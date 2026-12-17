"""Notifications aggregate API router for GravityLAN."""

import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.api.policy import policy
from app.database import get_db
from app.api.auth import get_current_admin
from app.models.device import DeviceHistory
from app.schemas.notification import NotificationResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("", response_model=list[NotificationResponse], dependencies=[policy(scope="devices:read")])
async def list_notifications(
    since: datetime | None = None,
    unread: bool | None = None,
    device_id: int | None = None,
    # A negative limit used to lift the cap (SQLite reads LIMIT -1 as "no limit")
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> list[NotificationResponse]:
    """Retrieve dynamic notifications aggregated from system history logs with filtering support."""
    query = _filtered_history(select(DeviceHistory).options(
        selectinload(DeviceHistory.device),
        selectinload(DeviceHistory.service)
    ), since, unread, device_id)
    query = query.order_by(DeviceHistory.timestamp.desc()).limit(limit)

    result = await db.execute(query)
    return [_to_notification(h) for h in result.scalars().all()]


def _filtered_history(query, since: datetime | None, unread: bool | None, device_id: int | None):
    """Apply the read state, device and time filters of the notification list."""
    if unread is not None:
        query = query.where(DeviceHistory.read == (not unread))
    if device_id is not None:
        query = query.where(DeviceHistory.device_id == device_id)
    if since is not None:
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        query = query.where(DeviceHistory.timestamp >= since)
    return query


# (title, severity, type) per history status
_SERVICE_UP = ("🟢 Service online", "success", "service_up")
_SERVICE_DOWN = ("⚠️ Service ausgefallen", "error", "service_down")
_DEVICE_EVENTS = {
    "online": ("🟢 Gerät online", "success", "device_online"),
    "up": ("🟢 Gerät online", "success", "device_online"),
    "offline": ("🔴 Gerät offline", "warning", "device_offline"),
    "down": ("🔴 Gerät offline", "warning", "device_offline"),
    "ip_changed": ("📡 IP-Adresse geändert", "info", "ip_changed"),
    "mac_conflict": ("⚠️ IP-/MAC-Konflikt", "warning", "mac_conflict"),
    "new_device": ("✨ Neues Gerät", "info", "new_device"),
}
_UNKNOWN_EVENT = ("System-Ereignis", "info", "unknown")


def _event_kind(h: DeviceHistory) -> tuple[str, str, str]:
    """(title, severity, type) of a history entry."""
    if h.service_id:
        return _SERVICE_UP if h.status in ("up", "online") else _SERVICE_DOWN
    return _DEVICE_EVENTS.get(h.status, _UNKNOWN_EVENT)


def _to_notification(h: DeviceHistory) -> NotificationResponse:
    """One notification built from a history entry."""
    title, severity, event_type = _event_kind(h)
    dev_name = h.device.display_name or h.device.ip if h.device else f"Device #{h.device_id}"
    return NotificationResponse(
        id=h.id,
        title=title,
        message=h.message or f"{dev_name} is now {h.status}",
        read=bool(getattr(h, "read", False)),
        timestamp=h.timestamp,
        type=event_type,
        severity=severity,
        device_id=h.device_id
    )


@router.post("/{notification_id}/read", dependencies=[policy(scope="devices:write")])
async def mark_notification_read(
    notification_id: int,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> dict:
    """Mark a single notification as read."""
    entry = await db.get(DeviceHistory, notification_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Notification not found")
    entry.read = True
    await db.commit()
    return {"status": "success", "id": notification_id, "read": True}


@router.post("/read-all", dependencies=[policy(scope="devices:write")])
async def mark_all_notifications_read(
    device_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> dict:
    """Mark all unread notifications as read, optionally filtered by device."""
    stmt = update(DeviceHistory).where(DeviceHistory.read == False)
    if device_id is not None:
        stmt = stmt.where(DeviceHistory.device_id == device_id)
    stmt = stmt.values(read=True)
    res = await db.execute(stmt)
    await db.commit()
    return {"status": "success", "marked_read": res.rowcount or 0}
