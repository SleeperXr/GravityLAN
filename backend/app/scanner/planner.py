"""Network Planner Scan logic — Fast discovery via ARP/Ping/DNS."""

import asyncio
import logging
import ipaddress
import time
from datetime import datetime, timezone
from docker.errors import DockerException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from app.database import async_session
from app.models.device import DiscoveredHost, Device
from app.models.network import Subnet
from app.scanner.discovery import ScanCancelled, discover_hosts_simple
from app.scanner.subnets import scan_target_ips
from app.scanner.arp import resolve_mac_addresses, get_local_arp_table, get_linux_stale_ips
from app.scanner.hostname import is_ip_like, resolve_hostnames
from app.scanner.l2_duplicates import add_duplicate_answers
from app.scanner.presence import (
    DEFAULT_OFFLINE_THRESHOLD,
    get_offline_threshold,
    register_miss,
    register_seen,
    tcp_fallback_alive,
    update_interface_presence,
)
from app.services.cache_service import discovery_cache, dashboard_cache, topology_cache
from app.services.mac_observations import collect_usable_macs_by_ip, macs_differ, open_conflict_device_ids

logger = logging.getLogger(__name__)


def _normalize_subnets(subnets: list[str]) -> list[str]:
    """Ensure unique, sorted, and normalized subnet strings."""
    normalized = []
    for s in set(subnets):
        if not s:
            continue
        if "/" not in s:
            if s.count(".") == 2:
                s = f"{s}.0/24"
            elif s.count(".") == 3:
                s = f"{s}/32"
            else:
                s = f"{s}/24"
        normalized.append(s)
    return sorted(normalized)


def _parse_subnet_list(values) -> list:
    """Parse an iterable of subnet strings, skipping invalid entries."""
    nets = []
    for s in values:
        try:
            nets.append(ipaddress.ip_network(s.strip(), strict=False))
        except ValueError:
            logger.debug(f"Planner: Skipping invalid subnet '{s}'")
    return nets


async def _load_allowed_networks(db):
    """Load the enabled subnets of the Subnet table, falling back to auto-detected local subnets."""
    from app.scanner.subnets import get_scan_subnets
    return _parse_subnet_list(await get_scan_subnets(db))


def _ip_in_any_subnet(ip: str, subnets: list[str]) -> bool:
    """Return True when the IP belongs to any of the given subnets."""
    for s in subnets:
        try:
            if ipaddress.IPv4Address(ip) in ipaddress.IPv4Network(s, strict=False):
                return True
        except (ValueError, OSError):
            continue
    return False


async def _sync_local_docker_containers():
    """Best-effort sync of local Docker containers; failures must not abort the scan."""
    from app.services.docker_service import docker_service
    from app.scanner.sync import sync_docker_containers

    if not docker_service.is_available():
        return
    try:
        local_c = await asyncio.to_thread(docker_service.get_local_containers)  # blocking Docker API
        if local_c:
            logger.info(f"Planner: Syncing {len(local_c)} local Docker containers...")
            await sync_docker_containers(local_c)
    except (DockerException, SQLAlchemyError, OSError) as e:
        logger.warning(f"Planner: Docker container sync failed: {e}", exc_info=True)


async def _get_subnet_dns_servers(subnets: list[str]) -> dict[str, str]:
    """Batch-load configured DNS servers for given subnets in a single DB session."""
    if not subnets:
        return {}
    dns_map: dict[str, str] = {}
    async with async_session() as db:
        res = await db.execute(
            select(Subnet.cidr, Subnet.dns_server).where(
                Subnet.cidr.in_(subnets),
                Subnet.dns_server.isnot(None),
            )
        )
        for cidr, dns_server in res.all():
            if dns_server:
                dns_map[cidr] = dns_server
                logger.info(f"Planner: Using custom DNS {dns_server} for subnet {cidr}")
    return dns_map


async def _get_subnet_dns_server(subnet: str):
    """Return the configured DNS server for a subnet, if any."""
    servers = await _get_subnet_dns_servers([subnet])
    return servers.get(subnet)


async def _scan_subnet_alive_hosts(subnet: str, dns_server, cancel_event: asyncio.Event | None = None):
    """Fast ARP + Ping discovery over one subnet; ``cancel_event`` stops nmap early."""
    try:
        target_ips = scan_target_ips(subnet)
    except ValueError as e:
        logger.error(f"Planner: Skipping invalid subnet '{subnet}': {e}")
        return []

    # No more immediate per-host callback to DB to prevent locks
    return await discover_hosts_simple(target_ips, dns_server=dns_server, cancel_event=cancel_event)


async def _cleanup_discovered_hosts(db, subnets: list[str], all_alive_ips: set):
    """Delete unmonitored discovered hosts absent from the scan; mark monitored ones offline.

    Guests imported from Proxmox VE stay (offline) while the integration is enabled.
    """
    from app.services.proxmox import imported_addresses
    proxmox_ips = await imported_addresses(db)
    res_disc = await db.execute(select(DiscoveredHost).where(DiscoveredHost.is_online == True))
    for host in res_disc.scalars().all():
        if not _ip_in_any_subnet(host.ip, subnets) or host.ip in all_alive_ips:
            continue

        # IMPORTANT: Only delete if NOT monitored.
        # Dashboard devices are handled by dashboard scanner.
        if not host.is_monitored and host.ip not in proxmox_ips:
            logger.info(f"Planner: Host {host.ip} GONE, deleting.")
            await db.delete(host)
        else:
            # Just mark as offline for UI consistency until Dashboard scan confirms
            host.is_online = False


def _scan_verdict(
    dev: Device, subnets: list[str], all_alive_ips: set, frozen_ids: set, alive_macs_by_ip: dict[str, set[str]],
) -> str:
    """What the scan says about an online device: "seen", "missing" (needs a TCP check) or "skip"."""
    if not _ip_in_any_subnet(dev.ip, subnets) or dev.id in frozen_ids:
        return "skip"
    if any(macs_differ(dev.mac, m) for m in alive_macs_by_ip.get(dev.ip, ())):
        # Another valid MAC answered at dev.ip in this scan: stay neutral (no register_seen,
        # no TCP fallback against the foreign host, and no register_miss solely for the conflict).
        return "skip"
    if dev.ip in all_alive_ips:
        return "seen"
    # Skipping: Devices with configured services are handled by the
    # Dashboard scanner (TCP port + ICMP hybrid check). Marking them
    # offline here based on a single missed ping causes false positives
    # on devices with a busy management CPU (e.g. UniFi switches).
    return "skip" if dev.services else "missing"


async def _cleanup_devices(
    db, subnets: list[str], all_alive_ips: set, offline_threshold: int = DEFAULT_OFFLINE_THRESHOLD,
    alive_macs_by_ip: dict[str, set[str]] | None = None,
):
    """Count a miss for devices absent from the scan; they go offline only at the threshold."""
    res_dev = await db.execute(select(Device).where(Device.is_online == True))
    devices = res_dev.scalars().all()
    # An open MAC conflict freezes presence until it is adopted, dismissed or cleared by a clean
    # sighting of the documented MAC (applied by the sync before this cleanup)
    frozen_ids = await open_conflict_device_ids(db, [dev.id for dev in devices])
    missing = []
    for dev in devices:
        verdict = _scan_verdict(dev, subnets, all_alive_ips, frozen_ids, alive_macs_by_ip or {})
        if verdict == "seen":
            register_seen(dev)
        elif verdict == "missing":
            missing.append(dev)

    # ICMP/ARP silence alone is no proof of absence (e.g. ipvlan containers
    # on Unraid), so try a TCP handshake before counting the miss.
    tcp_alive = await tcp_fallback_alive([dev.ip for dev in missing])
    for dev in missing:
        if dev.ip in tcp_alive:
            register_seen(dev)
        else:
            await register_miss(dev, db, offline_threshold)


async def _cleanup_planner_offline(
    db, subnets: list[str], all_alive_ips: set, offline_threshold: int = DEFAULT_OFFLINE_THRESHOLD,
    alive_macs_by_ip: dict[str, set[str]] | None = None,
):
    """
    Delete unmonitored discovered hosts and count misses for devices that
    were absent from the planner scan (exclusive to the planner scanner).
    """
    await _cleanup_discovered_hosts(db, subnets, all_alive_ips)
    await _cleanup_devices(db, subnets, all_alive_ips, offline_threshold, alive_macs_by_ip=alive_macs_by_ip)
    await update_interface_presence(db, subnets, all_alive_ips, offline_threshold)


# The Turbo loop reads the ARP table every 10 s. An entry it already saved with the same MAC is
# saved again only after this long: every pass used to run ~6 queries per host and take the write
# lock, for little more than a new last_seen. A new address or a changed MAC is saved at once.
TURBO_RESYNC_SECONDS = 60.0


class _TurboSeen:
    """(MAC, monotonic time) of the last saved sighting per IP, for the Turbo loop's throttle."""

    def __init__(self) -> None:
        self._saved: dict[str, tuple[str, float]] = {}

    def due(self, hosts: list[dict], now: float) -> list[dict]:
        return [
            h for h in hosts
            if (prev := self._saved.get(h["ip"])) is None
            or prev[0] != h["mac"].lower()
            or now - prev[1] >= TURBO_RESYNC_SECONDS
        ]

    def mark_saved(self, hosts: list[dict], now: float) -> None:
        for h in hosts:
            self._saved[h["ip"]] = (h["mac"].lower(), now)

    def reset(self) -> None:
        self._saved.clear()


turbo_seen = _TurboSeen()


def _in_allowed(ip: str, allowed_nets: list) -> bool:
    """Whether an ARP entry's IPv4 address lies in one of the allowed networks."""
    try:
        ip_obj = ipaddress.IPv4Address(ip)
    except (ValueError, OSError):
        logger.debug(f"Planner: Skipping invalid ARP entry {ip}")
        return False
    return any(ip_obj in net for net in allowed_nets)


def _arp_hosts_in(allowed_nets: list) -> list[dict]:
    """The fresh local ARP entries with a real MAC inside the allowed networks."""
    arp_hosts = get_local_arp_table()
    for stale_ip in get_linux_stale_ips():
        arp_hosts.pop(stale_ip, None)
    return [
        {"ip": ip, "mac": mac} for ip, mac in arp_hosts.items()
        if mac and mac != "00:00:00:00:00:00" and _in_allowed(ip, allowed_nets)
    ]


async def run_arp_only_scan():
    """
    Extremely fast scan that only looks at the local ARP table.
    Used for the Turbo mode. Filters results by the enabled scan subnets.

    Returns how many entries the table holds in those subnets; only those that are new, changed
    or not saved for TURBO_RESYNC_SECONDS go to the database.
    """
    async with async_session() as db:
        allowed_nets = await _load_allowed_networks(db)

    hosts_to_sync = _arp_hosts_in(allowed_nets)
    now = time.monotonic()
    due = turbo_seen.due(hosts_to_sync, now)
    if due:
        from app.scanner.sync import sync_hosts_batch
        # Only what was saved is throttled, not a batch rolled back on stale data or a host the database refused
        await sync_hosts_batch(due, is_planner_scan=True, on_saved=lambda hosts: turbo_seen.mark_saved(hosts, now))

    return len(hosts_to_sync)


def _skip_reason(subnet: str) -> str:
    """Why the scan leaves a subnet out (the validation message, e.g. 'too large to scan')."""
    try:
        scan_target_ips(subnet)
    except ValueError as e:
        return str(e)
    return "no addresses to scan"


def _target_count(subnet: str) -> int:
    """Host addresses the scan sweeps in a subnet, 0 for one it skips (invalid or too large, #43)."""
    try:
        return len(scan_target_ips(subnet))
    except ValueError:
        return 0


async def _scan_and_resolve_subnet(
    subnet: str, dns_server: str | None, progress_callback=None, cancel_event: asyncio.Event | None = None
) -> list[dict]:
    """Fast discovery (ARP+Ping), MAC resolution, and DNS hostname resolution for one subnet."""
    say = progress_callback or _no_progress
    await say(f"Scanner: Scanning {subnet} (ARP + Ping)...")

    # 1. Fast Discovery (Nmap -sn -PR -PE)
    alive_hosts = await _scan_subnet_alive_hosts(subnet, dns_server, cancel_event)
    if _cancelled(cancel_event):
        return alive_hosts

    await say(f"Scanner: Found {len(alive_hosts)} active hosts. Resolving MACs...")

    # 2. MAC Resolution & Batch Sync (scoped to this subnet's target IPs)
    try:
        subnet_target_ips = scan_target_ips(subnet)
    except ValueError:
        subnet_target_ips = None
    resolved_hosts = await resolve_mac_addresses(alive_hosts, all_target_ips=subnet_target_ips)
    # 2a. Every box that answers at a monitored device's address, not just the one ARP kept
    await add_duplicate_answers(resolved_hosts, cancel_event)

    # 2b. Names nmap's reverse DNS missed: NetBIOS, mDNS, OS resolver, ping -a
    nameless = [h for h in resolved_hosts if is_ip_like(h.get("hostname"))]
    if nameless:
        await say(f"Scanner: Resolving names of {len(nameless)} hosts...")
        await resolve_hostnames(nameless, dns_server=dns_server, max_concurrent=10, cancel_event=cancel_event)

    return resolved_hosts


async def _post_scan_cleanup(
    subnets: list[str], all_alive_ips: set, alive_macs_by_ip: dict[str, set[str]] | None = None,
) -> None:
    """Offline cleanup, mark initial scan done, and invalidate caches."""
    async with async_session() as db:
        offline_threshold = await get_offline_threshold(db)
        await _cleanup_planner_offline(db, subnets, all_alive_ips, offline_threshold, alive_macs_by_ip=alive_macs_by_ip)
        from app.models.setting import Setting
        res_done = await db.execute(select(Setting).where(Setting.key == "scanner.initial_scan_done"))
        if res_done.scalar_one_or_none() is None:
            db.add(Setting(key="scanner.initial_scan_done", value="true", category="scan"))
        await db.commit()
        # Consolidated cache invalidation
        discovery_cache.invalidate()
        dashboard_cache.invalidate_all()
        topology_cache.invalidate()


async def _announce_scan_complete(total_found: int) -> None:
    """Send scan.complete webhook event."""
    from app.services.webhook_service import trigger_webhooks
    await trigger_webhooks(
        event_type="scan.complete",
        data={
            "scan_type": "planner",
            "hosts_found": total_found,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    )


def _cancelled(cancel_event: asyncio.Event | None) -> bool:
    return bool(cancel_event and cancel_event.is_set())


class _ScanTally:
    """Hosts found so far: their addresses, the MACs that answered at each, and the count."""

    def __init__(self) -> None:
        self.total_found = 0
        self.all_alive_ips: set = set()
        self.alive_macs_by_ip: dict[str, set[str]] = {}

    def add(self, resolved_hosts: list[dict]) -> None:
        for ip, macs in collect_usable_macs_by_ip(resolved_hosts).items():
            self.alive_macs_by_ip.setdefault(ip, set()).update(macs)
        for h in resolved_hosts:
            # A second box at one address (l2_duplicates) is one more entry, not one more host
            if h["ip"] not in self.all_alive_ips:
                self.total_found += 1
            self.all_alive_ips.add(h["ip"])


async def _announce_skipped(skipped: list[str], say) -> None:
    """Log and report each subnet the scan leaves out, with the reason."""
    for subnet in skipped:
        reason = _skip_reason(subnet)
        logger.warning("Planner: Skipping subnet %s: %s", subnet, reason)
        await say(f"Scanner: Skipping {subnet}: {reason}")


async def _drop_unscannable(subnets: list[str], progress_callback) -> tuple[list[str], list[str], dict[str, int]]:
    """Leave out subnets the scan cannot sweep; returns (subnets, valid subnets, target count per subnet).

    A subnet the scan cannot sweep (larger than a /16, or not IPv4) is said so in the scan's own
    progress, not just the server log, and stays out of the offline cleanup: nothing in it was looked at.
    Link-local (169.254.x) subnets are never scanned.
    """
    valid_subnets = [s for s in subnets if not s.startswith("169.254.")]
    targets = {s: _target_count(s) for s in valid_subnets}
    skipped = [s for s in valid_subnets if targets[s] == 0]
    await _announce_skipped(skipped, progress_callback or _no_progress)
    return (
        [s for s in subnets if s not in skipped],
        [s for s in valid_subnets if s not in skipped],
        targets,
    )


async def _scan_subnet_into(
    subnet: str, dns_server: str | None, tally: _ScanTally, progress_callback, cancel_event
) -> None:
    """Scan one subnet, save what answered and add it to the tally."""
    from app.scanner.sync import sync_hosts_batch

    resolved_hosts = await _scan_and_resolve_subnet(subnet, dns_server, progress_callback, cancel_event)
    if not resolved_hosts:
        return
    await sync_hosts_batch(resolved_hosts, is_planner_scan=True)
    tally.add(resolved_hosts)
    if progress_callback:
        await progress_callback("EVENT:RELOAD_DEVICES")


def _stop_cancelled_scan(total_found: int) -> None:
    """Refresh the caches for the hosts found so far and raise ScanCancelled."""
    logger.info("Planner: Scan cancelled after %d hosts; no offline cleanup", total_found)
    discovery_cache.invalidate()
    dashboard_cache.invalidate_all()
    topology_cache.invalidate()
    raise ScanCancelled(total_found)


async def run_planner_scan(
    subnets: list[str], progress_callback=None, hosts_callback=None, announce: bool = True,
    cancel_event: asyncio.Event | None = None,
):
    """
    Executes a lightweight discovery scan for the Network Planner.
    Uses ARP + Ping + DNS.

    ``hosts_callback(subnet, hosts_scanned, hosts_total)`` is awaited when a subnet starts and
    when it is done; nmap sweeps a whole subnet at once, so the count moves per subnet.
    ``announce=False`` for the recurring quick checks: every few minutes is no news worth a scan.complete.
    ``cancel_event`` stops the scan with ScanCancelled: the hosts found so far are kept, but nothing
    is marked offline and no scan.complete is sent, since the subnets were not swept completely.
    A Stop after the last subnet comes too late: the scan completes.
    """
    subnets = _normalize_subnets(subnets)
    logger.info(f"Planner: Starting discovery on {subnets}")

    # Sync local Docker containers first
    await _sync_local_docker_containers()

    subnets, valid_subnets, targets = await _drop_unscannable(subnets, progress_callback)
    hosts_total = sum(targets.values())
    hosts_scanned = 0
    tally = _ScanTally()
    dns_servers = await _get_subnet_dns_servers(valid_subnets)
    report = hosts_callback or _no_progress

    for subnet in subnets:
        if _cancelled(cancel_event):
            break
        if subnet.startswith("169.254."):
            continue
        await report(subnet, hosts_scanned, hosts_total)
        await _scan_subnet_into(subnet, dns_servers.get(subnet), tally, progress_callback, cancel_event)
        hosts_scanned += targets.get(subnet, 0)
        await report(subnet, hosts_scanned, hosts_total)

    if _cancelled(cancel_event):
        _stop_cancelled_scan(tally.total_found)

    # Last point a Stop takes effect: from here on the sweep was complete and the scan completes
    # Offline Cleanup & Cache Invalidation (Exclusive to Planner)
    await _post_scan_cleanup(subnets, tally.all_alive_ips, alive_macs_by_ip=tally.alive_macs_by_ip)

    logger.info(f"Planner: Scan complete. Found {tally.total_found} hosts.")

    if announce:
        await _announce_scan_complete(tally.total_found)

    return tally.total_found


async def _no_progress(*_args) -> None:
    """Stand-in for a missing hosts_callback."""
