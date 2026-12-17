"""Read-only Proxmox VE discovery: guest names and addresses, no guest operations.

Ported from the PedanXr fork (feat/proxmox-integration, author PedanXr).
"""
import asyncio
import ipaddress
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import select, update

from app.models.device import Device, DiscoveredHost
from app.models.proxmox import ProxmoxIntegration
from app.scanner.hostname import is_ip_like
from app.services.cache_service import dashboard_cache, discovery_cache, topology_cache
from app.services.secret_vault import VaultError, vault


# One sync at a time (manual or scheduled); it may wait up to two minutes on Proxmox.
sync_lock = asyncio.Lock()
# Settings changes and applying a sync result. Held only briefly, so saving the settings
# never waits for a slow Proxmox server. In-process locks: GravityLAN runs a single worker.
write_lock = asyncio.Lock()

DISCOVERY_TIMEOUT_SECONDS = 120

# What the last sync found, for Settings > Proxmox VE > Last sync. Kept in memory only:
# the next sync (at most five minutes away) rebuilds it, so no table or migration is needed.
last_report: dict | None = None


def clear_report() -> None:
    global last_report
    last_report = None


class ProxmoxError(Exception):
    """A safe, credential-free error suitable for the settings UI."""


@dataclass
class Guest:
    identity: str  # "qemu/100" or "lxc/101"
    name: str
    addresses: list[str]
    node: str = ""  # the Proxmox node the guest runs on, e.g. "pve2"


@dataclass
class Skipped:
    identity: str
    name: str
    # vm_stopped: a stopped VM has no guest agent to ask
    # unreadable: the agent or interface list could not be read (no agent, no permission)
    # no_address: read fine, but no usable address (e.g. a stopped container with DHCP)
    # incomplete: Proxmox listed the guest without a name, node or ID
    reason: str


def _inventory(connection: ProxmoxIntegration) -> dict:
    try:
        data = json.loads(connection.inventory or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def imported_addresses(db) -> set[str]:
    """Addresses of the last sync; they stay listed even before a network probe reaches them."""
    connection = await db.get(ProxmoxIntegration, 1)
    if not connection or not connection.enabled:
        return set()
    return set(_inventory(connection))


def usable_ip(value: str) -> str | None:
    """The address of an interface entry, or None for loopback, link-local, multicast and unspecified."""
    try:
        addr = ipaddress.ip_interface(value.strip()).ip
    except ValueError:
        return None
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return None
    return str(addr)


def _listed_addresses(interfaces: list) -> list:
    """The ``ip-address`` of every ``ip-addresses`` entry of a guest agent or LXC interface list."""
    return [a.get("ip-address", "") for i in interfaces for a in i.get("ip-addresses", [])]


def _is_net_option(key: str, value) -> bool:
    """Whether a container config entry is a network device line (``net0``, ``net1``, ...)."""
    return key.startswith("net") and key[3:].isdigit() and isinstance(value, str)


def _static_lxc_addresses(config: dict) -> list:
    """The ``ip=`` and ``ip6=`` values of a container's network device lines."""
    return [part.split("=", 1)[1] for key, value in config.items() if _is_net_option(key, value)
            for part in value.split(",") if part.startswith(("ip=", "ip6="))]


@dataclass
class _GuestRef:
    """A guest from the cluster resource list, before its addresses are read."""

    kind: str
    vmid: int
    node: str
    name: str
    running: bool

    @property
    def identity(self) -> str:
        return f"{self.kind}/{self.vmid}"

    @property
    def prefix(self) -> str:
        return f"nodes/{quote(self.node, safe='')}/{self.kind}/{self.vmid}"


def _is_guest_resource(resource) -> bool:
    """Whether a cluster resource is a VM or container (templates are not guests)."""
    return isinstance(resource, dict) and resource.get("type") in ("qemu", "lxc") and not resource.get("template")


def _guest_ref(resource) -> _GuestRef | Skipped | None:
    """The guest a cluster resource describes, a Skipped entry for one that cannot be read, or None."""
    if not _is_guest_resource(resource):
        return None
    kind = resource["type"]
    vmid = resource.get("vmid")
    node = resource.get("node")
    name = str(resource.get("name") or "").strip()[:100]
    if not name or not node or not isinstance(vmid, int):
        return Skipped(f"{kind}/{vmid}", name, "incomplete")
    running = resource.get("status") == "running"
    # A stopped VM has no guest agent to ask; never reuse stale agent data.
    if kind == "qemu" and not running:
        return Skipped(f"{kind}/{vmid}", name, "vm_stopped")
    return _GuestRef(kind, vmid, str(node), name, running)


def _usable_ips(addresses: list) -> list[str]:
    """The sorted, de-duplicated usable addresses among the reported values."""
    return sorted({ip for value in addresses if isinstance(value, str) and (ip := usable_ip(value))})


class ProxmoxClient:
    """GET-only client for the Proxmox VE API with an API token."""

    def __init__(self, url: str, token_id: str, secret: str, verify_tls: bool = True):
        self.client = httpx.AsyncClient(
            base_url=url + "/api2/json/",
            headers={"Authorization": f"PVEAPIToken={token_id}={secret}"},
            verify=verify_tls, follow_redirects=False, timeout=10.0,
        )

    async def get(self, path: str):
        try:
            response = await self.client.get(path)
            if response.status_code in (401, 403):
                raise ProxmoxError("Proxmox denied access. Check the API token and its permissions.")
            if response.status_code != 200:
                raise ProxmoxError(f"Proxmox returned HTTP {response.status_code}.")
            return response.json()["data"]
        except httpx.TransportError as exc:
            raise ProxmoxError("Cannot connect to Proxmox. Check the address, network and TLS certificate.") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise ProxmoxError("Proxmox returned an invalid API response.") from exc

    async def _guest_addresses(self, prefix: str, kind: str, running: bool) -> list:
        if kind == "qemu":
            data = await self.get(prefix + "/agent/network-get-interfaces")
            return _listed_addresses(data.get("result", []))
        if running:
            interfaces = await self.get(prefix + "/interfaces")
            addresses = [i.get(key, "") for i in interfaces for key in ("inet", "inet6")]
            addresses.extend(_listed_addresses(interfaces))
            return addresses
        # Static LXC addresses are known while the container is stopped; DHCP ones are not.
        return _static_lxc_addresses(await self.get(prefix + "/config"))

    async def discover(self) -> tuple[list[Guest], list[Skipped]]:
        """All VMs and containers with at least one usable address, and the ones skipped with the reason."""
        resources = await self.get("cluster/resources?type=vm")
        if not isinstance(resources, list):
            raise ProxmoxError("Proxmox returned an invalid guest list.")
        semaphore = asyncio.Semaphore(4)

        async def read_guest(resource) -> Guest | Skipped | None:
            ref = _guest_ref(resource)
            if not isinstance(ref, _GuestRef):
                return ref
            async with semaphore:
                try:
                    addresses = await self._guest_addresses(ref.prefix, ref.kind, ref.running)
                except (ProxmoxError, TypeError, AttributeError, KeyError):
                    # A missing guest agent or per-guest ACL must not hide the other guests
                    return Skipped(ref.identity, ref.name, "unreadable")
            ips = _usable_ips(addresses)
            return Guest(ref.identity, ref.name, ips, ref.node) if ips else Skipped(ref.identity, ref.name, "no_address")

        try:
            results = await asyncio.wait_for(asyncio.gather(*(read_guest(r) for r in resources)),
                                             timeout=DISCOVERY_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            raise ProxmoxError("Proxmox discovery timed out. Check guest agents and network access.") from exc
        return [r for r in results if isinstance(r, Guest)], [r for r in results if isinstance(r, Skipped)]

    async def nodes(self) -> list[dict]:
        """The cluster nodes with their address ([{name, ip}]); [] when Proxmox does not tell.

        Optional: without it guests are still named, only not hung on their node.
        """
        try:
            status = await self.get("cluster/status")
        except ProxmoxError:
            return []
        if not isinstance(status, list):
            return []
        return [{"name": str(e["name"]), "ip": e.get("ip") if isinstance(e.get("ip"), str) else None}
                for e in status if isinstance(e, dict) and e.get("type") == "node" and e.get("name")]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()


def _networks(subnets: list[str] | None):
    if subnets is None:
        return None
    nets = []
    for cidr in subnets:
        try:
            nets.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
    return nets


def _in_networks(ip: str, nets) -> bool:
    addr = ipaddress.ip_address(ip)
    return any(addr.version == net.version and addr in net for net in nets)


def _is_automatic(name: str | None, automatic: set) -> bool:
    return not name or is_ip_like(name) or name in automatic


def _short_hostname(device: Device) -> str:
    """The hostname up to its first dot ("" without a hostname)."""
    return (device.hostname or "").split(".")[0]


def _devices_by_name(devices: dict) -> dict:
    """Devices by lower-case display name and short hostname; the first device wins a shared name."""
    by_name: dict = {}
    for device in devices.values():
        for name in (device.display_name, _short_hostname(device)):
            if name:
                by_name.setdefault(name.lower(), device)
    return by_name


def _automatic_device_names(device: Device, *extra: str | None) -> set:
    """The names GravityLAN gave a device itself: its IP, hostname and short hostname, plus ``extra``."""
    return {device.ip, device.hostname, _short_hostname(device), *extra} - {None, ""}


def _node_devices(nodes: list[dict], devices: dict, url: str) -> dict:
    """Node name -> the dashboard device of that Proxmox node, or None.

    By the node's address from cluster/status; a single node without one is the API address
    itself. Failing that, by name (display name or short hostname equals the node name).
    """
    by_name = _devices_by_name(devices)
    url_host = urlsplit(url or "").hostname
    found = {}
    for node in nodes:
        ip = node.get("ip") or (url_host if len(nodes) == 1 else None)
        found[node["name"]] = (devices.get(ip) if ip else None) or by_name.get(node["name"].lower())
    return found


async def _hang_on_node(db, device: Device, host: Device | None, previous_host_id) -> bool:
    """Make the node the guest's physical host, unless a person chose another one.

    Ours to change: no host yet, or still the node the last sync set (the guest migrated).
    """
    if host is None or host.id == device.id or device.parent_id == host.id:
        return False
    if device.parent_id is not None and device.parent_id != previous_host_id:
        return False
    await db.execute(update(Device).where(Device.id == device.id).values(parent_id=host.id, last_seen=device.last_seen))
    device.parent_id = host.id
    if not host.is_host:
        # Only hosts are offered as physical host in the device editor
        await db.execute(update(Device).where(Device.id == host.id).values(is_host=True, last_seen=host.last_seen))
        host.is_host = True
    return True


def _assign_owners(guests: list[Guest], devices: dict, nets, statuses: dict) -> dict[str, list[Guest]]:
    """Address -> the guests reporting it; addresses outside the scan subnets are only marked "outside"."""
    owners: dict[str, list[Guest]] = {}
    for guest in guests:
        for ip in guest.addresses:
            if nets is not None and ip not in devices and not _in_networks(ip, nets):
                statuses[(guest.identity, ip)] = "outside"
            else:
                owners.setdefault(ip, []).append(guest)
    return owners


def _split_conflicts(owners: dict[str, list[Guest]], statuses: dict) -> tuple[dict[str, dict], list[dict]]:
    """The address -> guest mapping, leaving out (and listing) addresses that two guests report."""
    conflicts = []
    mapping: dict[str, dict] = {}
    for ip, owned_by in owners.items():
        if len({g.identity for g in owned_by}) > 1:
            conflicts.append({"ip": ip, "guests": sorted({g.name for g in owned_by})})
            for g in owned_by:
                statuses[(g.identity, ip)] = "conflict"
        else:
            mapping[ip] = {"name": owned_by[0].name, "guest": owned_by[0].identity, "node": owned_by[0].node}
    return mapping, conflicts


def _previous_entry(previous: dict, ip: str) -> dict:
    """The last sync's inventory entry for an address ({} when there is none)."""
    entry = previous.get(ip)
    return entry if isinstance(entry, dict) else {}


async def _rename_device(db, device: Device, name: str, old_name: str | None) -> bool:
    """Give the device the guest name unless a person chose its display name; True when renamed."""
    automatic = _automatic_device_names(device, old_name)
    if device.display_name == name or not _is_automatic(device.display_name, automatic):
        return False
    # Explicit last_seen suppresses the onupdate timestamp: a name from Proxmox
    # is not evidence that the address answered.
    await db.execute(update(Device).where(Device.id == device.id).values(
        display_name=name, last_seen=device.last_seen))
    return True


async def _name_discovered_host(db, discovered: dict, ip: str, name: str, old_name: str | None,
                                device: Device | None) -> bool:
    """Name the discovered host at the address, or create it; True when a new host was created.

    custom_name stays the user's; a running guest is not marked reachable.
    """
    host = discovered.get(ip)
    if host is None:
        db.add(DiscoveredHost(ip=ip, hostname=name, is_online=False, is_monitored=device is not None))
        return True
    if host.hostname != name and _is_automatic(host.hostname, {old_name} - {None}):
        await db.execute(update(DiscoveredHost).where(DiscoveredHost.id == host.id).values(
            hostname=name, last_seen=host.last_seen))
    return False


@dataclass
class _ApplyCounts:
    renamed: int = 0
    attached: int = 0


async def _rename_status(db, device, name: str, old_name: str | None, counts: "_ApplyCounts") -> str:
    """Rename a monitored device to the guest name; "host" without a device, else "device" or "renamed"."""
    if not device:
        return "host"
    if await _rename_device(db, device, name, old_name):
        counts.renamed += 1
        return "renamed"
    return "device"


async def _apply_entry(db, ip: str, entry: dict, old_entry: dict, devices: dict, discovered: dict,
                       node_devices: dict, counts: _ApplyCounts) -> str:
    """Apply one guest address to the device and discovered host there; returns its report status."""
    name = entry["name"]
    old_name = old_entry.get("name") if old_entry.get("guest") == entry["guest"] else None
    device = devices.get(ip)
    status = await _rename_status(db, device, name, old_name, counts)
    node_device = node_devices.get(entry["node"])
    if node_device is not None:
        entry["host_id"] = node_device.id  # also used when the guest is added to the dashboard later
    if device and await _hang_on_node(db, device, node_device, old_entry.get("host_id")):
        counts.attached += 1
    created = await _name_discovered_host(db, discovered, ip, name, old_name, device)
    return "new_host" if created and not device else status


async def _save_sync(db, connection: ProxmoxIntegration, mapping: dict) -> str:
    """Store the new inventory on the connection, commit and drop the caches; returns the sync time."""
    now = datetime.now(timezone.utc).isoformat()
    connection.inventory = json.dumps(mapping)
    connection.last_sync = now
    connection.last_error = None
    await db.commit()
    dashboard_cache.invalidate_all()
    discovery_cache.invalidate()
    topology_cache.invalidate()
    return now


def _node_report(nodes: list[dict], node_devices: dict) -> list[dict]:
    """Each node with its address and the name of the dashboard device found for it."""
    def device_name(node_name: str) -> str | None:
        device = node_devices.get(node_name)
        return device.display_name if device else None

    return [{"name": n["name"], "ip": n.get("ip"), "device": device_name(n["name"])} for n in nodes]


def _guest_report(guests: list[Guest], statuses: dict) -> list[dict]:
    """Each guest, sorted by name, with the status of every address it reported."""
    return [{"guest": g.identity, "name": g.name, "node": g.node,
             "addresses": [{"ip": ip, "status": statuses.get((g.identity, ip), "host")} for ip in g.addresses]}
            for g in sorted(guests, key=lambda g: g.name.lower())]


async def apply_guests(db, connection: ProxmoxIntegration, guests: list[Guest],
                       subnets: list[str] | None = None, skipped: list[Skipped] | None = None,
                       nodes: list[dict] | None = None) -> dict:
    """Name devices and discovered hosts by exact IP and describe what happened.

    Only addresses in the scan subnets (or of an existing device) are used; container
    bridges such as 172.17.0.1 or IPv6 addresses outside them are only listed. An address
    two guests report is left out instead of guessed. Only names never chosen by a person
    are replaced: a display name that is still the IP, hostname or previous guest name, and
    the hostname of a discovered host without a DNS name. The scanner keeps owning
    ``hostname`` and reachability (online state, last_seen).
    """
    nodes = nodes or []
    previous = _inventory(connection)
    devices = {d.ip: d for d in (await db.execute(select(Device))).scalars()}
    discovered = {d.ip: d for d in (await db.execute(select(DiscoveredHost))).scalars()}

    statuses: dict[tuple[str, str], str] = {}  # (guest, ip) -> status for the report
    owners = _assign_owners(guests, devices, _networks(subnets), statuses)
    mapping, conflicts = _split_conflicts(owners, statuses)

    node_devices = _node_devices(nodes, devices, connection.url)
    counts = _ApplyCounts()
    for ip, entry in mapping.items():
        statuses[(entry["guest"], ip)] = await _apply_entry(
            db, ip, entry, _previous_entry(previous, ip), devices, discovered, node_devices, counts
        )

    now = await _save_sync(db, connection, mapping)

    global last_report
    last_report = {
        "synced_at": now,
        "subnets": subnets,
        "nodes": _node_report(nodes, node_devices),
        "guests": _guest_report(guests, statuses),
        "skipped": [{"guest": s.identity, "name": s.name, "reason": s.reason} for s in (skipped or [])],
        "conflicts": sorted(conflicts, key=lambda c: c["ip"]),
    }
    outside = sum(1 for s in statuses.values() if s == "outside")
    return {"guests": len(guests), "addresses": len(mapping), "updated_devices": counts.renamed,
            "conflicts": len(conflicts), "outside": outside, "attached": counts.attached}


MAX_ADD_AT_ONCE = 256


async def _checked_inventory(db, ips: list[str]) -> tuple[dict, list[str]]:
    """The last sync's inventory and the requested addresses, refused unless all of them are in it."""
    connection = await db.get(ProxmoxIntegration, 1)
    if not connection or not connection.enabled:
        raise ProxmoxError("Enable and save the Proxmox connection first.")
    inventory = _inventory(connection)
    wanted = list(dict.fromkeys(ips))
    unknown = [ip for ip in wanted if ip not in inventory]
    if unknown:
        raise ProxmoxError(f"Not an address of the last Proxmox sync: {', '.join(unknown[:5])}")
    return inventory, wanted


async def _add_guest(db, ip: str, entry: dict, add_device_from_ip) -> dict | None:
    """Create the dashboard device for one guest address; None when the dashboard refuses it."""
    name = entry.get("name") or ip
    try:
        device = await add_device_from_ip(ip, db)
    except HTTPException:
        return None  # e.g. an IPv6 address: the dashboard takes IPv4 devices only
    if device.display_name != name and _is_automatic(device.display_name, _automatic_device_names(device)):
        device.display_name = name
    host_id = entry.get("host_id")
    if isinstance(host_id, int) and device.parent_id is None:
        await _hang_on_node(db, device, await db.get(Device, host_id), None)
    await db.execute(update(DiscoveredHost).where(DiscoveredHost.ip == ip).values(
        is_monitored=True, last_seen=DiscoveredHost.last_seen))
    await db.commit()
    return {"ip": ip, "id": device.id, "name": device.display_name}


def _mark_added_in_report(added: list[dict]) -> None:
    """Show the added addresses as dashboard devices in the last sync report."""
    if not last_report:
        return
    done = {a["ip"] for a in added}
    for guest in last_report["guests"]:
        for address in guest["addresses"]:
            if address["ip"] in done:
                address["status"] = "device"


async def add_guests_to_dashboard(db, ips: list[str]) -> list[dict]:
    """Put guests of the last sync on the dashboard, named after the guest. Only on request:
    a sync itself never creates a device.

    Only addresses of the last sync are accepted, so this cannot add arbitrary hosts. The
    device is created the usual way (MAC and vendor lookup); a display name that is still
    automatic becomes the guest name right away instead of with the next sync.
    """
    from app.api.devices import add_device_from_ip

    async with write_lock:
        inventory, wanted = await _checked_inventory(db, ips)
        added = []
        for ip in wanted:
            result = await _add_guest(db, ip, inventory[ip], add_device_from_ip)
            if result is not None:
                added.append(result)

    dashboard_cache.invalidate_all()
    discovery_cache.invalidate()
    topology_cache.invalidate()
    _mark_added_in_report(added)
    return added


def _target(connection: ProxmoxIntegration) -> tuple:
    return connection.enabled, connection.url, connection.token_id, connection.encrypted_secret, connection.verify_tls


async def _reload(db) -> ProxmoxIntegration | None:
    """The connection as stored now; another request may have changed it during discovery."""
    result = await db.execute(select(ProxmoxIntegration).where(ProxmoxIntegration.id == 1)
                              .execution_options(populate_existing=True))
    return result.scalar_one_or_none()


async def _scan_subnets(db) -> list[str]:
    """The networks GravityLAN scans: the enabled subnets, else the auto-detected local ones."""
    from app.scanner.subnets import get_enabled_subnets
    from app.scanner.utils import get_auto_scan_subnets
    return await get_enabled_subnets(db) or get_auto_scan_subnets()


async def _record_sync_error(db, target: tuple, message: str) -> None:
    """Show the error on the connection, unless its settings changed while the sync ran."""
    async with write_lock:
        connection = await _reload(db)
        if connection and _target(connection) == target:
            connection.last_error = message
            await db.commit()


async def sync_proxmox(db) -> dict:
    """Read all guests and apply their names. Raises ProxmoxError with a UI-safe message."""
    async with sync_lock:
        connection = await _reload(db)
        if not connection or not connection.enabled:
            raise ProxmoxError("Enable and save the Proxmox connection first.")
        target = _target(connection)
        try:
            secret = vault.decrypt(connection.encrypted_secret)
            async with ProxmoxClient(connection.url, connection.token_id, secret, connection.verify_tls) as client:
                guests, skipped = await client.discover()
                nodes = await client.nodes()
        except (ProxmoxError, VaultError) as exc:
            # Never expose a response body, request headers or the token in errors and logs
            message = str(exc) if isinstance(exc, ProxmoxError) else "Cannot decrypt the Proxmox token. Check the secret vault key."
            await _record_sync_error(db, target, message)
            raise ProxmoxError(message) from exc

        subnets = await _scan_subnets(db)
        async with write_lock:
            connection = await _reload(db)
            if not connection or _target(connection) != target:
                raise ProxmoxError("The Proxmox settings changed during the sync. Synchronize again.")
            result = await apply_guests(db, connection, guests, subnets, skipped, nodes)
        result["skipped"] = len(skipped)
        return result
