"""Admin settings for the read-only Proxmox VE integration (Settings > Proxmox VE)."""
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.policy import policy, NO_API_TOKEN
from app.database import get_db
from app.models.proxmox import ProxmoxIntegration
from app.services.audit import record as audit
from app.services.cache_service import discovery_cache
from app.services import proxmox as proxmox_service
from app.services.proxmox import ProxmoxError, sync_lock, sync_proxmox, write_lock
from app.services.secret_vault import VaultError, vault

router = APIRouter(prefix="/api/settings/proxmox", tags=["proxmox"])

TOKEN_ID_PATTERN = re.compile(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+![A-Za-z0-9_.-]+")


def _plain_https_url(value: str):
    """The parsed URL when it is a bare HTTPS API address (no credentials, query, fragment or other path), else None."""
    if any(c.isspace() for c in value):
        return None
    try:
        parsed = urlsplit(value)
        _ = parsed.port  # raises ValueError for a port out of range
    except ValueError:
        return None
    return parsed if _is_bare_api_address(parsed) else None


def _is_bare_api_address(parsed) -> bool:
    """True for an https URL with a host, the API path at most, and no credentials, query or fragment."""
    if parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/api2/json"):
        return False
    return not (parsed.username or parsed.password or parsed.query or parsed.fragment)


class ProxmoxSettings(BaseModel):
    enabled: bool = False
    url: str = Field(default="", max_length=500)
    token_id: str = Field(default="", max_length=255)
    token_secret: SecretStr | None = None
    verify_tls: bool = True

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value:
            return ""
        parsed = _plain_https_url(value)
        if parsed is None:
            raise ValueError("Use an HTTPS Proxmox address such as https://pve.example:8006, without credentials or a query.")
        return f"https://{parsed.netloc}"

    @field_validator("token_id")
    @classmethod
    def validate_token_id(cls, value: str) -> str:
        value = value.strip()
        if value and not TOKEN_ID_PATTERN.fullmatch(value):
            raise ValueError("Token ID must have the form user@realm!token-name.")
        return value


def public_settings(connection: ProxmoxIntegration | None) -> dict:
    """The settings without the secret; has_token_secret says whether one is stored."""
    if not connection:
        return {"enabled": False, "url": "", "token_id": "", "verify_tls": True,
                "has_token_secret": False, "last_sync": None, "last_error": None}
    return {"enabled": connection.enabled, "url": connection.url, "token_id": connection.token_id,
            "verify_tls": connection.verify_tls, "has_token_secret": bool(connection.encrypted_secret),
            "last_sync": connection.last_sync, "last_error": connection.last_error}


@router.get("", dependencies=[policy(scope="settings:read")])
async def get_settings(db: AsyncSession = Depends(get_db)):
    return public_settings(await db.get(ProxmoxIntegration, 1))


def _checked_secret(body: ProxmoxSettings) -> str:
    """The new token secret ("" when none was entered); printable ASCII, at most 4096 characters."""
    secret = body.token_secret.get_secret_value() if body.token_secret else ""
    if secret and (len(secret) > 4096 or any(not 33 <= ord(c) <= 126 for c in secret)):
        raise HTTPException(400, "Invalid API token secret.")
    return secret


def _target_changed(body: ProxmoxSettings, connection: ProxmoxIntegration) -> bool:
    """Whether the server address or token ID differs from the stored one."""
    return body.url != connection.url or body.token_id != connection.token_id


def _check_complete(body: ProxmoxSettings, connection: ProxmoxIntegration | None, secret: str) -> None:
    """Refuse an enabled connection without address, token ID or secret, and a stored secret for another target."""
    stored = bool(connection and connection.encrypted_secret)
    if body.enabled and not all((body.url, body.token_id, secret or stored)):
        raise HTTPException(400, "An enabled connection needs an API address, token ID and token secret.")
    # A stored token must never be sent to a server or token ID it was not entered for
    if stored and not secret and _target_changed(body, connection):
        raise HTTPException(400, "Enter the token secret again when changing the server or token ID.")


def _encrypt_secret(secret: str) -> str:
    try:
        return vault.encrypt(secret)
    except VaultError:
        raise HTTPException(500, "Cannot encrypt the Proxmox token. Check the secret vault key.")


@router.put("", dependencies=[policy(callers=NO_API_TOKEN, step_up="credentials")])
async def save_settings(body: ProxmoxSettings, request: Request, db: AsyncSession = Depends(get_db)):
    async with write_lock:
        connection = await db.get(ProxmoxIntegration, 1)
        secret = _checked_secret(body)
        _check_complete(body, connection, secret)
        if not connection:
            connection = ProxmoxIntegration(id=1)
            db.add(connection)
        if secret or _target_changed(body, connection):
            proxmox_service.clear_report()  # describes another server or token now
        if secret:
            connection.encrypted_secret = _encrypt_secret(secret)
        connection.enabled = body.enabled
        connection.url = body.url
        connection.token_id = body.token_id
        connection.verify_tls = body.verify_tls
        connection.last_error = None
        await db.commit()
        discovery_cache.invalidate()
        result = public_settings(connection)
    await audit(request, "proxmox.save", target=urlsplit(body.url).hostname or "",
                detail=f"enabled={body.enabled} verify_tls={body.verify_tls} new_secret={bool(secret)}")
    return result


@router.delete("", status_code=204, dependencies=[policy(callers=NO_API_TOKEN, step_up="credentials")])
async def disconnect(request: Request, db: AsyncSession = Depends(get_db)):
    async with write_lock:
        connection = await db.get(ProxmoxIntegration, 1)
        if not connection:
            return
        host = urlsplit(connection.url).hostname or ""
        await db.delete(connection)
        await db.commit()
        discovery_cache.invalidate()
        proxmox_service.clear_report()
    await audit(request, "proxmox.delete", target=host)


@router.get("/report", dependencies=[policy(scope="settings:read")])
async def last_sync_report():
    """What the last sync found per guest; null until a sync ran since the start."""
    return {"report": proxmox_service.last_report}


class AddToDashboard(BaseModel):
    ips: list[str] = Field(..., min_length=1, max_length=proxmox_service.MAX_ADD_AT_ONCE)


@router.post("/add-to-dashboard", dependencies=[policy(scope="settings:write")])
async def add_to_dashboard(body: AddToDashboard, request: Request, db: AsyncSession = Depends(get_db)):
    """Put chosen guests of the last sync on the dashboard (Settings > Proxmox VE > Last sync)."""
    try:
        added = await proxmox_service.add_guests_to_dashboard(db, body.ips)
    except ProxmoxError as exc:
        raise HTTPException(400, str(exc))
    await audit(request, "proxmox.add_to_dashboard", target=", ".join(a["ip"] for a in added)[:200],
                detail=f"{len(added)} device(s)")
    return {"added": added}


@router.post("/sync", dependencies=[policy(scope="settings:write")])
async def synchronize(db: AsyncSession = Depends(get_db)):
    if sync_lock.locked():
        raise HTTPException(409, "A Proxmox sync is already running. Try again shortly.")
    try:
        return await sync_proxmox(db)
    except ProxmoxError as exc:
        raise HTTPException(502, str(exc))
