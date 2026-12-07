"""Symmetric encryption for secrets GravityLAN keeps at rest (SSH keys, passwords).

New secrets are sealed with AES-256-GCM (CNSA 2.0 strength, also against Grover). Its key is
derived with HKDF-SHA256 from the 32 random bytes of the vault key, so the key format stays a
Fernet key: GRAVITYLAN_VAULT_KEY when set, otherwise <data_dir>/ssh_vault.key, which is generated
on first use with owner-only permissions. Losing that file makes stored secrets unreadable, so it
is deliberately not part of the JSON backup (see docs/adr/002-ssh-keystore.md).

Values from before 0.9 are Fernet tokens (AES-128-CBC + HMAC-SHA256). They still decrypt, and the
startup migration re-encrypts them (see is_legacy and app.database.migrations).
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import threading
from pathlib import Path
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import settings

logger = logging.getLogger(__name__)

VAULT_KEY_FILENAME = "ssh_vault.key"

# Stored values with this prefix are AES-256-GCM: prefix + urlsafe base64(nonce || ciphertext || tag).
# Fernet tokens always start with "gAAAA", so the two never clash.
AESGCM_PREFIX = "gv2:"
_NONCE_BYTES = 12
_HKDF_INFO = b"gravitylan secret vault v2 aes-256-gcm"


class VaultError(Exception):
    """Raised when the vault key is unusable or a stored secret cannot be decrypted."""
    pass


class SecretVault:
    """Lazily initialised AES-256-GCM vault with a Fernet fallback for old values; thread-safe."""

    def __init__(self, key_file: Optional[Path] = None, env_key: Optional[str] = None):
        self._key_file = key_file
        self._env_key = env_key
        self._fernet: Optional[Fernet] = None
        self._aesgcm: Optional[AESGCM] = None
        self._lock = threading.Lock()

    @property
    def key_source(self) -> str:
        """'env' when the key comes from GRAVITYLAN_VAULT_KEY, otherwise 'file'."""
        return "env" if self._configured_env_key() else "file"

    def encrypt(self, plaintext: str) -> str:
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._get_aesgcm().encrypt(nonce, plaintext.encode("utf-8"), None)
        return AESGCM_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")

    def decrypt(self, token: str) -> str:
        try:
            if token.startswith(AESGCM_PREFIX):
                raw = base64.urlsafe_b64decode(token[len(AESGCM_PREFIX):].encode("ascii"))
                if len(raw) < _NONCE_BYTES + 16:
                    raise InvalidTag()
                plain = self._get_aesgcm().decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], None)
                return plain.decode("utf-8")
            return self._get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidTag, InvalidToken, binascii.Error, ValueError) as exc:
            raise VaultError(
                "Stored secret cannot be decrypted. Was the vault key (ssh_vault.key / GRAVITYLAN_VAULT_KEY) replaced?"
            ) from exc

    @staticmethod
    def is_legacy(token: Optional[str]) -> bool:
        """True for a stored value still in the old Fernet format (re-encrypted by the startup migration)."""
        return bool(token) and not token.startswith(AESGCM_PREFIX)

    def reencrypt(self, token: str) -> str:
        """Return the value sealed with AES-256-GCM; one that already is stays unchanged."""
        return token if not self.is_legacy(token) else self.encrypt(self.decrypt(token))

    def encrypt_optional(self, plaintext: Optional[str]) -> Optional[str]:
        return self.encrypt(plaintext) if plaintext else None

    def decrypt_optional(self, token: Optional[str]) -> Optional[str]:
        return self.decrypt(token) if token else None

    def _configured_env_key(self) -> str:
        return (self._env_key if self._env_key is not None else settings.vault_key).strip()

    def _key_path(self) -> Path:
        return self._key_file or settings.data_dir / VAULT_KEY_FILENAME

    def _get_fernet(self) -> Fernet:
        self._load()
        return self._fernet

    def _get_aesgcm(self) -> AESGCM:
        self._load()
        return self._aesgcm

    def _load(self) -> None:
        if self._fernet is not None:
            return
        with self._lock:
            if self._fernet is not None:
                return
            key = self._read_or_create_key()
            try:
                fernet = Fernet(key)
                raw = base64.urlsafe_b64decode(key)
            except (ValueError, binascii.Error) as exc:
                raise VaultError("The vault key is not a valid Fernet key.") from exc
            # The vault key holds 32 random bytes; HKDF turns them into an independent AES-256 key.
            aes_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_HKDF_INFO).derive(raw)
            self._aesgcm = AESGCM(aes_key)
            self._fernet = fernet

    def _read_or_create_key(self) -> bytes:
        env_key = self._configured_env_key()
        if env_key:
            return env_key.encode("ascii")

        key_path = self._key_path()
        if key_path.exists():
            return key_path.read_bytes().strip()

        key = Fernet.generate_key()
        key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # Another worker created it in the meantime.
            return key_path.read_bytes().strip()
        with os.fdopen(fd, "wb") as fh:
            fh.write(key)
        logger.info("Generated new secret vault key at %s", key_path)
        return key


vault = SecretVault()
