"""Dashboard/Full Scan logic — Health checks and Management Port discovery."""

import asyncio
import logging
import os
from datetime import datetime, timezone
from sqlalchemy import select
from app.database import async_session
from app.models.device import Device
from app.models.network import Subnet
from app.scanner.discovery import ScanCancelled, discover_hosts_simple
from app.scanner.subnets import scan_target_ips
from app.scanner.arp import resolve_mac_addresses
from app.scanner.l2_duplicates import add_duplicate_answers
from app.scanner.port_scanner import scan_ports
from app.scanner.presence import (
    DEFAULT_OFFLINE_THRESHOLD,
    FALLBACK_PROBE_PORTS,
    get_offline_threshold,
    register_miss,
    register_seen,
    update_interface_presence,
)
from app.services.cache_service import discovery_cache, dashboard_cache, topology_cache
from app.services.mac_observations import collect_usable_macs_by_ip, macs_differ, open_conflict_device_ids

logger = logging.getLogger(__name__)

# Ports that make a device "interesting" for management/dashboard
MANAGEMENT_PORTS = [22, 80, 443, 8000, 8080, 8443, 23, 161, 5000, 5001]


async def _sync_local_docker_containers():
    """Sync local Docker containers into the device registry when available."""
    from app.services.docker_service import docker_service
    from app.scanner.sync import sync_docker_containers

    if not docker_service.is_available():
        return
    try:
        local_c = await asyncio.to_thread(docker_service.get_local_containers)  # blocking Docker API
        if local_c:
            logger.info(f"Dashboard: Syncing {len(local_c)} local Docker containers...")
            await sync_docker_containers(local_c)
    except Exception as e:
        logger.warning(f"Dashboard: Docker container sync failed: {e}")


async def _discover_subnet_hosts(subnet: str, cancel_event: asyncio.Event | None = None) -> list[dict]:
    """Ping/ARP discovery for one subnet; returns resolved hosts."""
    from app.scanner.sync import sync_hosts_batch

    dns_server = None
    async with async_session() as db:
        res_sub = await db.execute(select(Subnet).where(Subnet.cidr == subnet))
        sub_obj = res_sub.scalar_one_or_none()
        if sub_obj:
            dns_server = sub_obj.dns_server

    try:
        target_ips = scan_target_ips(subnet)
    except ValueError as e:
        logger.error(f"Dashboard: Skipping subnet '{subnet}': {e}")
        return []

    # No callback here either to prevent many commits
    alive_hosts = await discover_hosts_simple(target_ips, dns_server=dns_server, cancel_event=cancel_event)
    if cancel_event and cancel_event.is_set():
        resolved = alive_hosts  # stopped: keep what was found, no more ARP/ping probes
    else:
        resolved = await resolve_mac_addresses(alive_hosts)
        # Every box that answers at a monitored device's address, not just the one ARP kept
        await add_duplicate_answers(resolved, cancel_event)

    if resolved:
        await sync_hosts_batch(resolved, is_planner_scan=False, should_invalidate_cache=False)
    return resolved


def _is_docker_host(ip: str) -> bool:
    from app.services.docker_service import docker_service

    host_ip = os.getenv("DOCKER_HOST_IP")
    return ip == host_ip and docker_service.is_available()


def _mark_device_online(dev, alive_host):
    """Refresh last_seen and backfill MAC/vendor from the alive-map entry."""
    dev.last_seen = datetime.now(timezone.utc)
    if alive_host and not dev.mac:
        dev.mac = alive_host.get("mac")
        if dev.mac:
            dev.vendor = alive_host.get("vendor")


def _has_mac_conflict_in_scan(dev, alive_map: dict, macs_by_ip: dict[str, set[str]] | None = None) -> bool:
    """True when this scan saw a usable MAC at ``dev.ip`` that conflicts with ``dev.mac``."""
    if macs_by_ip is not None:
        observed = macs_by_ip.get(dev.ip, ())
    else:
        alive_host = alive_map.get(dev.ip)
        observed = (alive_host.get("mac"),) if alive_host else ()
    return any(macs_differ(dev.mac, m) for m in observed)


async def _update_device_health(
    dev, alive_map: dict, open_ports: list, db, offline_threshold: int = DEFAULT_OFFLINE_THRESHOLD,
    macs_by_ip: dict[str, set[str]] | None = None,
):
    """Update online state, MAC/vendor backfill and service status for one device."""
    if _has_mac_conflict_in_scan(dev, alive_map, macs_by_ip):
        # Conflicting L2 MAC at this IP: stay neutral (no online confirmation, no miss, no foreign ports)
        return
    is_online = dev.ip in alive_map or bool(open_ports) or _is_docker_host(dev.ip)

    if is_online:
        _mark_device_online(dev, alive_map.get(dev.ip))
        register_seen(dev)
    else:
        # Offline only after N consecutive misses (history + webhook shared with planner)
        await register_miss(dev, db, offline_threshold)

    for svc in dev.services:
        svc.is_up = svc.port in open_ports
        svc.last_checked = datetime.now(timezone.utc)


def _mark_unreachable_services_down(dev, open_ports: list) -> None:
    """Presence frozen by a MAC conflict: a service that does not answer is down, one that answers
    changes nothing (it may be the other box's port), as in the health probe."""
    now = datetime.now(timezone.utc)
    for svc in dev.services:
        if svc.port not in open_ports:
            svc.is_up = False
            svc.last_checked = now


def _is_set(cancel_event: asyncio.Event | None) -> bool:
    return bool(cancel_event and cancel_event.is_set())


async def _frozen_device_ids(db, batch, alive_map: dict, macs_by_ip: dict[str, set[str]] | None) -> set[int]:
    """Devices whose presence stays frozen: an open MAC conflict, or a foreign MAC seen in this scan."""
    open_conflicts = await open_conflict_device_ids(db, [dev.id for dev in batch])
    return {
        dev.id for dev in batch
        if dev.id in open_conflicts or _has_mac_conflict_in_scan(dev, alive_map, macs_by_ip)
    }


def _scan_device_ports(dev: Device, alive_map: dict, cancel_event: asyncio.Event | None):
    """Port scan of a device's service ports (fallback ports without services); patient for silent hosts."""
    target_ports = [s.port for s in dev.services] or FALLBACK_PROBE_PORTS
    timeout = 0.5 if dev.ip in alive_map else 1.0
    return scan_ports(dev.ip, ports=target_ports, timeout=timeout, cancel_event=cancel_event)


async def _check_health_batch(
    batch, alive_map: dict, db, offline_threshold: int = DEFAULT_OFFLINE_THRESHOLD,
    cancel_event: asyncio.Event | None = None,
    macs_by_ip: dict[str, set[str]] | None = None,
) -> bool:
    """Port-scan one batch of devices and update their health; False when stopped before applying it.

    A port scan cut short by Stop finds nothing, so its results are not applied: they would
    count every device of the batch as a miss.
    """
    # Presence stays frozen while a MAC conflict is open, also when this scan saw no foreign MAC
    # (the other box went quiet, or a routed subnet shows no MAC at all). Only a clean sighting of
    # the documented MAC, applied by the sync before this phase, closes the conflict.
    frozen_ids = await _frozen_device_ids(db, batch, alive_map, macs_by_ip)
    checkable = [dev for dev in batch if dev.id not in frozen_ids or dev.services]
    if not checkable:
        return not _is_set(cancel_event)

    batch_results = await asyncio.gather(
        *(_scan_device_ports(dev, alive_map, cancel_event) for dev in checkable)
    )
    if _is_set(cancel_event):
        return False
    for dev, open_ports in zip(checkable, batch_results):
        if dev.id in frozen_ids:
            _mark_unreachable_services_down(dev, open_ports)
        else:
            await _update_device_health(dev, alive_map, open_ports, db, offline_threshold, macs_by_ip=macs_by_ip)
    return True


async def _run_health_phase(
    alive_map: dict, progress_callback=None, scanned_subnets: list[str] | None = None,
    cancel_event: asyncio.Event | None = None,
    macs_by_ip: dict[str, set[str]] | None = None,
):
    """Verify health of all known dashboard devices; returns the device list.

    Stopped: the batches already checked stay saved, no further batch starts, and the batch that
    was running and the interface presence are not applied. The caller raises ScanCancelled.
    """
    async with async_session() as db:
        from sqlalchemy.orm import selectinload

        res_dev = await db.execute(
            select(Device).options(selectinload(Device.services))
        )
        devices = res_dev.scalars().all()
        offline_threshold = await get_offline_threshold(db)

        logger.info(f"Dashboard: Verifying health for {len(devices)} devices.")
        if progress_callback: await progress_callback(f"Verifying {len(devices)} devices...")

        batch_size = 12  # Increased batch size for efficiency
        for i in range(0, len(devices), batch_size):
            if _is_set(cancel_event):
                break
            if not await _check_health_batch(
                devices[i:i+batch_size], alive_map, db, offline_threshold, cancel_event, macs_by_ip=macs_by_ip,
            ):
                break
            # One commit per batch
            await db.commit()

        if scanned_subnets and not _is_set(cancel_event):
            await update_interface_presence(db, scanned_subnets, set(alive_map), offline_threshold)
            # A Stop during its query: the changes are only in the session, so drop them
            if _is_set(cancel_event):
                await db.rollback()
            else:
                await db.commit()

        dashboard_cache.invalidate_all()
        topology_cache.invalidate()
    return devices


def _invalidate_scan_caches() -> None:
    discovery_cache.invalidate()
    dashboard_cache.invalidate_all()
    topology_cache.invalidate()


def _stopped(where: str):
    """End a stopped dashboard scan: what it saved so far shows, then ScanCancelled."""
    logger.info("Dashboard: Scan cancelled %s", where)
    _invalidate_scan_caches()
    raise ScanCancelled()


async def _find_new_management_devices(all_resolved_hosts: list[dict], devices, cancel_event: asyncio.Event | None = None) -> list[dict]:
    """Scan unknown hosts for management ports; returns new-found hosts (stops early on ``cancel_event``)."""
    from app.scanner.classifier import classify_device

    new_found_hosts = []
    # A router's VLAN addresses are interfaces of a known device, not new finds
    known_ips = {d.ip for d in devices} | {i.ip for d in devices for i in d.interfaces}

    for host in all_resolved_hosts:
        if cancel_event and cancel_event.is_set():
            break
        ip = host["ip"]
        if ip in known_ips:
            continue
        # For new hosts, we check management ports
        found_ports = await scan_ports(ip, ports=MANAGEMENT_PORTS, timeout=0.5, cancel_event=cancel_event)
        if found_ports:
            classification = classify_device({"ip": ip, "ports": found_ports})
            hostname = host.get("hostname") or classification.get("hostname")
            new_found_hosts.append({
                "ip": ip,
                "mac": host.get("mac"),
                "hostname": hostname,
                "vendor": host.get("vendor"),
                "ports": found_ports
            })
    return new_found_hosts


async def _discover_subnet_safely(subnet: str, progress_callback=None, cancel_event: asyncio.Event | None = None) -> list[dict]:
    """Discover one subnet; logs and returns [] on failure."""
    try:
        if progress_callback: await progress_callback(f"Ping/ARP discovery on {subnet}...")
        resolved = await _discover_subnet_hosts(subnet, cancel_event)
    except Exception as e:
        logger.error(f"Discovery failed for subnet {subnet}: {e}")
        return []
    if resolved and progress_callback:
        await progress_callback("EVENT:RELOAD_DEVICES")
    return resolved


async def _run_discovery_phase(subnets: list[str], progress_callback=None, cancel_event: asyncio.Event | None = None) -> list[dict]:
    """Ping/ARP discovery across all subnets; returns every resolved host."""
    all_resolved_hosts = []
    for subnet in subnets:
        if cancel_event and cancel_event.is_set():
            break
        resolved = await _discover_subnet_safely(subnet, progress_callback, cancel_event)
        all_resolved_hosts.extend(resolved)
    logger.info(f"Dashboard: Discovery phase complete. Found {len(all_resolved_hosts)} potential hosts.")
    return all_resolved_hosts


async def run_dashboard_scan(subnets: list[str], progress_callback=None, cancel_event: asyncio.Event | None = None):
    """
    Executes a deep scan for the Dashboard.
    1. Checks health of all existing Dashboard devices.
    2. Scans subnets for 'relevant' devices (with management ports).

    ``cancel_event`` stops it with ScanCancelled. Stopped during the discovery, the health phase
    does not run (it would count every device the cut-short discovery missed as offline); stopped
    later, the health batches checked so far stay, and the search for new devices,
    ``scanner.initial_scan_done`` and scan.complete are left out. A Stop after the new finds are
    saved comes too late: the scan completes.
    """
    logger.info("Dashboard: Starting hybrid strongest scan (Ping/ARP + Port Health).")
    if progress_callback: await progress_callback("Dashboard: Starting discovery...")

    # Sync local Docker containers first
    await _sync_local_docker_containers()

    from app.scanner.sync import sync_hosts_batch

    # 1. Faster discovery phase
    all_resolved_hosts = await _run_discovery_phase(subnets, progress_callback, cancel_event)
    if _is_set(cancel_event):
        _stopped(f"after discovery of {len(all_resolved_hosts)} hosts; health phase skipped")

    # Map for quick lookup (and all observed usable MACs per IP for conflict detection)
    # The first entry of an address is the one ARP/nmap reported; further ones are other boxes
    # that answer there too (l2_duplicates) and only count for the conflict check
    alive_map = _first_answer_by_ip(all_resolved_hosts)
    macs_by_ip = collect_usable_macs_by_ip(all_resolved_hosts)

    # 2. Deep Health & Service Phase (judged against a complete discovery)
    devices = await _run_health_phase(
        alive_map, progress_callback, scanned_subnets=subnets, cancel_event=cancel_event, macs_by_ip=macs_by_ip,
    )
    if _is_set(cancel_event):
        _stopped("during the health phase; no search for new devices")

    # 3. Intelligent Discovery Phase (New Finds)
    logger.info("Dashboard: Scanning for new management devices.")
    if progress_callback: await progress_callback("Searching for new devices...")

    new_found_hosts = await _find_new_management_devices(all_resolved_hosts, devices, cancel_event)
    if _is_set(cancel_event):
        _stopped("while searching for new devices; nothing new saved")

    if new_found_hosts:
        await sync_hosts_batch(new_found_hosts, is_planner_scan=False)
    # From here on the scan completes, also if Stop arrived while the new finds were saved

    await _mark_initial_scan_done()
    logger.info(f"Dashboard scan finished. Discovered {len(new_found_hosts)} new interesting devices.")
    await _announce_dashboard_scan(len(new_found_hosts))

    # Final invalidation
    discovery_cache.invalidate()
    dashboard_cache.invalidate_all()
    topology_cache.invalidate()
    return len(new_found_hosts)


def _first_answer_by_ip(hosts: list[dict]) -> dict[str, dict]:
    """Map for quick lookup: the first entry of each address.

    The first entry of an address is the one ARP/nmap reported; further ones are other boxes
    that answer there too (l2_duplicates) and only count for the conflict check.
    """
    alive_map: dict[str, dict] = {}
    for h in hosts:
        alive_map.setdefault(h["ip"], h)
    return alive_map


async def _mark_initial_scan_done() -> None:
    """Record that the first full scan has run (the setup wizard waits for it)."""
    async with async_session() as db:
        from app.models.setting import Setting
        res_done = await db.execute(select(Setting).where(Setting.key == "scanner.initial_scan_done"))
        if res_done.scalar_one_or_none() is None:
            db.add(Setting(key="scanner.initial_scan_done", value="true", category="scan"))
            await db.commit()


async def _announce_dashboard_scan(new_devices_found: int) -> None:
    """Trigger the scan.complete webhook."""
    from app.services.webhook_service import trigger_webhooks
    await trigger_webhooks(
        event_type="scan.complete",
        data={
            "scan_type": "dashboard",
            "new_devices_found": new_devices_found,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    )