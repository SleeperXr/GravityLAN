"""Secret vault: AES-256-GCM for new values, Fernet values from before still readable and migrated."""

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.database import migrations
from app.models.proxmox import ProxmoxIntegration
from app.models.ssh import SshKey, SshProfile
from app.services import secret_vault
from app.services.secret_vault import AESGCM_PREFIX, SecretVault, VaultError


@pytest.fixture
def test_vault(tmp_path, monkeypatch):
    vault = SecretVault(key_file=tmp_path / "ssh_vault.key", env_key="")
    monkeypatch.setattr(secret_vault, "vault", vault)
    return vault


def _legacy(vault: SecretVault, plaintext: str) -> str:
    """A value as versions before 0.9 stored it: a plain Fernet token under the same key."""
    return Fernet(vault._read_or_create_key()).encrypt(plaintext.encode()).decode()


def test_new_values_are_aes_gcm_and_round_trip(test_vault):
    token = test_vault.encrypt("geheim äöü")
    assert token.startswith(AESGCM_PREFIX)
    assert test_vault.decrypt(token) == "geheim äöü"
    assert test_vault.encrypt("x") != test_vault.encrypt("x")  # fresh nonce each time


def test_key_file_format_is_unchanged(test_vault, tmp_path):
    test_vault.encrypt("x")
    Fernet((tmp_path / "ssh_vault.key").read_bytes().strip())  # still a valid Fernet key


def test_legacy_fernet_values_still_decrypt(test_vault):
    old = _legacy(test_vault, "alt")
    assert test_vault.is_legacy(old)
    assert test_vault.decrypt(old) == "alt"
    new = test_vault.reencrypt(old)
    assert not test_vault.is_legacy(new)
    assert test_vault.decrypt(new) == "alt"
    assert test_vault.reencrypt(new) == new


def test_env_key_works(tmp_path):
    key = Fernet.generate_key().decode()
    a = SecretVault(key_file=tmp_path / "a.key", env_key=key)
    b = SecretVault(key_file=tmp_path / "b.key", env_key=key)
    assert b.decrypt(a.encrypt("same key")) == "same key"
    assert not (tmp_path / "a.key").exists()


@pytest.mark.parametrize("mutate", [
    lambda t: t[:-4] + ("AAAA" if not t.endswith("AAAA") else "BBBB"),
    lambda t: AESGCM_PREFIX + "!!kein-base64!!",
    lambda t: AESGCM_PREFIX + "QUJD",
])
def test_tampered_or_broken_values_raise_vault_error(test_vault, mutate):
    with pytest.raises(VaultError):
        test_vault.decrypt(mutate(test_vault.encrypt("x")))


def test_other_key_raises_vault_error(tmp_path):
    token = SecretVault(key_file=tmp_path / "a.key", env_key="").encrypt("x")
    with pytest.raises(VaultError):
        SecretVault(key_file=tmp_path / "b.key", env_key="").decrypt(token)


@pytest.mark.asyncio
async def test_startup_migration_reencrypts_legacy_values(db, test_vault, tmp_path):
    key = SshKey(name="k", key_type="ssh-ed25519", fingerprint="fp", public_key="pub",
                 encrypted_private_key=_legacy(test_vault, "PRIVATE"), encrypted_passphrase=None)
    profile = SshProfile(name="p", host="h", username="u", auth_method="password",
                         encrypted_password=test_vault.encrypt("already new"))
    foreign = SecretVault(key_file=tmp_path / "other.key", env_key="")
    proxmox = ProxmoxIntegration(url="https://pve", token_id="t", encrypted_secret=_legacy(foreign, "lost"))
    db.add_all([key, profile, proxmox])
    await db.commit()
    already_new = profile.encrypted_password
    unreadable = proxmox.encrypted_secret

    await migrations._reencrypt_vault_secrets(db)

    key = (await db.execute(select(SshKey))).scalar_one()
    profile = (await db.execute(select(SshProfile))).scalar_one()
    proxmox = (await db.execute(select(ProxmoxIntegration))).scalar_one()
    assert key.encrypted_private_key.startswith(AESGCM_PREFIX)
    assert test_vault.decrypt(key.encrypted_private_key) == "PRIVATE"
    assert key.encrypted_passphrase is None
    assert profile.encrypted_password == already_new
    assert proxmox.encrypted_secret == unreadable  # wrong key: left untouched

    # A second start finds nothing more to do
    await migrations._reencrypt_vault_secrets(db)
    assert (await db.execute(select(SshKey))).scalar_one().encrypted_private_key == key.encrypted_private_key
