"""Device classification engine.

Classifies discovered network devices based on hostname patterns and open ports.
Ported from remote_access.py _classify_device() and _is_client_hostname().

The classifier determines device type (firewall, server, nas, webui) and
subtype (Sophos, Proxmox, Synology, etc.) using a priority-based rule system.
"""

import logging
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

# --- Hostname Pattern Databases ---

FIREWALL_HOSTNAME_PATTERNS: list[str] = [
    "FIREWALL", "GATEWAY", "FW-", "-FW", "UTM", "ROUTER",
    "UDM", "USG", "UNIFI", "EDGEROUTER", "MOCA",
    "SPEEDPORT", "DIGIBOX", "EASYBOX", "HOMEBOX",
    "FRITZ", "FRITZBOX", "ZYXEL", "NETGEAR", "ASUS-RT", "TPLINK", "LINKSYS",
    "SOPHOS", "SECUREPOINT", "LANCOM", "BINTEC", "DRAYTEK",
    "FORTINET", "FORTIGATE", "WATCHGUARD", "BARRACUDA",
    "PALOALTO", "CHECKPOINT", "SONICWALL", "CISCO-ASA", "MERAKI",
    "OPNSENSE", "PFSENSE", "IPFIRE", "UNTANGLE",
    "MIKROTIK", "ROUTEROS",
]

HYPERVISOR_HOSTNAME_PATTERNS: list[str] = [
    "PVE", "PROXMOX", "ESXI", "VCENTER", "HYPER-V", "XEN",
]

NAS_SYNOLOGY_PATTERNS: list[str] = [
    "NAS", "DS-", "RS-", "SYNOLOGY", "DISKSTATION", "RACKSTATION",
]

NAS_QNAP_PATTERNS: list[str] = [
    "QNAP", "TS-", "TVS-",
]

SERVER_HOSTNAME_PATTERNS: list[str] = [
    # Infrastructure
    "SRV", "SERVER", "DC", "AD", "DNS", "DHCP", "WSUS", "SCCM", "WDS",
    "CLU", "NODE", "CLUSTER", "KMS", "CA", "PKI",
    # Terminal Services
    "TS", "TERM", "RDS", "VDI", "CITRIX", "CTX", "XEN", "VBOX",
    # Applications / Databases
    "APP", "ERP", "CRM", "SQL", "DB", "ORA", "MYSQL", "MARIA", "POSTGRE",
    "SAP", "BI", "DEV", "TEST", "PROD", "STAGE", "INT",
    # File / Print / Mail
    "FILE", "FS", "PRINT", "PRT", "MAIL", "EXCHANGE", "SMTP", "IMAP", "POP",
    # Web / Proxy
    "WEB", "WWW", "IIS", "APACHE", "NGINX", "PROXY", "PRX", "LB", "GW",
    # Virtualization / Management
    "HV", "VM-", "MGMT", "ADMIN", "MONITOR", "MON",
    "ZABBIX", "PRTG", "CHECKMK",
    "BACKUP", "VEEAM", "BCK",
    "NAS", "SAN", "STORAGE", "DOCKER", "KUBE",
    "VCENTER", "VCSA", "ESXI", "PVE", "PROXMOX",
    # Communication
    "PHONE", "PBX", "SIP", "VOIP", "UCC", "LYNC", "SKYPE", "3CX", "STARFACE",
]

CLIENT_HOSTNAME_PATTERNS: list[str] = [
    "LAPTOP-", "DESKTOP-", "PC-", "CLIENT-", "WKS-", "WORKSTATION",
    "NB-", "NOTEBOOK", "SURFACE",
    "ALEXA", "ECHO", "SONOS", "CHROMECAST", "HOST.DOCKER",
    "KYO", "EPSON", "HP-", "CANON", "BROTHER", "PRINTER", "DRUCKER",
]

# --- Service Templates Database ---

SERVICE_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "ssh": {
        "name": "SSH",
        "protocol": "ssh",
        "port": 22,
        "color": "#34495e",
        "url_template": "ssh://{ip}",
    },
    "scp": {
        "name": "SCP",
        "protocol": "scp",
        "port": 22,
        "color": "#2c3e50",
        "url_template": "scp://{ip}",
    },
    "rdp": {
        "name": "RDP",
        "protocol": "rdp",
        "port": 3389,
        "color": "#2980b9",
        "url_template": "rdp://{ip}",
    },
    "http": {
        "name": "HTTP",
        "protocol": "http",
        "port": 80,
        "color": "#95a5a6",
        "url_template": "http://{ip}",
    },
    "https": {
        "name": "HTTPS",
        "protocol": "https",
        "port": 443,
        "color": "#7f8c8d",
        "url_template": "https://{ip}",
    },
    "smb": {
        "name": "SMB (File Share)",
        "protocol": "smb",
        "port": 445,
        "color": "#27ae60",
        "url_template": "smb://{ip}",
    },
    "sophos_admin": {
        "name": "Sophos WebAdmin",
        "protocol": "https",
        "port": 4444,
        "color": "#e67e22",
        "url_template": "https://{ip}:4444",
    },
    "sophos_vpn": {
        "name": "Sophos User Portal",
        "protocol": "https",
        "port": 443,
        "color": "#d35400",
        "url_template": "https://{ip}",
    },
    "securepoint": {
        "name": "Securepoint Admin",
        "protocol": "https",
        "port": 11115,
        "color": "#c0392b",
        "url_template": "https://{ip}:11115",
    },
    "proxmox": {
        "name": "Proxmox WebUI",
        "protocol": "https",
        "port": 8006,
        "color": "#d35400",
        "url_template": "https://{ip}:8006",
    },
    "esxi": {
        "name": "ESXi WebUI",
        "protocol": "https",
        "port": 443,
        "color": "#2980b9",
        "url_template": "https://{ip}",
    },
    "nutanix": {
        "name": "Nutanix Prism",
        "protocol": "https",
        "port": 9440,
        "color": "#2c3e50",
        "url_template": "https://{ip}:9440",
    },
    "synology": {
        "name": "DSM (HTTPS)",
        "protocol": "https",
        "port": 5001,
        "color": "#2980b9",
        "url_template": "https://{ip}:5001",
    },
    "synology_http": {
        "name": "DSM (HTTP)",
        "protocol": "http",
        "port": 5000,
        "color": "#3498db",
        "url_template": "http://{ip}:5000",
    },
    "qnap": {
        "name": "QTS WebUI",
        "protocol": "https",
        "port": 8080,
        "color": "#2980b9",
        "url_template": "https://{ip}:8080",
    },
    "homeassistant": {
        "name": "Home Assistant",
        "protocol": "http",
        "port": 8123,
        "color": "#3498db",
        "url_template": "http://{ip}:8123",
    },
    "iobroker": {
        "name": "ioBroker Admin",
        "protocol": "http",
        "port": 8081,
        "color": "#27ae60",
        "url_template": "http://{ip}:8081",
    },
    "cockpit": {
        "name": "Cockpit Admin",
        "protocol": "https",
        "port": 9090,
        "color": "#c0392b",
        "url_template": "https://{ip}:9090",
    },
    "webmin": {
        "name": "Webmin Admin",
        "protocol": "https",
        "port": 10000,
        "color": "#2980b9",
        "url_template": "https://{ip}:10000",
    },
}

# --- Helper Functions ---

# Longer words that also live inside common device names (IPHONE, SMARTPHONE)
_WHOLE_PART_PATTERNS = {"PHONE"}


def _name_parts(hostname: str) -> tuple[str, set[str]]:
    """The first label of a host name and its parts.

    Parts are the pieces between separators plus the letter runs inside them, so
    ``SRV-DC01`` gives ``SRV``, ``DC01`` and ``DC``, and ``SRV-3CX`` gives ``3CX``.
    """
    label = (hostname or "").upper().split(".")[0]
    pieces = [p for p in re.split(r"[^A-Z0-9]+", label) if p]
    parts = set(pieces)
    for piece in pieces:
        parts.update(re.findall(r"[A-Z]+", piece))
    return label, parts


def _name_has(hostname: str, patterns) -> bool:
    """True when the host name matches one of the patterns.

    Only the first label counts: the domain (``fritz.box``, ``corp.lan``) says nothing
    about the device. A short code of up to three letters or digits (``AD``, ``NAS``,
    ``3CX``) must be a whole part of the name, so ``IPAD`` is no ``AD`` and ``JONAS`` no
    ``NAS``; longer patterns and patterns with a separator (``FW-``) match anywhere.
    """
    label, parts = _name_parts(hostname)
    for pattern in patterns:
        if (len(pattern) <= 3 and pattern.isalnum()) or pattern in _WHOLE_PART_PATTERNS:
            if pattern in parts:
                return True
        elif pattern in label:
            return True
    return False


def is_client_hostname(hostname: str) -> bool:
    """Check if a hostname belongs to a client device (desktop, printer, IoT).

    Args:
        hostname: The hostname to check (case-insensitive).

    Returns:
        True if the hostname matches known client patterns.
    """
    if not hostname:
        return False

    h = hostname.upper().split(".")[0]

    # Wortmann/Terra pattern: R + 3-8 digits
    if re.match(r"^R\d{3,8}$", h):
        return True

    # Lenovo SNR pattern: 8 alphanumeric chars with at least one digit
    if re.match(r"^[A-Z0-9]{8}$", h) and any(c.isdigit() for c in h):
        return True

    # Generic client patterns
    return _name_has(h, CLIENT_HOSTNAME_PATTERNS)


def _refine_server_subtype(hostname: str, port_set: set[int]) -> str:
    """Determine a more specific server subtype from hostname keywords."""
    role_map = [
        (["DC", "AD"], "Domain Controller"),
        (["DNS"], "DNS Server"),
        (["SQL", "DB", "ORA"], "Database"),
        (["FILE", "FS", "NAS"], "File Server"),
        (["BACKUP", "VEEAM"], "Backup Server"),
        (["TS", "TERM", "RDS", "CTX", "CITRIX"], "Terminal Server"),
        (["PHONE", "PBX", "SIP", "VOIP", "3CX"], "Phone System"),
        (["WEB", "IIS", "APACHE", "NGINX"], "Web Server"),
        (["MON", "PRTG", "ZABBIX", "CHECKMK"], "Monitoring"),
    ]

    for keywords, subtype in role_map:
        if _name_has(hostname, keywords):
            return subtype

    # Fallback by port
    if 3389 in port_set:
        return "Windows Server"
    if 22 in port_set:
        return "Linux Server"

    return "Server"


# Firewall-specific services, added when their port is open
_FIREWALL_SERVICES = {
    "sophos": ("sophos_admin", "sophos_vpn"),
    "securepoint": ("securepoint",),
}

# Standard service mapping
_STANDARD_PORT_MAP = {
    22:   "ssh",
    3389: "rdp",
    445:  "smb",
    443:  "https",
    80:   "http",
    9090: "cockpit",
    10000: "webmin",
    8123: "homeassistant",
    8081: "iobroker",
}

_GENERIC_WEB_PORTS = (8080, 8443, 9443, 8000, 8008, 8888)


class _ServiceList:
    """The services found so far and the ports they already cover."""

    def __init__(self) -> None:
        self.services: list[dict] = []
        self.handled_ports: set[int] = set()

    def add(self, service: dict) -> None:
        self.services.append({**service, "is_auto_detected": True})
        self.handled_ports.add(service["port"])

    def add_template(self, key: str) -> None:
        self.add(SERVICE_TEMPLATES[key])

    def unhandled(self, ports, port_set: set[int]) -> list[int]:
        """The ports among ``ports`` that are open and not covered yet, in the given order."""
        return [port for port in ports if port in port_set and port not in self.handled_ports]


def _port_service(port: int, protocol: str, url_scheme: str) -> dict:
    """A generic "Port N" service."""
    return {
        "name": f"Port {port}",
        "protocol": protocol,
        "port": port,
        "color": "#34495e",
        "url_template": f"{url_scheme}://{{ip}}:{port}",
    }


def _priority_templates(port_set: set[int], firewall_type: str | None, add_specific: list[str] | None) -> list[str]:
    """Template keys added before the port map: the requested ones, then the firewall's open ones."""
    keys = [key for key in add_specific or () if key in SERVICE_TEMPLATES]
    keys += [key for key in _FIREWALL_SERVICES.get(firewall_type, ()) if SERVICE_TEMPLATES[key]["port"] in port_set]
    return keys


def _add_scp(found: "_ServiceList", port_set: set[int]) -> None:
    """SCP when SSH is open and no SCP service is listed yet."""
    if 22 in port_set and "scp" not in [s.get("protocol") for s in found.services]:
        found.services.append({**SERVICE_TEMPLATES["scp"], "is_auto_detected": True})


def _build_services(
    port_set: set[int],
    firewall_type: str | None = None,
    add_specific: list[str] | None = None,
) -> list[dict]:
    """Build a list of service dicts from open ports."""
    found = _ServiceList()

    # Add specific services first (higher priority)
    for key in _priority_templates(port_set, firewall_type, add_specific):
        found.add_template(key)
    for port in found.unhandled(_STANDARD_PORT_MAP, port_set):
        found.add_template(_STANDARD_PORT_MAP[port])

    _add_scp(found, port_set)

    for port in found.unhandled(_GENERIC_WEB_PORTS, port_set):
        scheme = "https" if port in {8443, 9443} else "http"
        found.add(_port_service(port, scheme, scheme))
    # Final catch-all for any other port not yet handled
    for port in found.unhandled(port_set, port_set):
        found.add(_port_service(port, "tcp", "http"))
    return found.services


class ClassificationRule(ABC):
    """Abstract base class for classification rules."""
    
    @abstractmethod
    def matches(self, hostname: str, port_set: Set[int]) -> bool:
        """Check if this rule applies to the device."""
        pass

    @abstractmethod
    def apply(self, host_info: Dict[str, Any], hostname: str, port_set: Set[int]) -> Dict[str, Any]:
        """Apply the classification logic and return updated host info."""
        pass

class FirewallRule(ClassificationRule):
    def matches(self, hostname: str, port_set: Set[int]) -> bool:
        if 4444 in port_set or 4445 in port_set: return True
        if 11115 in port_set: return True
        return _name_has(hostname, FIREWALL_HOSTNAME_PATTERNS)

    def apply(self, host_info: Dict[str, Any], hostname: str, port_set: Set[int]) -> Dict[str, Any]:
        if 4444 in port_set or 4445 in port_set:
            return {**host_info, "device_type": "firewall", "device_subtype": "Sophos", "services": _build_services(port_set, firewall_type="sophos")}
        if 11115 in port_set:
            return {**host_info, "device_type": "firewall", "device_subtype": "Securepoint", "services": _build_services(port_set, firewall_type="securepoint")}
        return {**host_info, "device_type": "firewall", "device_subtype": "Router/Firewall", "services": _build_services(port_set)}

class HypervisorRule(ClassificationRule):
    def matches(self, hostname: str, port_set: Set[int]) -> bool:
        if 8006 in port_set: return True
        if 902 in port_set: return True
        if 9440 in port_set: return True
        # Only match by name if very specific
        h = _name_parts(hostname)[0]
        if "PROXMOX" in h or h.startswith("PVE-"): return True
        return _name_has(hostname, ["PVE", "ESXI", "VCENTER", "HYPER-V", "XEN"])

    def apply(self, host_info: Dict[str, Any], hostname: str, port_set: Set[int]) -> Dict[str, Any]:
        if 8006 in port_set or _name_has(hostname, ["PVE", "PROXMOX"]):
            return {**host_info, "device_type": "server", "device_subtype": "Proxmox", "services": _build_services(port_set, add_specific=["proxmox"])}
        if 902 in port_set:
            return {**host_info, "device_type": "server", "device_subtype": "ESXi", "services": _build_services(port_set, add_specific=["esxi"])}
        if 9440 in port_set:
            return {**host_info, "device_type": "server", "device_subtype": "Nutanix", "services": _build_services(port_set, add_specific=["nutanix"])}
        return {**host_info, "device_type": "server", "device_subtype": "Hypervisor", "services": _build_services(port_set)}

class NasRule(ClassificationRule):
    def matches(self, hostname: str, port_set: Set[int]) -> bool:
        is_synology_port = bool(port_set & {5000, 5001})
        is_nas_name = _name_has(hostname, NAS_SYNOLOGY_PATTERNS) or _name_has(hostname, NAS_QNAP_PATTERNS)
        return is_synology_port or is_nas_name

    def apply(self, host_info: Dict[str, Any], hostname: str, port_set: Set[int]) -> Dict[str, Any]:
        is_synology_port = bool(port_set & {5000, 5001})
        has_file_services = bool(port_set & {445, 2049})
        is_synology_name = _name_has(hostname, NAS_SYNOLOGY_PATTERNS)
        
        if (is_synology_port and has_file_services) or (is_synology_port and is_synology_name):
            specific = ["synology" if 5001 in port_set else "synology_http"]
            return {**host_info, "device_type": "server", "device_subtype": "Synology", "services": _build_services(port_set, add_specific=specific)}
        
        if _name_has(hostname, NAS_QNAP_PATTERNS) and port_set & {80, 443, 8080}:
            return {**host_info, "device_type": "server", "device_subtype": "QNAP", "services": _build_services(port_set, add_specific=["qnap"])}
        
        return {**host_info, "device_type": "server", "device_subtype": "NAS", "services": _build_services(port_set)}

class IotRule(ClassificationRule):
    def matches(self, hostname: str, port_set: Set[int]) -> bool:
        return bool(port_set & {8123, 8081})

    def apply(self, host_info: Dict[str, Any], hostname: str, port_set: Set[int]) -> Dict[str, Any]:
        if 8123 in port_set:
            return {**host_info, "device_type": "server", "device_subtype": "Home Assistant", "services": _build_services(port_set, add_specific=["homeassistant"])}
        return {**host_info, "device_type": "server", "device_subtype": "ioBroker", "services": _build_services(port_set, add_specific=["iobroker"])}

class ServerRule(ClassificationRule):
    def matches(self, hostname: str, port_set: Set[int]) -> bool:
        return _name_has(hostname, SERVER_HOSTNAME_PATTERNS)

    def apply(self, host_info: Dict[str, Any], hostname: str, port_set: Set[int]) -> Dict[str, Any]:
        return {**host_info, "device_type": "server", "device_subtype": _refine_server_subtype(hostname, port_set), "services": _build_services(port_set)}

class GenericAdminRule(ClassificationRule):
    def matches(self, hostname: str, port_set: Set[int]) -> bool:
        return bool(port_set & {22, 3389, 80, 443, 8080, 8443})

    def apply(self, host_info: Dict[str, Any], hostname: str, port_set: Set[int]) -> Dict[str, Any]:
        # If it has any web port, classify as webui
        if port_set & {80, 443, 8080, 8443}:
            return {**host_info, "device_type": "webui", "device_subtype": "Web Interface", "services": _build_services(port_set)}
        
        # Otherwise (SSH/RDP only), it's a server/host
        device_subtype = "SSH Device" if 22 in port_set else "RDP Device"
        return {**host_info, "device_type": "server", "device_subtype": device_subtype, "services": _build_services(port_set)}

# Registered Rules in priority order
CLASSIFICATION_RULES: List[ClassificationRule] = [
    FirewallRule(),
    HypervisorRule(),
    NasRule(),
    IotRule(),
    ServerRule(),
    GenericAdminRule()
]

def classify_device(host_info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Classify a network device using the modular rule engine."""
    hostname = (host_info.get("hostname") or "").upper()
    ports = host_info.get("ports", [])
    port_set = set(ports)

    # Base state
    result = {
        **host_info,
        "device_type": "unknown",
        "device_subtype": "Unknown",
        "services": [],
    }

    # Iterate through rules by priority
    for rule in CLASSIFICATION_RULES:
        if rule.matches(hostname, port_set):
            return rule.apply(result, hostname, port_set)

    # Filter out boring clients without admin interfaces
    if is_client_hostname(hostname) and not port_set:
        return None

    # Even if no rule matched, if we have any ports, return them as unknown device
    if port_set:
        result["services"] = _build_services(port_set)
        return result

    return result



