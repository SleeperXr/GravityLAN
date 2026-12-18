"""Summary API endpoint for GravityLAN."""

import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from app.api.policy import policy
from app.database import get_db
from app.api.auth import get_current_admin
from app.models.device import Device, Service
from app.models.agent import AgentToken, DeviceMetrics
from app.schemas.summary import SummaryResponse, ActiveIssue
from app.scanner.utils import ensure_utc
from app.services.agent_activity import is_token_reporting, load_intervals
from app.api.scanner import state

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/summary", tags=["summary"])

@router.get("", response_model=SummaryResponse, dependencies=[policy(scope="devices:read")])
async def get_summary(
    token: str = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
) -> SummaryResponse:
    """Fetch aggregated system metrics and status summary."""
    now = datetime.now(timezone.utc)
    intervals = await load_intervals(db)

    devices = (await db.execute(select(Device.id, Device.is_online))).all()
    online_devices = sum(1 for d in devices if d.is_online)

    # Active tokens only: revoked/pending placeholders are not agents
    agents = (await db.execute(select(AgentToken).where(AgentToken.is_active.is_(True)))).scalars().all()
    active_device_ids = [a.device_id for a in agents if is_token_reporting(a, intervals.get(a.device_id), now)]
    avg_cpu, avg_ram = await _latest_averages(db, active_device_ids)

    return SummaryResponse(
        devices={
            "total": len(devices),
            "online": online_devices,
            "offline": len(devices) - online_devices
        },
        agents={
            "total": len(agents),
            "active": len(active_device_ids),
            "avg_cpu": round(avg_cpu, 2),
            "avg_ram": round(avg_ram, 2)
        },
        scanner={
            "status": state.last_progress.status.value if state.last_progress else "idle",
            "last_scan": await _last_scan(db)
        },
        active_issues=await _offline_agent_issues(db, intervals, now) + await _down_service_issues(db),
    )


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


async def _latest_averages(db: AsyncSession, device_ids: list[int]) -> tuple[float, float]:
    """Mean CPU and RAM of the latest report of each given device (0.0 without any)."""
    if not device_ids:
        return 0.0, 0.0
    metrics_res = await db.execute(
        select(DeviceMetrics).where(DeviceMetrics.id.in_(
            select(func.max(DeviceMetrics.id)).group_by(DeviceMetrics.device_id)
        ))
    )
    latest_metrics = {m.device_id: m for m in metrics_res.scalars().all()}
    reports = [m for dev_id in device_ids if (m := latest_metrics.get(dev_id)) is not None]
    cpu_vals = [m.cpu_percent for m in reports if m.cpu_percent is not None]
    ram_vals = [m.ram_percent for m in reports if m.ram_percent is not None]
    return _mean(cpu_vals), _mean(ram_vals)


async def _last_scan(db: AsyncSession) -> datetime | None:
    """When a device was last seen, else when the last scan reported progress."""
    last_scan_dt = (await db.execute(select(func.max(Device.last_seen)))).scalar_one_or_none()
    if last_scan_dt:
        return ensure_utc(last_scan_dt)
    if state.last_progress:
        return ensure_utc(state.last_progress.timestamp)
    return None


def _device_name(dev: Device) -> str:
    return dev.display_name or dev.hostname or dev.ip


async def _offline_agent_issues(db: AsyncSession, intervals: dict, now: datetime) -> list[dict]:
    """Offline agents: only devices with an active agent token that stopped reporting."""
    res = await db.execute(
        select(Device, AgentToken)
        .join(AgentToken, Device.id == AgentToken.device_id)
        .where(AgentToken.is_active.is_(True))
    )
    issues = []
    for dev, agent_token in res.all():
        if is_token_reporting(agent_token, intervals.get(dev.id), now):
            continue
        last_seen_str = ensure_utc(agent_token.last_seen).isoformat() if agent_token.last_seen else "never"
        issues.append({
            "type": "agent_offline",
            "severity": "error",
            "device_id": dev.id,
            "device_name": _device_name(dev),
            "details": f"Agent has not reported since {last_seen_str}"
        })
    return issues


async def _down_service_issues(db: AsyncSession) -> list[dict]:
    """Every service that is down."""
    res = await db.execute(
        select(Service, Device)
        .join(Device, Service.device_id == Device.id)
        .where(Service.is_up == False)
    )
    return [{
        "type": "service_down",
        "severity": "error",
        "device_id": dev.id,
        "device_name": _device_name(dev),
        "details": f"Service {svc.name} on port {svc.port} is down"
    } for svc, dev in res.all()]




issues_router = APIRouter(prefix="/api/issues", tags=["issues"])

@issues_router.get("", response_model=list[ActiveIssue], dependencies=[policy(scope="devices:read")])
async def get_active_issues(
    device_id: int | None = None,
    type: str | None = None,
    token: str = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
) -> list[ActiveIssue]:
    """Exposes active issues as a standalone list with optional filters."""
    summary = await get_summary(token, db)
    issues = summary.active_issues
    
    if device_id is not None:
        issues = [i for i in issues if i.device_id == device_id]
        
    if type is not None:
        issues = [i for i in issues if i.type == type]
        
    return issues
