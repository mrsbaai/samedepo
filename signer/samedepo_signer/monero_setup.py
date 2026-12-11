"""One-off Monero wallet provisioning on the signer host.

Generates a 25-word MONERO mnemonic into the encrypted seed file (if missing)
and restores the deterministic wallet in monero-wallet-rpc. Idempotent. The
seed is never printed unless --show-seed is passed from an interactive TTY.

Usage: python -m samedepo_signer.monero_setup [--show-seed]
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

from cryptography.fernet import Fernet

from samedepo_signer import monero
from samedepo_signer.config import wallet_enc_path, wallet_key_path

SEED_LABEL = "MONERO"


def _cipher() -> Fernet:
    return Fernet(wallet_key_path().read_bytes())


def _seeds_text() -> str:
    return _cipher().decrypt(wallet_enc_path().read_bytes()).decode()


def _seed_value(text: str, label: str) -> Optional[str]:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == label:
            return lines[i + 1].strip()
    return None


def _append_seed(text: str, label: str, mnemonic: str) -> None:
    updated = text.rstrip("\n") + f"\n{label}\n{mnemonic}\n"
    wallet_enc_path().write_bytes(_cipher().encrypt(updated.encode()))


def _generate_mnemonic() -> str:
    from bip_utils import MoneroMnemonicGenerator

    return MoneroMnemonicGenerator().FromWordsNumber(25)


def _daemon_height(entry: dict) -> int:
    """Probe the configured daemons for a height without touching the wallet —
    no wallet exists yet when the restore runs."""
    for url in entry["daemon_urls"]:
        try:
            return int(monero.daemon_rpc(url, "get_info")["height"])
        except Exception:
            continue
    return 0


def run(show_seed: bool = False, is_tty: Optional[bool] = None) -> dict:
    text = _seeds_text()
    mnemonic = _seed_value(text, SEED_LABEL)
    generated = False
    if mnemonic is None:
        mnemonic = _generate_mnemonic()
        _append_seed(text, SEED_LABEL, mnemonic)
        generated = True

    restored = False
    entry = monero._entry()
    try:
        monero.rpc("open_wallet", {"filename": entry["wallet_file"], "password": entry["wallet_password"]})
    except Exception:
        height = _daemon_height(entry)
        monero.rpc("restore_deterministic_wallet", {
            "filename": entry["wallet_file"],
            "password": entry["wallet_password"],
            "seed": mnemonic,
            "restore_height": max(0, height - 10),
        })
        restored = True

    if show_seed:
        if is_tty is None:
            is_tty = sys.stdout.isatty() and sys.stdin.isatty()
        if is_tty:
            print(f"{SEED_LABEL} seed — back this up offline and never store it digitally:")
            print(mnemonic)
        else:
            print("Refusing to print the seed: --show-seed requires an interactive TTY.")

    return {"generated": generated, "restored": restored}


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision the Monero signer wallet")
    parser.add_argument("--show-seed", action="store_true",
                        help="Print the MONERO seed for offline backup (interactive TTY only)")
    args = parser.parse_args()
    result = run(show_seed=args.show_seed)
    print(f"done: generated={result['generated']} restored={result['restored']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
