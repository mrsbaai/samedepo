"""monero-wallet-rpc client: one wallet, per-customer subaddresses, remote-node failover."""
from __future__ import annotations

import logging
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Optional

import requests
from requests.auth import HTTPDigestAuth

from samedepo_signer import config

log = logging.getLogger(__name__)

PICONERO = Decimal(10 ** 12)
LEDGER_QUANTUM = Decimal("0.00000001")
# ~30 days of blocks scanned for incoming transfers, plus the pool.
INCOMING_WINDOW = 21600
# The wallet may lag the daemon by at most this many blocks before we send.
MAX_SYNC_LAG = 2


class WalletRpcError(Exception):
    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


class FundsLocked(Exception):
    """The wallet has the balance but recent deposits are still in Monero's 10-block lock."""

    def __init__(self, unlocked: str, required: str):
        super().__init__(f"funds locked: unlocked {unlocked}, required {required}")
        self.unlocked = unlocked
        self.required = required


class WalletSyncing(Exception):
    """The wallet trails the daemon by more than MAX_SYNC_LAG blocks."""


def _entry() -> dict:
    return config.NETWORKS["monero"]


def to_atomic(amount: str) -> int:
    """Exact conversion of an 8-decimal ledger string into piconero."""
    return int(Decimal(amount) * PICONERO)


def from_atomic_floor(piconero) -> str:
    """Piconero → 8-decimal ledger string, floored (sub-1e-8 dust stays treasury)."""
    xmr = Decimal(int(piconero)) / PICONERO
    return f"{xmr.quantize(LEDGER_QUANTUM, rounding=ROUND_FLOOR):.8f}"


def fee_from_atomic_ceil(piconero) -> str:
    """Fee quote: ceiled to 8 decimals so the limit never under-covers the real fee."""
    xmr = Decimal(int(piconero)) / PICONERO
    return f"{xmr.quantize(LEDGER_QUANTUM, rounding=ROUND_CEILING):.8f}"


def rpc(method: str, params: Optional[dict] = None) -> dict:
    """Low-level monero-wallet-rpc JSON-RPC call with digest auth."""
    entry = _entry()
    auth = None
    if entry["wallet_rpc_user"]:
        auth = HTTPDigestAuth(entry["wallet_rpc_user"], entry["wallet_rpc_password"])
    response = requests.post(
        entry["wallet_rpc_url"],
        json={"jsonrpc": "2.0", "id": "0", "method": method, "params": params or {}},
        auth=auth,
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    if "error" in data:
        raise WalletRpcError(data["error"].get("message", "wallet rpc error"), data["error"].get("code"))
    return data["result"]


def call(method: str, params: Optional[dict] = None) -> dict:
    """Wallet call that opens the configured wallet on demand."""
    try:
        return rpc(method, params)
    except WalletRpcError as exc:
        if exc.code not in (-1, -13) and "wallet" not in str(exc).lower():
            raise
        entry = _entry()
        rpc("open_wallet", {"filename": entry["wallet_file"], "password": entry["wallet_password"]})
        return rpc(method, params)


def daemon_rpc(url: str, method: str, params: Optional[dict] = None) -> dict:
    response = requests.post(
        url.rstrip("/") + "/json_rpc",
        json={"jsonrpc": "2.0", "id": "0", "method": method, "params": params or {}},
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()
    if "error" in data:
        raise WalletRpcError(data["error"].get("message", "daemon rpc error"), data["error"].get("code"))
    return data["result"]


_active_daemon: Optional[str] = None


def ensure_daemon() -> int:
    """Probe the remote nodes in order and point the wallet at the first healthy
    one (untrusted — remote nodes never see keys or balances). Returns the
    daemon height."""
    global _active_daemon
    urls = _entry()["daemon_urls"]
    ordered = ([_active_daemon] if _active_daemon else []) + [u for u in urls if u != _active_daemon]
    last_exc: Optional[Exception] = None
    for url in ordered:
        try:
            height = int(daemon_rpc(url, "get_info")["height"])
        except Exception as exc:
            last_exc = exc
            log.warning("monero daemon probe failed", extra={"daemon": url})
            continue
        if url != _active_daemon:
            ssl = "enabled" if url.startswith("https://") else "disabled"
            call("set_daemon", {
                "address": url.replace("https://", "").replace("http://", ""),
                "trusted": False,
                "ssl_support": ssl,
                "ssl_allow_any_cert": ssl == "enabled",
            })
            _active_daemon = url
        return height
    raise RuntimeError(f"No Monero daemon reachable: {last_exc}")


def synced() -> bool:
    wallet_height = int(call("get_height")["height"])
    return ensure_daemon() - wallet_height <= MAX_SYNC_LAG


def address_map(indices: list[int]) -> dict[int, str]:
    """minor index → subaddress string for the requested derivation indexes."""
    wanted = sorted(set(indices))
    result = call("get_address", {"account_index": 0, "address_index": wanted, "subaddr_indices": wanted})
    return {int(a["address_index"]): a["address"] for a in result.get("addresses", [])}


def ensure_subaddress(index: int) -> str:
    """Return the wallet's address at minor index, creating subaddresses up to
    it so the wallet watches it for incoming transfers."""
    try:
        result = call("get_address", {"account_index": 0, "address_index": [index], "subaddr_indices": [index]})
        addresses = result.get("addresses") or []
    except WalletRpcError:
        addresses = []
    if not addresses:
        existing = call("get_address", {"account_index": 0}).get("addresses") or []
        call("create_address", {"account_index": 0, "count": index + 1 - len(existing)})
        addresses = call("get_address", {"account_index": 0, "address_index": [index], "subaddr_indices": [index]}).get("addresses") or []
    if not addresses:
        raise RuntimeError(f"wallet has no address at index {index}")
    return addresses[0]["address"]


def incoming(indices: list[int], min_height: Optional[int] = None) -> list[dict]:
    """Confirmed + pool transfers into the given subaddresses, aggregated per
    (txid, subaddress). Pool entries report 0 confirmations."""
    daemon_height = ensure_daemon()
    if min_height is None:
        min_height = max(0, daemon_height - INCOMING_WINDOW)
    indices = sorted(set(int(i) for i in indices))
    result = call("get_transfers", {
        "in": True, "pool": True, "account_index": 0,
        "subaddr_indices": indices, "min_height": int(min_height), "filter_by_height": True,
    })
    addresses = address_map(indices)
    aggregated: dict[tuple, dict] = {}
    for bucket in ("in", "pool"):
        for transfer in result.get(bucket, []):
            if transfer.get("double_spend_seen"):
                continue
            minor = int(transfer.get("subaddr_index", {}).get("minor", 0))
            if bucket == "pool":
                confirmations = 0
            else:
                confirmations = int(transfer.get("confirmations")
                                    or max(0, daemon_height - int(transfer["height"]) + 1))
            key = (transfer["txid"], minor)
            row = aggregated.setdefault(key, {
                "tx_hash": transfer["txid"], "address": addresses.get(minor, ""),
                "index": minor, "amount": 0, "confirmations": confirmations,
            })
            row["amount"] += int(transfer["amount"])
            row["confirmations"] = max(row["confirmations"], confirmations)
    return [{**row, "amount": from_atomic_floor(row["amount"])} for row in aggregated.values()]


def unlocked_atomic() -> int:
    return int(call("get_balance", {"account_index": 0})["unlocked_balance"])


def transfer(destination: str, amount_atomic: int, do_not_relay: bool = False) -> dict:
    return call("transfer", {
        "destinations": [{"address": destination, "amount": amount_atomic}],
        "account_index": 0,
        "do_not_relay": do_not_relay,
    })
