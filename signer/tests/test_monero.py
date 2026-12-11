"""Feature 031 / XM01 — Monero signer tests (mocked wallet-rpc and daemons)."""
import hashlib
import hmac
import json
import time
from decimal import Decimal
from unittest.mock import patch

import pytest
import requests
from requests.auth import HTTPDigestAuth

from samedepo_signer import api as api_module
from samedepo_signer import config, fees, keys, monero, transactions

# Test vector: the 25-word mnemonic documented on docs.getmonero.org/mnemonics
# (24 words + checksum "strained"), cross-checked against its derivation.
MONERO_MNEMONIC = (
    "lush bagpipe stacking mice imitate village gang efficient strained "
    "different together vain puck roped pancakes shocking liar moisture "
    "memoir sorry syndrome kettle swept dehydrate strained"
)
PRIMARY = "49xUJKk4CfkQ7jKRgm3KaESpTdVmYRRH9HEvnJ1TioRogYDYnFpAoQeVo8FRfpyz5YA6WkHoaVrxAgo2ttsehmNz87nsotz"
SUB1 = "89c5jkmHRzq966ndAw2Z66NhB2a1mzw6REe95mFw9uW1J5vTHhUxqaeNT11ic3SYa9GzAcTqUtZNQcJNM7qNVMqtPeR3Hau"
SUB2 = "88VtqNW3375XwEHppwYdaX3RMSYuyKc3HJTUFddgwfbjQft5qbFS3wxTaNDXxeMVKGLuKmSS83tA3indKm5JhLrCQo1FkGu"

PICO = 10 ** 12


@pytest.fixture(autouse=True)
def _monero_state(monkeypatch):
    """Reset cached signer state and point config at test daemons."""
    monkeypatch.setattr(monero, "_active_daemon", None)
    monkeypatch.setitem(config.NETWORKS["monero"], "daemon_urls", ["https://node-a:18089", "https://node-b:18089"])
    fees._fee_cache.clear()
    yield


@pytest.fixture
def seed(monkeypatch):
    monkeypatch.setattr(keys, "_seed_for", lambda network: MONERO_MNEMONIC)


class FakeWalletRpc:
    """Stateful fake for the monero-wallet-rpc json_rpc endpoint."""

    def __init__(self):
        self.open = True
        self.wallet_exists = True
        self.height = 1000
        self.balance = 5 * PICO
        self.unlocked = 5 * PICO
        # minor index -> address; the wallet only knows indices already created.
        self.subaddresses = {0: PRIMARY, 1: SUB1, 2: SUB2}
        self.transfers = {"in": [], "pool": []}
        self.by_txid = {}
        self.relayed = []
        self.calls = []

    def __call__(self, method, params=None):
        params = params or {}
        self.calls.append(method)
        if method == "open_wallet":
            if not self.wallet_exists:
                raise monero.WalletRpcError("No wallet file", -1)
            self.open = True
            return {}
        if method == "restore_deterministic_wallet":
            self.wallet_exists = True
            self.open = True
            return {"address": PRIMARY}
        if not self.open:
            raise monero.WalletRpcError("No wallet file", -13)
        handler = getattr(self, f"_m_{method}", None)
        if handler is None:
            raise AssertionError(f"unmocked wallet-rpc method {method}")
        return handler(params)

    def _m_get_height(self, params):
        return {"height": self.height}

    def _m_set_daemon(self, params):
        return {"status": "OK", "trusted": params.get("trusted", False)}

    def _m_get_address(self, params):
        wanted = params.get("subaddr_indices")
        addrs = [
            {"address": addr, "address_index": i, "used": True}
            for i, addr in sorted(self.subaddresses.items())
            if wanted is None or i in wanted
        ]
        if wanted is not None and not addrs:
            raise monero.WalletRpcError("Subaddress index doesn't exist", -37)
        return {"address": self.subaddresses[0], "addresses": addrs}

    def _m_create_address(self, params):
        count = int(params.get("count", 1))
        start = max(self.subaddresses) + 1
        for offset in range(count):
            self.subaddresses[start + offset] = f"8sub{start + offset}"
        return {"address": self.subaddresses[start], "address_index": start}

    def _m_get_transfers(self, params):
        assert params.get("account_index") == 0
        result = {}
        for key in ("in", "pool"):
            if params.get(key):
                items = [
                    t for t in self.transfers[key]
                    if t.get("subaddr_index", {}).get("minor", 0) in (params.get("subaddr_indices") or [])
                    and (not params.get("filter_by_height") or int(t.get("height", 0)) >= params.get("min_height", 0))
                ]
                if items:
                    result[key] = items
        return result

    def _m_get_balance(self, params):
        if params.get("subaddr_indices"):
            return {"balance": PICO, "unlocked_balance": PICO}
        return {"balance": self.balance, "unlocked_balance": self.unlocked}

    def _m_transfer(self, params):
        if params.get("do_not_relay"):
            return {"fee": 30_000_000, "tx_hash": "dryhash"}
        self.relayed.append(params)
        return {"fee": 30_000_000, "tx_hash": "senthash"}

    def _m_get_transfer_by_txid(self, params):
        txid = params.get("txid")
        if txid not in self.by_txid:
            raise monero.WalletRpcError("no transfer with txid", -8)
        return {"transfer": self.by_txid[txid], "transfers": [self.by_txid[txid]]}


def fake_daemons(heights):
    """heights: {url: height}; missing urls raise a connection error."""

    def _daemon(url, method, params=None):
        if url not in heights:
            raise requests.ConnectionError("unreachable")
        return {"height": heights[url], "status": "OK"}

    return _daemon


@pytest.fixture
def wallet(monkeypatch):
    fake = FakeWalletRpc()
    monkeypatch.setattr(monero, "rpc", fake)
    monkeypatch.setattr(monero, "daemon_rpc", fake_daemons({"https://node-a:18089": 1002, "https://node-b:18089": 1002}))
    return fake


def _signed_post(client, path, payload):
    body = json.dumps(payload)
    ts = str(int(time.time()))
    sig = hmac.new(api_module.auth.API_KEY.encode(), f"{ts}.{body}".encode(), hashlib.sha256).hexdigest()
    return client.post(path, data=body, content_type="application/json",
                       headers={"X-Signer-Timestamp": ts, "X-Signer-Signature": sig},
                       environ_base={"REMOTE_ADDR": "127.0.0.1"})


@pytest.fixture
def client():
    api_module.app.config["TESTING"] = True
    api_module.Config.manual_approval = False
    api_module.Config.allowed_ips = ["127.0.0.1"]
    return api_module.app.test_client()


# A1 — registry -----------------------------------------------------------------


def test_monero_network_registered():
    entry = config.NETWORKS["monero"]
    assert entry["family"] == "monero"
    assert entry["kind"] == "native"
    assert entry["seed_label"] == "MONERO"
    assert entry["decimals"] == 12
    assert entry["wallet_rpc_url"].startswith("http")
    assert isinstance(entry["daemon_urls"], list) and entry["daemon_urls"]


# A2 — client behaviour ---------------------------------------------------------


def test_rpc_uses_digest_auth(monkeypatch):
    calls = {}

    def post(url, json=None, auth=None, timeout=None):
        calls.update(url=url, json=json, auth=auth, timeout=timeout)
        response = type("R", (), {"raise_for_status": lambda s: None,
                                  "json": staticmethod(lambda: {"result": {"ok": 1}})})()
        return response

    monkeypatch.setitem(config.NETWORKS["monero"], "wallet_rpc_user", "user")
    monkeypatch.setitem(config.NETWORKS["monero"], "wallet_rpc_password", "pass")
    monkeypatch.setattr(monero.requests, "post", post)
    assert monero.rpc("get_height") == {"ok": 1}
    assert isinstance(calls["auth"], HTTPDigestAuth)
    assert calls["auth"].username == "user" and calls["auth"].password == "pass"
    assert calls["timeout"] is not None
    assert calls["json"]["method"] == "get_height"


def test_wallet_opened_on_demand(monkeypatch, wallet):
    wallet.open = False
    assert monero.call("get_height") == {"height": 1000}
    assert "open_wallet" in wallet.calls


def test_daemon_failover_and_sync_gate(monkeypatch, wallet):
    monkeypatch.setattr(monero, "daemon_rpc",
                        fake_daemons({"https://node-b:18089": 1002}))
    assert monero.ensure_daemon() == 1002
    # node-a unreachable -> wallet switched to node-b, untrusted.
    set_daemon = wallet.calls.count("set_daemon")
    assert set_daemon == 1

    wallet.height = 1000  # daemon 1002: lag 2 is within the gate
    assert monero.synced() is True
    wallet.height = 900
    assert monero.synced() is False


def test_piconero_conversion():
    assert monero.to_atomic("1.23456789") == 1_234_567_890_000
    assert monero.to_atomic("0.00000001") == 10_000
    # Incoming amounts floor to 8 decimals; dust below 1e-8 is dropped.
    assert monero.from_atomic_floor(1_234_567_890_123) == "1.23456789"
    assert monero.from_atomic_floor(9999) == "0.00000000"
    # Outgoing fee strings are exact 8-decimal values.
    assert monero.fee_from_atomic_ceil(30_000_000) == "0.00003000"
    assert monero.fee_from_atomic_ceil(30_000_001) == "0.00003001"


# A3 — derivation ----------------------------------------------------------------


def test_derive_address_matches_monero_docs_vector(seed):
    assert keys.derive_address("monero", 0) == PRIMARY
    assert keys.derive_address("monero", 1) == SUB1
    assert keys.derive_address("monero", 2) == SUB2


def test_derive_address_endpoint_expands_wallet(client, seed, wallet):
    # index 5 is unknown to the wallet -> create_address expands it.
    expected = keys.derive_address("monero", 5)
    wallet.subaddresses[5] = expected
    del wallet.subaddresses[5]  # wallet still must create it first
    created = {}

    def create(params):
        idx = max(wallet.subaddresses) + 1
        created["count"] = params.get("count")
        for i in range(int(params.get("count", 1))):
            wallet.subaddresses[idx + i] = expected if idx + i == 5 else f"8x{i}"
        return {"address": expected, "address_index": idx}

    wallet._m_create_address = create
    response = _signed_post(client, "/derive-address", {"network": "monero", "index": 5})
    assert response.status_code == 200
    assert response.get_json()["data"]["address"] == expected


def test_derive_address_mismatch_returns_500(client, seed, wallet):
    wallet.subaddresses[1] = "8" + "x" * 94  # wallet disagrees with derivation
    response = _signed_post(client, "/derive-address", {"network": "monero", "index": 1})
    assert response.status_code == 500
    assert response.get_json()["error"] == "monero_address_mismatch"


# A4 — /incoming ------------------------------------------------------------------


def _transfer(txid, minor, amount, height=None, double_spend=False):
    return {
        "txid": txid, "amount": amount,
        "height": height if height is not None else 1000,
        "subaddr_index": {"major": 0, "minor": minor},
        "confirmations": None if height is None else 3,
        "double_spend_seen": double_spend,
    }


def test_incoming_aggregates_and_drops_double_spend(client, wallet):
    wallet.transfers = {
        "in": [
            _transfer("aa" * 32, 1, 2 * PICO, height=1000),
            _transfer("aa" * 32, 1, 1 * PICO + 5555, height=1000),  # same tx, second output
            _transfer("bb" * 32, 1, 4 * PICO, height=999, double_spend=True),
            _transfer("cc" * 32, 2, 7 * PICO, height=995),
        ],
        "pool": [_transfer("dd" * 32, 1, 8 * PICO)],
    }
    response = _signed_post(client, "/incoming", {"network": "monero", "indices": [1, 2]})
    assert response.status_code == 200
    txs = {t["tx_hash"]: t for t in response.get_json()["data"]["transactions"]}
    assert set(txs) == {"aa" * 32, "cc" * 32, "dd" * 32}
    # Aggregated per (txid, subaddress); amount floored to 8 decimals.
    assert txs["aa" * 32]["amount"] == "3.00000000"
    assert txs["aa" * 32]["index"] == 1
    assert txs["aa" * 32]["address"] == SUB1
    assert txs["dd" * 32]["confirmations"] == 0  # pool entry
    assert txs["cc" * 32]["confirmations"] > 0


def test_incoming_default_window_is_last_21600_blocks(client, wallet):
    seen_params = {}
    original = wallet._m_get_transfers
    wallet._m_get_transfers = lambda params: (seen_params.update(params), original(params))[1]

    response = _signed_post(client, "/incoming", {"network": "monero", "indices": [1]})
    assert response.status_code == 200
    # daemon height 1002 - 21600 → clamped to 0; pool + confirmed scanned.
    assert seen_params["min_height"] == 0
    assert seen_params["in"] is True and seen_params["pool"] is True


def test_incoming_rejects_non_monero_network(client):
    response = _signed_post(client, "/incoming", {"network": "bitcoin", "indices": [1]})
    assert response.status_code == 400


# A5 — fee / withdraw / balance / receipt / unsupported ----------------------------


def test_fee_estimate_uses_non_relayed_transfer(client, wallet):
    response = _signed_post(client, "/fee", {"network": "monero", "amount": "0.5"})
    assert response.status_code == 200
    assert response.get_json()["data"]["fee"] == "0.00003000"
    assert wallet.relayed == []  # never broadcast


def test_withdraw_success(client, wallet):
    response = _signed_post(client, "/withdraw", {
        "network": "monero", "index": 0, "destination": SUB1,
        "amount": "2.00000000", "fee": "0.00003000",
    })
    assert response.status_code == 200
    assert response.get_json()["data"]["tx_hash"] == "senthash"
    sent = wallet.relayed[0]
    # Native fee out of amount: destination receives amount - fee.
    assert sent["destinations"][0]["amount"] == 2 * PICO - 30_000_000
    assert sent["destinations"][0]["address"] == SUB1


def test_withdraw_funds_locked_returns_422(client, wallet):
    wallet.balance = 10 * PICO
    wallet.unlocked = 1 * PICO  # rest still in the 10-block lock
    response = _signed_post(client, "/withdraw", {
        "network": "monero", "index": 0, "destination": SUB1,
        "amount": "2.00000000", "fee": "0.00003000",
    })
    assert response.status_code == 422
    body = response.get_json()
    assert body["error"] == "funds_locked"
    assert "unlocked" in body and "required" in body
    assert wallet.relayed == []


def test_withdraw_wallet_syncing_returns_503(client, wallet):
    wallet.height = 100  # far behind the daemon
    response = _signed_post(client, "/withdraw", {
        "network": "monero", "index": 0, "destination": SUB1,
        "amount": "2.00000000", "fee": "0.00003000",
    })
    assert response.status_code == 503
    assert response.get_json()["error"] == "wallet_syncing"
    assert wallet.relayed == []


def test_withdraw_dry_run_does_not_relay_and_records_checks(client, wallet):
    response = _signed_post(client, "/withdraw", {
        "network": "monero", "index": 0, "destination": SUB1,
        "amount": "2.00000000", "fee": "0.00003000", "dry_run": True,
    })
    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["dry_run"] is True
    assert wallet.relayed == []
    names = [c["name"] for c in data["checks"]]
    assert names  # at least one check recorded


def test_balance_account_and_subaddress(client, wallet):
    response = _signed_post(client, "/balance", {"network": "monero", "index": 0})
    assert response.get_json()["data"]["balance"] == "5.00000000"
    response = _signed_post(client, "/balance", {"network": "monero", "index": 7})
    assert response.get_json()["data"]["balance"] == "1.00000000"


def test_receipt_shapes_like_other_families(client, wallet):
    wallet.by_txid["aa" * 32] = {"height": 1000, "confirmations": 4, "fee": 30_000_000}
    response = _signed_post(client, "/receipt", {"network": "monero", "tx_hash": "aa" * 32})
    data = response.get_json()["data"]
    assert data["status"] == "confirmed"
    assert data["confirmations"] == 4
    assert data["fee"] == "0.00003000"


def test_receipt_unknown_tx_reports_not_seen(client, wallet):
    response = _signed_post(client, "/receipt", {"network": "monero", "tx_hash": "ee" * 32})
    data = response.get_json()["data"]
    assert data["status"] == "pending" and data["seen"] is False


@pytest.mark.parametrize("path,payload", [
    ("/sweep", {"network": "monero", "source_index": 1, "destination_index": 0, "amount": "1", "fee": "0.00003"}),
    ("/topup", {"network": "monero", "source_index": 0, "destination_index": 1, "amount": "0.01", "fee": "0.00003"}),
    ("/speedup", {"network": "monero", "index": 0, "tx_hash": "aa" * 32}),
])
def test_unsupported_endpoints_return_400(client, wallet, path, payload):
    response = _signed_post(client, path, payload)
    assert response.status_code == 400
    assert response.get_json()["error"] == "unsupported_for_network"


# A6 — setup -----------------------------------------------------------------------


def test_setup_generates_seed_and_restores(monkeypatch, tmp_path, wallet):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key()
    key_file = tmp_path / "key"
    enc_file = tmp_path / "wallets.enc"
    key_file.write_bytes(key)
    enc_file.write_bytes(Fernet(key).encrypt(b"BITCOIN\nseed words\n"))

    monkeypatch.setattr(config, "_WALLET_KEY_FILE", key_file)
    monkeypatch.setattr(config, "_WALLET_ENC_FILE", enc_file)
    monkeypatch.setattr("samedepo_signer.monero_setup.wallet_key_path", lambda: key_file)
    monkeypatch.setattr("samedepo_signer.monero_setup.wallet_enc_path", lambda: enc_file)

    wallet.wallet_exists = False  # wallet does not exist yet -> restore runs
    from samedepo_signer import monero_setup
    result = monero_setup.run(show_seed=False)

    assert "restore_deterministic_wallet" in wallet.calls
    text = Fernet(key).decrypt(enc_file.read_bytes()).decode()
    assert "MONERO" in text
    words = text.splitlines()[-1].split()
    assert len(words) == 25
    assert result["restored"] is True


def test_setup_idempotent_and_seed_never_printed(monkeypatch, tmp_path, wallet, capsys):
    from cryptography.fernet import Fernet
    from samedepo_signer import monero_setup

    key = Fernet.generate_key()
    key_file = tmp_path / "key"
    enc_file = tmp_path / "wallets.enc"
    key_file.write_bytes(key)
    seed_lines = "MONERO\n" + MONERO_MNEMONIC + "\n"
    enc_file.write_bytes(Fernet(key).encrypt(seed_lines.encode()))

    monkeypatch.setattr("samedepo_signer.monero_setup.wallet_key_path", lambda: key_file)
    monkeypatch.setattr("samedepo_signer.monero_setup.wallet_enc_path", lambda: enc_file)

    wallet.open = True  # wallet already restored
    result = monero_setup.run(show_seed=False, is_tty=True)
    assert result["restored"] is False
    out = capsys.readouterr().out
    assert MONERO_MNEMONIC.split()[0] not in out

    # --show-seed on a non-tty still refuses to print.
    monero_setup.run(show_seed=True, is_tty=False)
    out = capsys.readouterr().out
    assert MONERO_MNEMONIC.split()[0] not in out

    # Only an interactive TTY prints it.
    monero_setup.run(show_seed=True, is_tty=True)
    out = capsys.readouterr().out
    assert MONERO_MNEMONIC in out
