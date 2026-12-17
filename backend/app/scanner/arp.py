import asyncio
import ipaddress
import logging
import re
import shutil
import socket
import subprocess
import sys
import json
from typing import Any, Dict, List, Optional
from app.scanner.vendor import get_vendor

logger = logging.getLogger(__name__)

async def trigger_arp_probe(ip: str):
    """Send a tiny UDP packet to trigger an ARP entry for the target IP."""
    loop = asyncio.get_running_loop()
    # NetBIOS Name Service (137) is great for triggering responses
    # Also try MDNS (5353) and LLMNR (5355)
    for port in [137, 5353, 5355]:
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: asyncio.DatagramProtocol(),
                remote_addr=(ip, port)
            )
            transport.sendto(b'\x00', (ip, port))
            transport.close()
        except OSError as exc:
            # Best effort: an unreachable port still leaves the ARP request behind
            logger.debug("ARP trigger to %s:%d failed: %s", ip, port, exc)

def _decode_output(stdout: bytes) -> str:
    """Decode command output trying common encodings; falls back to empty string."""
    output = ""
    for encoding in ['cp850', 'utf-8', 'latin-1', 'ascii']:
        try:
            output = stdout.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    return output


def _parse_arp_lines(output: str) -> dict[str, str]:
    """Extract {ip: mac} entries from raw 'arp -a' output, skipping broadcast/multicast."""
    arp_map = {}
    for line in output.splitlines():
        line = line.strip()
        # Match IP and MAC
        ip_match = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", line)
        mac_match = re.search(r"([0-9a-fA-F]{2}[:-][0-9a-fA-F]{2}[:-][0-9a-fA-F]{2}[:-][0-9a-fA-F]{2}[:-][0-9a-fA-F]{2}[:-][0-9a-fA-F]{2})", line)

        if ip_match and mac_match:
            ip = ip_match.group(1)
            mac = mac_match.group(1).replace("-", ":").lower()
            # Skip broadcast/multicast
            if not mac.startswith("ff:ff:ff") and not mac.startswith("01:00:5e") and mac != "00:00:00:00:00:00":
                arp_map[ip] = mac
    return arp_map


def _run_arp_command() -> bytes | None:
    """Run 'arp -a' (fallback 'arp -g') and return raw stdout, or None on failure."""
    if not shutil.which("arp"):
        return None
    try:
        return subprocess.check_output(["arp", "-a"], stderr=subprocess.STDOUT, timeout=10.0)
    except subprocess.SubprocessError:
        try:
            return subprocess.check_output(["arp", "-g"], stderr=subprocess.STDOUT, timeout=10.0)
        except subprocess.SubprocessError:
            return None


def get_local_arp_table() -> dict[str, str]:
    """Read and parse the system ARP table. Returns {ip: mac}."""
    try:
        stdout = _run_arp_command()
        if not stdout:
            return {}
        return _parse_arp_lines(_decode_output(stdout))
    except Exception as e:
        logger.error(f"ARP command failed: {e}")
        return {}

def _extract_neighbor(line: str):
    """Parse a single 'ip neighbor' line into (ip, mac) or None, ignoring stale/failed entries."""
    parts = line.split()
    if len(parts) < 4:
        return None
    state = parts[-1].upper()
    if state in ("STALE", "FAILED", "INCOMPLETE"):
        return None
    ip = parts[0]
    try:
        socket.inet_aton(ip)
    except (socket.error, ValueError):
        return None
    if 'lladdr' not in parts:
        return None
    mac_idx = parts.index('lladdr') + 1
    if mac_idx >= len(parts):
        return None
    mac = parts[mac_idx].lower()
    if len(mac) != 17:
        return None
    return ip, mac


def get_linux_stale_ips() -> set[str]:
    """Return IPs marked STALE, FAILED, or INCOMPLETE in the Linux neighbor table."""
    if sys.platform == 'win32':
        return set()
    try:
        output = subprocess.check_output(
            ["ip", "neighbor", "show"], stderr=subprocess.STDOUT, timeout=10.0
        ).decode(errors='ignore')
        stale: set[str] = set()
        for line in output.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[-1].upper() in ("STALE", "FAILED", "INCOMPLETE"):
                stale.add(parts[0])
        return stale
    except Exception:
        return set()


def get_linux_neighbors() -> dict[str, str]:
    """Get MAC addresses via 'ip neighbor' (Linux native)."""
    if sys.platform == 'win32': return {}
    try:
        output = subprocess.check_output(["ip", "neighbor", "show"], stderr=subprocess.STDOUT, timeout=10.0).decode(errors='ignore')
        mapping = {}
        for line in output.splitlines():
            parsed = _extract_neighbor(line)
            if parsed:
                mapping[parsed[0]] = parsed[1]
        return mapping
    except Exception:
        return {}

def get_powershell_neighbors() -> dict[str, str]:
    """Get MAC addresses via PowerShell Get-NetNeighbor (Windows native)."""
    if sys.platform != 'win32': return {}
    try:
        ps_cmd = "Get-NetNeighbor | Select-Object IPAddress, LinkLayerAddress | ConvertTo-Json"
        output = subprocess.check_output(["powershell", "-Command", ps_cmd], timeout=10.0).decode('cp850')
        data = json.loads(output)
        if isinstance(data, dict): data = [data]
        
        mapping = {}
        for item in data:
            ip = item.get("IPAddress")
            mac = item.get("LinkLayerAddress")
            if ip and mac and len(mac) >= 11:
                mapping[ip] = mac.replace("-", ":").lower()
        return mapping
    except Exception:
        return {}

async def _collect_arp_maps() -> dict[str, str]:
    """Gather the ARP/neighbor tables from all platform-specific sources."""
    loop = asyncio.get_running_loop()
    arp_map = await loop.run_in_executor(None, get_local_arp_table)

    if sys.platform == 'win32':
        ps_map = await loop.run_in_executor(None, get_powershell_neighbors)
        arp_map.update(ps_map)
    else:
        stale_ips = await loop.run_in_executor(None, get_linux_stale_ips)
        for stale_ip in stale_ips:
            arp_map.pop(stale_ip, None)
        linux_map = await loop.run_in_executor(None, get_linux_neighbors)
        arp_map.update(linux_map)
    return arp_map


async def _probe_and_retry_missing(discovered_hosts: list[dict[str, Any]], arp_map: dict[str, str]) -> None:
    """Actively probe hosts without a MAC, then merge any fresh entries back."""
    missing_mac_ips = [host["ip"] for host in discovered_hosts if not host.get("mac")]

    if not missing_mac_ips:
        return

    logger.debug(f"Triggering active ARP probes for {len(missing_mac_ips)} hosts...")
    loop = asyncio.get_running_loop()
    probe_tasks = []
    for ip in missing_mac_ips:
        probe_tasks.append(trigger_arp_probe(ip))
        # Simple ping also triggers ARP
        from app.scanner.utils import ping_host_async
        probe_tasks.append(ping_host_async(ip, timeout=0.2))

    await asyncio.gather(*probe_tasks)
    await asyncio.sleep(0.3)

    # Re-read tables after probes
    arp_map_retry = await loop.run_in_executor(None, get_local_arp_table)
    if not arp_map_retry:
        return
    for ip, mac in arp_map_retry.items():
        arp_map[ip] = mac
        for host in discovered_hosts:
            if host["ip"] == ip:
                host["mac"] = mac


def _is_valid_ipv4(ip: str) -> bool:
    try:
        ipaddress.IPv4Address(ip)
        return True
    except (ValueError, AttributeError):
        return False


def _group_ips_by_mac(arp_map: dict[str, str]) -> dict[str, list[str]]:
    """Lower-case MAC -> every IP the table lists for it."""
    mac_to_ips: dict[str, list[str]] = {}
    for ip, mac in arp_map.items():
        if mac:
            mac_to_ips.setdefault(mac.lower(), []).append(ip)
    return mac_to_ips


def _default_local_subnets() -> list[Any]:
    """The subnets of the local interfaces, or [] when they cannot be read."""
    try:
        from app.scanner.utils import get_local_subnets
        return get_local_subnets()
    except Exception as exc:
        logger.debug("Local subnets unavailable for the gateway MAC filter: %s", exc)
        return []


def _local_networks(local_subnets: list[Any] | None) -> list:
    """The parsed local networks (subnet objects or CIDR strings); unparsable entries are left out."""
    if local_subnets is None:
        local_subnets = _default_local_subnets()
    nets = []
    for s in local_subnets:
        try:
            nets.append(ipaddress.ip_network(getattr(s, "subnet", s), strict=False))
        except (ValueError, TypeError):
            logger.debug("Ignoring unparsable local subnet %r", s)
    return nets


def _in_local_nets(ip_obj, local_nets: list) -> bool:
    return any(ip_obj in net for net in local_nets)


def _any_local(ips: list[str], local_nets: list) -> bool:
    """Whether any of the (valid IPv4) addresses lies in a local network."""
    return any(_in_local_nets(ipaddress.ip_address(ip), local_nets) for ip in ips if _is_valid_ipv4(ip))


def _slash24(ip: str) -> str | None:
    """The /24 network around an address, or None for a value that is no address."""
    try:
        return str(ipaddress.ip_network(f"{ip}/24", strict=False))
    except ValueError:
        return None


def _strip_reason(ip: str, mac: str, shared_ips: list[str], local_nets: list) -> str | None:
    """Why a MAC shared by several IPs must not be kept for ``ip``, or None to keep it."""
    try:
        ip_obj = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if local_nets and _in_local_nets(ip_obj, local_nets):
        return None
    # If this MAC belongs to a local IP (e.g. gateway 192.168.1.1),
    # remote IPs (outside local_nets) must NOT inherit it!
    if local_nets and _any_local(shared_ips, local_nets):
        return "Filter gateway MAC: stripping shared gateway MAC %s from remote routed IP %s"
    # If a MAC is shared across multiple distinct /24 subnets, it is a router/proxy-ARP
    if len({net for other in shared_ips if (net := _slash24(other))}) > 1:
        return "Filter proxy-ARP MAC: stripping cross-subnet MAC %s from IP %s"
    return None


def _filter_gateway_and_proxy_macs(
    arp_map: dict[str, str],
    local_subnets: list[Any] | None = None
) -> dict[str, str]:
    """Filter out router/gateway and proxy-ARP MACs mistakenly assigned to routed remote IPs.

    When scanning across VLAN boundaries through a router/firewall, the local ARP cache
    frequently associates remote IPs with the local gateway's MAC address (or proxy-ARP).
    Allowing remote devices to inherit the gateway's MAC leads to massive device collisions,
    false IP migrations, and vendor misclassifications in sync_hosts_batch.
    """
    if not arp_map:
        return {}

    mac_to_ips = _group_ips_by_mac(arp_map)
    local_nets = _local_networks(local_subnets)

    sanitized: dict[str, str] = {}
    for ip, mac in arp_map.items():
        shared_ips = mac_to_ips.get(mac.lower(), [])
        # Unique MAC on a single IP is always trusted
        reason = _strip_reason(ip, mac, shared_ips, local_nets) if len(shared_ips) > 1 else None
        if reason:
            logger.debug(reason, mac, ip)
            continue
        sanitized[ip] = mac

    return sanitized


def _backfill_host(host: dict[str, Any], mac: str) -> None:
    """Fill a known host's missing MAC and vendor."""
    if not host.get("mac"):
        host["mac"] = mac
    if not host.get("vendor"):
        host["vendor"] = get_vendor(mac)


def _merge_into_hosts(discovered_hosts: list[dict[str, Any]], arp_map: dict[str, str], all_target_ips: list[str] | None) -> None:
    """Consolidate the ARP table into the discovered hosts list (append new, backfill existing)."""
    for ip, mac in arp_map.items():
        if all_target_ips and ip not in all_target_ips:
            continue
        existing = next((h for h in discovered_hosts if h["ip"] == ip), None)
        if existing:
            _backfill_host(existing, mac)
        else:
            discovered_hosts.append({
                "ip": ip,
                "mac": mac,
                "hostname": None,
                "vendor": get_vendor(mac)
            })


def _filtered_mac(host: dict[str, Any], arp_map: dict[str, str], raw_arp_map: dict[str, str], kept_macs: set) -> str | None:
    """The MAC a host keeps after the gateway/proxy-ARP filter."""
    host_ip = host["ip"]
    if host_ip in arp_map:
        return arp_map[host_ip]
    if host_ip in raw_arp_map:
        # The filter stripped this IP's entry: its MAC is the gateway's or a
        # proxy-ARP MAC. Checking arp_map.values() is not enough here, since the
        # gateway itself keeps that MAC there.
        return None
    mac = host.get("mac")
    return mac if mac and mac.lower() in kept_macs else None


def _sync_filtered_macs(discovered_hosts: list[dict[str, Any]], arp_map: dict[str, str], raw_arp_map: dict[str, str]) -> None:
    """Sync the filtered table back to the hosts, clearing any stripped gateway MACs."""
    kept_macs = {m.lower() for m in arp_map.values()}
    for host in discovered_hosts:
        mac = _filtered_mac(host, arp_map, raw_arp_map, kept_macs)
        if mac != host.get("mac"):
            host["mac"] = mac


async def resolve_mac_addresses(discovered_hosts: list[dict[str, Any]], all_target_ips: list[str] | None = None) -> list[dict[str, Any]]:
    """
    Robust MAC address resolution using multiple methods, active probing,
    and gateway/proxy-ARP filtering.
    
    Args:
        discovered_hosts: List of host dicts to update with MACs.
        all_target_ips: Optional filter to only include these IPs in the result.
    """
    try:
        # 1. Collect ARP/Neighbor tables from all sources
        raw_arp_map = await _collect_arp_maps()

        if not raw_arp_map:
            return discovered_hosts

        # 2. Check which hosts are still missing a MAC
        for host in discovered_hosts:
            if host["ip"] in raw_arp_map:
                host["mac"] = raw_arp_map[host["ip"]]

        # 3. ACTIVE PROBING: Trigger ARP for missing entries
        await _probe_and_retry_missing(discovered_hosts, raw_arp_map)

        # 4. Filter gateway and proxy-ARP MACs from routed/remote IPs
        arp_map = _filter_gateway_and_proxy_macs(raw_arp_map)

        _sync_filtered_macs(discovered_hosts, arp_map, raw_arp_map)

        # 5. Consolidate results
        # In a thread: get_vendor can wait on the rate-limited vendor API
        await asyncio.to_thread(_merge_into_hosts, discovered_hosts, arp_map, all_target_ips)

    except Exception as e:
        logger.error(f"Error during ARP resolution: {e}")
    
    return discovered_hosts
