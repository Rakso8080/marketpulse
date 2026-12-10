"""Bot wallet and signing boundary.

The bot wallet is a dedicated Solana hot wallet, not the user's Phantom wallet.
Its secret is generated and signed inside a short-lived Node process; the Python
service stores only an AES-256-GCM blob whose key lives in the macOS Keychain.
There is deliberately no key export, no withdrawal and no plaintext fallback.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from marketpulse.config import Settings
from marketpulse.db.repositories import Repositories
from marketpulse.logging_setup import get_logger

log = get_logger("marketpulse.trading.wallets")

KEYCHAIN_SERVICE = "com.marketpulse.bot-wallet"
KEYCHAIN_ACCOUNT = "default"
BASE58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


class WalletUnavailable(RuntimeError):
    pass


class WalletService:
    def __init__(self, settings: Settings, repos: Repositories):
        self.settings = settings
        self.repos = repos

    # -- keychain -----------------------------------------------------------
    def _security(self, *args: str) -> str:
        if not shutil.which("security"):
            raise WalletUnavailable("macOS Keychain (security) is not available; live mode is disabled")
        proc = subprocess.run(
            ["security", *args],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if proc.returncode != 0:
            raise WalletUnavailable("Keychain operation failed; live mode is disabled")
        return proc.stdout.strip()

    def _key(self, create: bool) -> str:
        try:
            value = self._security(
                "find-generic-password", "-w", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT
            )
        except WalletUnavailable:
            if not create:
                raise
            value = ""
        if value:
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                raise WalletUnavailable("Keychain entry is not a valid 32-byte key")
            return value
        if not create:
            raise WalletUnavailable("no bot wallet encryption key in the Keychain")
        value = secrets.token_hex(32)
        self._security(
            "add-generic-password",
            "-s",
            KEYCHAIN_SERVICE,
            "-a",
            KEYCHAIN_ACCOUNT,
            "-w",
            value,
            "-U",
        )
        return value

    # -- node signer --------------------------------------------------------
    def _node(self, payload: Dict[str, Any], timeout: int = 45) -> Dict[str, Any]:
        node = shutil.which("node")
        if not node:
            raise WalletUnavailable("Node.js is required for Solana signing")
        if not self.settings.signer_path.exists():
            raise WalletUnavailable("signer.mjs is missing")
        proc = subprocess.run(
            [node, str(self.settings.signer_path)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(self.settings.signer_path.parent.parent.parent),
        )
        if proc.returncode != 0:
            message = (proc.stderr or "signer failed").strip()[:300]
            log.warning("wallet signer failed: %s", message)
            raise WalletUnavailable("signer failed: {}".format(message))
        try:
            result = json.loads(proc.stdout)
        except ValueError as exc:
            raise WalletUnavailable("signer returned an invalid response") from exc
        if not isinstance(result, dict):
            raise WalletUnavailable("signer returned an invalid response")
        return result

    # -- public API ---------------------------------------------------------
    def bot(self) -> Optional[Dict[str, Any]]:
        return self.repos.trading.wallet("bot")

    def create_bot(self) -> Dict[str, Any]:
        existing = self.bot()
        if existing:
            return {"address": existing["address"], "created": False}
        key = self._key(create=True)
        result = self._node({"command": "new", "encryptionKeyHex": key})
        address = str(result.get("address") or "")
        if not BASE58_RE.match(address):
            raise WalletUnavailable("signer returned an invalid address")
        path = self.settings.wallets_dir / "{}.json".format(address)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result.get("encrypted") or {}, separators=(",", ":")), encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self.repos.trading.upsert_wallet(
            kind="bot",
            address=address,
            label="Sniper bot",
            encrypted_key_path=str(path),
            keychain_service=KEYCHAIN_SERVICE,
            keychain_account=KEYCHAIN_ACCOUNT,
        )
        self.repos.trading.add_event(
            kind="wallet",
            message="Created a dedicated Solana bot wallet at {}".format(address),
            mode="live",
        )
        return {"address": address, "created": True}

    def sign_transaction(self, transaction_base64: str) -> Dict[str, Any]:
        wallet = self.bot()
        if not wallet:
            raise WalletUnavailable("create the bot wallet before using live mode")
        path = Path(wallet.get("encrypted_key_path") or "")
        if not path.exists():
            raise WalletUnavailable("the encrypted bot key file is missing")
        try:
            encrypted = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WalletUnavailable("the encrypted bot key file is unreadable") from exc
        key = self._key(create=False)
        result = self._node(
            {
                "command": "sign",
                "encryptionKeyHex": key,
                "encrypted": encrypted,
                "transaction": transaction_base64,
            }
        )
        if result.get("address") != wallet["address"]:
            raise WalletUnavailable("signer address does not match the stored wallet")
        if not result.get("signedTransaction"):
            raise WalletUnavailable("signer did not return a signed transaction")
        return result

    def link_phantom(self, address: str) -> Dict[str, Any]:
        address = (address or "").strip()
        if not BASE58_RE.match(address):
            raise ValueError("that does not look like a Solana public address")
        self.repos.trading.upsert_wallet(kind="phantom_watch", address=address, label="Phantom watch-only")
        return {"address": address, "kind": "phantom_watch"}
