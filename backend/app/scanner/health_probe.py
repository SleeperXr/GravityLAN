"""Network & Device Health Telemetry Collector.

Periodically measures round-trip latency, service port response times, and SSL certificate
validity for every monitored device, persisting time-series samples for historical dashboards.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import async_session
from app.models.agent import AgentToken
from app.models.device import Device, DeviceHealthSample
from app.scanner.presence import (
    FALLBACK_PROBE_PORTS,
    get_offline_threshold,
    register_miss,
    register_seen,
)
from app.scanner.sync import commit_or_discard
from app.scanner.utils import (
    check_ssl_expiry_days,
    ensure_utc,
    measure_ping_latency_ms,
    measure_tcp_latency_ms,
)
from app.services.agent_activity import load_intervals, stale_window
from app.services.mac_observations import open_conflict_device_ids
from app.services.cache_service import dashboard_cache, topology_cache

logger = logging.getLogger(__name__)

# Concurrency limit for background latency/health probes
MAX_PROBE_CONCURRENCY = 15
SERVICE_PROBE_TIMEOUT = 0.8
SERVICE_RETRY_TIMEOUT = 2.0


SSL_RECHECK_SECONDS = 21600  # certificate expiry is re-read every 6 hours

ProbeResult = tuple[float | None, str | None, bool]  # latency_ms, probe_type, is_online
_OFFLINE: ProbeResult = (None, None, False)


def _ssl_check_due(svc, now: datetime) -> bool:
    """Whether an HTTPS service's certificate expiry should be read again on this pass."""
    if not (svc.protocol.lower() == "https" or svc.port in (443, 8443)):
        return False
    if svc.ssl_checked_at is None:
        return True
    return (now - ensure_utc(svc.ssl_checked_at)).total_seconds() > SSL_RECHECK_SECONDS


async def _probe_single_service(
    ip: str, hostname: str | None, svc, now: datetime
) -> tuple[int, float | None, int | None, bool]:
    """Probe a single service port for TCP RTT and (every 6h) SSL certificate expiry."""
    rtt = await measure_tcp_latency_ms(ip, svc.port, timeout=SERVICE_PROBE_TIMEOUT)
    if rtt is None:
        # One slow answer (a busy NAS, a sleeping disk) is no outage: a second, more patient try decides
        rtt = await measure_tcp_latency_ms(ip, svc.port, timeout=SERVICE_RETRY_TIMEOUT)

    if rtt is None or getattr(svc, "ignore_ssl", False) or not _ssl_check_due(svc, now):
        return svc.id, rtt, None, False
    ssl_days = await check_ssl_expiry_days(ip, svc.port, hostname, timeout=2.0)
    return svc.id, rtt, ssl_days, True


async def _probe_device_services(
    dev: Device, now: datetime
) -> tuple[dict[int, tuple[float | None, int | None, bool]], list[float]]:
    """Probe every configured service of a device concurrently; returns results by id and the RTTs that answered."""
    if not dev.services:
        return {}, []
    svc_probes = await asyncio.gather(
        *(_probe_single_service(dev.ip, dev.hostname, svc, now) for svc in dev.services)
    )
    service_results = {svc_id: (rtt, ssl_days, ssl_checked) for svc_id, rtt, ssl_days, ssl_checked in svc_probes}
    service_rtts = [rtt for _, rtt, _, _ in svc_probes if rtt is not None]
    return service_results, service_rtts


async def _fallback_tcp_probe(ip: str) -> ProbeResult:
    """Fallback probe for devices without services (SSH, Web, etc.)."""
    tcp_rtts = await asyncio.gather(
        *(measure_tcp_latency_ms(ip, p, timeout=0.5) for p in FALLBACK_PROBE_PORTS)
    )
    alive_rtts = [r for r in tcp_rtts if r is not None]
    return (min(alive_rtts), "tcp", True) if alive_rtts else _OFFLINE


async def _overall_reachability(dev: Device, ping_rtt: float | None, service_rtts: list[float]) -> ProbeResult:
    """Pick the device's latency and probe method: ICMP first, then answering services, then fallback ports."""
    if ping_rtt is not None:
        return ping_rtt, "icmp", True
    if service_rtts:
        return min(service_rtts), "tcp", True
    if not dev.services:
        return await _fallback_tcp_probe(dev.ip)
    return _OFFLINE


async def _probe_single_device(
    dev: Device, now: datetime, semaphore: asyncio.Semaphore
) -> tuple[DeviceHealthSample, dict[int, tuple[float | None, int | None, bool]]]:
    """Probe a single device for latency, service responsiveness, and SSL expiry."""
    async with semaphore:
        ping_rtt = await measure_ping_latency_ms(dev.ip, timeout=0.8)
        service_results, service_rtts = await _probe_device_services(dev, now)
        latency_ms, probe_type, is_online = await _overall_reachability(dev, ping_rtt, service_rtts)

        sample = DeviceHealthSample(
            device_id=dev.id,
            timestamp=now.replace(tzinfo=None),
            is_online=is_online,
            latency_ms=latency_ms,
            probe_type=probe_type,
            ports_up=len(service_rtts),
            ports_total=len(dev.services),
        )
        return sample, service_results


async def _mark_failed_services(devices: list[Device], now: datetime, semaphore: asyncio.Semaphore) -> int:
    """Probe the services of devices with an open MAC conflict and mark the ones that fail as down.

    A port that answers may be the other box's, so a success changes nothing. A port that does not
    answer is down for everyone who uses the address, whichever box holds it right now: hiding that
    while the conflict is open left a real outage invisible. Returns the number of failed services,
    whose state or telemetry changed and must be committed.
    """
    async def probe(dev: Device):
        async with semaphore:
            return dev, await asyncio.gather(
                *(_probe_single_service(dev.ip, dev.hostname, svc, now) for svc in dev.services),
                return_exceptions=True,
            )

    marked = 0
    for result in await asyncio.gather(*(probe(dev) for dev in devices), return_exceptions=True):
        if isinstance(result, BaseException):
            logger.debug("Service probe error on a device with a MAC conflict: %s", result)
            continue
        dev, svc_results = result
        marked += _mark_down(dev, _failed_service_ids(svc_results), now)
    return marked


def _failed_service_ids(svc_results: list) -> set[int]:
    """Ids of the services whose probe ran and got no answer."""
    return {r[0] for r in svc_results if not isinstance(r, BaseException) and r[1] is None}


def _mark_down(dev: Device, failed: set[int], now: datetime) -> int:
    """Mark the device's services in ``failed`` as down; returns how many were marked."""
    marked = 0
    for svc in dev.services:
        if svc.id in failed:
            svc.latency_ms = None
            svc.last_checked = now
            svc.is_up = False
            marked += 1
    return marked


@dataclass
class _ProbeContext:
    """What one probe pass needs besides the devices: thresholds and each device's agent heartbeat."""

    now: datetime
    offline_threshold: int
    tokens_by_dev: dict[int, AgentToken]
    intervals: dict


async def _load_probe_devices(db) -> list[Device]:
    """Every visible device with a real IP address, services loaded."""
    res = await db.execute(
        select(Device)
        .options(selectinload(Device.services))
        .where(Device.is_hidden == False, Device.ip_placeholder == False)
    )
    return list(res.scalars().all())


async def _active_tokens_by_device(db, device_ids: list[int]) -> dict[int, AgentToken]:
    """The active agent token of each device that has one."""
    res_tokens = await db.execute(
        select(AgentToken).where(
            AgentToken.device_id.in_(device_ids),
            AgentToken.is_active.is_(True),
        )
    )
    return {t.device_id: t for t in res_tokens.scalars().all()}


def _apply_service_results(dev: Device, svc_results: dict, now: datetime) -> None:
    """Write the latest probe outcome into each of the device's services."""
    for svc in dev.services:
        if svc.id not in svc_results:
            continue
        rtt, ssl_days, ssl_checked = svc_results[svc.id]
        svc.latency_ms = rtt
        svc.last_checked = now
        svc.is_up = rtt is not None
        if ssl_checked:
            svc.ssl_expiry_days = ssl_days
            svc.ssl_checked_at = now


def _agent_is_stale(token: AgentToken | None, ctx: _ProbeContext, device_id: int) -> bool:
    """Whether the device's agent heartbeat is missing or older than its stale window."""
    agent_last_seen = ensure_utc(token.last_seen) if token and token.last_seen else None
    if not agent_last_seen:
        return True
    return (ctx.now - agent_last_seen).total_seconds() > stale_window(ctx.intervals.get(device_id))


async def _register_unreachable(dev: Device, db, ctx: _ProbeContext) -> None:
    """Count a missed probe for a device that answered neither ICMP nor TCP, unless its agent vouches for it."""
    token = ctx.tokens_by_dev.get(dev.id)
    agent_stale = _agent_is_stale(token, ctx, dev.id)
    if token is not None and agent_stale:
        # Both independent channels (ICMP/TCP probe + 30s agent heartbeat) confirm offline
        dev.missed_scans = max(dev.missed_scans or 0, ctx.offline_threshold - 1)
        await register_miss(dev, db, ctx.offline_threshold)
    elif dev.services and token is None:
        # Devices with services are skipped by planner.py (_cleanup_devices);
        # since ICMP and all configured service TCP ports failed here, count the miss.
        await register_miss(dev, db, ctx.offline_threshold)


async def _apply_probe_result(dev: Device, result, db, ctx: _ProbeContext) -> DeviceHealthSample | None:
    """Apply one device's probe outcome to its services and presence; returns its sample, or None on error."""
    if isinstance(result, Exception):
        logger.debug(f"Health probe error for {dev.ip}: {result}")
        return None
    sample, svc_results = result
    # Update services telemetry first so service state reflects the latest probe
    _apply_service_results(dev, svc_results, ctx.now)
    if sample.is_online:
        dev.last_seen = ctx.now
        register_seen(dev)
    else:
        await _register_unreachable(dev, db, ctx)
    return sample


async def _commit_conflict_only_pass(db, services_failed: int) -> int:
    """Save a pass that probed only devices with a MAC conflict; such a pass samples nothing."""
    if services_failed and await commit_or_discard(db) == "ok":
        dashboard_cache.invalidate_all()
    return 0


async def _commit_samples(db, samples: list[DeviceHealthSample]) -> int:
    """Commit the pass's state changes, then its samples; returns how many devices were sampled."""
    # The samples go to telemetry.db after the state changes (lock order, see app.database)
    outcome = await commit_or_discard(db, telemetry_rows=samples)
    if outcome != "ok":
        # The rollback dropped this pass's samples and state changes; the next pass probes again
        logger.warning("Health probe pass not saved (%s): %d samples dropped", outcome, len(samples))
        return 0
    dashboard_cache.invalidate_all()
    topology_cache.invalidate()
    logger.debug(f"Health probe pass completed: {len(samples)} devices sampled")
    return len(samples)


async def _load_probe_context(db, device_ids: list[int], now: datetime) -> _ProbeContext:
    """Read the offline threshold, agent tokens and agent intervals one pass needs."""
    return _ProbeContext(
        now=now,
        offline_threshold=await get_offline_threshold(db),
        tokens_by_dev=await _active_tokens_by_device(db, device_ids),
        intervals=await load_intervals(db),
    )


async def _split_conflicted(db, devices: list[Device]) -> tuple[list[Device], list[Device]]:
    """Split devices into those to probe and those with an open MAC conflict and services to check.

    Devices with an open MAC conflict cannot be confirmed by L3 probes alone: they get no
    presence change and no health sample, so a foreign box at the IP neither wakes the device
    nor writes false-positive samples (normal L3 devices without conflict continue).
    """
    conflict_ids = await open_conflict_device_ids(db, [d.id for d in devices])
    probe_devices = [dev for dev in devices if dev.id not in conflict_ids]
    conflicted = [dev for dev in devices if dev.id in conflict_ids and dev.services]
    return probe_devices, conflicted


async def _probe_and_apply(db, devices: list[Device], semaphore: asyncio.Semaphore, ctx: _ProbeContext) -> list:
    """Probe the devices concurrently and apply each outcome; returns the samples of the devices that answered a probe."""
    results = await asyncio.gather(
        *(_probe_single_device(dev, ctx.now, semaphore) for dev in devices), return_exceptions=True
    )
    samples = [await _apply_probe_result(dev, result, db, ctx) for dev, result in zip(devices, results)]
    return [s for s in samples if s is not None]


async def run_health_probe_pass() -> int:
    """Execute a single network-wide health and latency probing pass.

    Returns the number of devices sampled.
    """
    now = datetime.now(UTC)

    async with async_session() as db:
        devices = await _load_probe_devices(db)
        if not devices:
            return 0

        semaphore = asyncio.Semaphore(MAX_PROBE_CONCURRENCY)
        ctx = await _load_probe_context(db, [d.id for d in devices], now)
        probe_devices, conflicted = await _split_conflicted(db, devices)
        services_failed = await _mark_failed_services(conflicted, now, semaphore) if conflicted else 0
        if not probe_devices:
            return await _commit_conflict_only_pass(db, services_failed)

        samples = await _probe_and_apply(db, probe_devices, semaphore, ctx)
        return await _commit_samples(db, samples)
