"""
vault.py — Per-agent encrypted credential vault.
Uses AES-256-GCM via the cryptography library.
Master key is injected via VAULT_KEY env var (base64-encoded 32 bytes).
"""
import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VAULT_DIR = Path(os.environ.get("AGENT_VAULT", "/vault"))
VAULT_DIR.mkdir(parents=True, exist_ok=True)

def _get_key() -> bytes:
    raw = os.environ.get("VAULT_KEY", "")
    if not raw:
        raise RuntimeError("VAULT_KEY environment variable not set")
    return base64.b64decode(raw)


def _key_path(key: str) -> Path:
    safe = key.replace("/", "_").replace("..", "")
    return VAULT_DIR / f"{safe}.enc"


def store(key: str, value: str, metadata: dict | None = None) -> None:
    """Encrypt and store a credential."""
    aesgcm = AESGCM(_get_key())
    nonce = os.urandom(12)
    payload = json.dumps({"value": value, "meta": metadata or {}}).encode()
    ciphertext = aesgcm.encrypt(nonce, payload, None)
    _key_path(key).write_bytes(nonce + ciphertext)


def retrieve(key: str) -> dict:
    """Decrypt and return a credential."""
    path = _key_path(key)
    if not path.exists():
        raise KeyError(f"Vault key '{key}' not found")
    data = path.read_bytes()
    nonce, ciphertext = data[:12], data[12:]
    aesgcm = AESGCM(_get_key())
    payload = aesgcm.decrypt(nonce, ciphertext, None)
    return json.loads(payload)


def delete(key: str) -> None:
    """Remove a credential from the vault."""
    path = _key_path(key)
    if path.exists():
        path.unlink()


def list_keys() -> list[str]:
    """List all stored credential keys."""
    return [p.stem for p in VAULT_DIR.glob("*.enc")]
