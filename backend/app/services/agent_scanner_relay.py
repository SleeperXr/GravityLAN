"""Service for ingesting Layer-2 ARP neighbors relayed by deployed agents."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import AgentConfig
from app.models.device import Device, DiscoveredHost
from app.models.network import Subnet
from app.scanner.vendor import get_vendor
from app.services.mac_observations import (
    ReportedPairs,
    close_conflicts_on_clean_sighting,
    collect_usable_macs_by_ip,
    is_usable_mac,
    macs_differ,
    record_mac_conflict,
)

logger = logging.getLogger(__name__)

ProbeNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def is_valid_mac_address(mac: str | None) -> bool:
    """A colon-separated unicast MAC that is not all zeros (multicast and broadcast are no card's MAC)."""
    if not mac or len(mac) != 17 or mac.count(":") != 5:
        return False
    return is_usable_mac(mac)


async def get_probe_networks(db: AsyncSession, device_id: int) -> list[ProbeNetwork]:
    """Return the configured subnets a device may relay ARP neighbors for.

    Empty unless the device has the scanner relay enabled. Like the probe
    badge in ``app.api.network._enrich_subnet``, a probe covers every
    configured subnet that contains its own IP.
    """
    relay_enabled = (await db.execute(
        select(AgentConfig.enable_scanner_relay).where(AgentConfig.device_id == device_id)
    )).scalar_one_or_none()
    if not relay_enabled:
        return []

    device = await db.get(Device, device_id)
    try:
        probe_addr = ipaddress.ip_address(device.ip) if device else None
    except ValueError:
        probe_addr = None
    if probe_addr is None:
        return []

    networks: list[ProbeNetwork] = []
    # Only the networks the scan itself sweeps: a paused one must not be updated by a relay either
    for cidr in (await db.execute(select(Subnet.cidr).where(Subnet.is_enabled.is_(True)))).scalars():
        try:
            net = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            continue
        if probe_addr in net:
            networks.append(net)
    return networks


@dataclass
class _RelayBatch:
    """State of one relayed ARP table while its entries are applied."""

    db: AsyncSession
    reporting_device_id: int
    probe_networks: list[ProbeNetwork]
    now: datetime
    devices_by_ip: dict[str, Device]
    disc_by_ip: dict[str, DiscoveredHost]
    seen_macs_by_ip: dict
    reported: ReportedPairs = field(default_factory=ReportedPairs)
    updated_count: int = 0
    conflicts_seen: bool = False  # only last_seen of an observation may have moved: commit, but no broadcast
    presence_changed: bool = False  # a conflict opened or closed: the cached device lists show presence_frozen
    out_of_scope: list[str] = field(default_factory=list)

    def in_scope(self, addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        return any(addr in net for net in self.probe_networks)


def _entry_field(entry: Any, name: str) -> Any:
    """A field of an ARP entry given as a dict or as an object."""
    return entry.get(name) if isinstance(entry, dict) else getattr(entry, name, None)


def _normalize_entry(entry: Any) -> tuple[str, str, ipaddress.IPv4Address | ipaddress.IPv6Address] | None:
    """The entry's IP, lower-case colon MAC and parsed address, or None when either is missing or the IP is bad."""
    raw_ip = _entry_field(entry, "ip")
    raw_mac = _entry_field(entry, "mac")
    if not raw_ip or not raw_mac:
        return None
    raw_ip = str(raw_ip).strip()
    # Lower case, like the local scanner (arp.py), so sync.py's MAC matching
    # finds the same host whichever path saw it first
    raw_mac = str(raw_mac).strip().replace("-", ":").lower()
    try:
        return raw_ip, raw_mac, ipaddress.ip_address(raw_ip)
    except ValueError:
        return None


async def _load_batch(db: AsyncSession, reporting_device_id: int, probe_networks, arp_entries) -> _RelayBatch:
    """Cache existing devices and discovered hosts by IP for one relayed table."""
    dev_res = await db.execute(select(Device))
    disc_res = await db.execute(select(DiscoveredHost))
    return _RelayBatch(
        db=db,
        reporting_device_id=reporting_device_id,
        probe_networks=probe_networks,
        now=datetime.now(timezone.utc),
        devices_by_ip={d.ip: d for d in dev_res.scalars().all()},
        disc_by_ip={h.ip: h for h in disc_res.scalars().all()},
        # Pre-collect all usable MACs per IP in this batch so ambiguous A+B passes are order-independent
        seen_macs_by_ip=collect_usable_macs_by_ip(arp_entries),
    )


async def _record_conflict(batch: _RelayBatch, dev: Device, mac: str) -> None:
    """Another box answers at this address: the device stays as it is, the sighting is recorded."""
    batch.conflicts_seen = True
    if await record_mac_conflict(batch.db, dev, mac, "relay", batch.reported):
        batch.updated_count += 1
        batch.presence_changed = True


async def _close_quiet_conflicts(batch: _RelayBatch, dev: Device) -> tuple[bool, bool]:
    """Close the device's conflicts that went quiet; returns (something closed, a conflict is still open).

    The agent's ARP table keeps one MAC per address: it shows the documented box also
    while another still answers, so it closes only conflicts that went quiet.
    """
    closed, still_open = await close_conflicts_on_clean_sighting(batch.db, dev.id, verified=False)
    if closed:
        batch.conflicts_seen = True
        batch.presence_changed = True
    return bool(closed), bool(still_open)


async def _enrich_device(dev: Device, mac: str, now: datetime) -> bool:
    """Fill a missing MAC and vendor and mark an agentless device online; True when anything changed."""
    changed = False
    if not is_usable_mac(dev.mac):
        dev.mac = mac
        changed = True
    if not dev.vendor:
        dev.vendor = await asyncio.to_thread(get_vendor, mac)
        changed = True
    if not dev.is_online and not dev.has_agent:
        dev.is_online = True
        dev.last_seen = now
        # Back online starts the miss count again, as a scan does (register_seen); the
        # old count made a single missed scan take it offline at once
        dev.missed_scans = 0
        changed = True
    return changed


async def _apply_to_device(batch: _RelayBatch, dev: Device, ip: str, mac: str) -> None:
    """Enrich a dashboard device with what the relay saw at its address."""
    if macs_differ(dev.mac, mac):
        await _record_conflict(batch, dev, mac)
        return
    if any(macs_differ(dev.mac, m) for m in batch.seen_macs_by_ip.get(ip, ())):
        # Same batch saw both the documented MAC and a conflicting MAC at this IP:
        # treat the pass as ambiguous (no online confirmation, no auto-recovery).
        return
    closed = False
    if is_usable_mac(dev.mac):
        closed, still_open = await _close_quiet_conflicts(batch, dev)
        if still_open:
            batch.updated_count += int(closed)
            return
    if await _enrich_device(dev, mac, batch.now) or closed:
        batch.updated_count += 1


async def _apply_to_discovered(batch: _RelayBatch, ip: str, mac: str) -> None:
    """Update the discovered host at this address, or record a new one."""
    disc = batch.disc_by_ip.get(ip)
    if disc is None:
        new_disc = DiscoveredHost(
            ip=ip,
            mac=mac,
            vendor=await asyncio.to_thread(get_vendor, mac),
            is_online=True,
            first_seen=batch.now,
            last_seen=batch.now,
        )
        batch.db.add(new_disc)
        batch.disc_by_ip[ip] = new_disc
        batch.updated_count += 1
        return
    if macs_differ(disc.mac, mac):
        return  # another box at this address: the record keeps its MAC and state
    if not is_usable_mac(disc.mac):
        disc.mac = mac
    if not disc.vendor:
        disc.vendor = await asyncio.to_thread(get_vendor, mac)
    disc.is_online = True
    disc.last_seen = batch.now
    batch.updated_count += 1


async def _apply_entry(batch: _RelayBatch, entry: Any) -> None:
    """Apply one ARP entry: to the dashboard device at its IP, else to a discovered host."""
    normalized = _normalize_entry(entry)
    if normalized is None:
        return
    ip, mac, addr = normalized
    if not batch.in_scope(addr):
        batch.out_of_scope.append(ip)
        return
    if not is_valid_mac_address(mac):
        return
    dev = batch.devices_by_ip.get(ip)
    if dev is not None:
        await _apply_to_device(batch, dev, ip, mac)
    else:
        await _apply_to_discovered(batch, ip, mac)


async def _broadcast_relay_update(batch: _RelayBatch) -> None:
    """Tell open scan views that a relay updated L2 neighbors."""
    count, reporter = batch.updated_count, batch.reporting_device_id
    try:
        from app.api.scanner import state as scan_state
        from app.schemas.scan import ScanProgress, ScanStatus
        await scan_state.broadcast(ScanProgress(
            status=ScanStatus.COMPLETED,
            current_subnet="",
            hosts_scanned=count,
            hosts_total=count,
            devices_found=count,
            message=f"Agent probe {reporter} updated {count} L2 neighbors",
            timestamp=batch.now,
        ))
    except Exception as e:
        logger.debug(f"Could not broadcast scan progress from agent relay: {e}")


async def _finish_batch(batch: _RelayBatch) -> None:
    """Log skipped entries, commit, refresh caches and announce the update."""
    if batch.out_of_scope:
        logger.debug(
            f"Agent probe {batch.reporting_device_id}: ignored {len(batch.out_of_scope)} ARP entries "
            f"outside its subnets: {', '.join(batch.out_of_scope)}"
        )
    if batch.updated_count > 0 or batch.conflicts_seen:
        await batch.db.commit()
    if batch.presence_changed:
        from app.services.cache_service import dashboard_cache
        dashboard_cache.invalidate_all()
    if batch.updated_count > 0:
        logger.info(f"Agent probe {batch.reporting_device_id} updated {batch.updated_count} L2 neighbors.")
        await _broadcast_relay_update(batch)


async def ingest_agent_arp_table(
    db: AsyncSession,
    reporting_device_id: int,
    arp_entries: list[Any],
) -> int:
    """Ingest ARP table reported by an agent probe.

    Only devices with the scanner relay enabled are heard, and only for
    addresses inside their own subnets (see ``get_probe_networks``), so one
    agent token cannot rewrite MAC, vendor or online state elsewhere.

    An ARP answer confirms an endpoint at an address, not the device documented there: a
    missing MAC is filled, but a different valid MAC changes neither the MAC nor the online
    state; it is recorded once as an observation (app.services.mac_observations). One MAC at
    several addresses (ipvlan) is normal. New addresses become discovered hosts.
    Returns the number of ingested/updated hosts.
    """
    if not arp_entries:
        return 0

    probe_networks = await get_probe_networks(db, reporting_device_id)
    if not probe_networks:
        logger.debug(
            f"Ignoring ARP table from device {reporting_device_id}: "
            "scanner relay disabled or no configured subnet contains the device"
        )
        return 0

    batch = await _load_batch(db, reporting_device_id, probe_networks, arp_entries)
    for entry in arp_entries:
        await _apply_entry(batch, entry)
    await _finish_batch(batch)
    return batch.updated_count
