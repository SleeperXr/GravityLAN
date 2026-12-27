<div align="center">

<img src="./assets/logo.png" alt="GravityLAN logo" width="120">

# GravityLAN

**Your homelab, mapped and maintained.**<br>
Self-hosted network radar, device inventory, interactive orbit topology, and rack planner — with an optional Linux agent and in-browser SSH terminal.

**English** · **[Deutsch](README.de.md)**

[![Release](https://img.shields.io/badge/release-v0.8.1-3DB8F5?style=flat-square&labelColor=151A21)](https://github.com/SleeperXr/GravityLAN/releases)
[![Agent](https://img.shields.io/badge/agent-v0.3.19-3DB8F5?style=flat-square&labelColor=151A21)](docs/linux-agent.md)
[![CI](https://img.shields.io/github/actions/workflow/status/SleeperXr/GravityLAN/ci.yml?branch=main&style=flat-square&labelColor=151A21&label=CI)](https://github.com/SleeperXr/GravityLAN/actions/workflows/ci.yml)
[![Docker Pulls](https://img.shields.io/docker/pulls/sleeperxr/gravitylan?style=flat-square&labelColor=151A21&color=3DB8F5&logo=docker&logoColor=white)](https://hub.docker.com/r/sleeperxr/gravitylan)
[![License: MIT](https://img.shields.io/badge/license-MIT-5B6674?style=flat-square&labelColor=151A21)](LICENSE)

[Why GravityLAN?](#why-gravitylan) · [Quick Start](#quick-start) · [Unraid](#unraid) · [Good to Know](#good-to-know) · [Documentation](#documentation) · [Releases](https://github.com/SleeperXr/GravityLAN/releases)

</div>

<p align="center">
  <img src="./docs/screenshots/vue/overview.png" alt="GravityUI overview showing the network status bar, per-subnet health, system notices, live orbit map, and device groups" width="100%">
</p>

## What is GravityLAN?

GravityLAN is a self-hosted dashboard for home and lab networks. It scans your subnets, keeps every discovered host and service in one inventory, and lets you model what a scanner cannot deduce on its own: device groups, physical racks with cabling, and host-to-guest relationships. Everything runs in a single Docker container backed by SQLite, designed for trusted private networks rather than direct exposure to the public internet.

<table>
  <tr>
    <td width="50%" valign="top"><img src="./docs/screenshots/vue/orbit.png" alt="Orbit map showing the gateway at the center, switches and hosts on orbits, and endpoints as moons"><br><sub><b>Orbit map</b>: hierarchical topology and calculated failover</sub></td>
    <td width="50%" valign="top"><img src="./docs/screenshots/vue/racks.png" alt="Rack view showing hardware faceplates, patch panels, UPS, and front/rear cabling"><br><sub><b>Racks</b>: hardware faceplates, passive equipment, ports, and cables</sub></td>
  </tr>
</table>

## Why GravityLAN?

- **L2/L3 Discovery & Subnet Maps:** Scheduled Nmap and ARP scans detect hosts, open ports, services, and vendors across your subnets. Multi-VLAN routers stay a single device with multiple interfaces, shared IPVLAN MACs are supported, and unexpected MAC changes are flagged for review instead of silently overwriting device identity.
- **Interactive Orbit Topology:** Models your network around the gateway with switches, access points, hosts, and clients on concentric orbits. Combines discovered status with your modelled links to highlight single points of failure and backup paths without claiming live traffic measurement.
- **Rack & Cable Planner:** Mount devices and passive equipment (patch panels, UPS, power strips) into 19-inch or 10-inch racks and wire front or rear ports with undo support.
- **Health & Availability History:** Tracks reachability, latency, jitter, flapping, SSL certificate expiry, and pending security updates over 24 hours, 7 days, or 30 days. Sleeping client devices can be excluded from 24/7 monitoring so they do not lower your score.
- **Optional Linux Agent & Patching:** A lightweight Python script reports CPU, RAM, disk, and temperature metrics, acts as an optional Layer-2 ARP probe inside routed VLANs, and lets you install pending package updates over SSH from the web UI.
- **In-Browser SSH Terminal:** Open multi-tab shell sessions from desktop or mobile using an encrypted server-side key store, host-key verification, and password confirmation before sensitive actions.
- **Integrations, Notifications & API:** Import subnets from routers (SNMP or UniFi) and guest names from Proxmox VE in read-only mode, send alerts via webhooks, ntfy, or Gotify, and query or automate the inventory via scoped API tokens and the Python client.

## Quick Start

```bash
docker run -d --name gravitylan --hostname gravitylan \
  -p 8000:8000 \
  -v gravitylan-data:/app/data \
  -e PUID=1000 -e PGID=1000 \
  --cap-add=NET_RAW --cap-add=NET_ADMIN \
  --restart unless-stopped \
  sleeperxr/gravitylan:latest
```

**Which image should I use?** For everyday use, choose `:latest` or pin a specific [release](https://github.com/SleeperXr/GravityLAN/releases) with `:X.Y.Z`. Use `:next` to test the latest release candidate.

`:dev` follows `main` and can change how data is stored. Give it a separate data directory and don't use that directory with a release afterwards: older versions may not be able to read it. See the [release process](docs/RELEASING.md#images).

Open `http://<your-host>:8000` and complete the setup wizard: it detects local subnets, runs the initial scan (or restores a JSON backup), and sets the admin password.

> [!IMPORTANT]
> **Finish the setup wizard immediately after the first start** (and after any database reset). Until setup is completed, whoever opens the wizard first sets the admin password.

**Docker Compose variants:**
- [`docker-compose.yml`](docker-compose.yml) — Bridge network on port `8000` (simplest start, but NAT hides Layer-2 MAC addresses outside the bridge).
- [`docker-compose.hostnet.yml`](docker-compose.hostnet.yml) — Host network (recommended on Linux for direct Layer-2 ARP, MAC addresses, and mDNS).
- [`docker-compose.macvlan.yml`](docker-compose.macvlan.yml) & [`docker-compose.multi-vlan.yml`](docker-compose.multi-vlan.yml) — Dedicated LAN IP or 802.1Q trunk interfaces across multiple VLANs (see [Multi-VLAN Setup](docs/multi-vlan-setup.md)).

## Unraid

GravityLAN includes an official template in [`templates/gravitylan.xml`](templates/gravitylan.xml) configured for Unraid's defaults (`PUID=99`, `PGID=100`, appdata in `/mnt/user/appdata/gravitylan`, `NET_RAW` and `NET_ADMIN` without privileged mode). It uses `host` networking by default for full Layer-2 visibility and also supports custom `br0` / VLAN networks. See [docs/unraid-template.md](docs/unraid-template.md) for setup details and permission troubleshooting.

## Good to Know

- **Trusted network & HTTPS:** GravityLAN is built for private home and lab networks. Do not expose it directly to the internet. Over plain HTTP, passwords, session cookies, uploaded keys, and terminal keystrokes travel unencrypted — fine for an initial local test, but use a reverse proxy with HTTPS (and set `GRAVITYLAN_SECURE_COOKIES=true` plus `GRAVITYLAN_TRUSTED_PROXIES`) for regular use and browser SSH sessions. For remote access, combine HTTPS with a VPN or an authenticating reverse proxy.
- **Layer-2 vs. Layer-3 scanning:** Routers do not forward ARP broadcasts across subnets. In routed VLANs, Nmap still finds hosts and open ports (`L3 Routed`), but MAC addresses and vendors require either a container interface in that VLAN (`L2 Direct`) or a Linux agent inside the subnet with its Layer-2 probe enabled (`L2 Probe`).
- **Single-instance operation:** Run exactly one container and one worker process (`--workers 1`) per data directory. In-memory sessions, password confirmations, terminal tickets, and the scan scheduler live in that process.
- **Backups vs. full rollback copies:** The JSON export under *Settings → Backup* saves your inventory, subnets, topology, racks, cabling, and general settings for migrating to a new host. It excludes the admin password, master token, API tokens, agent tokens, webhook tokens, stored SSH keys/profiles, known hosts, router/Proxmox credentials, measurement history, and the audit log. Before upgrading, stop the container and copy the entire `/app/data` directory (plus `GRAVITYLAN_VAULT_KEY` if stored externally, or your external database if `GRAVITYLAN_DATABASE_URL` is used). GravityLAN also creates up to three automatic pre-migration copies of `gravitylan.db` in `data/backups/`.
- **Optional Docker socket:** If you mount `/var/run/docker.sock` into the container, GravityLAN matches local containers to devices by IP address. Mounting the Docker socket grants host-equivalent privileges to the container and is completely optional.

## Documentation

| Topic | Document |
|---|---|
| **Configuration, Backup & Operations** | [docs/configuration.md](docs/configuration.md) — Environment variables, reverse proxy setup, backup/restore details, and UI overview |
| **Multi-VLAN & Routed Subnets** | [docs/multi-vlan-setup.md](docs/multi-vlan-setup.md) — Macvlan trunks, agent Layer-2 probes, and SNMP / UniFi router import |
| **Linux Agent & Patching** | [docs/linux-agent.md](docs/linux-agent.md) — SSH and one-line enrollment, Agent Update Center, package updates, and L2 probe |
| **Proxmox VE Integration** | [docs/proxmox.md](docs/proxmox.md) — Read-only API token permissions, guest naming, and node assignment |
| **REST API, Python Client & AI Agents** | [docs/api-and-integrations.md](docs/api-and-integrations.md) & [gravitylan_api/README.md](gravitylan_api/README.md) — Scopes, read-only tokens for AI assistants, webhooks |
| **Unraid Template Guide** | [docs/unraid-template.md](docs/unraid-template.md) — Community Applications template parameters and permissions |
| **Security & Hardening** | [SECURITY.md](SECURITY.md) · [Security Matrix](docs/security-matrix.md) · [Container Hardening](docs/container-hardening.md) · [Security Baseline](docs/security-baseline.md) · [Threat Model](docs/threat-model.md) |
| **Architecture & Development** | [CONTRIBUTING.md](CONTRIBUTING.md) · [ADRs](docs/adr) · [Design System](frontend-vue/DESIGN.md) · [Releasing](docs/RELEASING.md) · [Roadmap](docs/ROADMAP.md) · [Changelog](CHANGELOG.md) |

## Why I built GravityLAN

Which devices are online? Where are they connected in the rack? Which hosts need an update? I built GravityLAN to answer these questions without switching between tools. I use it in my own homelab and publish it so you can use it in yours.

I use AI tools including Claude Code, Perplexity and CodeRabbit to help write and review code, design regression tests and improve the documentation. I make the technical decisions and approve releases.

Alongside automated checks, I test changes and release candidates in my homelab. These checks do not replace an independent security audit.

## Support, Contributing & License

I maintain GravityLAN in my spare time. Bug reports, suggestions and pull requests are welcome, but I can't guarantee support or a response time.

- **Security:** [Report a vulnerability privately](SECURITY.md#reporting-a-vulnerability) rather than opening a public issue.
- **Bugs & Feedback:** Use [GitHub Issues](https://github.com/SleeperXr/GravityLAN/issues) for other problems and suggestions.
- **Contributing & Local Development:** See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, the demo backend (`scripts/dev_demo.py --homelab` or `--company`), and test suites.
- **License:** [MIT](LICENSE) (see also [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). Built by **SleeperXr**.
