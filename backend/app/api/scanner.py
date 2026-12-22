"""Network scanner API.

Provides endpoints for subnet discovery, health monitoring,
and real-time updates via WebSockets.
"""

import asyncio
import ipaddress
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ValidationError
from sqlalchemy import or_, select
from fastapi import Depends

from app.api.policy import policy, NO_API_TOKEN
from app.api.auth import get_current_admin

from app.database import async_session
from app.models.device import DiscoveredHost
from app.models.setting import Setting
from app.models.network import Subnet
from app.schemas.device import DiscoveredHostResponse, DiscoveredHostUpdate
from app.schemas.network import is_setup_scan_target
from app.schemas.scan import ScanProgress, ScanRequest, ScanStatus, SubnetInfo
from app.scanner.planner import run_planner_scan
from app.scanner.dashboard import run_dashboard_scan
from app.scanner.subnets import get_scan_subnets, scan_target_ips
from app.scanner.sync import sync_host_to_db
from app.services.cache_service import discovery_cache
from app.services.stream_revocation import close_if_revoked
from app.scanner.utils import get_local_subnets
from app.scanner.port_scanner import nmap_scan, scan_ports
from app.scanner.discovery import ScanCancelled, discover_hosts_simple
from app.scanner.scan_slot import REQUESTED, scan_slot
from app.scanner.arp import resolve_mac_addresses
from app.scanner.hostname import resolve_hostname, resolve_hostnames
from app.scanner.vendor import get_vendor

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/scanner", tags=["scanner"])

class ScanStateManager:
    """Manages global scan task state and WebSocket broadcasting."""
    
    def __init__(self):
        self.task: Optional[asyncio.Task] = None
        self.cancel_event = asyncio.Event()
        self.last_progress: Optional[ScanProgress] = None
        self.is_active: bool = False
        self.ws_clients: List[WebSocket] = []
        self._lock = asyncio.Lock()

    async def set_active(self, active: bool) -> None:
        async with self._lock:
            self.is_active = active

    async def get_active(self) -> bool:
        async with self._lock:
            return self.is_active

    async def try_start(self) -> bool:
        """Mark a scan active unless one is; True when this caller may start it (one check and set).

        It also takes the shared scan slot: a scheduled scan that holds it is stopped first, and
        a quick subnet scan someone started refuses this one (see app.scanner.scan_slot).
        """
        async with self._lock:
            if self.is_active:
                return False
            self.is_active = True  # reserved while the slot is taken
            # Stop can arrive while a scheduled scan still makes way: it sets this event
            pending_stop = asyncio.Event()
            self.cancel_event = pending_stop
        try:
            cancel_event = await scan_slot.try_acquire(REQUESTED)
        except BaseException:
            # The request went away while it waited: free the reservation, or every later start is refused
            async with self._lock:
                self.is_active = False
            raise
        async with self._lock:
            if cancel_event is None:
                self.is_active = False
                return False
            if pending_stop.is_set():
                cancel_event.set()  # the scan starts stopped and ends as cancelled at once
            self.cancel_event = cancel_event
            return True

    async def finish(self, cancel_event: asyncio.Event | None = None) -> None:
        """The started scan is over: the scan slot is free again, then it is no longer active.

        The slot goes first and by the scan's own event: once ``is_active`` is False a new start
        may replace ``self.cancel_event``, and releasing by that one would keep the slot taken.
        """
        await scan_slot.release(cancel_event or self.cancel_event)
        await self.set_active(False)

    async def add_client(self, ws: WebSocket) -> None:
        async with self._lock:
            self.ws_clients.append(ws)

    async def remove_client(self, ws: WebSocket) -> None:
        async with self._lock:
            if ws in self.ws_clients:
                self.ws_clients.remove(ws)

    async def detach_all_clients(self) -> List[WebSocket]:
        """Stop sending progress to every client and return them, so the caller can close them."""
        async with self._lock:
            detached = list(self.ws_clients)
            self.ws_clients.clear()
        return detached

    async def broadcast(self, data: ScanProgress) -> None:
        """Sends scan progress updates to all connected clients."""
        async with self._lock:
            self.last_progress = data
            data_dict = data.model_dump(mode="json")
            clients = list(self.ws_clients)

        disconnected: List[WebSocket] = []
        
        for ws in clients:
            try:
                await ws.send_json(data_dict)
            except Exception:
                disconnected.append(ws)
        
        if disconnected:
            async with self._lock:
                for ws in disconnected:
                    if ws in self.ws_clients:
                        self.ws_clients.remove(ws)

# Initialize global state manager
state = ScanStateManager()

@router.get("/subnets", response_model=List[SubnetInfo], dependencies=[policy(scope="scanner:read", setup="open")])
async def get_subnets() -> List[SubnetInfo]:
    """Get available network interfaces and subnets for scanning."""
    return get_local_subnets()

@router.get("/test", dependencies=[policy(scope="scanner:read")])
async def test_scanner() -> Dict[str, str]:
    """Verify scanner API availability."""
    return {"status": "ok", "module": "scanner"}

class ScanIpRequest(BaseModel):
    ip: str


class LiveDiscoveryRequest(BaseModel):
    subnets: List[str]


# Scans and DB writes must not be triggered by a link: SameSite=Lax still sends the
# session cookie on a cross-site GET, so the GET routes only take a Bearer token
# (scripts) and the browser uses the POST routes.
@router.post("/scan-ip", dependencies=[policy(scope="scanner:start")])
async def scan_ip_post(request: ScanIpRequest) -> Dict[str, Any]:
    """Perform a robust scan on a specific IP address."""
    return await scan_ip(request.ip)


@router.get("/scan-ip", dependencies=[policy(scope="scanner:start", bearer_only=True)])
async def scan_ip(ip: str) -> Dict[str, Any]:
    """Perform a robust scan on a specific IP address (Bearer token only; browsers use POST)."""
    # Issue 6: Validate IP address
    try:
        ipaddress.IPv4Address(ip)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid IP address format")
        
    logger.info("Manual scan requested for %s", ip)
    
    dns_server = None
    async with async_session() as db:
        dns_q = await db.execute(select(Setting).where(Setting.key == "dns.server"))
        dns_s = dns_q.scalar_one_or_none()
        if dns_s:
            dns_server = dns_s.value

    ports = await nmap_scan(ip, dns_server=dns_server)
    if not ports:
        ports = await scan_ports(ip, gentle=False, timeout=0.5)
    
    return {"ip": ip, "ports": ports, "timestamp": datetime.now(timezone.utc).isoformat()}

def _subnets_param(subnets: str) -> list[str]:
    """Subnets of a comma-separated query parameter, bounded like a ScanRequest body (#43).

    Bare prefixes such as ``192.168.1`` mean the /24 behind them.
    """
    entries = [_normalize_subnet_input(s.strip()) for s in subnets.split(",") if s.strip()]
    try:
        return ScanRequest(subnets=entries).subnets
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=e.errors()[0]["msg"]) from None


@router.post("/quick-subnet-scan", dependencies=[policy(scope="scanner:start")])
async def quick_subnet_scan(subnets: str) -> Dict[str, str]:
    """Turbo-fast subnet refresh (ARP + ICMP) via Planner scan."""
    subnet_list = _subnets_param(subnets)
    # The same scan slot as Start scan: it stops a scheduled scan, but never runs next to a started one
    cancel_event = await scan_slot.try_acquire(REQUESTED)
    if cancel_event is None:
        return {"status": "error", "message": "A scan is already in progress"}
    try:
        await run_planner_scan(subnet_list, announce=False, cancel_event=cancel_event)
    except ScanCancelled:
        return {"status": "cancelled", "message": "Quick scan stopped"}
    finally:
        await scan_slot.release(cancel_event)
    return {"status": "ok", "message": "Quick scan triggered"}

@router.post("/discover", dependencies=[policy(scope="scanner:start")])
async def discover_subnet(request: ScanRequest) -> Dict[str, str]:
    """Trigger a full host discovery on subnets."""
    return await start_scan(request)

@router.get("/status", response_model=ScanProgress, dependencies=[policy(scope="scanner:read")])
async def get_scan_status() -> ScanProgress:
    """Get current scan job status."""
    if state.last_progress:
        return state.last_progress
    return ScanProgress(status=ScanStatus.IDLE, message="No scan active")

@router.get("/discovered", response_model=List[DiscoveredHostResponse], dependencies=[policy(scope="scanner:read", setup="open")])
async def get_discovered_hosts() -> List[DiscoveredHost]:
    """Get all hosts from the persistent discovery table."""
    cached = discovery_cache.get_hosts()
    if cached is not None:
        return cached

    async with async_session() as db:
        from app.services.proxmox import imported_addresses
        proxmox_ips = await imported_addresses(db)
        result = await db.execute(
            select(DiscoveredHost)
            .where(or_(DiscoveredHost.is_online == True, DiscoveredHost.is_monitored == True,
                       DiscoveredHost.ip.in_(proxmox_ips)))
            .order_by(DiscoveredHost.is_monitored.desc(), DiscoveredHost.last_seen.desc())
        )
        hosts = list(result.scalars().all())
        discovery_cache.set_hosts(hosts)
        return hosts

@router.patch("/discovered/{host_id}", response_model=DiscoveredHostResponse, dependencies=[policy(scope="scanner:start")])
async def patch_discovered_host(host_id: int, update: DiscoveredHostUpdate) -> DiscoveredHost:
    """Update a discovered host's details."""
    async with async_session() as db:
        host = await db.get(DiscoveredHost, host_id)
        if not host:
            raise HTTPException(status_code=404, detail="Host not found")
            
        update_data = update.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(host, field, value)
            
        await db.commit()
        discovery_cache.invalidate()
        await db.refresh(host)
        return host

@router.post("/discovered/{host_id}/refresh-info", response_model=DiscoveredHostResponse, dependencies=[policy(scope="scanner:start")])
async def refresh_discovered_host(host_id: int) -> DiscoveredHost:
    """Look up name, MAC and vendor of a host that is not on the dashboard, like a device's Info-Refresh."""
    async with async_session() as db:
        host = await db.get(DiscoveredHost, host_id)
        if not host:
            raise HTTPException(status_code=404, detail="Host not found")

        dns_row = (await db.execute(select(Setting).where(Setting.key == "dns.server"))).scalar_one_or_none()
        hostname = await resolve_hostname(host.ip, dns_server=dns_row.value if dns_row else None, use_cache=False)
        if hostname:
            host.hostname = hostname
        if not host.mac:
            found = [{"ip": host.ip, "mac": None}]
            await resolve_mac_addresses(found)
            host.mac = found[0]["mac"] or host.mac
        if host.mac:
            host.vendor = await asyncio.to_thread(get_vendor, host.mac) or host.vendor

        await db.commit()
        discovery_cache.invalidate()
        await db.refresh(host)
        return host


@router.delete("/discovered/{host_id}", dependencies=[policy(scope="scanner:start")])
async def delete_discovered_host(host_id: int) -> Dict[str, str]:
    """Delete a discovered host from the database."""
    async with async_session() as db:
        host = await db.get(DiscoveredHost, host_id)
        if not host:
            raise HTTPException(status_code=404, detail="Host not found")
        
        await db.delete(host)
        await db.commit()
        discovery_cache.invalidate()
        return {"status": "success", "message": "Host deleted"}

async def _requested_or_enabled_subnets(request: ScanRequest) -> list[str]:
    """The subnets named in the request, else the enabled subnets of the network overview."""
    if request.subnets:
        return request.subnets
    async with async_session() as db:
        return await get_scan_subnets(db)


@router.post("/start-dashboard", dependencies=[policy(scope="scanner:start")])
async def start_dashboard_scan_api(request: ScanRequest, background_tasks: BackgroundTasks) -> Dict[str, str]:
    """Manually trigger the high-intensity Dashboard scan."""
    if not await state.try_start():
        return {"status": "error", "message": "A scan is already in progress"}
    cancel_event = state.cancel_event
    # No await until the task below exists: its finally is what frees the scan slot again
    initial = ScanProgress(status=ScanStatus.RUNNING, message="Initializing Dashboard Scan...", progress=0)
    state.last_progress = initial

    async def progress_cb(msg: str):
        status = ScanStatus.RUNNING
        if msg == "EVENT:RELOAD_DEVICES":
            status = ScanStatus.DEVICES_UPDATED
            msg = "Host discovered..."
        await state.broadcast(ScanProgress(status=status, message=msg, progress=50))

    async def run_dashboard_task():
        try:
            await state.broadcast(initial)
            subnets = await _requested_or_enabled_subnets(request)
            found_count = await run_dashboard_scan(subnets, progress_callback=progress_cb, cancel_event=cancel_event)
            # Completed also when Stop came too late to change anything: the status matches what the scan did
            await state.broadcast(ScanProgress(
                status=ScanStatus.COMPLETED,
                message=f"Dashboard scan complete: {found_count} devices updated",
                devices_found=found_count
            ))
        except ScanCancelled:
            await state.broadcast(ScanProgress(status=ScanStatus.CANCELLED, message="Dashboard scan cancelled"))
        except Exception as e:
            logger.error("Dashboard scan failed: %s", e, exc_info=True)
            await state.broadcast(ScanProgress(status=ScanStatus.FAILED, message=f"Scan error: {str(e)}"))
        finally:
            await state.finish(cancel_event)

    state.task = asyncio.create_task(run_dashboard_task())
    return {"status": "ok", "message": "Dashboard scan started"}

@router.post("/start", dependencies=[policy(scope="scanner:start", setup="open")])
async def start_scan(request: ScanRequest, admin: str = Depends(get_current_admin)) -> Dict[str, str]:
    """Trigger a Network Planner scan."""
    if admin == "setup_mode":
        # An empty list would fall back to the auto-detected subnets, which skip this check
        if not request.subnets:
            raise HTTPException(status_code=403, detail="Before the setup is completed the networks to scan must be named")
        refused = [cidr for cidr in request.subnets if not is_setup_scan_target(cidr)]
        if refused:
            raise HTTPException(
                status_code=403,
                detail=f"Before the setup is completed only private networks can be scanned: {', '.join(refused)}",
            )
    if not await state.try_start():
        return {"status": "error", "message": "Scan already in progress"}
    cancel_event = state.cancel_event
    # No await until the task below exists: its finally is what frees the scan slot again
    initial = ScanProgress(status=ScanStatus.RUNNING, message="Initializing Planner Scan...", progress=0)
    state.last_progress = initial

    # Every update carries the host count, so the setup wizard and the scan strip can show it
    counts = {"subnet": "", "scanned": 0, "total": 0}

    def snapshot(status: ScanStatus, message: str, **extra) -> ScanProgress:
        percent = round(counts["scanned"] / counts["total"] * 100, 1) if counts["total"] else 0.0
        return ScanProgress(
            status=status, message=message, current_subnet=counts["subnet"],
            hosts_scanned=counts["scanned"], hosts_total=counts["total"], progress=percent, **extra,
        )

    async def progress_cb(msg: str):
        status = ScanStatus.RUNNING
        if msg == "EVENT:RELOAD_DEVICES":
            status = ScanStatus.DEVICES_UPDATED
            msg = "Host discovered..."
        await state.broadcast(snapshot(status, msg))

    async def hosts_cb(subnet: str, scanned: int, total: int):
        counts.update(subnet=subnet, scanned=scanned, total=total)
        await state.broadcast(snapshot(ScanStatus.RUNNING, f"Scanner: Scanning {subnet}..."))

    async def run_scan_task():
        try:
            await state.broadcast(initial)
            subnets = await _requested_or_enabled_subnets(request)
            found_count = await run_planner_scan(
                subnets, progress_callback=progress_cb, hosts_callback=hosts_cb, cancel_event=cancel_event,
            )
            await state.broadcast(snapshot(ScanStatus.COMPLETED, "Scan complete", devices_found=found_count))
        except ScanCancelled as stopped:
            await state.broadcast(snapshot(ScanStatus.CANCELLED, "Scan cancelled", devices_found=stopped.found))
        except Exception as e:
            logger.error("Manual scan failed: %s", e, exc_info=True)
            await state.broadcast(ScanProgress(status=ScanStatus.FAILED, message=f"Scan error: {str(e)}"))
        finally:
            await state.finish(cancel_event)

    state.task = asyncio.create_task(run_scan_task())
    return {"status": "ok", "message": "Planner scan started"}

@router.post("/stop", dependencies=[policy(scope="scanner:start", setup="open")])
async def stop_scan() -> Dict[str, str]:
    """Cancel any running scan: the started one, a quick subnet scan or a scheduled scan."""
    state.cancel_event.set()
    scan_slot.cancel()
    return {"status": "cancelling"}

def _normalize_subnet_input(subnet: str) -> str:
    """Normalize a bare IP or CIDR into a proper subnet string."""
    if "/" in subnet:
        return subnet
    return f"{subnet}.0/24" if subnet.count(".") == 2 else f"{subnet}/24"


async def _discover_and_sync_subnet(db, subnet: str, global_dns: str | None) -> list[dict]:
    """Run discovery + MAC/hostname resolution + DB sync for one subnet."""
    res_sub = await db.execute(select(Subnet).where(Subnet.cidr == subnet))
    sub_obj = res_sub.scalar_one_or_none()
    dns_server = sub_obj.dns_server if sub_obj and sub_obj.dns_server else global_dns

    target_ips = scan_target_ips(subnet)

    alive_hosts = await discover_hosts_simple(target_ips, dns_server=dns_server, timeout=2.0)
    if alive_hosts:
        alive_hosts = await resolve_mac_addresses(alive_hosts)
        await resolve_hostnames(alive_hosts, dns_server=dns_server)

        for host in alive_hosts:
            await sync_host_to_db(
                ip=host["ip"],
                mac=host.get("mac"),
                hostname=host.get("hostname"),
                vendor=host.get("vendor")
            )
    return alive_hosts


@router.post("/live-discovery", dependencies=[policy(scope="scanner:start")])
async def live_discovery_post(request: LiveDiscoveryRequest) -> List[Dict[str, Any]]:
    """Perform a fast ICMP/ARP discovery and sync results to DB."""
    return await live_discovery(",".join(request.subnets))


@router.get("/live-discovery", dependencies=[policy(scope="scanner:start", bearer_only=True)])
async def live_discovery(subnets: str) -> List[Dict[str, Any]]:
    """Perform a fast ICMP/ARP discovery and sync results to DB (Bearer token only; browsers use POST)."""
    subnet_list = _subnets_param(subnets)
    all_hosts = []
    
    async with async_session() as db:
        res_dns = await db.execute(select(Setting).where(Setting.key == "dns.server"))
        dns_s = res_dns.scalar_one_or_none()
        global_dns = dns_s.value if dns_s else None

        for subnet in subnet_list:
            try:
                all_hosts.extend(await _discover_and_sync_subnet(db, subnet, global_dns))
            except Exception as e:
                logger.error("Live-discovery error for %s: %s", subnet, e)
            
    return all_hosts

@router.websocket("/ws", dependencies=[policy(callers=NO_API_TOKEN, setup="open", channel="scanner", note="API tokens are refused here (the query token must be the master token)")])
async def scan_websocket(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time scan progress updates with authentication."""
    await websocket.accept()
    await state.add_client(websocket)
    if await close_if_revoked(websocket, lambda: state.ws_clients.remove(websocket)):
        return
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await state.remove_client(websocket)
