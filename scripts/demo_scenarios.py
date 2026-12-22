"""Demo networks for ``scripts/dev_demo.py``.

``home()`` is a standardized multi-VLAN homelab network: one central UniFi gateway and core switch
distribution point branching out to two room switches (living room and office), dedicated access
points for living room/kitchen, office, and garage/basement, separated VLANs with distinct colours
(Management, Server & Storage, Clients, Smart Home / IoT, Guest Wi-Fi), Unraid + Proxmox hosts
with redundant backup uplinks, and a wired 22U basement rack.

``company()`` is a small company on Linux: a firewall with eight VLANs, a core stack, aggregation and
access switches, a four-node Proxmox cluster with its own cluster and backup networks, storage, many
clients, access points, printers, cameras and a lot of Shellys.

A device row is ``(name, ip, type, group, flags, services, agent profile)``:
- flags: ``is_ap``, ``is_wlan``, ``is_host``, ``virtual_type``, ``parent`` (device name), ``offline``,
  ``old_ip``, ``alert_offline``, ``subtype``, ``vendor``, ``mac``, ``max_ports``
- services: ``[(name, protocol, port, up)]``
- agent profile: ``(os, ram GB, base cpu %, agent version)`` or ``None``
"""

from dataclasses import dataclass, field

# Agent version the demos report; older ones show up in the update center
CURRENT_AGENT = "0.3.19"


@dataclass
class Scenario:
    name: str
    domain: str
    devices: list[tuple]
    links: list[tuple]  # (source, target, link type) or (source, target, link type, 'backup')
    subnets: list[tuple[str, str, str, int | None, str | None]]  # key, cidr, name, vlan, gateway
    extra_groups: list[tuple[str, str, int]]
    racks: list[tuple[str, int]]  # name, units
    rack_slots: dict[str, tuple[str, int, int]]  # device -> (rack, top unit, height)
    grid: dict[str, tuple[float, float]]  # device -> (column, row) for the React topology
    router: str
    router_mac: str
    router_interfaces: list[tuple[str, str, int | None]]  # ip, subnet key, vlan
    pending_router_ips: list[str]  # same MAC, waiting as merge suggestion
    interfaces: list[tuple[str, str, str, int | None, str]] = field(default_factory=list)  # device, ip, subnet, vlan, label
    unknown_hosts: list[tuple[str, str | None]] = field(default_factory=list)  # ip, vendor
    outages: dict[str, list[range]] = field(default_factory=dict)  # device -> 5-minute steps (of 288) it was down
    down_events: list[tuple[str, str, int]] = field(default_factory=list)  # device, message, minutes ago
    patches: dict[str, tuple[int, int]] = field(default_factory=dict)  # device -> (available, security)
    reboot_required: set[str] = field(default_factory=set)
    link_colors: dict[str, str] = field(default_factory=dict)
    # Rack equipment: (name, rack, kind, top unit, height, ports, port kind)
    rack_items: list[tuple] = field(default_factory=list)
    # Ports of devices: device name -> (count, kind)
    port_counts: dict[str, tuple] = field(default_factory=dict)
    # Cables: (owner, port number, owner, port number, cable type); owners are device or rack item names
    cables: list[tuple] = field(default_factory=list)
    # Optional explicit Orbit world coordinates (enables ui.orbit_layout="custom" when seeded)
    orbit_positions: dict[str, tuple[int, int]] | None = None


@dataclass
class DeviceSpec:
    """Parameter object specifying a device row before insertion."""

    name: str
    ip: str
    dtype: str
    group: str
    flags: dict = field(default_factory=dict)
    services: list | tuple = field(default_factory=list)
    profile: tuple | None = None

    def to_row(self) -> tuple:
        return (self.name, self.ip, self.dtype, self.group, dict(self.flags), list(self.services), self.profile)


# --------------------------------------------------------------------------------------------- home

def _home_devices() -> list[tuple]:
    """Device catalogue for the standardized multi-VLAN homelab demo network."""
    raw = [
        # Gateway & central distribution (VLAN 10: Management / Infra)
        ("UniFi Gateway", "192.168.10.1", "firewall", "Firewalls",
         {"subtype": "Cloud Gateway Max", "vendor": "Ubiquiti Inc.", "max_ports": 5, "mac": "f4:e2:c6:10:00:01"},
         [("SSH", "ssh", 22, True), ("UniFi OS", "https", 443, True)], None),
        ("Core-Switch", "192.168.10.2", "switch", "Netzwerk",
         {"subtype": "USW Pro Max 16 PoE", "vendor": "Ubiquiti Inc.", "max_ports": 18},
         [("SSH", "ssh", 22, True), ("Web UI", "https", 443, True)], None),

        # Core servers & storage placed symmetrically (VLAN 20: Server & Storage)
        # Note: Proxmox first and Unraid later in branch order keeps their backup links along the outer flanks.
        ("Proxmox", "192.168.20.10", "server", "Server",
         {"is_host": True, "subtype": "Proxmox VE 8.3", "vendor": "Dell Inc.", "max_ports": 4},
         [("Proxmox", "https", 8006, True), ("SSH", "ssh", 22, True)],
         ("Debian GNU/Linux 12 (bookworm) · Proxmox VE 8.3", 64, 34, CURRENT_AGENT)),

        # Room switches & access points (VLAN 10: Management / Infra, max 3 switches total)
        ("Switch Büro", "192.168.10.4", "switch", "Netzwerk",
         {"subtype": "USW Lite 8 PoE", "vendor": "Ubiquiti Inc.", "max_ports": 8},
         [("SSH", "ssh", 22, True), ("Web UI", "https", 443, True)], None),
        ("AP Garage", "192.168.10.10", "webui", "Netzwerk",
         {"is_ap": True, "subtype": "U6 Mesh", "vendor": "Ubiquiti Inc."},
         [("SSH", "ssh", 22, True)], None),
        ("Switch Wohnzimmer", "192.168.10.3", "switch", "Netzwerk",
         {"subtype": "USW Flex Mini 2.5G", "vendor": "Ubiquiti Inc.", "max_ports": 5},
         [("Web UI", "https", 443, True)], None),
        ("AP Büro", "192.168.10.12", "webui", "Netzwerk",
         {"is_ap": True, "subtype": "U6 Pro", "vendor": "Ubiquiti Inc."},
         [("SSH", "ssh", 22, True)], None),
        ("AP Wohnzimmer", "192.168.10.11", "webui", "Netzwerk",
         {"is_ap": True, "subtype": "U6 Pro", "vendor": "Ubiquiti Inc."},
         [("SSH", "ssh", 22, True)], None),

        # Second compute host & NAS/UPS (VLAN 20 / VLAN 10)
        ("Unraid", "192.168.20.20", "server", "Server",
         {"is_host": True, "subtype": "Unraid 7.0", "vendor": "ASRock Incorporation", "max_ports": 4},
         [("Web UI", "http", 80, True), ("SMB", "smb", 445, True), ("SSH", "ssh", 22, True)],
         ("Slackware 15.0 (Unraid 7.0)", 64, 46, CURRENT_AGENT)),
        ("Synology NAS", "192.168.20.30", "nas", "NAS / Storage",
         {"subtype": "DiskStation DS923+", "vendor": "Synology Inc.", "max_ports": 2},
         [("DSM", "https", 5001, True), ("SMB", "smb", 445, True), ("NFS", "nfs", 2049, True), ("SSH", "ssh", 22, True)],
         ("Synology DSM 7.2.2", 16, 22, "0.3.16")),
        ("USV Keller", "192.168.10.20", "webui", "Netzwerk",
         {"subtype": "Back-UPS Pro (NUT)", "vendor": "APC"},
         [("NUT", "nut", 3493, True), ("Web UI", "http", 80, True)], None),

        # Guests on Proxmox (VLAN 20: Server & Storage + Smart Home)
        ("Pi-hole DNS", "192.168.20.11", "server", "Server",
         {"virtual_type": "vm", "parent": "Proxmox", "subtype": "Pi-hole + Unbound", "vendor": "QEMU/KVM"},
         [("DNS", "dns", 53, True), ("Admin", "http", 80, True), ("SSH", "ssh", 22, True)],
         ("Debian GNU/Linux 12 (bookworm)", 4, 9, CURRENT_AGENT)),
        ("Home Assistant", "192.168.40.5", "webui", "Smart Home",
         {"virtual_type": "vm", "parent": "Proxmox", "subtype": "Home Assistant OS", "vendor": "QEMU/KVM"},
         [("Home Assistant", "http", 8123, True)], None),
        ("RustDesk Relay", "192.168.20.13", "server", "Server",
         {"virtual_type": "vm", "parent": "Proxmox", "subtype": "hbbs / hbbr", "vendor": "QEMU/KVM"},
         [("Relay", "https", 21117, True), ("SSH", "ssh", 22, True)],
         ("Debian GNU/Linux 12 (bookworm)", 4, 7, "0.3.16")),
        ("Docker VM", "192.168.20.14", "server", "Server",
         {"virtual_type": "vm", "parent": "Proxmox", "subtype": "Docker & Compose", "vendor": "QEMU/KVM"},
         [("Portainer", "https", 9443, True), ("SSH", "ssh", 22, True)],
         ("Ubuntu 24.04.1 LTS", 16, 41, CURRENT_AGENT)),

        # Containers on Unraid (VLAN 20: Server & Storage)
        ("GravityLAN", "192.168.20.21", "webui", "Web Interfaces",
         {"virtual_type": "docker", "parent": "Unraid", "subtype": "Network Radar"},
         [("GravityUI", "http", 8000, True)], None),
        ("Nextcloud", "192.168.20.22", "webui", "Web Interfaces",
         {"virtual_type": "docker", "parent": "Unraid", "subtype": "Nextcloud Hub"},
         [("Nextcloud", "https", 443, True)], None),
        ("Jellyfin", "192.168.20.23", "webui", "Web Interfaces",
         {"virtual_type": "docker", "parent": "Unraid", "subtype": "Media Server"},
         [("Jellyfin", "http", 8096, True)], None),
        ("Paperless-ngx", "192.168.20.24", "webui", "Web Interfaces",
         {"virtual_type": "docker", "parent": "Unraid", "subtype": "DMS"},
         [("Paperless", "http", 8000, True)], None),
        ("netboot.xyz", "192.168.20.25", "webui", "Web Interfaces",
         {"virtual_type": "docker", "parent": "Unraid", "subtype": "PXE Boot"},
         [("Web UI", "http", 3000, False)], None),

        # Clients & Workstations (VLAN 30: Home LAN)
        ("Workstation", "192.168.30.10", "server", "Clients",
         {"alert_offline": False, "subtype": "Linux / Gaming PC", "vendor": "ASRock Incorporation"},
         [("SSH", "ssh", 22, True), ("SMB", "smb", 445, True)],
         ("Fedora Linux 41 (Workstation)", 32, 27, CURRENT_AGENT)),
        ("Kyocera Drucker", "192.168.30.11", "webui", "Clients",
         {"subtype": "ECOSYS Laser", "vendor": "KYOCERA Document Solutions"},
         [("IPP", "ipp", 631, True), ("Web UI", "http", 80, True)], None),
        ("LG OLED TV", "192.168.30.20", "webui", "Clients",
         {"alert_offline": False, "subtype": "webOS TV", "vendor": "LG Electronics"},
         [("Web UI", "http", 3000, True)], None),
        ("MacBook Pro", "192.168.30.30", "unknown", "Clients",
         {"is_wlan": True, "alert_offline": False, "old_ip": "192.168.30.140", "subtype": "macOS", "vendor": "Apple, Inc."},
         [], None),
        ("Pixel 9 Pro", "192.168.30.31", "unknown", "Clients",
         {"is_wlan": True, "alert_offline": False, "subtype": "Android", "vendor": "Google, Inc."},
         [], None),

        # Smart Home & Sensors separated in VLAN 40 (IoT & Smart Home)
        ("Kamera Einfahrt", "192.168.40.15", "webui", "Smart Home",
         {"subtype": "PoE Bullet Cam", "vendor": "Hikvision"},
         [("RTSP", "rtsp", 554, True), ("Web UI", "http", 80, True)], None),
        ("Hue Bridge", "192.168.40.20", "webui", "Smart Home",
         {"subtype": "Zigbee Bridge", "vendor": "Signify (Philips Hue)"},
         [("Hue API", "https", 443, True)], None),
        ("Shelly Garagentor", "192.168.40.10", "webui", "Smart Home",
         {"is_wlan": True, "subtype": "Shelly Plus 1", "vendor": "Shelly (Allterco)"},
         [("Web UI", "http", 80, True)], None),
        ("Temp Garage", "192.168.40.11", "unknown", "Smart Home",
         {"is_wlan": True, "subtype": "Shelly H&T Gen3", "vendor": "Shelly (Allterco)"},
         [], None),
        ("Shelly Waschmaschine", "192.168.40.40", "webui", "Smart Home",
         {"is_wlan": True, "offline": True, "subtype": "Shelly Plus Plug S", "vendor": "Shelly (Allterco)"},
         [("Web UI", "http", 80, False)], None),
        ("Shelly Wohnzimmer", "192.168.40.21", "webui", "Smart Home",
         {"is_wlan": True, "subtype": "Shelly Dimmer 2", "vendor": "Shelly (Allterco)"},
         [("Web UI", "http", 80, True)], None),
        ("Temp Wohnzimmer", "192.168.40.22", "unknown", "Smart Home",
         {"is_wlan": True, "subtype": "Shelly H&T Gen3", "vendor": "Shelly (Allterco)"},
         [], None),
        ("Shelly Kaffeemaschine", "192.168.40.30", "webui", "Smart Home",
         {"is_wlan": True, "subtype": "Shelly Plus Plug S", "vendor": "Shelly (Allterco)"},
         [("Web UI", "http", 80, True)], None),
        ("Temp Küche", "192.168.40.31", "unknown", "Smart Home",
         {"is_wlan": True, "subtype": "Shelly H&T Gen3", "vendor": "Shelly (Allterco)"},
         [], None),

        # Guest Wi-Fi client in VLAN 50
        ("Gast Laptop", "192.168.50.10", "unknown", "Clients",
         {"is_wlan": True, "alert_offline": False, "subtype": "Guest Device", "vendor": "Dell Inc."},
         [], None),
    ]
    for i, d in enumerate(raw):
        d[4].setdefault("mac", f"02:48:4c:00:{(i >> 8) & 255:02x}:{(i + 10) & 255:02x}")
    return raw


def home() -> Scenario:
    devices = _home_devices()
    links = [
        # Gateway -> single central distribution switch (Core-Switch)
        ("UniFi Gateway", "Core-Switch", "10GbE"),

        # Core-Switch fanning out to servers, storage, APs, and 2 room switches
        ("Core-Switch", "Proxmox", "10GbE"),
        ("Core-Switch", "Unraid", "10GbE"),
        ("Core-Switch", "Synology NAS", "2.5GbE"),
        ("Core-Switch", "USV Keller", "1GbE"),
        ("Core-Switch", "Kamera Einfahrt", "1GbE"),
        ("Core-Switch", "Switch Büro", "2.5GbE"),
        ("Core-Switch", "Switch Wohnzimmer", "2.5GbE"),
        ("Core-Switch", "AP Garage", "2.5GbE"),

        # Redundant backup uplinks for main services (Proxmox & Unraid directly to Gateway, NAS to Switch Büro)
        ("UniFi Gateway", "Proxmox", "2.5GbE", "backup"),
        ("UniFi Gateway", "Unraid", "2.5GbE", "backup"),
        ("Switch Büro", "Switch Wohnzimmer", "1GbE", "backup"),

        # Office switch branch
        ("Switch Büro", "AP Büro", "2.5GbE"),
        ("Switch Büro", "Workstation", "2.5GbE"),
        ("Switch Büro", "Kyocera Drucker", "1GbE"),
        ("AP Büro", "MacBook Pro", "WLAN"),
        ("AP Büro", "Pixel 9 Pro", "WLAN"),

        # Living room & kitchen branch
        ("Switch Wohnzimmer", "AP Wohnzimmer", "2.5GbE"),
        ("Switch Wohnzimmer", "LG OLED TV", "1GbE"),
        ("Switch Wohnzimmer", "Hue Bridge", "1GbE"),
        ("AP Wohnzimmer", "Shelly Wohnzimmer", "WLAN"),
        ("AP Wohnzimmer", "Temp Wohnzimmer", "WLAN"),
        ("AP Wohnzimmer", "Shelly Kaffeemaschine", "WLAN"),
        ("AP Wohnzimmer", "Temp Küche", "WLAN"),
        ("AP Wohnzimmer", "Gast Laptop", "WLAN"),

        # Garage & basement AP branch
        ("AP Garage", "Shelly Garagentor", "WLAN"),
        ("AP Garage", "Temp Garage", "WLAN"),
        ("AP Garage", "Shelly Waschmaschine", "WLAN"),
    ]
    rack_slots = {
        "UniFi Gateway": ("Keller-Rack", 21, 1),
        "Core-Switch": ("Keller-Rack", 19, 1),
        "Proxmox": ("Keller-Rack", 16, 2),
        "Unraid": ("Keller-Rack", 13, 3),
        "Synology NAS": ("Keller-Rack", 9, 2),
        "USV Keller": ("Keller-Rack", 3, 2),
    }
    return Scenario(
        name="home",
        domain="homelab.lan",
        devices=devices,
        links=links,
        subnets=[
            ("mgmt", "192.168.10.0/24", "Management & Infra", 10, "192.168.10.1"),
            ("server", "192.168.20.0/24", "Server & Storage", 20, "192.168.20.1"),
            ("lan", "192.168.30.0/24", "Home LAN", 30, "192.168.30.1"),
            ("iot", "192.168.40.0/24", "Smart Home & IoT", 40, "192.168.40.1"),
            ("guest", "192.168.50.0/24", "Gäste-WLAN", 50, "192.168.50.1"),
        ],
        extra_groups=[("Netzwerk", "network", 1), ("Smart Home", "home", 5), ("Clients", "laptop", 6)],
        racks=[("Keller-Rack", 22)],
        rack_slots=rack_slots,
        grid=tree_grid(devices, links, root="UniFi Gateway"),
        router="UniFi Gateway",
        router_mac="f4:e2:c6:10:00:01",
        router_interfaces=[
            ("192.168.20.1", "server", 20),
            ("192.168.30.1", "lan", 30),
            ("192.168.40.1", "iot", 40),
        ],
        pending_router_ips=["192.168.50.1"],
        interfaces=[("Unraid", "192.168.40.220", "iot", 40, "IoT Docker VLAN")],
        unknown_hosts=[
            ("192.168.30.188", "Valve Corporation"),
            ("192.168.40.35", "Espressif Inc."),
            ("192.168.40.36", "Espressif Inc."),
            ("192.168.50.105", "Apple, Inc."),
        ],
        outages={"AP Garage": [range(190, 193)]},
        down_events=[("netboot.xyz", "Service Web UI (3000) is down", 18)],
        patches={"Synology NAS": (4, 1), "RustDesk Relay": (9, 2), "Workstation": (3, 0)},
        reboot_required={"RustDesk Relay"},
        link_colors={"10GbE": "#dfe6ee", "2.5GbE": "#3db8f5", "1GbE": "#a6e35b", "WLAN": "#2ec4a6"},
        rack_items=[
            ("Patchfeld Hausverteilung", "Keller-Rack", "patch_copper", 22, 1, 24, "RJ45"),
            ("Kabelführung", "Keller-Rack", "cable_management", 20, 1, 0, "RJ45"),
            ("Fachboden (Hue & Zubehör)", "Keller-Rack", "blank", 18, 1, 0, "RJ45"),
            ("Steckdosenleiste 19\"", "Keller-Rack", "power_strip", 6, 1, 8, "Power"),
        ],
        port_counts={
            "UniFi Gateway": (5, "RJ45"),
            "Core-Switch": (16, "RJ45"),
            "Proxmox": (4, "RJ45"),
            "Unraid": (4, "RJ45"),
            "Synology NAS": (2, "RJ45"),
            "USV Keller": (4, "Power"),
        },
        cables=[
            ("UniFi Gateway", 1, "Core-Switch", 1, "DAC / Modul"),
            ("Patchfeld Hausverteilung", 1, "Core-Switch", 2, "Cat6"),
            ("Patchfeld Hausverteilung", 2, "Core-Switch", 3, "Cat6"),
            ("Patchfeld Hausverteilung", 3, "Core-Switch", 4, "Cat6"),
            ("Core-Switch", 15, "Proxmox", 1, "DAC / Modul"),
            ("Core-Switch", 16, "Unraid", 1, "DAC / Modul"),
            ("Core-Switch", 8, "Synology NAS", 1, "Cat6"),
            ("USV Keller", 1, "Steckdosenleiste 19\"", 1, "Stromkabel C13"),
        ],
        orbit_positions={
            # Center distribution & gateway
            "Core-Switch": (0, 0),
            "UniFi Gateway": (0, -185),
            "Synology NAS": (-155, -5),
            "USV Keller": (155, -5),
            "Kamera Einfahrt": (-105, 130),

            # North-West: Proxmox + VMs
            "Proxmox": (-350, -205),
            "RustDesk Relay": (-350, -320),
            "Pi-hole DNS": (-465, -255),
            "Docker VM": (-470, -155),
            "Home Assistant": (-355, -90),

            # North-East: Unraid + Containers
            "Unraid": (350, -205),
            "GravityLAN": (340, -320),
            "Nextcloud": (460, -265),
            "Jellyfin": (475, -165),
            "Paperless-ngx": (425, -80),
            "netboot.xyz": (290, -85),

            # South-West: Office switch & AP
            "Switch Büro": (-295, 140),
            "Workstation": (-330, 30),
            "Kyocera Drucker": (-225, 245),
            "AP Büro": (-490, 195),
            "MacBook Pro": (-585, 120),
            "Pixel 9 Pro": (-570, 290),

            # South-East: Living room switch & AP + Kitchen Smart Home
            "Switch Wohnzimmer": (295, 140),
            "LG OLED TV": (330, 30),
            "Hue Bridge": (225, 245),
            "AP Wohnzimmer": (505, 190),
            "Gast Laptop": (560, 75),
            "Shelly Wohnzimmer": (620, 155),
            "Temp Wohnzimmer": (615, 250),
            "Shelly Kaffeemaschine": (520, 320),
            "Temp Küche": (405, 310),

            # South: Garage & Basement AP + Shellies
            "AP Garage": (0, 245),
            "Shelly Garagentor": (-120, 345),
            "Temp Garage": (0, 380),
            "Shelly Waschmaschine": (125, 345),
        },
    )


# ------------------------------------------------------------------------------------------ company

_DEBIAN = "Debian GNU/Linux 12 (bookworm)"
_UBUNTU = "Ubuntu 24.04.1 LTS"
_PVE = "Debian GNU/Linux 12 (bookworm) · Proxmox VE 8.2"
_WEB = [("Web UI", "https", 443, True)]
_SSH = ("SSH", "ssh", 22, True)

_FLOORS = {
    "EG": ("Access EG", ["AP EG Empfang", "AP EG Besprechung"]),
    "OG1": ("Access OG1", ["AP OG1 Ost", "AP OG1 West"]),
    "OG2": ("Access OG2", ["AP OG2 Ost", "AP OG2 West"]),
    "Lager": ("Access Lager", ["AP Lager Halle", "AP Lager Außen"]),
    "Werkstatt": ("Access Werkstatt", ["AP Werkstatt"]),
}


def _mac(n: int) -> str:
    return f"02:47:4c:{(n >> 16) & 255:02x}:{(n >> 8) & 255:02x}:{n & 255:02x}"


def _vm(parent: str, **extra) -> dict:
    return {"virtual_type": "vm", "parent": parent, **extra}


def _ct(parent: str, **extra) -> dict:
    return {"virtual_type": "docker", "parent": parent, **extra}


class _CompanyBuilder:
    """Builder that structures the generation of the company demo scenario."""

    def __init__(self) -> None:
        self.devices: list[tuple] = []
        self.links: list[tuple] = []
        self.interfaces: list[tuple[str, str, str, int | None, str]] = []

    def add(self, spec: DeviceSpec) -> None:
        self.devices.append(spec.to_row())

    def link(self, a: str, b: str, kind: str, role: str = "primary") -> None:
        self.links.append((a, b, kind) if role == "primary" else (a, b, kind, role))

    def build_core(self) -> None:
        """Core network: firewall, core, aggregation and access switches, APs, UPS (VLAN 10)."""
        self.add(DeviceSpec("fw-01", "10.20.10.1", "firewall", "Firewalls",
                            flags={"subtype": "nftables / keepalived", "vendor": "Supermicro", "max_ports": 8},
                            services=[_SSH, ("Web UI", "https", 443, True)], profile=(_DEBIAN, 16, 14, CURRENT_AGENT)))
        for name, ip in (("Core-Switch 01", "10.20.10.2"), ("Core-Switch 02", "10.20.10.3")):
            self.add(DeviceSpec(name, ip, "switch", "Netzwerk",
                                flags={"subtype": "Core (Stack)", "vendor": "Juniper", "max_ports": 48},
                                services=[_SSH, *_WEB]))
        self.link("fw-01", "Core-Switch 01", "Fiber")
        self.link("Core-Switch 01", "Core-Switch 02", "Fiber")

        aggregation = {
            "Agg Serverraum": ("10.20.10.5", "Core-Switch 01"),
            "Agg Verwaltung": ("10.20.10.6", "Core-Switch 02"),
            "Agg Lager": ("10.20.10.7", "Core-Switch 02"),
        }
        for name, (ip, core) in aggregation.items():
            self.add(DeviceSpec(name, ip, "switch", "Netzwerk",
                                flags={"subtype": "Aggregation", "vendor": "Juniper", "max_ports": 24},
                                services=[_SSH, *_WEB]))
            self.link(core, name, "Fiber")

        access = {
            "ToR Rack A": ("10.20.10.10", "Agg Serverraum", "10GbE"),
            "ToR Rack B": ("10.20.10.11", "Agg Serverraum", "10GbE"),
            "Access EG": ("10.20.10.20", "Agg Verwaltung", "10GbE"),
            "Access OG1": ("10.20.10.21", "Agg Verwaltung", "10GbE"),
            "Access OG2": ("10.20.10.22", "Agg Verwaltung", "10GbE"),
            "Access Lager": ("10.20.10.23", "Agg Lager", "Fiber"),
            "Access Werkstatt": ("10.20.10.24", "Agg Lager", "10GbE"),
        }
        for name, (ip, uplink, kind) in access.items():
            tor = name.startswith("ToR")
            self.add(DeviceSpec(
                name, ip, "switch", "Netzwerk",
                flags={"subtype": "Top of Rack" if tor else "Access PoE+",
                       "vendor": "Juniper" if tor else "Aruba", "max_ports": 48,
                       # Rack A's top-of-rack switch is down: nodes/TrueNAS fail over to rack B, UPS is cut off
                       "offline": name == "ToR Rack A"},
                services=[_SSH, *_WEB],
            ))
            self.link(uplink, name, kind)

        aps = {
            "AP EG Empfang": ("10.20.10.30", "Access EG"), "AP EG Besprechung": ("10.20.10.31", "Access EG"),
            "AP OG1 Ost": ("10.20.10.32", "Access OG1"), "AP OG1 West": ("10.20.10.33", "Access OG1"),
            "AP OG2 Ost": ("10.20.10.34", "Access OG2"), "AP OG2 West": ("10.20.10.35", "Access OG2"),
            "AP Lager Halle": ("10.20.10.36", "Access Lager"), "AP Lager Außen": ("10.20.10.37", "Access Lager"),
            "AP Werkstatt": ("10.20.10.38", "Access Werkstatt"),
        }
        for name, (ip, switch) in aps.items():
            self.add(DeviceSpec(name, ip, "webui", "Netzwerk",
                                flags={"is_ap": True, "subtype": "Access Point Wi-Fi 6E", "vendor": "Aruba"},
                                services=_WEB))
            self.link(switch, name, "2.5GbE")

        self.add(DeviceSpec("USV Serverraum", "10.20.10.50", "webui", "Netzwerk",
                            flags={"subtype": "USV (NUT)", "vendor": "APC"},
                            services=[("NUT", "nut", 3493, True), ("Web UI", "http", 80, True)]))
        self.link("ToR Rack A", "USV Serverraum", "1GbE")

    def build_proxmox(self) -> None:
        """Proxmox cluster, storage, and all guest VMs / containers."""
        self._build_pve_nodes()
        self._build_storage()
        self._build_vms()
        self._build_cluster_services()

    def _build_pve_nodes(self) -> None:
        """Four Proxmox nodes with cluster and backup interfaces, and the backup server."""
        nodes = {"pve-01": ("ToR Rack A", 41), "pve-02": ("ToR Rack A", 47), "pve-03": ("ToR Rack B", 55), "pve-04": ("ToR Rack B", 38)}
        for i, (name, (tor, cpu)) in enumerate(nodes.items(), start=1):
            ceph = [("Ceph Dashboard", "https", 8443, True)] if i == 1 else []
            self.add(DeviceSpec(
                name, f"10.20.20.1{i}", "server", "Server",
                flags={"is_host": True, "subtype": "Proxmox VE", "vendor": "Supermicro", "max_ports": 6},
                services=[("Proxmox", "https", 8006, True), _SSH, *ceph],
                profile=(_PVE, 256, cpu, CURRENT_AGENT),
            ))
            self.link(tor, name, "10GbE")
            self.interfaces.append((name, f"10.20.30.1{i}", "cluster", 30, "Corosync / Ceph"))
            self.interfaces.append((name, f"10.20.40.1{i}", "backup", 40, "Backup"))

        self.add(DeviceSpec("pbs-01", "10.20.40.20", "server", "Server",
                            flags={"subtype": "Proxmox Backup Server", "vendor": "Supermicro"},
                            services=[("Backup Server", "https", 8007, True), _SSH],
                            profile=(_DEBIAN, 64, 22, CURRENT_AGENT)))
        self.link("ToR Rack B", "pbs-01", "10GbE")
        self.interfaces.append(("pbs-01", "10.20.20.20", "server", 20, "Management"))

    def _build_storage(self) -> None:
        self.add(DeviceSpec("TrueNAS", "10.20.20.30", "nas", "NAS / Storage",
                            flags={"subtype": "TrueNAS SCALE", "vendor": "iXsystems"},
                            services=[("Web UI", "https", 443, True), ("SMB", "smb", 445, True), ("NFS", "nfs", 2049, True), _SSH],
                            profile=("TrueNAS SCALE 24.10 (Debian 12)", 128, 31, CURRENT_AGENT)))
        self.link("ToR Rack A", "TrueNAS", "10GbE")
        self.interfaces.append(("TrueNAS", "10.20.40.30", "backup", 40, "Replikation"))

        self.add(DeviceSpec("Archiv-NAS", "10.20.40.31", "nas", "NAS / Storage",
                            flags={"subtype": "Synology RS1221+", "vendor": "Synology"},
                            services=[("DSM", "https", 5001, True), ("Hyper Backup", "https", 6281, True)],
                            profile=("Synology DSM 7.2.2 (Linux 4.4)", 32, 17, "0.3.9")))
        self.link("ToR Rack B", "Archiv-NAS", "10GbE")

    def _build_vms(self) -> None:
        """Guests on the nodes: the first VMs."""
        self.add(DeviceSpec("dc-01", "10.20.20.101", "server", "Server", flags=_vm("pve-01", subtype="Samba AD DC"),
                            services=[("LDAP", "ldap", 389, True), ("Kerberos", "kerberos", 88, True), _SSH],
                            profile=(_UBUNTU, 8, 12, CURRENT_AGENT)))
        self.add(DeviceSpec("dns-01", "10.20.20.102", "server", "Server", flags=_vm("pve-01", subtype="Bind9"),
                            services=[("DNS", "dns", 53, True), _SSH], profile=(_DEBIAN, 2, 6, CURRENT_AGENT)))
        self.add(DeviceSpec("gitlab", "10.20.20.103", "webui", "Web Interfaces", flags=_vm("pve-01", subtype="GitLab CE"),
                            services=[("GitLab", "https", 443, True), _SSH], profile=(_UBUNTU, 16, 46, CURRENT_AGENT)))
        self.add(DeviceSpec("mail-gw", "10.20.90.10", "webui", "DMZ", flags=_vm("pve-01", subtype="Mailcow"),
                            services=[("SMTP", "smtp", 25, True), ("Webmail", "https", 443, True)]))
        self.add(DeviceSpec("nextcloud", "10.20.20.111", "webui", "Web Interfaces", flags=_vm("pve-02", subtype="Nextcloud Hub"),
                            services=[("Nextcloud", "https", 443, True), _SSH], profile=(_DEBIAN, 16, 28, CURRENT_AGENT)))
        self.add(DeviceSpec("postgres-01", "10.20.20.112", "server", "Server", flags=_vm("pve-02", subtype="PostgreSQL 16"),
                            services=[("PostgreSQL", "postgres", 5432, True), _SSH], profile=(_DEBIAN, 32, 37, CURRENT_AGENT)))
        self.add(DeviceSpec("erp", "10.20.20.113", "webui", "Web Interfaces", flags=_vm("pve-02", subtype="Odoo 17"),
                            services=[("Odoo", "http", 8069, False), _SSH]))
        self.add(DeviceSpec("web-01", "10.20.90.12", "webui", "DMZ", flags=_vm("pve-02", subtype="Nginx"),
                            services=[("HTTPS", "https", 443, True)]))
        self.add(DeviceSpec("docker-01", "10.20.20.120", "server", "Server", flags=_vm("pve-03", subtype="Docker Host"),
                            services=[("Portainer", "https", 9443, True), _SSH], profile=(_DEBIAN, 32, 63, CURRENT_AGENT)))
        self.add(DeviceSpec("monitoring", "10.20.20.121", "webui", "Web Interfaces", flags=_vm("pve-03", subtype="Zabbix 7"),
                            services=[("Zabbix", "https", 443, True), _SSH], profile=(_UBUNTU, 8, 33, CURRENT_AGENT)))

    def _build_cluster_services(self) -> None:
        """k3s, the bastion, IoT guests, and the containers on pve-04 and docker-01."""
        for i, role in enumerate(("master", "worker-1", "worker-2"), start=1):
            self.add(DeviceSpec(f"k3s-{role}", f"10.20.20.13{i}", "server", "Server", flags=_vm("pve-03", subtype="k3s"),
                                services=[("Kubernetes API", "https", 6443, True), _SSH],
                                profile=(_DEBIAN, 16, 44 + 6 * i, CURRENT_AGENT)))
        self.add(DeviceSpec("jumphost", "10.20.20.143", "server", "Server", flags=_vm("pve-04", subtype="Bastion"),
                            services=[_SSH], profile=(_DEBIAN, 2, 4, CURRENT_AGENT)))
        self.add(DeviceSpec("iot-gw", "10.20.60.10", "webui", "IoT", flags=_vm("pve-04", subtype="Home Assistant OS"),
                            services=[("Home Assistant", "http", 8123, True)]))
        self.add(DeviceSpec("frigate", "10.20.60.12", "webui", "IoT", flags=_vm("pve-04", subtype="Frigate NVR"),
                            services=[("Frigate", "http", 5000, True)]))
        self.add(DeviceSpec("mqtt", "10.20.60.11", "webui", "IoT", flags=_ct("pve-04", subtype="Mosquitto (LXC)"),
                            services=[("MQTT", "mqtt", 1883, True)]))
        self.add(DeviceSpec("netbox", "10.20.20.141", "webui", "Web Interfaces", flags=_ct("pve-04", subtype="NetBox (LXC)"),
                            services=[("NetBox", "https", 443, True)]))
        for name, ip, svc, port, up in (("grafana", "10.20.20.122", "Grafana", 3000, True),
                                        ("uptime-kuma", "10.20.20.123", "Uptime Kuma", 3001, True),
                                        ("vaultwarden", "10.20.20.142", "Vaultwarden", 443, True),
                                        ("wiki", "10.20.20.114", "BookStack", 6875, True)):
            self.add(DeviceSpec(name, ip, "webui", "Web Interfaces", flags=_ct("docker-01"),
                                services=[(svc, "https" if port == 443 else "http", port, up)]))
        self.add(DeviceSpec("traefik", "10.20.90.11", "webui", "DMZ", flags=_ct("docker-01", subtype="Reverse Proxy"),
                            services=[("Dashboard", "http", 8080, True), ("HTTPS", "https", 443, True)]))

    def build_offices(self) -> None:
        """Wired workstations, printers, and mobile devices across floors."""
        self._build_desks()
        self._build_printers()
        self._build_office_wireless()

    def _build_desks(self) -> None:
        """Wired workstations per department; the first three developer machines run the agent."""
        desks = [("empfang", "EG", 1), ("gf", "OG2", 1), ("buchhaltung", "OG1", 3), ("vertrieb", "OG1", 4),
                 ("entwicklung", "OG2", 6), ("lager", "Lager", 2), ("werkstatt", "Werkstatt", 2)]
        seats = [(dept, floor, n) for dept, floor, count in desks for n in range(1, count + 1)]
        for host, (dept, floor, n) in enumerate(seats, start=21):
            name = f"ws-{dept}-{n:02d}"
            agent = (("Fedora Linux 40 (Workstation)", 32, 24 + 7 * n, CURRENT_AGENT) if dept == "entwicklung" and n <= 3 else None)
            self.add(DeviceSpec(name, f"10.20.50.{host}", "unknown", "Clients",
                                flags={"subtype": "Linux Workstation", "vendor": "Lenovo"},
                                services=[_SSH] if agent else [], profile=agent))
            self.link(_FLOORS[floor][0], name, "1GbE")

    def _build_printers(self) -> None:
        printers = [("Drucker EG", "EG", "Brother"), ("Drucker OG1", "OG1", "Kyocera"), ("Farbdrucker OG2", "OG2", "HP"),
                    ("Plotter Werkstatt", "Werkstatt", "Canon"), ("Etikettendrucker Lager", "Lager", "Zebra")]
        for i, (name, floor, vendor) in enumerate(printers):
            self.add(DeviceSpec(name, f"10.20.50.{200 + i}", "webui", "Drucker",
                                flags={"subtype": "Drucker", "vendor": vendor, "offline": name == "Plotter Werkstatt"},
                                services=[("IPP", "ipp", 631, True), ("Web UI", "http", 80, True)]))
            self.link(_FLOORS[floor][0], name, "1GbE")

    def _build_office_wireless(self) -> None:
        """Notebooks, phones, scanners and a tablet on the floors' access points."""
        wireless = ([(f"nb-vertrieb-{n:02d}", "OG1", "Linux Notebook", "Dell") for n in range(1, 6)]
                    + [(f"nb-entwicklung-{n:02d}", "OG2", "Linux Notebook", "Framework") for n in range(1, 5)]
                    + [(f"Diensthandy {n:02d}", floor, "Android", "Google") for n, floor in enumerate(["EG", "OG1", "OG1", "OG2", "OG2", "Lager", "Werkstatt"], start=1)]
                    + [(f"Scanner Lager {n}", "Lager", "Handscanner (Android)", "Zebra") for n in range(1, 4)]
                    + [("Tablet Werkstatt", "Werkstatt", "Android", "Samsung"), ("Konferenz-Display", "EG", "Linux Kiosk", "Raspberry Pi")])
        for i, (name, floor, subtype, vendor) in enumerate(wireless):
            offline = name in ("Diensthandy 06", "nb-vertrieb-05")
            flags = {"is_wlan": True, "subtype": subtype, "vendor": vendor, "offline": offline}
            if name == "nb-entwicklung-02":
                flags["old_ip"] = "10.20.50.188"
            self.add(DeviceSpec(name, f"10.20.50.{100 + i}", "unknown", "Clients", flags=flags))
            ap_list = _FLOORS[floor][1]
            self.link(ap_list[i % len(ap_list)], name, "WLAN")

    def build_iot(self) -> None:
        """IoT devices: Shellys, PoE cameras, access control, and weather station."""
        shellys = [("Licht Empfang", "EG", "Shelly Plus 1PM"), ("Licht Besprechung", "EG", "Shelly Plus 2PM"), ("Rollo Besprechung", "EG", "Shelly Plus 2PM"),
                   ("Kaffeemaschine", "EG", "Shelly Plug S"), ("Licht Büro Ost", "OG1", "Shelly Plus 1PM"), ("Licht Büro West", "OG1", "Shelly Plus 1PM"),
                   ("Heizung OG1", "OG1", "Shelly TRV"), ("Drucker-Steckdose OG1", "OG1", "Shelly Plug S"), ("Licht Entwicklung", "OG2", "Shelly Plus 1PM"),
                   ("Rollo GF", "OG2", "Shelly Plus 2PM"), ("Klima GF", "OG2", "Shelly Plus 1"), ("Temperatur Serverraum", "EG", "Shelly H&T"),
                   ("Hallenlicht 1", "Lager", "Shelly Pro 4PM"), ("Hallenlicht 2", "Lager", "Shelly Pro 4PM"), ("Rolltor Lager", "Lager", "Shelly Plus 1"),
                   ("Außenlicht Hof", "Lager", "Shelly Plus 1PM"), ("Kompressor", "Werkstatt", "Shelly Pro 1PM"), ("Absaugung", "Werkstatt", "Shelly Pro 2PM"),
                   ("Lüftung Werkstatt", "Werkstatt", "Shelly Plus 1"), ("Ladestation E-Auto", "Lager", "Shelly Pro 3EM"), ("Tür-Sensor Lager", "Lager", "Shelly Door/Window 2"),
                   ("Wassermelder Serverraum", "EG", "Shelly Flood")]
        for i, (where, floor, model) in enumerate(shellys):
            name = f"Shelly {where}"
            wired = model.startswith("Shelly Pro")
            flags = {"subtype": model, "vendor": "Shelly (Allterco)", "is_wlan": not wired, "offline": where in ("Rolltor Lager", "Wassermelder Serverraum")}
            if where == "Kaffeemaschine":
                flags["old_ip"] = "10.20.60.199"
            self.add(DeviceSpec(name, f"10.20.60.{50 + i}", "webui", "IoT", flags=flags, services=[("Web UI", "http", 80, not flags["offline"])]))
            if wired:
                self.link(_FLOORS[floor][0], name, "1GbE")
            else:
                ap_list = _FLOORS[floor][1]
                self.link(ap_list[i % len(ap_list)], name, "WLAN")

        cameras = [("Kamera Eingang", "EG"), ("Kamera Parkplatz", "Lager"), ("Kamera Lager Tor", "Lager"), ("Kamera Halle", "Lager"), ("Kamera Werkstatt", "Werkstatt")]
        for i, (name, floor) in enumerate(cameras):
            self.add(DeviceSpec(name, f"10.20.60.{20 + i}", "webui", "IoT",
                                flags={"subtype": "IP-Kamera (PoE)", "vendor": "Reolink", "offline": name == "Kamera Parkplatz"},
                                services=[("RTSP", "rtsp", 554, True), ("Web UI", "http", 80, True)]))
            self.link(_FLOORS[floor][0], name, "1GbE")
        self.add(DeviceSpec("Zutrittskontrolle", "10.20.60.30", "webui", "IoT", flags={"subtype": "Türcontroller", "vendor": "Siemens"}, services=_WEB))
        self.link("Access EG", "Zutrittskontrolle", "1GbE")
        self.add(DeviceSpec("Wetterstation Dach", "10.20.60.31", "webui", "IoT", flags={"subtype": "Wetterstation", "vendor": "Ecowitt", "is_wlan": True}, services=[("Web UI", "http", 80, True)]))
        self.link("AP Lager Außen", "Wetterstation Dach", "WLAN")

    def build_redundancy(self) -> None:
        """Standby paths taking over on primary failure (Agg Lager stays deliberate single point of failure)."""
        self.link("fw-01", "Core-Switch 02", "Fiber", "backup")
        self.link("Core-Switch 01", "Agg Verwaltung", "Fiber", "backup")
        self.link("Core-Switch 02", "Agg Serverraum", "Fiber", "backup")
        for node, tor in (("pve-01", "ToR Rack B"), ("pve-02", "ToR Rack B"), ("pve-03", "ToR Rack A"), ("pve-04", "ToR Rack A")):
            self.link(tor, node, "10GbE", "backup")
        self.link("ToR Rack B", "TrueNAS", "10GbE", "backup")

    def build_guests(self) -> None:
        """Guest Wi-Fi devices (VLAN 70)."""
        guests = [("Gast iPhone", "AP EG Besprechung"), ("Gast Laptop 1", "AP EG Besprechung"), ("Gast Laptop 2", "AP EG Besprechung"),
                  ("Gast Android", "AP EG Empfang"), ("Gast iPad", "AP EG Empfang"), ("Lieferant Scanner", "AP Lager Halle")]
        for i, (name, ap) in enumerate(guests):
            self.add(DeviceSpec(name, f"10.20.70.{100 + i}", "unknown", "Gäste", flags={"is_wlan": True, "subtype": "Gastgerät", "offline": name == "Gast Laptop 2"}))
            self.link(ap, name, "WLAN")

    def finish(self) -> Scenario:
        """Assign MAC addresses and assemble the completed Scenario."""
        for i, d in enumerate(self.devices):
            d[4].setdefault("mac", _mac(i + 1))

        rack_slots = {
            # Server room, rack A: edge, core and the first two nodes plus storage
            "fw-01": ("Serverraum Rack A", 42, 1), "Core-Switch 01": ("Serverraum Rack A", 40, 1), "Core-Switch 02": ("Serverraum Rack A", 39, 1),
            "Agg Serverraum": ("Serverraum Rack A", 38, 1), "ToR Rack A": ("Serverraum Rack A", 36, 1),
            "pve-01": ("Serverraum Rack A", 32, 2), "pve-02": ("Serverraum Rack A", 29, 2), "TrueNAS": ("Serverraum Rack A", 24, 4),
            "USV Serverraum": ("Serverraum Rack A", 4, 3),
            # Rack B: second ToR, nodes 3 and 4, backup
            "ToR Rack B": ("Serverraum Rack B", 42, 1), "pve-03": ("Serverraum Rack B", 36, 2), "pve-04": ("Serverraum Rack B", 33, 2),
            "pbs-01": ("Serverraum Rack B", 28, 2), "Archiv-NAS": ("Serverraum Rack B", 24, 2),
            # Floor distribution and warehouse
            "Agg Verwaltung": ("Netzwerkschrank Verwaltung", 24, 1), "Access EG": ("Netzwerkschrank Verwaltung", 22, 1),
            "Access OG1": ("Netzwerkschrank Verwaltung", 21, 1), "Access OG2": ("Netzwerkschrank Verwaltung", 20, 1),
            "Agg Lager": ("Verteiler Lager", 12, 1), "Access Lager": ("Verteiler Lager", 10, 1), "Access Werkstatt": ("Verteiler Lager", 9, 1),
        }

        vlans = [("mgmt", 10, "Management"), ("server", 20, "Server"), ("cluster", 30, "Cluster (Corosync/Ceph)"), ("backup", 40, "Backup"),
                 ("clients", 50, "Clients"), ("iot", 60, "IoT"), ("guest", 70, "Gast-WLAN"), ("dmz", 90, "DMZ")]
        routed = {"server", "backup", "clients", "iot", "dmz"}

        return Scenario(
            name="company",
            domain="musterfirma.lan",
            devices=self.devices,
            links=self.links,
            subnets=[(key, f"10.20.{vlan}.0/24", label, vlan, f"10.20.{vlan}.1" if key != "cluster" else None) for key, vlan, label in vlans],
            extra_groups=[("Netzwerk", "network", 1), ("DMZ", "shield", 4), ("Drucker", "printer", 5), ("IoT", "home", 6),
                          ("Clients", "laptop", 7), ("Gäste", "users", 8)],
            racks=[("Serverraum Rack A", 42), ("Serverraum Rack B", 42), ("Netzwerkschrank Verwaltung", 24), ("Verteiler Lager", 12)],
            rack_slots=rack_slots,
            grid=tree_grid(self.devices, self.links, root="fw-01"),
            router="fw-01",
            router_mac="02:47:4c:00:00:01",
            router_interfaces=[(f"10.20.{vlan}.1", key, vlan) for key, vlan, _ in vlans if key in routed],
            pending_router_ips=["10.20.70.1"],
            interfaces=self.interfaces,
            unknown_hosts=[("10.20.60.240", "Espressif Inc."), ("10.20.60.241", "Espressif Inc."), ("10.20.60.242", "Tuya Smart"),
                           ("10.20.50.230", None), ("10.20.70.150", "Apple, Inc."), ("10.20.70.151", None)],
            outages={"AP Lager Außen": [range(150, 152), range(205, 208), range(270, 271)], "Access Werkstatt": [range(96, 98)]},
            down_events=[("erp", "Service Odoo (8069) is down", 12)],
            patches={"pve-02": (12, 3), "Archiv-NAS": (5, 1), "ws-entwicklung-02": (23, 6), "gitlab": (4, 0), "pbs-01": (2, 0)},
            reboot_required={"pve-03", "ws-entwicklung-02"},
            link_colors={"Fiber": "#f5a524", "10GbE": "#dfe6ee", "2.5GbE": "#3db8f5", "1GbE": "#a6e35b", "WLAN": "#2ec4a6"},
            rack_items=[
                ("USV Netzwerkschrank", "Netzwerkschrank Verwaltung", "ups", 18, 2, 4, "Power"),
                ("Patchfeld Kupfer EG", "Netzwerkschrank Verwaltung", "patch_copper", 23, 1, 24, "RJ45"),
                ("Steckdosenleiste", "Netzwerkschrank Verwaltung", "power_strip", 16, 1, 8, "Power"),
                ("Blende", "Netzwerkschrank Verwaltung", "blank", 19, 1, 0, "RJ45"),
                ("Kabelführung", "Serverraum Rack A", "cable_management", 35, 1, 0, "RJ45"),
                ("Patchfeld Glasfaser", "Serverraum Rack B", "patch_fiber", 41, 1, 12, "LC"),
                ("Switch Lager (unmanaged)", "Verteiler Lager", "switch_unmanaged", 11, 1, 8, "RJ45"),
            ],
            port_counts={"ToR Rack A": (48, "RJ45"), "ToR Rack B": (48, "RJ45"), "Access EG": (48, "RJ45"), "Access OG1": (48, "RJ45"),
                         "pve-01": (4, "RJ45"), "pve-02": (4, "RJ45"), "pve-03": (4, "RJ45"), "pve-04": (4, "RJ45")},
            cables=[
                ("ToR Rack A", 1, "pve-01", 1, "DAC / Modul"),
                ("ToR Rack A", 2, "pve-02", 1, "DAC / Modul"),
                ("ToR Rack B", 3, "pve-03", 1, "DAC / Modul"),
                ("USV Netzwerkschrank", 1, "Steckdosenleiste", 1, "Stromkabel C13"),
                ("Patchfeld Kupfer EG", 1, "Access EG", 2, "Cat6"),
                ("Patchfeld Kupfer EG", 2, "Access OG1", 1, "Cat6"),
            ],
        )


def company() -> Scenario:
    builder = _CompanyBuilder()
    builder.build_core()
    builder.build_proxmox()
    builder.build_offices()
    builder.build_iot()
    builder.build_redundancy()
    builder.build_guests()
    return builder.finish()


def _build_tree_children(devices: list[tuple], links: list[tuple], root: str) -> dict[str, list[str]]:
    """Build directed child mapping from primary links and device parent links, starting at root."""
    adjacency: dict[str, list[str]] = {}
    for a, b, *_rest in (l for l in links if len(l) < 4):
        adjacency.setdefault(a, []).append(b)
        adjacency.setdefault(b, []).append(a)
    for d in devices:
        parent = d[4].get("parent")
        if parent:
            adjacency.setdefault(parent, []).append(d[0])

    children: dict[str, list[str]] = {}
    seen = {root}
    queue = [root]
    while queue:
        node = queue.pop(0)
        for nxt in adjacency.get(node, []):
            if nxt not in seen:
                seen.add(nxt)
                children.setdefault(node, []).append(nxt)
                queue.append(nxt)
    return children


def tree_grid(devices: list[tuple], links: list[tuple], root: str) -> dict[str, tuple[float, float]]:
    """(column, row) per device for the React topology: a tidy tree from `root` over primary links, then guests under their host."""
    children = _build_tree_children(devices, links, root)
    grid: dict[str, tuple[float, float]] = {}
    next_col = [0.0]

    def place(node: str, depth: int) -> float:
        kids = children.get(node, [])
        if not kids:
            col = next_col[0]
            next_col[0] += 1
        else:
            cols = [place(k, depth + 1) for k in kids]
            col = (cols[0] + cols[-1]) / 2
        grid[node] = (col, depth)
        return col

    place(root, 0)
    for d in devices:  # nothing should be unreachable; if it is, it lands on the top row
        if d[0] not in grid:
            grid[d[0]] = (next_col[0], 0)
            next_col[0] += 1
    return grid


SCENARIOS = {"home": home, "company": company}
