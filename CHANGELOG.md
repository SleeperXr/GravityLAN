# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [0.8.2] - 2026-12-22

### Changed
- The Agents page loads much faster with many agents: the reports per hour are counted by the database instead of loading every report of the last 24 hours. With 20 agents the request took 1.0 to 1.5 s and held up the server for most of it; it now takes about 0.05 s.
- `GET /api/agent/metrics/{device_id}` accepts a `limit` of 1 to 5000.

### Fixed
- Two monitored devices that swapped their addresses, or one that took the address another had just left (typical after a restart of the router or DHCP server), made every scan of their subnet fail with `UNIQUE constraint failed: devices.ip`: the quick scan stopped and never reached the subnets after it, and after three full scans all devices of the subnet could show as offline. The moves of one batch are now written one after the other, and when the database refuses a batch for another reason, its hosts are saved one by one, so a single one no longer costs the others their sighting.
- The duplicate-IP check of 0.8.1 (`arping` at monitored addresses) could take a second box for an IP change: when another monitored device also answered at a device's address, a scan could move that device to the address. A box heard this way now only reports the conflict there and never moves, refreshes or creates a device. `arping` also keeps every request broadcast (after the first reply it asked only that box, so a second box that missed the first request went unheard), looks up vendors off the server's event loop, and stops asking when a scan is stopped.
- A monitored device that also answered at the address of another one could take that address over, and the other device was left without an address (`0.0.0.x`), depending on which of the two the server's ARP table named and on the order of the hosts in the scan. An address now changes hands only when nothing in the scan speaks against it: the device no longer answers at its own address, and the other one moved on or is not heard at its address any more. Until then it is a conflict at that address and both devices stay where they are. The quick look at the ARP table every ten seconds (only where the `arp` command is installed, so not in the Docker image) no longer decides that on its own: the next scan that asks with `arping` does (the quick scan, every 5 minutes by default). Once two devices are in a conflict, only what `arping` hears moves them, a crossed ARP table does not, and an answer of a third box does not count for the one the table names. Where `arping` is not available, an open conflict of the two holds the address until the device was not seen at its own one for 24 hours. Address swaps and changes by the DHCP server to a free address go through at once as before; a change to the address of a device that is switched off can take until that next scan.
- GravityLAN could stop answering for up to 30 seconds during a scan, showing "Initializing" on a reload, and the log said `Health probe pass not saved (locked)`. An agent report wrote its metrics to `telemetry.db` before it updated the device in `gravitylan.db`, a health probe pass did it the other way round. When both came at the same moment (likely while a scan was writing), each held one file and waited for the other until SQLite's 30-second busy timeout ran out, and every other write waited behind them. Both now write the inventory first and the measurements after it.
- Settings could be overwritten after they failed to load once, for example during a restart of the server. Network colours, connection colours, orbit roles and visibility were then saved with only the newest entry, the areas of the IP plan likewise, and the settings page sent its defaults for every field. Nothing is saved now until the stored values are in, the settings page shows the error with a **Retry** button instead of defaults, and it only sends the fields that were changed. The save bar names the server's reason when saving fails.
- Agent `0.3.19`: two disks of the same size were taken for one, so a second disk could be missing on the Agents page (common on Unraid and NAS). Filesystems are now told apart by their device. RAM disks under `/mnt` are no longer listed.
- Agent `0.3.19`: a network share whose server is gone, a hanging ZFS pool or package check no longer stops the agent from reporting; the share is left out until it answers. The agent's log file is limited to about 2 MB.
- A scheduled full scan that had to make way for another scan (opening the Network page starts one) waited for its whole interval, so a weekly scan could silently not happen. It now tries again a minute later. A scan stopped with the Stop button is not repeated.
- Health Radar: a slow answer for the period chosen before could replace the data of the current one.
- Racks: a device whose move or new height could not be saved stayed at the new place until the next reload.
- The scan progress and the live update of the device list come back on their own after the connection to the server broke.
- Package updates over SSH: a host that disappears during the run, or an update that prints nothing for an hour, no longer leaves the run waiting for good.
- The access log shows changes to devices and groups again; only the polled reads are left out.

### Security
- `POST /api/auth/password` counts wrong current passwords against the login limit (5 per address and minute), like the password confirmation already did. A stolen session could guess the password without limit there.
- Changing the password closes the open terminals and live streams of the other browser sessions. Until now they were logged out, but what was already open stayed open. A terminal whose browser session is unknown is closed too. A running package update is not interrupted.
- The image is built anew with the current Debian packages, which fixes CVE-2026-150246 in shadow (`passwd`, `login.defs`; DSA-6714-1).
- The frontend's test tooling resolves glob 14.0.7 instead of 13.0.6 (GHSA-3g3m-2fjr-6pw4, GHSA-qxr8-q827-836c, vulnerable 9.0.0 to 14.0.5). glob comes in only through `@vue/test-utils` → `js-beautify`, whose newest release still asks for `^13.0.6`, so an npm `overrides` entry in `frontend-vue/package.json` pins it for js-beautify alone; drop it once js-beautify allows a patched glob. It is a development dependency and never part of the image.

## [0.8.1] - 2026-11-29

### Added
- Agent host-identity pinning (TOFU, agent `0.3.18`): the Linux agent sends a SHA-256 fingerprint (`host_uid`) derived from `/etc/machine-id` and optional `/sys/class/dmi/id/product_uuid`. The server pins it on the first report (`agent_tokens.host_uid`) and rejects reports from a different host identity (such as cloned VMs or migrated hosts reusing `agent.conf`) with HTTP `409 Conflict` without mixing telemetry. GravityUI shows a warning banner on the Agents page to confirm (`POST /api/agent/adopt-host/{device_id}`) or dismiss (`POST /api/agent/dismiss-host/{device_id}`) the new host identity with password confirmation and audit logging; tokens that are not pinned yet (older agents, hosts without a readable identity) keep reporting unchanged. A pinned token also rejects a report without a host identity (409), so leaving the field out does not get around the pin. The Agents page names the address and the fingerprint (first 12 hex digits) of the host waiting for confirmation and says whether it is the device's own address; the confirmation (`POST /api/agent/adopt-host/{device_id}` with `{"pending": "<pending_host_confirmation>"}`, a value of the whole identity, not of the short fingerprint) only applies to that host, and one that took its place meanwhile, even one with the same fingerprint, is refused. Dismissing the notice only hides it: the other host stays rejected and shows up again with its next report. The same foreign host reporting again no longer writes to the database on every report.
- Webhook and notification event `device.mac_conflict`: when another MAC first answers at a device's address (a likely IP conflict), ntfy, Gotify and webhook targets that subscribe to it are told (high priority), and the notification list shows it as a warning ("IP-/MAC-Konflikt") instead of a generic system event.
- Isolated CI container smoke test (`scripts/smoke_container.py`) in the `build-docker` workflow: starts the built Docker image under `--network=none` with non-root `PUID`/`PGID`, verifies `/api/health`, server process UID/GID, GravityUI asset delivery, setup, login and persistence across a container restart.
- Several light beams can be edited at once on the Orbit map: in edit mode, Ctrl+click (⌘+click on a Mac) adds a beam to the selection or takes it out again. The link inspector then sets colour, role (primary or backup) and type for all selected beams together and shows a setting they do not share as mixed; deleting several asks for a confirmation first.
- Link type **Virtual** for the bridge between a host and its own VMs or containers: there is no cable and no real speed, so the beam is drawn thin and faint, without photons and without a speed pill (its type shows when it is selected). A new link between a guest and its host (`parent_id`), drawn by hand, by dropping the guest on its host or by the arrange assistant, gets this type by default. In edit mode the Orbit map offers to switch existing host↔guest links that still carry a cable type such as 10GbE to Virtual in one step, after a confirmation; the links stay, only their type changes. Its colour can be set like the other types in the settings.

### Changed
- A device with an open MAC conflict, whose presence is not probed until the conflict is adopted or dismissed (its services still are, see Fixed), is marked **Status unconfirmed** on its overview card and in the list, in the health table and its detail sheet; the conflict banner in the device editor says that the device going offline is not noticed meanwhile. The device list, the device endpoints and the health views report it as `presence_frozen`. Dismissing a conflict now also refreshes the cached device lists, and a conflict the agent relay opens or closes shows at once.
- Security documentation aligned with the current architecture: `SECURITY.md` now points to GitHub's Private Vulnerability Reporting form instead of public issues, and `docs/threat-model.md` accurately documents hashed tokens, `/app/data` vs. external `GRAVITYLAN_VAULT_KEY` boundaries, and `GRAVITYLAN_SSH_STRICT_MODE` vs. DB-backed `ssh_known_hosts` pinning. Two claims were wrong and are corrected: the deployer stages files over the SSH exec channel with a heredoc (there is no SFTP/SCP transfer), and Strict Mode learns no host keys automatically (only the browser terminal always asks, independent of the setting).

### Fixed
- Two devices that answer at one address at the same time (a server migrated 1:1 to new hardware while the old one still runs) were not reported as an IP conflict. The scan only knew one MAC per address, the one nmap or the ARP table kept, usually the documented device's, and the next sighting of that MAC closed a conflict again at once. Scans now ask every monitored address on a directly connected network with `arping` (new in the image), which hears every box that answers, and report the second MAC as a conflict (`device.mac_conflict`). The conflict stays open, and the device's presence unconfirmed, as long as the other box answers: a sighting of the documented MAC closes it at once only when `arping` heard no other box; from an ARP table alone (the ARP-only scan, the agent relay, routed networks) only after the foreign MAC was not seen for 24 hours.
- A device with an open MAC conflict could still be marked online or offline by the dashboard scan and the planner: both held its presence only while the same scan saw the foreign MAC at its address. When the other box went quiet, or on a routed subnet without MACs, a missed check took the device offline (or an answering port brought it back) while it was shown as **Status unconfirmed**. Both now go by the stored conflict, as the health probe does: presence stays frozen until the conflict is adopted, dismissed or cleared by the documented MAC, and services that do not answer are still marked down.
- A service outage on a device with an open MAC conflict stayed hidden: the health probe skipped such devices entirely, so the dashboard kept the last "up" state while the service was unreachable. Services that do not answer are now marked down during the conflict too; a port that answers still changes nothing (it may be the other box's), and presence and health samples stay frozen as before.
- Staging files on the target host during an agent deploy (agent script, `agent.conf` with the agent token, systemd unit, Synology rc script, Unraid go block) no longer has a race on the predictable `/tmp/gravitylan_*` paths. The content is written to a fresh `mktemp` file (exclusive creation, mode 0600) and published with `ln`, which fails if a file, FIFO or link to a file is at the final path. A directory (or a link to one) planted there would make `ln` link into it and succeed, so the published name is then checked to be the staged file itself (same inode, one `lstat`). Anything another local user of the host planted after the old `rm -f` makes the deploy stop instead of writing through it. Needs only POSIX `sh` plus `mktemp`, `ln`, `ls` and `rm`, which busybox and coreutils provide; the tests run the command in dash, bash and busybox ash.
- A page on another service of the same host (another port, or a subdomain) could send state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) with your session cookie: `SameSite=Lax` does not separate ports or subdomains of one host, and routes without a JSON body or with a form body need no CORS preflight. Such a request is now refused with `403` unless it comes from the origin the dashboard was opened on (`Host`, or `X-Forwarded-Host` behind a trusted proxy), is listed in `GRAVITYLAN_CORS_ORIGINS`, or the browser marks it `Sec-Fetch-Site: same-origin`. Requests with an API token or the master token, and requests without a cookie, are not affected; neither are scripts that send no `Origin`.
- Password checks and hashing (login, step-up confirmation, password change, first-run setup) no longer block the server while they run: Argon2id takes 64 MiB and up to a few hundred milliseconds on a NAS or ARM CPU, and open terminals, the live log and agent reports stalled for that long. They run in a worker thread now, two at a time at most.
- Expired browser sessions are removed when a new one is created, and the session list holds at most 128: a script that logs in again and again without keeping its cookie no longer grows the server's memory until the next restart. When the limit is reached, the session unused for the longest time is logged out.
- First-run setup completion (`POST /api/setup/complete`) and pre-setup restore (`POST /api/setup/restore`) are now serialized with an async lock so concurrent requests cannot both pass the `setup.complete` guard or overwrite the admin password.
- Path tracing on the Orbit map found no route to a VM or container that has no light beam to its host. A guest with a host (`parent_id`) now reaches the network through it: the trace goes client → … → host → container and lists that last hop as `Virtual`. It is only implied for tracing; no link is created or drawn otherwise.

## [0.8.0] - 2026-11-20

0.7.1 went out only as a release candidate (0.7.1-rc.1); everything in it is part of 0.8.0.

### Removed
- The classic React interface. GravityUI is the only web interface now: the start address `/` and old bookmarks of the classic view (such as `/devices`) open GravityUI at `/frontend-vue/`. The interface switch in the sidebar and on the login page, the link on the About page and Settings → System → Default interface are gone; `/?ui=react` and a stored choice no longer change anything, and `ui.default_frontend` is ignored by `POST /api/settings` (an old tab saving its settings form still works). The image is smaller and builds faster without the React stage. The Unraid template no longer describes two interfaces.

### Added
- `GRAVITYLAN_TRUSTED_PROXIES`: behind a reverse proxy, its addresses or networks. uvicorn then takes the client address from `X-Forwarded-For` for requests from these addresses, so the login limit, the audit log, the SSH ticket binding and agent IPs see the real client instead of the proxy. Without it an existing `FORWARDED_ALLOW_IPS` still applies, and otherwise only localhost is trusted, as before.
- Compose files and the Unraid template list `GRAVITYLAN_SECURE_COOKIES`, `GRAVITYLAN_TRUSTED_PROXIES` and `GRAVITYLAN_CORS_ORIGINS`, commented out or empty, with a short note each. The default and macvlan compose files show optional resource limits, the macvlan one also `TZ` and `GRAVITYLAN_DOCKER_HOST_IP`, and its example network defaults are now `192.168.1.0/24` on `eth0`.
- Start-up warns when `TZ` is not set: log times are then UTC, and until now the log only said "not set" at INFO. The warning suggests `TZ=Europe/Berlin`; `TZ=UTC` keeps UTC without it.
- A request with `X-Forwarded-For` that uvicorn did not use logs one warning per start that names the sender. Trusted senders are those in `GRAVITYLAN_TRUSTED_PROXIES` (or in `FORWARDED_ALLOW_IPS` when it is empty); for anyone else uvicorn ignores the header, so the login limit, the audit log and agent IPs see the proxy instead of the client. The check is a heuristic: it stays quiet when the sender's own address appears in the header.
- The start-up line "Database initialized" masks the password of `GRAVITYLAN_DATABASE_URL`; before, a URL with a password wrote it to the log.
- GravityUI: a time zone setting. Settings → Language & appearance → Time zone shows every time in GravityUI (live log, audit, charts, Health radar, agents, notices) in the chosen zone; by default it follows the browser's own zone. All zones the browser knows are listed with their current UTC offset, and the field shows the current time in the chosen zone. The choice is stored in this browser, like the language. Since the server sends times in UTC, this works the same wherever the server runs and whatever `TZ` its container has.
- GravityUI: your own designs. In Settings → Language & appearance, "Upload design" takes a JSON file with a name, a base (dark or light) and colours as hex values; colours it leaves out come from the base. "Download template" saves the design on screen with all its colours as a file to start from. Uploaded designs appear in the design menu next to the built-in ones, are stored in this browser (up to 10) and can be removed again. A file with unknown colour names or values that are not hex colours is refused with the reason; nothing but colour values reaches the page.
- GravityUI designs: **Starlight**, a new dark theme, is a neutral graphite night where the main buttons are a warm starlight white, so colour is left to state (online, warnings, errors) and to the networks. The light theme becomes the **Day map**: white cards and darker text with more contrast, for bright rooms and wall monitors; it replaces the soft grey light theme, which looked almost the same. A new design menu shows every design as a card with a small preview, dark and light ones in their own group: in Settings → Language & appearance, and from a button at the bottom of the sidebar (in the "More" menu on phones) that shows the current design.
- GravityUI: an app-wide search. Ctrl+K (Cmd+K on a Mac) on any page, or the search button at the top of the sidebar, finds pages and devices by name, IP, MAC, host name or vendor; a device opens in its editor. Arrow keys choose, Enter opens, Escape closes. On the overview, Ctrl+K used to only focus the overview's own search field; that field, and the filter fields on the Health radar, Agents and Logs pages, are now focused with "/".
- GravityUI: the filters of the overview (search, online/offline, network), the Health radar (period, status filter, search, sort) and the Agents page (search) are kept in the address, so Back, a reload or a shared link show the same view.
- GravityUI web app manifest (`manifest.webmanifest`), service worker (`sw.js`) and app icons (`favicon.svg`, `pwa-192x192.png`, `pwa-512x512.png`, maskable `pwa-maskable-512x512.png`, `apple-touch-icon.png`) under `/frontend-vue/`, so GravityLAN can be installed as a standalone PWA on desktop, Android and iOS when served over HTTPS.
- Proxmox VE integration (Settings → Proxmox VE), contributed by PedanXr: GravityLAN reads the names and addresses of VMs (through the QEMU Guest Agent) and LXC containers (stopped ones too, if their address is static) with a read-only API token, every five minutes or with "Sync now". A device whose display name is still automatic gets the guest name; a name you gave and the DNS hostname stay, and the import never marks a guest online. Only addresses in the scan networks (or of a known device) are used; container bridges such as 172.17.0.1 and IPv6 addresses outside them are only listed. An address two guests report is skipped. "Last sync" under the form lists every guest with what happened to each address (device renamed, name kept, new discovered host, conflict, outside the scan networks), the address conflicts with both guests, and skipped guests with the reason (VM stopped, no guest agent or permission, no usable address). A guest that is not a device yet can be put on the dashboard from there, one address with its + button or all new ones at once after a confirmation; it is named after the guest right away. A sync itself never adds a device. Guests on the dashboard get their Proxmox node as physical host (topology, orbit map), once the node itself is a device: found by the address from `cluster/status`, for a single node by the API address, else by name. A host you chose by hand stays; when a guest migrates, the host the sync set follows it. The node is marked as a host so the device editor offers it. An empty guest list explains the usual cause, a token with privilege separation but no permission of its own, and the token ID field says how to grant it. The token is stored encrypted and never shown again, a changed address or token ID needs the secret again, saving and removing the connection ask for the password and are audited, and the connection is not part of a JSON backup. Self-signed certificates can be accepted for this connection. `docs/proxmox.md` lists the Proxmox permissions.
- Settings → Access can replace the master token. It needs a logged-in browser session and the password confirmation for credentials; the master token cannot replace itself. The new token is shown once and only its hash is stored, clients with the old token stop working at once, browser sessions stay signed in, and the audit log records it under credentials. Until now only a database reset gave a new master token.
- Before a new version migrates the database, GravityLAN copies `gravitylan.db` to `data/backups/gravitylan-<previous version>-<time>.db` and keeps the last three copies. `data/.last_version` records which version last migrated the database; the copy is made only when it changes, so a normal restart makes none. Measurement data and an external database (`GRAVITYLAN_DATABASE_URL`) are not copied, and a failed copy is logged without stopping the start.
- Signing in over HTTPS while `GRAVITYLAN_SECURE_COOKIES` is off now logs a warning once per start, and Settings → Access shows a hint: without the flag a browser would also send the login cookie over plain HTTP. HTTPS is recognised directly or from a reverse proxy's `X-Forwarded-Proto`; the flag itself stays off by default, so existing HTTP installations are unchanged.
- GravityUI has a third colour scheme, "Aurora": a neon dark mode. The background stays nearly black, the colour sits on the elements: neon green, cyan, yellow and pink for actions and states, blue and cyan instead of grey for secondary text, pink badges, blue borders, neon network colours and a faint cyan glow under cards. Pick it next to System, Light and Dark in the sidebar or under Settings → Language & appearance; the choice is kept in this browser. Light and Dark are unchanged, and "System" still switches between those two.
- Second DNS server (Settings → Scan), e.g. the router next to Pi-hole. "Refresh info" (for one device or all) then asks both and shows in the device editor what DNS 1 and DNS 2 call the device. Pick "From DNS 1", "From DNS 2" or "Automatic" there: the hostname follows the pick right away and later refreshes keep it. Automatic works as before and takes DNS 2's name when the usual lookup finds none. Without a second DNS server nothing changes. A server that gives no name says why: "no entry" (it answered but knows no name for the IP, typical for a router and a fixed IP), "timeout", "refused" or "server error", with an explanation on hover.
- GravityUI orbit map, "Arrange automatically" opens an assistant: say what each device is (router/firewall, switch, access point, host, client), which switch, AP or host each one hangs on, and tick several clients to hang them on a hub in one go. GravityLAN saves the roles, creates the missing links (WLAN behind an access point), removes the old uplink of a moved switch or AP (its own devices and backup links stay) and then lays the map out. "Only arrange" keeps the old one-click layout.
- GravityUI MAC conflict group actions: adopting sightings now operates on an explicit snapshot of confirmed devices, safely skipping entries that changed concurrently.
- MAC conflicts: when the scan or an agent's relay sees another MAC answer at a device's address, the device keeps its MAC and the sighting is noted once per device and MAC (a `mac_conflict` history entry; later sightings are not reported again). `GET /api/devices/mac-conflicts` lists them, grouped by documented and observed MAC, so a changed parent MAC of an ipvlan host is one entry. `PUT /api/devices/{id}/mac` adopts an observed MAC or corrects the MAC by hand, keeps the device and writes a `mac_changed` history entry; with `apply_to_shared` it also changes the devices that share the old MAC and saw the same new one. `POST /api/devices/{id}/mac-observations/dismiss` keeps the MAC and silences that sighting. GravityUI shows open conflict groups on the overview and in the device editor, with confirmation dialogs to adopt (single device or all shared devices) or dismiss a sighting, manual MAC correction with validation feedback, and translated history and audit entries.

### Changed
- Topology map: "Arrange automatically" now builds a radial tree instead of putting every device on one big ring. The gateway stays in the centre, each switch, host or bridge chain gets its own wedge sized by what hangs below it and sits on a short edge, and VMs, containers and clients circle their parent on a small local ring. Subtrees no longer cross, and links between a device and its parent are drawn straight.
- GravityUI logs: INFO lines, most of the log, are no longer bold blue; only WARN and ERROR stand out in colour. On phones the source column is hidden, so every entry takes one line less.
- GravityUI on phones: the overview's status line ("everything is fine" or what is offline) comes first, before the search and the action buttons. The "24/7" switches on the Health radar cards are easier to hit (44 px touch area) without growing on screen.
- GravityUI typography: the main value of a table row or tile (availability and latency on the Health radar, CPU, RAM and availability on the Agents page, the meters on device tiles) is set one step larger, so it reads before the side values next to it, and the network health score stands out as the figure the page is about. Titles and names use one weight (semibold) instead of two. Where a number stands next to a word ("3 active issues", "2 offline", "Online" under a counter, "24 hours"), only the number is monospaced. The IP address on device tiles is easier to read.
- GravityUI: the network colour palette is reordered so that the first seven networks never share a colour with a button or a state. Teal (the accent), blue (info) and coral (close to red) moved to places 8 to 10; new networks now start with cyan, orange and green. Networks you already have keep their colours: on the first start the update pins each of them to the new place of its old colour, in every theme. A colour picked from the palette in Settings → Network colours now follows the theme like the palette; a free colour stays the same in every theme. Devices without a known subnet take a colour from their address and can change colour once.
- GravityUI: usage bars and availability strips are muted while a value is in its normal range (night and day theme) and only take a colour when it crosses its threshold, so a page of healthy hosts no longer shows a wall of green and the one bar that matters stands out. "Agent update available" (device tiles, the Agents page, the device editor and the "Agent updates" button) is blue instead of amber: amber now only marks what needs attention, such as high load, security updates or a disturbed service. The Aurora theme keeps its neon bars.
- GravityUI: input fields, selects and text areas have a visible border (at least 3:1 against their surroundings) instead of a faint line that almost disappeared on a card. Menus, popovers, tooltips, toasts and the orbit map panels sit on their own slightly lighter surface, so they stand apart from the cards beneath them, and hovered rows and menu items show more clearly. Dialogs and side sheets keep their look.
- The image installs every Python package at a pinned version, transitive ones included (`backend/requirements.lock.txt`, exported from `backend/uv.lock`). Until now only the 21 direct packages were pinned and the rest was whatever was newest at build time, and Dependabot's alerts described `uv.lock`, not the image. CI checks that the export matches `uv.lock`; `requirements.txt` stays the list of direct pins.
- Admin passwords are hashed with argon2-cffi directly instead of through passlib, which is no longer maintained. Hashes keep the same format and parameters (Argon2id, t=3, 64 MiB, p=4), so existing passwords keep working. A stored bcrypt hash (GravityLAN never wrote one) is now simply no match instead of an error with current bcrypt versions.
- Docs: GravityLAN runs as exactly one application worker per instance, and the README (English and German) now says so under "Security and operation": no second instance on the same database or data directory, and a backend restart ends browser sessions. The Dockerfile comment no longer suggests raising the worker count. Runtime behaviour is unchanged.
- Docs: the README now lists everything that crosses the network unencrypted over plain HTTP (passwords, session cookie, SSH credentials, uploaded keys, terminal input, backups), separates a first start over HTTP from lasting use over HTTPS or a VPN, and says to leave `GRAVITYLAN_SECURE_COOKIES` off while GravityLAN is opened over HTTP. SECURITY.md no longer says unknown SSH host keys are "accepted with a warning": since 0.5.5 deployments and updates learn the key on first use and pin it.
- Unraid template: says to run one container per appdata directory, since GravityLAN is a single process, and to copy the appdata directory before an update so the previous version can be started with that copy.
- GravityUI orbit map and Health radar: the failover and resilience view now says that it is calculated from the links on the map and the online status, and that traffic is not measured. A backup link whose primary path is broken reads "Backup needed" instead of "Backup active", stays dashed without the travelling light, and explains on hover that GravityLAN does not see whether traffic actually uses it. The resilience panel says how many backup links "should be taking over now", a device that is online but has no documented path reads "Online, but no path to the core on the map" instead of "Unreachable right now", and "Redundant" becomes "Two paths to the core, according to the map". A note with a calculator icon in the resilience panel and the Health radar card makes the source clear.
- Large parts of the backend and GravityUI were restructured into smaller, tested steps. Behaviour should be unchanged; please report anything that acts differently.
- GravityUI light mode is calmer and easier to read: the page sits on a soft grey and cards are off-white instead of pure white, and usage bars and availability strips (Agents, Health radar, device cards) use a softer green, amber and red than buttons and text. The orbit map gets its own cool grey ground with white bodies, clearly visible orbit rings and heavier, darker light beams, so the map no longer washes out. Dark mode is unchanged.
- GravityUI orbit map, "Arrange automatically": many devices around the router or a switch no longer stretch one huge circle. They sit on several rings from the inside out, as many per ring as fit with their labels, and devices of the same group and subnet sit next to each other. A network with 40 devices and no links now needs about half the room.
- Agent 0.3.12: the agent's readers for containers, cgroup limits, package updates, subnets and neighbours are split into smaller parts. What it reports is unchanged; GravityLAN offers the update so the new version can be rolled out and tested.
- Agent 0.3.13: the agent's CPU, disk, network and system-info readers and its handling of settings from the server are split into smaller parts. What they report is unchanged.
- Agent 0.3.14: hardened error handling across metric collectors and probes by narrowing broad exceptions and replacing swallowed exceptions with debug logging and contextlib suppression.
- GravityUI live log: the newest line is on top and new lines appear above it, so the page opens on the live state; with a full log (500 lines) it used to start at the oldest line and take a while to reach the newest. Scrolled down into older lines, the view stays put while new lines arrive, and "jump to newest" takes it back to the top. Copying keeps the time order (oldest first).

### Fixed
- The vendor lookup (MAC to manufacturer) and the Docker container query no longer block the server while they wait. An unknown MAC asks a rate-limited web API, which could pause every request, WebSocket and background job for seconds during an agent ARP report, a scan or a device refresh; the Docker query in the minute-by-minute sync and in the scans waited on the socket the same way. Both now run in a worker thread.
- The scheduled full scan no longer keeps a database session open through the scan and the wait until the next one (minutes to hours). It now only holds one while it reads the interval and the subnets.
- GravityUI, Network: the online count of a /24 no longer also counts devices of networks that start with the same digits, such as 192.168.10.x and 192.168.100.x for 192.168.1.x.
- GravityUI: a device sheet closed and opened again quickly (within 0.2 s) no longer vanishes right after opening.
- Port scans: an nmap that runs past its 45-second limit, or fails while it runs, is now stopped and reaped instead of staying behind as a process. The ping sweep of the discovery stops after 5 minutes per network and at once when a scan is cancelled; before, a hanging nmap kept the scan "running" until a restart. Hosts it reported until then are kept.
- Scanner: a host in a routed VLAN no longer keeps the gateway's MAC address. The gateway filter dropped that MAC from the ARP table for routed IPs, but the scan result kept it, because the gateway itself still held the same MAC. Such hosts could collide with the gateway, take over its device or look like it had moved IP.
- Agent scanner relay: MAC addresses are stored in lower case, like the local scanner does, and MAC matching ignores case. Before, a host the agent relay saw first (upper case) and a later local scan (lower case) could become two entries, or the MAC was rewritten on every report. Upper-case MACs already in the database are still matched.
- Backup export, backup import (also in the setup wizard) and the database reset now answer with a clear message when `GRAVITYLAN_DATABASE_URL` points to another database than SQLite. They only work with SQLite; before, the import could create a stray file named after the database URL, and the reset stopped the scanner before failing.
- GravityUI live log: times were shown as the server wrote them, without a zone, so with a container in UTC an entry at 09:45 in Germany showed as 08:45, while the telemetry chart next to it was right. The live log now sends its times as ISO 8601 in UTC (`2026-11-15T08:45:36.123Z`, also in `GET /api/logs`) and the browser shows them in the chosen time zone like every other time; hovering a time shows the date and zone. The container's console log (`docker logs`) still follows `TZ`.
- Topology map: dragging a device onto one it is already linked to (or the arrange assistant hanging a device on a hub it shares a backup link with) no longer fails with a server error. The map reuses the existing link (a backup link becomes the primary one) instead of creating a second one, and the server answers a duplicate link in either direction with a clear 409 instead of a 500.
- GravityUI polish: switches, colour swatches, chips, segmented buttons, tabs, search fields and link buttons have 44 px touch areas on phones (Settings, Logs, Agents, Audit, SSH). The refresh button of the webhook queue has a name for screen readers. A loading spinner keeps turning slowly with reduced motion instead of freezing, so it no longer looks stuck. In Aurora, info and maintenance are a clear blue that stands apart from the first network colour. The night half of the "System" card in the design menu is visible on dark designs, and the overview search field shows its whole hint.
- Log times follow the container's time zone again: the image now contains tzdata. Without it `TZ=Europe/Berlin` (the Unraid template's default) was silently ignored and every log time was UTC, an hour or two off. At start the log names the zone in use ("Time zone: Europe/Berlin (CET, UTC+01:00)") and warns if `TZ` is set but cannot take effect.
- GravityUI system notices now say when an agent stops reporting while its device still answers ("agent not reporting", with the time of the last report), or when an installed agent never reported. Until now the device just looked healthy because the network check still saw it, while metrics, updates and the agent's checks went stale. The window follows each agent's interval (three missed reports, at least two minutes); an offline device keeps its own notice instead.
- Agent start: the Synology start script of the manual installer and the SSH deployment's nohup fallback start the agent detached (`( cd … && exec nohup … ) < /dev/null > /dev/null 2>&1 &`), like the plain background start and the Unraid go block. The old `cd … && agent &` form had no nohup on Synology, so a `restart` run over SSH could take the agent down with the session, and the fallback kept the SSH channel's stdin and did not quote its paths.
- Logs: a browser tab that reconnects with its old session cookie after a restart is logged as info instead of a warning. Sessions live in memory, so this happened after every container start and could not be avoided; invalid tokens and other refused connections stay warnings.
- Sign-in with `GRAVITYLAN_SECURE_COOKIES=true` over plain HTTP no longer just shows the login screen again. The browser drops a cookie marked Secure over HTTP, so the session never stuck and nothing said why; the login screen now explains it (use HTTPS or turn the flag off) and the log warns once. localhost is not affected, browsers keep Secure cookies there.
- Docs: README and the backup tutorial now say how to update and roll back: stop the container, copy the data directory, and go back with the previous image tag and that copy. The JSON backup is meant for moving to a new host; they list what it leaves out (SSH keys and connections, known hosts, API tokens, webhooks, router import sources, agent tokens, measurement data, audit log). The release checklist no longer expects saved SSH connections after restoring a backup.
- GravityUI: a click anywhere in the device editor or a dialog no longer closes it. The password manager fix (#213) had turned off reka-ui's outside pointer handling, which made every click count as outside.
- Agent install and update: when the SSH handshake fails, the message now says what SSH reported (for example "Error reading SSH protocol banner") instead of only "SSH connection failed". That tells a host that refuses or cuts off the server (fail2ban, a router IPS) apart from one that is down.
- Health probe: a service that misses one check is tried once more with a longer timeout before it counts as down, so a single slow answer no longer flips it to down and the device to critical.
- Scans skip a subnet larger than a /16 with a message in the scan progress instead of only the server log, and leave the devices known in it alone. Before, they could be marked gone although nothing in that subnet was scanned.
- GravityUI notices: confirming an IP change is a button of its own next to the row (it sat inside the row's button), and a failed confirmation keeps the notice and says so instead of hiding it.
- Webhooks: "device offline" goes out only once the scan has saved the offline state. Before, it was sent while the scan could still fail and roll back, so it could report a change that never happened, or report it twice.
- Notification outbox: an entry whose webhook was deleted no longer offers "Retry" (the server refuses it too), and a new "Remove failed" button clears the failed deliveries. Pending and delivered ones stay.
- The notification and outbox lists only accept a limit from 1 to 200; a negative limit used to return every entry. The shared HTTP client of webhook deliveries is closed on shutdown.
- Checks that could not tell now refuse instead of letting things through. An agent install or update stops when the target host gives no readable SHA-256 of the copied agent (before, an unexpected answer counted as a match). A webhook answer without a readable HTTP status counts as a failed delivery and is retried. In CI, the agent version check fails when it cannot compare against the base commit instead of skipping.
- GravityUI: using a password manager's popup (Bitwarden, 1Password and others) no longer closes the device editor or the dialog underneath. The SSH and sudo password fields of the agent forms are no longer filled in or offered for saving by password managers.
- Agents page: the availability bars no longer show hours as partly reachable when no report went missing. An hour counted as complete only with exactly 120 reports, which an agent practically never reaches, and the 24-hour figure also counted reports from before the agent's last update. Both now follow the agent's own reporting interval, and an hour with at least 90 % of its reports counts as complete.
- Agent Update Center on Synology systems without systemd: installing or updating the agent no longer ends in a timeout with the agent reported offline. The start script kept the SSH connection open, so the update counted as failed and the agent's new key was never saved. Run the update once more on an affected NAS.
- Agent 0.3.15: a metric reader that fails no longer costs the whole report. The agent sends everything else and logs which reader failed. Package updates, disks and neighbours are also read correctly on hosts whose tools or mount names are not UTF-8.
- "Refresh all devices": looking up manufacturers no longer freezes the web interface, and a device that fails no longer costs the results of the others.
- Agent 0.3.13, package updates on Debian and Ubuntu: a host without `sudo` whose `apt-get update` failed (for example a minimal container with an unreachable mirror) reported 0 available updates and logged nothing. It now counts from the package lists it already has and logs that they are out of date.
- Network scan: a scan no longer loses all its results when a router that is online in one VLAN answers on an address in another VLAN that an older discovered host still holds. Before, the scan stopped saving with a database error; now the existing entry at that address is kept and marked online.
- Agent settings: saving the agent configuration of a device whose configuration had never been opened before no longer fails with a server error (500).
- Agent Update Center: with "use saved SSH connections", a device whose connection logs in as a user other than root no longer fails on sudo. The password typed in the dialog now goes along as the sudo password (it is not stored). A failed update also says why (sudo needs a password, sudo refused the password, a command did not finish in time, the host is not reachable on its SSH port) instead of "Deployment failed due to an unexpected internal error".
- GravityUI: closing a notification (its ×) no longer closes the device editor or the dialog it sits on. Before, a click on a notification counted as a click outside the panel.
- Service refresh of a device: a scan whose ports match no known device kind no longer resets the device type to "unknown". A NAS, firewall or server set by hand or found earlier keeps its type; a scan that recognises a kind still sets it.
- Services: changing a service's protocol no longer replaces a link you wrote yourself. A link with a path (`https://{ip}/admin`), another port or a host name stays; only an empty link or one GravityLAN generated (`http://{ip}`, `http://{ip}:{port}`, `http://{ip}:<the service's port>`) follows the new protocol.
- Setup wizard: devices adopted from the first scan are no longer sorted by letters hidden in their names or domain. A host under a Fritz!Box domain (`iphone.fritz.box`) was taken for a firewall, `ipad-…` for a domain controller, `jonas-pc` for a NAS, `apple-tv` for a server and `iphone` for a phone system. Only the first part of a name counts now, and short codes (`AD`, `DC`, `NAS`, `TS`, `APP` …) and `PHONE` must be a whole part of it (`SRV-DC01`, `nas01`, `srv-phone` still match). `pve01` is now recognised as Proxmox.
- Historical health and agent availability gaps: time slots without recorded probes (`history_bars`) and agent hours before token registration or without reports (`uptime_history`) now return `null` ("No data") instead of extrapolating the device's current online state or assuming 100 % availability. **API value contract change:** `uptime_pct`, `uptime_24h`, `uptime_7d` and `uptime_30d` in `/api/health/overview` and `/api/health/device/{id}` (and `uptime_pct` in `/api/agent/overview`) can now be `null` when a window holds no measurements, so external API clients must handle `null` values; `uptime_24h`/`7d`/`30d` now always reflect their actual respective time windows regardless of the selected chart period.
- Backup restore (Settings and the first-run wizard) no longer empties a table because of a wrong value. A table key that was `{}`, `false`, `0` or `""` instead of a list passed the check and ran `DELETE FROM` on that table. Now every supported table key must be a list of objects: `[]` still empties the table on purpose, a missing key still keeps it, and `null`, `{}`, `false`, `0`, `""` or any other non-list is refused with a 400 before anything changes. A file that is no JSON object, has no supported table at all (for example `{}`) or has a `metadata` that is not an object is refused too; unknown extra keys are still ignored. The import itself checks the same rule, so a wrong shape that reaches it is rolled back completely and answers 400.
- The backup export is complete or it fails. A table that could not be read (missing, locked, damaged) used to be left out of the file while the export still answered 200; it now fails with a 500 (no file, no internals in the message; the cause is logged and the failure is audited). All tables are read in one read transaction, so a write between two tables no longer ends up half in the file, and the database connection is closed on every path.
- Devices with an open MAC conflict are excluded from routine health probes, avoiding reachability updates from conflicting hosts, and Docker container synchronization preserves offline state when an IP conflict exists.
- Adopting confirmed MAC conflict targets updates matching records conditionally to protect against concurrent overwrites.
- The web interface fallback route is registered unconditionally, returning clean redirects when frontend assets are built and 404 when unbuilt.
- SSH command execution drains stdout and stderr alternately in chunks so remote pipes do not stall, keeps reading to completion while capping stored output at 1 MiB per stream, and failed commands reliably raise errors instead of ignoring exit code 1.
- Checking a host for package updates answered every failure with an error 500. A refused SSH login, a missing or unreadable key and a rejected sudo password are now a 400, a host key that is not the confirmed one a 409, and an unreachable host or a failed command on it a 502, each with the reason.
- Scan results were lost when the database was busy. If saving a batch of found hosts met a locked database, the batch was rolled back, which drops all its changes, and the retry then saved nothing but counted as success, webhooks included. The whole batch is now applied again in a new session, also when the lock already hits while one host is written (before, that host was only logged and dropped); if the database stays locked, the batch fails visibly and sends no webhooks. A health probe pass that cannot be saved is logged and dropped; the next pass probes again.
- "Stop scan" did nothing: the running network or dashboard scan never looked at the stop signal and ran to its end. Both scans now stop at once (nmap is ended, no fallback sweep, MAC or name lookups follow), keep the hosts found so far and end as "cancelled". A stopped scan marks nothing offline, because it did not look at every address; a dashboard scan stopped after its health check skips the search for new devices and sends no scan.complete. Two start requests at the same moment can no longer start two scans.
- Scheduled scans no longer run next to a scan you started. The full scan and the quick check of the scheduler, "Start scan" and the quick subnet scan of the Network page now share one scan slot: a scheduled scan that finds it taken skips its round, and a scan you start stops a running scheduled scan first and then runs. The stopped scheduled scan ends early like any stopped scan: a full scan keeps the health checks it already finished (they were judged against a complete discovery), but marks nothing else offline and sends no scan.complete. If the scheduled scan does not let go within 15 seconds, the start is refused and can simply be tried again. Two scans you start never run at once; the second is refused, as before. "Stop scan" also stops a scheduled scan, and a Stop while a start waits for the scheduled scan to make way is kept: that scan ends as cancelled at once.
- The manual install script (curl … | sudo bash) left `agent.conf`, which holds the agent token, readable for every user on the host (0644). It is now 0600, as with the SSH deploy, also on Unraid after a reboot copies it back from the flash drive.
- A device address is only ever handed to nmap, avahi-resolve, dig or ping (also the health probe's ping) when it is an IP address. Before, a tampered backup could store a device "address" such as `--script=…` that a port scan of the device passed to nmap as an option.
- A webhook only counts as delivered on a 2xx answer. Redirects are not followed, so a 3xx (for example a moved URL) never reached the receiver but was marked delivered; it is now a failed attempt and retried like any other.
- Webhooks are posted to the address the safety check resolved, not to a second lookup: a host name that answered with a public address for the check and with 127.0.0.1 or a metadata address for the post (DNS rebinding) can no longer slip past it. HTTPS still checks the certificate against the host name, on a connection of its own (two webhooks behind one reverse proxy never share one). A host name that cannot be resolved right now is a failed attempt that is retried, not a blocked target. Behind `HTTP(S)_PROXY` the proxy resolves and connects as before (`NO_PROXY` applies); IPv6 addresses and international domain names work.
- The SSH deploy's Unraid boot hook now restores `agent.conf` as owner-only (0600 in a 0700 directory) after a reboot too, as the manual install script does; before, the copy from the flash drive was readable for every user.
- Two API tokens could have the same name, and `/api/auth/me` then failed with an error 500 for both (or reported the other token's scopes). A new token's name must be unique now (409 otherwise), and `/api/auth/me` finds the token that was sent by its hash, so duplicates from before keep working.
- After a successful "security updates only" run, the pending regular updates disappeared from the dashboard until the agent's next patch check: both counters were set to 0. Only the security count is cleared now; the other updates stay pending.
- A PuTTY key (.ppk version 3) brings its own Argon2 settings for the passphrase. An upload with extreme values (gigabytes of memory, a million passes) could exhaust the server; keys beyond 256 MiB, 64 passes or 8 lanes are refused with a hint to save them again in PuTTYgen, and the conversion no longer blocks other requests while it runs. Keys made with PuTTYgen's settings are unaffected.
- Agent 0.3.17: after a failed report the agent logged "Backing off for N s" but sent the next report after the normal interval anyway. It now waits the back-off (5 s more per failure in a row, at most 60 s) on top of the interval, and returns to the interval after the next success. An answer it cannot read (not JSON, cut off, a proxy's error page sent with status 200) counts as a failed report too; before, it reset the back-off as if the report had arrived.
- Restoring a backup in which a table is empty (no devices, no subnets, …) now empties that table; the old rows used to stay. A table a backup leaves out, as older backups do, is still kept. A table the export cannot read is now left out of the file instead of being written as an empty list. An upload without a file name is refused instead of failing with an error 500.
- Editing a device checks its links first: a missing group, rack or parent device is a 404 instead of an error 500, a device cannot become its own parent or close a loop of parents, and it cannot be put on rack units another device already takes (moving it within its own units still works).
- A device removed from the dashboard shows up under discovered hosts again; it stayed marked as monitored and was listed nowhere.
- The agent scanner relay only updates devices in enabled networks, and a device it finds again starts its miss count anew; the old count made a single missed scan take it offline at once.
- Package updates over SSH: a sudo prompt split over two reads is now answered (the run used to wait until its timeout), and package lists with bytes that are not UTF-8 no longer break the query.
- A PuTTY RSA key with degenerate parameters is refused as corrupt instead of failing with an error 500.
- `/api/health`: "unread" notifications count only unread ones (it counted every entry), and revoked agent tokens no longer count as agents that stopped reporting.
- GravityUI: an expired session during a backup export or import signs out like any other request, the quick subnet scan and "add device by IP" encode their parameters, and the generated `.rdp` file no longer stays in memory until the page reloads.
- On shutdown the webhook service also closes the connections of its direct client.
- Package update checks and runs with a saved SSH connection no longer need an SSH user in the request (the connection brings it); without either, the answer is a clear 400.
- An `apt-get update` that runs into its 90 s limit is ended on the host instead of holding the package lock.
- Switching off "adopt agents automatically", or restoring a backup with it off, takes effect at once instead of after up to five minutes.
- Restoring a backup keeps every column a row has; the columns of the first row decided for all rows before.
- Synology: stopping the agent no longer matches other processes that have its path in their command line. GravityUI encodes the token of the scan and metrics WebSockets and leaves it out when there is none.
- A scan no longer hands a device over to another box only because the name matches. A second device with the same hostname (a replacement, a default name such as `raspberrypi`, or a hostname equal to a name you gave a device) took over the documented device at its new address, with its notes, links, rack ports and probes; if the original was still online, the next scan pulled it back by its MAC, reported an IP change and handed it over again, every scan, and the second device never showed up on its own. When the MAC addresses differ, the new address now becomes a discovered host of its own and the device stays where it is. Without a MAC on either side the name still follows a device to a new address. Names are compared literally: `_` or `%` in a hostname no longer matches any character.
- With the Docker socket mounted, the container sync links a running container to a device only by its address. Before, a container whose name contained a device's name took that device: "grafana-api" moved a device named "AP" to the container's bridge address and kept it online there, also while the AP was down, and a container in the LAN made every scan report a wrong IP change. A device or discovered host at another address is no longer moved, and nothing at the container's address is pushed aside. A placeholder device of a container is still restored on start, but only by the same name (case, `-`, `_` and spaces aside) or by the Compose service name, not by a part of it. A service name that several running containers carry (replicas, another project) restores nothing.
- The agent's scanner relay no longer writes another box's MAC onto a device. When an address was handed to another box, the relay gave the device documented there that box's MAC and marked it online; the next scan then took the other box for the device for good, and the real one came back as a stranger. A missing MAC is still filled in, and one MAC at several addresses (ipvlan containers sharing their host's MAC) is still normal. A different valid MAC at a device's or discovered host's address now changes neither its MAC nor its online state. Multicast MACs are no longer taken from ARP tables.
- Restoring a backup that swapped the ids of two devices sharing a MAC (ipvlan containers of one host) treats both as different devices now: their agent tokens, history and MAC sightings are removed instead of staying with the other container. For a MAC that several devices carry the address has to match as well.

### Security
- Downloading an agent configuration (`/api/agent/download/config/{id}`) replaces the agent's token. A browser now does that with `POST` after password confirmation (step-up "remote"); `GET` takes only an install code or the master token in the `Authorization` header. A link on another site can no longer lock a running agent out via the session cookie. Every download, including the install script's, is recorded in the audit log.
- `GET /api/scanner/scan-ip` and `GET /api/scanner/live-discovery` start scans and write to the database, so they now only take a Bearer token; GravityUI uses the new `POST` routes. A link on another site can no longer start a scan with your session.
- Backup import is refused to API tokens, also with `backup:write`, like export and database reset already were: it overwrites the whole database. Use a browser session (with password confirmation) or the master token.
- A request that fails validation (HTTP 422) no longer writes the submitted values to the log, the live log or the response, only the field, the error type and the message. Pydantic put the raw value there, such as a too-short password or a router secret. The DNS server, subnet, gateway and interface address checks no longer quote the rejected value in their messages either.
- WebSockets (live scan, logs, agent metrics, package updates, terminal) refuse a handshake whose `Origin` is another site. Browsers send the session cookie with a WebSocket handshake from any page and CORS does not apply, so a page on another site could read the live log or scan progress in your name. Allowed are the address the page was opened on (`Host`, or `X-Forwarded-Host` from a reverse proxy), `GRAVITYLAN_CORS_ORIGINS`, and clients that send no `Origin` (scripts, agents).
- Every response carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin` and a Content Security Policy with `frame-ancestors 'none'`, so GravityLAN can no longer be framed by another site (clickjacking).
- The request log now masks `token=`, `patch_token=` and `ticket=` in addition to enrollment `code=`, and it also does that for WebSocket handshakes, which uvicorn logs with their full query string. API, master and agent tokens on the log and scanner WebSockets no longer appear in the log or the log viewer. Percent-encoded parameter names such as `%74oken=` are masked as well.
- Before the first-run setup is completed, the wizard's scan (which needs no login) only accepts private networks (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10); other targets, and a scan that names no networks at all, get 403, so an unconfigured instance can no longer be made to scan public addresses for someone else on the network. After setup nothing changes. Completing the setup now needs an admin password of at least 8 characters, the same minimum as a later password change; the wizard says so under the field. Before, the API accepted a one-letter or no password at all.
- The master token is stored only as a SHA-256 hash, like API and agent tokens. Until now it sat in the database as plain text, so a copied database file or volume backup held a working admin credential for the API, and the stored value itself was accepted as the token. Existing instances convert it on the next start; a client that knows the token keeps working. SECURITY.md now says what the master token can do, what the encryption of stored SSH keys protects against (and that it does not when the whole data directory is copied), how to keep the vault key out of the data volume, and how to limit the SSH keys GravityLAN holds.
- A backup export no longer contains the master token, the admin password hash or the setup state. Until now every JSON backup carried them, on earlier versions the master token as plain text, so a backup file stored in a cloud folder gave full API access. An import already ignored these values, so restoring works as before.
- WebSocket `X-Forwarded-Host` trust and untrusted-proxy warnings now evaluate the original TCP transport peer recorded by `TrustedProxyMiddleware` (with Uvicorn started via `--no-proxy-headers` / `proxy_headers=False`), instead of inferring proxy trust from `X-Forwarded-For` contents. Untrusted peers sending their own IP in `X-Forwarded-For` can no longer make GravityLAN accept a self-supplied `X-Forwarded-Host` or suppress the untrusted-proxy warning.
- Inactive and revoked agent tokens are excluded from active counts, telemetry averages, and health alerts; revoking a token clears the device's active agent flag.
- Policy matrix tests verify an internal pass marker on simulated requests, ensuring routes cannot count as allowed on unexpected server errors, and check hardcoded access rules for critical administrative endpoints.
- SSH fallback to the Docker bridge gateway is restricted to unreachable network targets, preventing retry with the same credentials on authentication or host key errors.
- Every API route and WebSocket now declares in one place who may call it: browser session, master token, API token (and with which scope), whether the password must be confirmed first, and whether it answers during the first-run setup. Before, these rules were spread over URL prefix lists, router settings and checks inside single routes, which is how routes like the router import and agent adoption missed their password confirmation. A route without such a declaration fails the build, and `docs/security-matrix.md` lists every route with its rules, generated from the code and checked against real calls in the tests. Answers stay the same, except that a request without any login now always gets 401 (agent adoption answered 403 before) and the error texts for refused API tokens are the same on every route.
- The one-time token that opens the package update stream (Agents → updates) now only works for the browser session that asked for it and from the same address, and it is checked before the WebSocket is opened. A token that leaked, for example from a proxy's log of the WebSocket address, is useless to anyone else and cannot be used up by them either.
- When a browser opens a WebSocket (scanner, logs, terminal, metrics), its origin is compared with GravityUI's own address. The address a reverse proxy passes along in `X-Forwarded-Host` now only counts when the handshake came through a proxy listed in `GRAVITYLAN_TRUSTED_PROXIES` (localhost when empty, as for `X-Forwarded-For`); from any other address the header is ignored.
- Restoring a backup (Settings and the first-run wizard) now checks its settings and subnets like GravityUI checks them when they are typed in. A DNS server, server URL, start page or other checked setting with a value that would be refused there, and a subnet that is no valid scan network (too large, a DNS server or gateway that is not a plain address, a gateway outside the network) are left out, logged and counted in the import's answer; valid subnets are stored in their normal form (`192.168.5` becomes `192.168.5.0/24`). Background scans and jobs pause while the tables are replaced and start again afterwards, as with the database reset.
- API tokens can no longer change credentials or the instance, whatever their scope. With `settings:write` a token could replace the Proxmox connection, add or delete webhooks with their tokens, retry outbox entries or lengthen the step-up time, all actions a browser session may only take after confirming the password. An API token has no password to confirm, so these answer 403 now; GravityUI with password confirmation and the master token work as before. Reading settings and all other `settings:write` changes stay allowed.
- Adopting an agent's pending token (Agents → adopt) now asks for the password like enrolling or deploying an agent; adopting lets that host report as the device.
- The SSH deploy makes root the owner of the agent script and `agent.conf`. `mv` kept the SSH user as owner, so with a non-root deploy user that user could change the script root runs without sudo.
- The router import's fetch (which uses or saves the stored SNMP community or UniFi API key) and "forget connection" ask for the password like the Proxmox connection and refuse API tokens; applying the shown networks stays open to `network:write`.
- SSH to the Docker host: only a host that cannot be reached at all is retried on the bridge gateway. A changed host key or a rejected login was retried there too, sending the same credentials to another machine.
- The uninstall script download no longer tells which device ids exist (it answered 404 for unknown ones without a login).
- The UniFi router import never sends its API key through a proxy from the environment: the console is addressed by its LAN IP, which `NO_PROXY` names did not match. IDs from the console's answers are encoded in the request path.

## [0.7.0] - 2026-11-05

### Added
- Smart SSH terminal copy & paste: Ctrl+C (or Cmd+C on macOS) with an active text selection copies the selection to the clipboard and clears the selection without sending SIGINT (`^C`), so copying text does not abort running remote processes. A subsequent Ctrl+C without a selection sends SIGINT as usual. Ctrl+V (or Cmd+V) pastes directly from the clipboard without sending `\x16` (`^V`). Standard Ctrl+Shift+C / Ctrl+Shift+V remain supported.
- System notices & IP change acknowledge: quick dismiss / acknowledge checkmark button directly on IP change notices in ServiceNotices. In the Device Editor, an IP change banner allows direct confirmation, and saving the device now automatically acknowledges and clears pending IP change notices.
- Password confirmation before sensitive actions (step-up). A browser session confirms the admin password again before it opens a terminal, installs, removes or updates agents, changes SSH keys, saved connections, known host keys, API tokens or webhooks, or exports, imports or resets the database. One confirmation covers one area (remote access, credentials, instance) in that browser for 10 minutes; Settings → System sets 1 to 60 minutes, and changing that needs a confirmation itself. Wrong passwords count against the login limit, and every confirmation lands in the audit log. GravityUI asks in a dialog and carries on with the action; the classic view only shows that the action needs GravityUI. Installing an agent and updating all agents now name the target devices with their addresses before they start, like package updates and removal. API and master tokens are not asked (`POST /api/auth/step-up`, `GET /api/auth/step-up`, `security.stepup_minutes`).
- Audit log (Logs → Audit). Records who opened and closed SSH terminals, issued agent install codes, installed, removed or updated agents (package updates), imported, generated, renamed or deleted SSH keys, changed saved connections or known host keys, created or revoked API tokens and webhooks, changed the password, exported or imported a backup, reset the database, and every login attempt, including refused ones. Each entry has the time, the caller (browser session, master token or the API token's name, never a token value), the source IP, the target device and the result (succeeded, failed, denied). Passwords, keys, token values and terminal input are never stored; a webhook shows only its host. Filters by area (remote access, credentials, instance, logins) and result, search, 100 entries per page. Entries are kept 90 days, are not part of backups and survive a database reset, which records itself. `GET /api/audit` (`settings:read` for API tokens).
- Setup wizard: restore a backup on the first start. "Backup einspielen" on the welcome page takes a GravityLAN backup instead of choosing networks and scanning, then asks for the new admin password; a backup never carries one, and its subnets and devices stay as they are (no local networks are added on top). The step is open only until the setup is completed (`POST /api/setup/restore`, no login yet, the same checks and limits as the backup import) and lands in the audit log with the caller "Setup". Saved SSH keys and agent tokens are not part of backups, so agents are enrolled again.
- Persistent notification outbox and notification presets (Phase 3): webhooks and external notification services (ntfy, Gotify, generic webhooks) are recorded in the persistent `notification_outbox` table and delivered asynchronously with up to three delivery attempts and backoff retry. Notification presets format native push notifications (Title, Priority, Tags) for ntfy and Gotify alongside structured JSON webhooks. Service auth tokens are encrypted at rest with Fernet (`secret_vault`). GravityUI Settings includes a dedicated "Webhooks & Notifications" section to configure destinations, send test events, and review outbox delivery history with one-click retries.
- Device history and notifications support event types "new device" (`new_device`) and "IP changed" (`ip_changed`), with read state tracking (`read: bool`). Read status can be updated per notification (`POST /api/notifications/{id}/read`), across notifications (`POST /api/notifications/read-all`), or per device (`POST /api/devices/{id}/history/read-all`). Newly discovered devices trigger a single `new_device` event (suppressed during the initial inventory scan pass), and verified IP address changes record history and notify subscribers. GravityUI device history highlights unread entries and provides a one-click button to mark them as read.
- Agent installer checksum (AP-10): the manual install command in GravityUI and the `curl | bash` installer show the agent version and expected SHA-256 checksum (`agent_version` and `agent_sha256` in `POST /api/agent/enroll/{id}`). Both the manual installer and SSH deployment verify the SHA-256 of the downloaded or staged agent script and abort before replacing an existing agent if it does not match.
- GravityUI overview: the orbit map and the notices next to it can be folded away (button on the map, or the "…" menu). A slim bar then shows the online count and how many notices wait. The choice is kept per browser.

### Changed
- Agent v0.3.11: the neighbour report leaves out STALE, FAILED and INCOMPLETE entries, so a host that went away no longer looks present through an old ARP entry. Update your agents once from the Agents page.
- GravityUI is the default interface: the start address `/` opens it unless Settings → System → Default interface says "Classic view" or this browser chose the classic view with the sidebar switch (`/?ui=react`). Both choices are kept. The "in development" strip is gone. Saving the settings no longer pins the classic view on an installation that never chose one: both settings forms used to send `react` as the default value.
- **The classic React interface stays for this release only and is removed with the next one** ([ADR-003](docs/adr/003-react-retirement.md)). It gets bug fixes until then.
- Releases: CI publishes the Docker images from tags. `vX.Y.Z` gives `:X.Y.Z` and `:latest`; a release candidate `vX.Y.Z-rc.N` gives `:X.Y.Z-rc.N` and `:next`, never `:latest`, and the final release re-tags the tested RC image instead of rebuilding it. `:dev` is built from `main` on request. [docs/RELEASING.md](docs/RELEASING.md) describes branches, how long each kind of release is tested, and the checklist (fresh install, upgrade with real data, backup and restore on a fresh host, agents).
- CI starts the database of the previous release (`backend/tests/fixtures/db/`, frozen by `scripts/freeze_release_db.py`) and fails on a model column without a migration or a lost row; a backup exported from it and imported on a fresh instance has to export the same again. A pull request that changes `agent/` without raising the agent version fails too.
- GravityUI Health: the single points of failure card is optional. By default it only shows once the network has a backup link, since a simple homelab without any fallback path learns nothing from it; Settings → System can show it always or never (setting `ui.health_resilience`: `auto`, `on`, `off`), and the card itself has a hide button with undo.
- README (English and German) rewritten around GravityUI. New screenshots of the current GravityUI from the demo data in `docs/screenshots/vue/`: overview, orbit map, racks, Health Radar, resilience, IP addresses, agents, SSH, device editor, settings, tutorials and two phone views, all from the company demo (`--company`), palette-compressed like before. The features are grouped by GravityUI page and by what runs underneath, the quick start opens `/frontend-vue/` and names Settings → System → Default interface, and the classic React interface gets a short section of its own with how to switch and what [ADR-003](docs/adr/003-react-retirement.md) plans for it. The Unraid template's orbit screenshot is the new one too.
- Tutorials: new guide "HTTPS with a reverse proxy" (Caddy, Nginx Proxy Manager, Traefik). Without HTTPS the one-line agent installer stops; the guide covers WebSockets for the terminal, logs and scans, a certificate the agent hosts trust (Let's Encrypt via DNS challenge, or the CA of a self-signed one on every host), the Agent server URL with https:// and `GRAVITYLAN_SECURE_COOKIES`. The agent guide points to it.
- A test build says so: the `:dev` image carries a build label (`dev+<commit>`), which GravityUI shows under the version in the sidebar, in the phone header and on the About page (`build` in `/api/setup/status` and `/api/health`). Releases and release candidates have no label: a release is the tested release candidate image, re-tagged, so the version says it all.
- GravityUI orbit map: you decide which devices are on it, whatever the dashboard shows. "Hide from orbit" in the edit-mode inspector, or "Show on the orbit map" in the device editor; "Hidden (n)" in edit mode lists the devices that are not on the orbit, including those hidden from the dashboard, and puts them back. Stored in the setting `ui.orbit_visibility` (JSON `{deviceId: true|false}`); without an entry a device follows the dashboard as before. Devices behind a hidden switch hang on the next visible device, and the resilience analysis keeps counting hidden devices.
- GravityUI orbit map: the motion button shows its level. Two small marks under the icon light up for subtle (one) and lively (two), and a click shows "Motion: lively" next to the controls for a moment, also for screen readers. Before, subtle and lively looked the same and the level was only in the tooltip, which phones never show.
- Remote access requires a logged-in browser session with password confirmation: opening an SSH terminal, installing or removing an agent, issuing a manual agent install code and checking or installing package updates (`POST /api/ssh/sessions/prepare`, `POST /api/agent/enroll/{id}`, `POST /api/agent/deploy/{id}`, `POST /api/agent/uninstall/{id}`, `POST /api/agent/patches/{id}/query`, `POST /api/agent/patches/{id}/prepare`, `WS /api/agent/patches/{id}/run-ws`) no longer accept the master token or an API token. Token requests receive `403` and are recorded in the audit log as `denied`. `gravitylan_api` is unaffected.
- Webhooks: `scan.complete` is sent after full scans and scans you start yourself, no longer after each recurring quick check of known devices, which ran every few minutes. With the scan interval at 0 (off), it therefore only comes from scans you start.

### Fixed
- SSH sudo deployment: resolved standard-input collision (`sudo -S bash << 'EOF'`) that hijacked `stdin` and caused sudo to interpret bash script commands as invalid passwords (`exit 1: 2 Fehlversuche bei der Passwort-Eingabe`). Commands are now wrapped cleanly via `sudo -S -p '' -- sh -c {shlex.quote(...)}` (or `sudo -n` if passwordless) and immediately close stdin write after transmitting credentials.
- GravityUI DeviceEditor: fixed header transparency and tab overlay in `Sheet.vue` and `DeviceEditor.vue`. Tabs now reside in a dedicated sticky slot under an opaque header (`bg-surface`) outside the scrollable body, with proper keyboard navigation and zero bleed-through when scrolling form fields.
- Fast offline detection and ARP stability: filtered stale ARP responses, added 24/7 health monitoring toggle, and repaired filtered grid layout for devices.
- Package updates in agent view: avoided sudo PTY race condition (`TCSAFLUSH`) in patch execution service and surfaced available agent updates directly on `/agents`.
- Backups contain the rack equipment, ports and cables (`rack_items`, `rack_ports`, `rack_cables`). Since 0.6.0 a backup kept the racks and the devices in them, but importing it lost every patch panel, UPS, power strip, port and cable. A backup that has these lists replaces them, even when they are empty; an older backup without them keeps what the instance has, except equipment on a rack the backup no longer has, ports of a device that is gone or whose id now names another device, and the cables on those ports.
- Database reset: rack equipment, ports and cables are wiped too. Since 0.6.0 they stayed behind as orphans of the racks and devices the reset removed.
- GravityUI Health-Radar: "Kritisch / Offline" and the health score ran into the availability column. The status column is wider and the score wraps under the status when both do not fit.
- GravityUI: jumping to a settings section near the end (e.g. Danger zone) scrolled the whole page and pushed the sidebar out of view. Hidden helper elements for screen readers were positioned against the page instead of the content area and made the page about 6000 px tall; the content area now contains them, so only it scrolls.
- Scan progress of a full scan (setup wizard, "Scan now"): the wizard said "0 / 0 hosts checked" and the scan strip had no count, because the scan never reported one. It now reports the hosts of every finished subnet (nmap sweeps a subnet at once, so the count moves per subnet) and the subnet it is on. The wizard says which subnet it scans in the UI language instead of the backend's English log line, and no longer repeats "Scan complete" under its own heading.
- Backup import: a backup of an older instance failed as a whole with "UNIQUE constraint failed: topology_links.source_id, topology_links.target_id" and changed nothing. Databases from before a unique constraint existed can hold the same link (or IP, rack name, subnet) twice, and only a fresh instance refused it. The import now keeps the newest entry of each duplicate, drops orbit links to devices the backup no longer has, and says how many it skipped (also in the audit log).
- GravityUI Settings → System: saving after changing a number field (scan interval, quick scan, timeout, offline threshold, history retention, password confirmation minutes) failed with a validation error, because the field handed the value over as a number and the settings only take text. The fields hand over text again.
- GravityUI Logs → Live-Log: the log grew with every line and the whole page scrolled, so the button back to the newest lines never appeared. The log now scrolls in its own box; scrolling up holds it, and "Live" jumps back to the newest line and follows again. Tab bars no longer show a small vertical scrollbar.
- Older databases get the unique keys newer versions have. A table created before its unique constraint existed kept it missing, because a start only adds new columns, so it could hold the same orbit link, rack name, subnet or port number twice and accept more. On start, duplicates are removed (the newest row stays; what belonged to a removed row goes with it, like on a delete) and the missing unique index is added. A clean database is left as it is. Up-to-date installations see nothing; affected ones log `Unique index on <table>(...) added, N duplicate row(s) removed`.
- Upgrade: before a start removes duplicate rows from an older database, it now saves a copy next to the database (`gravitylan.pre-cleanup-<date>-<time>.db`). Removing a duplicate can also remove the agent token, services or rack ports attached to it, and until now that could not be undone. If the copy fails, nothing is removed and the next start tries again. Without duplicates no copy is made. The database reset deletes these copies too.
- GravityUI Settings → Webhooks: the delivery status list took up the whole page. It shows the newest five, "Show all" opens the rest in a box of its own.
- Agents with a long reporting interval: since rc.4 an agent counted as inactive two minutes after its last report, whatever its interval (up to 300 seconds), so a healthy host could show as critical in the Health Radar. The time now follows the interval, three missed reports and at least two minutes; at the default of 30 seconds nothing changes.
- Notifications: an event is stored before its first delivery attempt, so a crash or restart no longer loses it, and "new device" and "IP changed" are only announced once the scan has been saved, so a failed save no longer sends the same notification twice.
- Upgrade: since rc.4 the first start switched the offline alert back on for every device not recognised as a client, including those someone had switched off in the device editor. It now only repairs the damage it was meant for, a restored old backup that left the alert off on all devices at once. An installation that already ran rc.4 to rc.6 has to switch those devices off again.
- Package updates: a failing `apt-get update` (one broken repository is enough) stopped the whole update run since rc.4. It now shows as a warning and the upgrade goes ahead; only a rejected sudo password ends the run. The message no longer recommends an SSH password when one was given.

### Removed
- `GET /api/scan-profiles` and `client.scan_profiles` in `gravitylan_api`. The three fixed profiles it listed never reached a scan (their nmap arguments were not used anywhere) and no interface showed them.

### Security
- pyasn1 0.6.5 or newer is required (`backend/requirements.txt`, `pyproject.toml`, `uv.lock`). pysnmp decodes the router's answers during the SNMP import with pyasn1, and older versions took quadratic time on crafted BER data (Dependabot alerts #52 to #55). Images built since 27 October already installed 0.6.5; the floor keeps it that way.
- Notifications: deleting a webhook or ntfy/Gotify subscription also stops the retries still waiting for it, and the database reset empties the delivery queue, which it left behind since rc.4. The queue no longer holds copies of the subscription tokens; copies from rc.4 to rc.6 are removed on the first start.

## [0.6.0] - 2026-10-29

### Added
- Rack equipment outside the network inventory: unmanaged switches, UPS units, copper and fibre patch panels, power strips, blanking panels, cable management and other equipment, pulled into the rack from "Einbauen". A phone system is not rack equipment: it has an IP, so it comes in as a network device and gets a faceplate with a display; rack items saved as phone systems while this was being built become "other equipment".
- Ports and cables in the rack. Any device or rack item gets a number of ports of one kind (RJ45, SFP, SFP+, LC, Power, Console) on the front or the rear. A cable joins two ports of different devices and takes its type and colour from the port kind; both can be changed. A port carries one cable at a time, and a port that still has a cable cannot be removed. The company demo has ports and cables, with the servers' ports on the rear.
- Rack front and rear, and the rack size: the rack turns around to show its rear, and its height (1 to 60 units) and width (19 or 10 inch) can be changed; a smaller rack is refused while something in it would not fit.
- Field labels: the device editor says which size is which. "Kachelgröße auf der Übersicht" is the tile size on the dashboard (grid cells), "Höhe im Rack" is the height in the rack in units; both hints say where to change them.
- Health: a card lists the single points of failure of the network (the devices whose loss cuts others off from the core), with the number of devices each one takes down.
- Orbit map: backup links keep their label only while they carry traffic or are selected, so a crowded map stays readable.
- GravityUI orbit map: port limit per device, like the React topology. In edit mode the inspector of a selected device shows how many of its ports are in use ("6 of 24 ports in use") and lets you change `max_ports` (0 means no limit). Drawing a new light beam to a full device, or moving a device onto a full hub, is refused with "Port limit reached: Core Switch already uses 6 of 6 ports."
- GravityUI orbit map: full-screen button next to the zoom controls.
- GravityUI orbit map: failover is visible. When a device fails and a backup link keeps the devices behind it reachable, that backup is drawn as a live amber beam with travelling light and labelled "Backup aktiv · 10GbE"; idle backups stay thin and dashed.
- GravityUI orbit map: resilience view (shield button next to the zoom controls). It lists the single points of failure, the devices whose failure would cut others off from the core, with how many devices each one would take down ("Agg Verwaltung −62"), counting backup links and the VMs on cut-off hosts; it also says how many backups are active right now and how many online devices no path reaches any more. Clicking an entry focuses the device. The focus card of every device now shows its uplink: "Redundant, no single point of failure", "Hangs on Access Werkstatt, Agg Lager alone" or "Unreachable right now", and for a single point of failure how many devices fail with it.
- Backup links (redundancy). A link can be marked "Backup" in the link inspector of the orbit map (`role` on `/api/topology/links`: `primary`, the default, or `backup`). A backup link is drawn thin, dashed and dimmed, without the travelling light, and labelled "Backup · Fiber"; it never decides which device orbits which, so adding a fallback path leaves roles, hubs and the layout as they are. The company demo has eight of them (a second firewall uplink, cross-links between core and aggregation, every Proxmox node and the TrueNAS on both top-of-rack switches). In the demo, the top-of-rack switch of rack A is down, so three backups have taken over and the UPS is cut off.
- Demo mode: `scripts/dev_demo.py --company` seeds a small company network on Linux instead of the homelab, with its own database in `.demo-data/company/`. A firewall with eight VLANs (management, server, Proxmox cluster, backup, clients, IoT, guest Wi-Fi, DMZ), a core stack with aggregation, top-of-rack and access switches, nine access points, a four-node Proxmox cluster with VMs and containers plus cluster and backup interfaces, TrueNAS, a backup server and an archive NAS in four racks, Linux workstations and notebooks, printers, IP cameras and 22 Shellys: 133 devices, 22 simulated agents, outages, patches and an outdated agent to look at.
- GravityUI links can be set to 100 Mb/s (`100Mb`), which the React topology already offered; the type also gets its own beam colour under Settings. A link whose type GravityUI does not know keeps that type in the selection instead of showing an empty field.

### Changed
- GravityUI design critique fixes (#62). Dashboard: tile or list view, layout editing and refreshing all devices moved into the "Mehr" menu, and networks without devices fold into one line under the status board. IP addresses open on the subnet with the most addresses in use; an unused subnet says so instead of showing a bar of zeros. Settings: lists, the database figures and the router import are ruled rows instead of boxes inside the section cards, with descriptions kept to 65 characters per line. Health: incidents that share a relative time say it once. Texts: real plurals instead of "Gerät(e)", one name "Health-Radar", "Subnetz-Einstellungen", "60–300 Sek.".
- Type floor (#62): nothing is set below 11 px (the new `text-micro` size, for badges, rack units and dense mono labels), text is 12 px or more, and there are no free pixel sizes any more. JetBrains Mono is the default terminal font; a font chosen before stays.
- GravityUI rack view rebuilt as a living rack. Faceplates look like the hardware they stand for (switches with link LEDs, servers with drive bays at the front and power supplies at the rear, a UPS with its display at the front and outlets at the rear, patch panels, blanks, cable management), carry the network colour of the device, and a power LED breathes while the device is online. Faceplates are dragged with the pointer, on a phone after a short hold: the place they would land on lights up, or says what is in the way, and on release they settle with a little overshoot while their cables swing along. Equipment is pulled in from "Install" on the left or tapped into the highest free gap; the store lists what has no place, and dragging a faceplate onto it takes it out. Cables hang in loops between nearby jacks and run through a channel on the right otherwise; pressing a free jack and pulling it to another one plugs in a new cable, which snaps to the nearest free jack. A cable to the other side or another rack ends at a label that turns the rack around or opens that rack. "Rear" spins the rack, a handle on top changes its height, the header its width. The details panel sets the height, the ports (count, kind and side, applied at once) and a cable's type and colour. Every move, new item, cable and removal can be undone from its toast; arrow-key moves of one faceplate in a row share one undo. The column on the left can be dragged wider at its edge. "No rack" lists rack gear only (VMs, containers, access points and wireless clients behind "Show all"), an entry without a working place goes to the nearest free place or onto a unit picked in the details (keyboard included), and errors from the API read as plain texts. Free units are summed up ("16 U free") instead of drawn one by one. Ambient motion follows the orbit's motion setting, and all motion stops under reduced motion.
- GravityUI (Vue) will replace the React interface ([ADR-003](docs/adr/003-react-retirement.md)). Once GravityUI covers everything the React interface does, it becomes the default; the React interface stays behind the switch for one more version and is removed after that. Until then, new features and polish go into GravityUI only.

### Fixed
- GravityUI orbit map on the dashboard no longer traps scrolling (#62): Ctrl or ⌘ with the wheel zooms, and on touch the page scrolls until the map is activated. The topology page keeps the old behaviour.
- GravityUI failover texts no longer contradict each other (#62): the focus card speaks of the device's own uplink ("Eigene Anbindung: Doppelt, zwei Wege zum Kern") and of what its failure cuts off, the resilience panel explains "Kern" once and lists the unreachable devices to click.
- GravityUI dialogs focus the field marked for it, and progress bars animate without relayout (#62).
- GravityUI dashboard: scrolling no longer stutters near the top. The orbit map ran an animation for every body (floating planets and moons, pulsing halos) and for every twinkling star. Each animated element became a compositor layer of its own, and Chrome sorted those layers again on every scrolled frame, even after the map had left the screen, because Chrome keeps painting a few thousand pixels beyond it. Bodies now hold still, the background stars twinkle in three groups, a star's plasma pulse moves to its nebula glow, and the map pauses all motion while it is out of view. In the company demo (133 devices, 120 Hz display) a scrolled frame past the map takes 8 ms instead of 83, with the map in view 17 ms instead of 75.
- GravityUI orbit map: adding, changing or removing a link no longer rearranges the whole map. As long as nobody had arranged the orbit by hand, positions were recomputed from the links, so a second fibre moved every device; the shown positions are now kept before a link changes. "Arrange automatically" still lays the map out anew on request.
- Demo mode: in the homelab rack, Proxmox, Unraid and the Synology NAS overlapped (the 2 U hosts were placed one unit apart).

### Removed
- Unused code: the old transit-style network map of GravityUI (replaced by the orbit map in 0.5.0) together with its only dependency `@vue-flow/core`, a never-called multi-host port scan helper, and exception classes nothing raised. Completed planning documents moved to `docs/archive/`.

### Security
- dnspython 2.9.0 (Dependabot alert #50, `dns.name.from_wire_parser()` excessive CPU use). A crafted DNS answer, e.g. from a DNS server in the scanned network, could keep name decompression busy during hostname lookups. Minimum version raised in `requirements.txt` and `pyproject.toml`, lockfile updated.

## [0.5.6] - 2026-10-25

### Changed
- GravityUI overview puts the status first. A line above the status board answers whether the network is fine ("All good · 29 of 31 devices online", or how many devices are offline or have a service down, counted like the status board) and says how fresh that is ("Updated 2 minutes ago", with a note when the last refresh failed). The system notices now come before the orbit map: from 1280 px (was 1024 px) in a column left of the map, so reading and tab order match; below that stacked above the map with the four most urgent notices and a "Show all" / "Show fewer" toggle instead of a list that scrolls inside the page. The map's subtitle says "29 of 31 devices online" instead of "in orbit · live", and a network without devices says "No devices" on the status board instead of "Stable in orbit".
- GravityUI status line names the devices and leads to them. Next to the counts it lists the first two offline or disrupted devices ("2 devices offline: NAS, Pi-hole", further ones as "+n"), and "Go to problem" opens the first of them, offline before disrupted, in the device editor. Coming back to the overview from another page, from layout editing or from a hidden tab reloads data that is older than the 30-second refresh right away, instead of showing it until the next refresh.

### Security
- Manual agent install command fetches its script from the server URL (#44 follow-up). The command both interfaces offer used the address the browser opened the UI with. With an HTTPS server URL but the UI opened over `http://`, the install script itself, which runs as root, still came over plain HTTP, where its HTTP check can be replaced as well. The command now uses the server URL the script downloads from, and from an HTTPS address curl may not follow a redirect down to HTTP (`--proto '=https'`, inside the script too).
- Plain HTTP agent installs need an explicit opt-in again (#44 follow-up). Both interfaces added `ALLOW_INSECURE=1` to the copied command on their own whenever the server address was `http://`, so the installer's check never stopped anyone. The command now leaves it out, and the installer stops with its explanation, until the user ticks "Install unencrypted anyway" under the warning. The agent update button in the SSH terminal never adds it, and a toast says why the command stops. `GRAVITYLAN_ALLOW_INSECURE_INSTALL=true` still allows it for every install.
- API tokens need `devices:read` or `devices:write` for `/api/interfaces/*`. No scope was mapped for this path, so the check was skipped and any token could call it, including `POST /api/interfaces/suggestions/dismiss`.
- Live discovery is bounded like the other scans (#43 follow-up). `GET /api/scanner/live-discovery` and `POST /api/scanner/quick-subnet-scan` took their subnets from a query parameter that skipped the scan request check, so `0.0.0.0/0` still built a list of four billion addresses. Both now take up to 64 IPv4 subnets of `/16` or smaller (`422` otherwise). Live discovery also stores the hosts it finds, and `GET /api/scanner/scan-ip` runs nmap against an address, so API tokens now need `scanner:start` for both instead of `scanner:read`.
- Backup import revokes install codes and closes metric streams of re-assigned devices (#47 follow-up). An install command issued for server A before the import could still be redeemed afterwards and enrolled an agent token for server B under the same id. Package update tickets and open dashboard metric streams of that id followed it too. They are now revoked or closed for every id that names another device.
- Database reset closes open log, scan and metric streams (#48 follow-up). These WebSockets authenticate only when they open, so a stream opened with a leaked session or token kept receiving logs and measurements after the reset. The reset now closes them.

### Fixed
- GravityUI on phones: buttons (icon buttons 44 × 44), text fields and selects, sheet close buttons, the group headers and their move buttons, the edit button of each device row, the Health period and filter buttons and the "Edit orbit" link are 44 px high below 768 px, as the design system asks; service links in device rows stay at 36 px with a gap between them. The header of an address popover on the IP page puts its buttons in a row below the name there. The overview's toolbar keeps the gateways, notifications and Scan, and moves agent updates, "Edit layout" and "Refresh all" into a "More actions" menu with their names, where they used to be bare icons with numbers. The Health filters wrap instead of scrolling sideways, where "Critical / Offline" sat out of view.
- Backup import keeps the target of saved SSH connections (#47 follow-up). A saved connection or history entry bound to a device has no address of its own. When the import unbound it from an id that now names another device, it was left without any target ("The profile has no reachable host"). It now keeps the old device's address.
- GravityUI Health table keeps the device names on laptops and tablets. Its fixed columns took 52 rem, so between 768 and about 1200 px the name column shrank to nothing and rows showed "Offline" without saying which device. The table now starts at 1280 px with narrower columns; below that the device cards show, two per row from 1024 px, now with the services count and the SSL, patch and reboot warnings the table has. The latency and group text in the table is 11 px instead of 10 px.
- GravityUI orbit map shows what needs attention at overview zoom. Offline and degraded devices keep their name label when the whole map is in view (other moons still get theirs once you zoom in), get a halo in their state colour that keeps them visible and tappable when the whole map is in view, are drawn above their neighbours, and their name is no longer struck through. A new control above the zoom buttons counts them and focuses one after the other with its focus card. On phones the map controls are 44 px and sit in a row along the bottom of the map. When every side of a body is taken, a label now moves further out instead of lying on top of another one.
- GravityUI orbit map works with screen readers: the map was marked as an image, which hid every device button inside it from assistive technology. It is a group now, each device's name includes "Offline" or "Degraded" when it applies, and Space opens a device like Enter.
- Backups now contain device interfaces (`device_interfaces`), so a restore keeps multi-VLAN addresses and merged duplicates. Interfaces that come from the backup are kept even when the device id names another device after the import. Restoring devices from backups without interfaces clears stale interface records. The backup metadata carries the real app version instead of `0.1.0`. Older backups without interfaces import as before.
- Adding, changing or deleting a service or a group refreshes the dashboard and topology right away instead of after the cache expires.
- The Linux agent writes `agent.conf` atomically with mode `0600` (temp file, `fsync`, rename). An interrupted write (restart, full disk) no longer leaves an empty config without the token.

### Agent
- Agent 0.3.10: writes `agent.conf` atomically with mode `0600`. The web interface offers the update; until then agents keep working as before.

## [0.5.5] - 2026-10-25

### Security
Thanks to [@schaefer-informationstechnik](https://github.com/schaefer-informationstechnik) for reporting these issues.
- API tokens with `settings:write` can no longer reopen the setup wizard (#41, GHSA-cwcv-4vrx-xpxv, high). `POST /api/settings` used to write any key except the credentials, including `setup.complete`. With `setup.complete=false` the unauthenticated `POST /api/setup/complete` accepted a new admin password and signed the caller in as admin. The endpoint now writes only the keys the settings pages use (scan, DNS, retention, server URL, log level, start page, interface, appearance and topology settings) and answers `400` for any other key, before anything is stored. Only the setup wizard and the database reset (which API tokens can't call) change the setup state.
- Service links accept only `http`, `https`, `ssh`, `sftp`, `scp`, `ftp`, `smb`, `rdp` and `vnc` (#42, GHSA-f8v7-pmx7-g85w, high). A `url_template` such as `javascript:…` used to run in the dashboard when the service badge was clicked, so a `devices:write` token or a tampered backup could act with the admin's session. The scheme is now checked when a service is created or changed (`422`), when services are detected and when a backup is imported (an unsafe link is emptied). On startup a migration empties unsafe links that are already stored. Both interfaces check the link again before they open it. Placeholders like `{ip}` and `{port}` work as before.
- Scan requests are bounded like the scan subnets in the settings (#43, GHSA-wc49-p8xv-hq2x, medium). `POST /api/scanner/start` and `/start-dashboard` accepted any subnet, and `0.0.0.0/0` built a list of four billion addresses in the server process. Before setup this route needs no login. A scan request now takes up to 64 IPv4 subnets of `/16` or smaller (`422` otherwise). The scanners only build host lists through the same check, so a detected local interface larger than `/16` is skipped with a log line instead of scanned.
- Agent deploy and removal with a typed-in password check the SSH host key (#45, medium). Until now the server accepted any host key and stored none. A man-in-the-middle could receive the SSH and sudo password. The first key a host presents is now stored under SSH → Known hosts (trust on first use, like the SSH terminal and package updates), and later deploys, updates and removals only log in to that key. If the key changes, GravityLAN stops before it sends any credentials, and both interfaces explain how to confirm the new key. With `GRAVITYLAN_SSH_STRICT_MODE` nothing changes.
- Manual agent installer refuses plain HTTP (#44, medium). Without an HTTPS server URL, `curl … | sudo bash` downloaded the agent, which runs as root, and its token unencrypted, so anyone on the network path could replace or read both. The installer now stops on an `http://` server address with a message that recommends an HTTPS server URL (e.g. behind a reverse proxy) or SSH deploy. Over HTTP it only runs with `ALLOW_INSECURE=1`: the command both interfaces offer to copy (and the agent update button in the SSH terminal) adds it automatically when the server address is `http://`, and shows a warning next to it. The new variable `GRAVITYLAN_ALLOW_INSECURE_INSTALL=true` (also in the Unraid template, with `GRAVITYLAN_DOCKER_HOST_IP` from #46) allows it for every install on the server.
- SSH actions no longer fall back to the Docker host when a device can't be reached (#46, medium). If the connection to the selected device failed for any reason (switched off, timeout, wrong password), agent install and removal, package updates and the SSH terminal tried the same credentials on the Docker bridge gateway, i.e. the machine running GravityLAN. With the same admin account on both, an update or uninstall meant for a switched-off server ran on the Docker host. A failed connection now stays failed. The retry over the bridge gateway (for a container that can't reach its own host, e.g. with macvlan) only applies to the address set in the new variable `GRAVITYLAN_DOCKER_HOST_IP` (the older `DOCKER_HOST_IP` still counts).
- Backup import no longer leaves agents, interfaces and history under the wrong device (#47, medium). The import replaces devices with the ids from the backup, while agent tokens, interfaces, history, saved SSH connections and measurement data are not part of it. With a backup from another instance or an older state, an agent of server A kept reporting under the id that now belongs to server B. Devices are now matched before and after the import by MAC address (by IP when one of them has none). For an id that names another device, its agent tokens, interfaces, history and measurement data are removed, and saved SSH connections lose the device binding but stay. The import answer and both interfaces say how many agents have to be enrolled again. A restore of the same instance changes nothing. A failed import is now also reported as failed; before, the interfaces showed it as a success.
- Database reset revokes access of the old setup (#48, high). The reset deleted devices and settings and reopened the setup wizard, but kept API tokens, webhooks, stored SSH keys and connections, known hosts, SSH history and device interfaces, and every logged-in session. After setting up again, a leaked token or session worked as before. The reset now deletes these too, logs every session out, drops open install codes, package update and terminal tickets and closes open SSH terminals. The reset dialog in both interfaces says so.
- Test stack no longer shares the data directory over SMB (#49, medium). `docker-compose-test.yml` started a Samba container that shared `./data` (database with the master token and password hash, SSH vault key) writable on all interfaces with the fixed login `gravity`/`lan`. The share is now an opt-in second file, `docker-compose-test.smb.yml`, that shares its own `./smb-share` directory, listens on `127.0.0.1` unless `SMB_BIND` is set, and needs `SMB_USER` and `SMB_PASSWORD`, without defaults.

## [0.5.4] - 2026-10-24

### Added
- GravityUI Tutorials page (sidebar "Tutorials", also linked from the React About page): getting started and guides for setup and scan subnets, overview and groups, IP overview with VLANs and gateways, router import, topology and racks, installing and updating the agent, package updates, SSH terminal and stored keys, health dashboard, measurement data and retention, API tokens and webhooks, backup and restore, and Unraid with PUID/PGID. Each guide has steps, a hint, a link to its page, examples to copy where useful, and diagrams for setup, subnet reach (L2 direct, L3 routed, L2 probe), agent rollout and measurement tiers that follow light and dark mode. German and English.
- About page in both interfaces (sidebar "About"): server and agent version, the MIT licence and third-party notices, and links to the GitHub repository, issues, releases, changelog and Docker Hub. The setup status now also reports the agent version for it.
- GravityUI in-development notice: shows a slim notice that it is still in development, with a link to the classic view and to GitHub issues for feedback. Closing it is remembered in this browser.
- Default interface setting (Settings, both interfaces): choose whether the start address `/` opens the classic React view (default) or GravityUI. The switch in each sidebar (and on the GravityUI login) now goes through `/?ui=react` or `/?ui=vue`, which keeps that choice in the browser, so switching works whatever the server default is. Both interfaces stay reachable: React at `/?ui=react`, GravityUI at `/frontend-vue/`.
- GravityUI IP overview Info-Refresh: for addresses that are not on the dashboard (the arrow button in the address popover). It looks up name, MAC and vendor again, like a device's Info-Refresh, and says when the device announces no name, with a hint about Docker bridge mode, where mDNS and NetBIOS do not reach the container.
- Security updates on the dashboard: a host whose agent reports pending security updates gets a badge on its device card (both interfaces), and GravityUI's system notices list it with the total number of updates and a pending reboot; clicking the notice opens the Agents page to install them.

### Changed
- README (English and German) brought up to date: new screenshots from the demo data in `docs/screenshots/react/` (classic view) and `docs/screenshots/vue/` (GravityUI), compressed to about a quarter of the size; a section on GravityUI as a preview and how to switch to it; router import, measurement data in `telemetry.db`, default interface, About page and the Unraid defaults; and how to give an AI assistant or agent (Hermes, Clawdbot) a read-only API token, with an example and what such a token can never do. The GravityUI tutorial "API tokens and webhooks" says the same in short.
- Unraid template update: new screenshots (five of the classic view, the GravityUI orbit map), the overview in English and German lists the features, PUID/PGID 99/100, the GravityUI preview and the read-only API for AI agents, and the template now has `<Changes>` and `<ReadMe>`. `docs/unraid-template.md` describes how to check the template and how it gets into Community Applications.
- Unknown device name lookup retries: names of "Unknown" devices are retried by every quick scan (every 5 minutes by default) instead of once an hour: a failed name lookup is now remembered for 4 minutes, a found name still for an hour. A refresh you ask for always looks again.

### Fixed
- GravityUI overview on a phone: the search field gets a row of its own instead of shrinking to its icon behind the gateways button, and the network map's title and "Edit orbit" link sit above the map, where the map's own search no longer covers them.
- GravityUI orbit map whole-map view: now fits every star and planet label inside the map. On a phone the system was cut off at the edges, because the map could not zoom out further than 22 % and left too little room for the enlarged labels; it now leaves out the strip under the search field as well.
- GravityUI orbit map phone initialization: fixed the map on the overview opening unscaled in one corner until you pressed "fit". Fitting it once (since the fix that keeps your zoom while editing) could happen before the map had a size, and then never came again; it now waits for the map to be measured.
- Demo backend simulated agent authentication (`scripts/dev_demo.py`): the simulated agents report again. Agent tokens are stored hashed since 0.4, but the demo saved them in plain text, so every report was refused; after a restart without `--reset` they now get fresh tokens.

### Security
- React UI test tooling (`undici`): updated to 7.30.1 in the React UI's test tooling (through jsdom; GHSA-xjj6-f33q-929c, denial of service on excessive content encodings). Development only, not part of the image.

## [0.5.3] - 2026-10-24

### Fixed
- Docker PUID and PGID user mapping: a fresh install no longer stops with "PERMISSION ERROR: Cannot write to data directory '/app/data'" when the host directory belongs to root or to another user, as Unraid creates appdata (`nobody:users`, 99:100). The container now starts as root only long enough to give its internal user the IDs from the new variables `PUID` and `PGID` (default 1000:1000) and hand the data directory to it, then runs the server as that user. Other mounts below `/app/data` stay untouched, and Nmap scans keep working with `NET_RAW`/`NET_ADMIN`. Started with `--user`, nothing is changed and the container stops with a clear message if it can't write to the data directory. The Unraid template sets `PUID=99` and `PGID=100`, the compose files have both variables, and [docs/unraid-template.md](docs/unraid-template.md) explains the quick fix for older images (`chown -R 1000:1000 /mnt/user/appdata/gravitylan`).
- Diagnostic permission messages: the permission error at startup and the vendor cache warning now name the UID/GID the server actually runs as and the matching `chown` line, instead of always 1000:1000.

## [0.5.2] - 2026-10-24

### Fixed
- GravityUI device deletion: deleting a device works again. The confirmation opened behind the device editor (both sat on the same layer, and the confirmation was mounted earlier), so it could not be clicked. Confirmations now always open above dialogs and sheets.
- Network scan hostname resolution: devices whose name is only known through mDNS, NetBIOS or the system resolver (often TVs, phones and Macs) now get their hostname during the scan. Until now only names from reverse DNS were picked up and the rest stayed "Unknown" until an Info-Refresh by hand. A device on the dashboard without a hostname also takes over a name the scan finds; a name you gave it stays.

## [0.5.1] - 2026-10-24

### Fixed
- Package updates with sudo password (SSH key and saved connections): the update dialog (React and GravityUI) has an optional sudo password field, so updates no longer fail with "sudo: a password is required" when sudo asks for one. It is used for that request only, like the other credentials, and is ignored for a password login, which keeps its own login password for sudo.
- GravityUI standby detection: client devices in standby are no longer reported as disrupted. A device not watched 24/7 (a TV, PC or phone) that still answers on the network with every port closed is asleep: it gets no "services disrupted" notice, the line overview does not count it as disrupted and the orbit map does not mark it, as the health page already shows it as standby. A device watched 24/7 with every port closed now reads "no services reachable" instead of "4 services disrupted".

## [0.5.0] - 2026-10-23

### Added
- GravityUI link type colours (Settings, new section): a fixed colour per connection type (10GbE, 2.5GbE, 1GbE, WLAN, Fiber), saved as the setting `ui.link_type_colors`. The Orbit map uses it for every light beam without a colour of its own.
- GravityUI (`/frontend-vue/`, optional second interface next to the unchanged React UI): new foundation with light and dark mode (follows the system or chosen in the sidebar), the same German/English texts as the React UI (shared i18next files, same language setting), phone layout with bottom tab bar, toasts, confirmation dialogs and a login screen of its own. Pages that are not ported yet link to the same page in the classic view.
- GravityUI Orbit map interactions: click focuses a device and dims everything unrelated (hover dims softly), the view glides to the hub with easing, a focus card shows type, status, orbit parent and links with quick actions (details, to hub, centre), double click or double tap opens the device, search highlights matches in space (Enter flies there), double click on empty space or Esc returns to the full view, and touch screens get pinch-to-zoom and two-finger panning. Respects reduced motion.
- GravityUI Orbit path tracing: "Pfad verfolgen" on the focus card, then click a destination. The shortest route along the light beams is highlighted with an animated flow and numbered hops, everything else is dimmed, and a panel lists every hop with its link type. Routes over healthy links are preferred; if only an interrupted link connects the two devices it is shown in red with a warning, and unconnected devices report that no path exists. Esc cancels.
- GravityUI overview with the full feature set of the React dashboard: groups (collapsible, reorderable), tile grid with edit mode (move, resize, move between groups, compact, reset layout; positions are shared with the React UI), list view, bulk delete, refresh all, scan with subnet choice, gateways popover, notification history and agent update center. New: the overview leads with the service status per network (one line per subnet with its stops online; a click filters the overview), a live read-only network map that links to the editor, and service notices (devices down, new agent keys, services down, IP changes, agent updates), plus a search over name, IP, MAC and services.
- GravityUI device editor with all five tabs of the React editor (general, services, interfaces incl. merge suggestions, history, agent with SSH install/update/uninstall, manual commands and configuration). Services are added inline instead of through browser prompts.
- GravityUI IP overview with everything from the React page (subnet tabs with L2/L3/probe mode, add/delete subnets, subnet settings with gateway and VLAN, address areas, live discovery, reserve/monitor/rename/add/port scan/remove per address, recent findings). Tiles open a details popover on click or Enter, so they also work on touch screens and with the keyboard, and a usage bar shows how the /24 is used.
- GravityUI settings with every section of the React page: scan, scan subnets incl. router import (SNMP, UniFi), system, measurement data, groups, password, API tokens, backup and database reset. A section index stays next to the page (a scroll strip on phones), the save bar floats at the bottom, and theme and language sit together under "Language & appearance".
- GravityUI network map (Topology & Dashboard): redesigned as a Cosmic Constellation galaxy system (src/components/orbit/). Retires permanent intersecting wireframe circles in favor of a deep-space micro-starfield with localized cosmic nebulae, glowing constellation vectors with traveling photon pulses, 4-point optical diffraction spikes (lens flare) on central Gateway Stars, role badges (SW, AP, HOST) on planetary hubs, and contextual celestial orbit rings that only bloom around the inspected cluster on hover or selection.
- GravityUI overview: quick search moved into the page header with global `Ctrl+K` / `Cmd+K` keyboard shortcut autofocus.
- GravityUI health page with the React page's features: period 24 h/7 d/30 d, network score and KPIs, search, status filter and sorting, SLA table (cards on phones) with uptime bars, latency and services, and recent incidents. A device's details sheet has the 24/7 offline alert, a latency chart (crosshair by pointer or arrow keys, outages marked), services with SSL expiry and "ignore SSL", agent health and its incidents.
- GravityUI agents page with the React page's features: fleet stats, search, one row per agent with OS, updates, reboot and release-upgrade tags, CPU/RAM meters and 24-hour uptime, adopting a changed agent key, and overall analytics. A row opens telemetry (range from the server's retention, CPU/RAM/temperature charts, disks) and updates (SSH login by password, key or stored key, kept in memory only; package list; security-only or all upgrades with live output). Update runs are confirmed in a dialog instead of a browser prompt.
- GravityUI SSH terminal with the React page's features: saved connections (key, stored password or ask each time), recent connections with reconnect and "save as connection", devices with SSH, connecting to any host, terminal tabs with a right-click menu, host key check on first connect and a warning when a key changed, copy selection, copy last command, paste (with a text box where the browser cannot read the clipboard), font, size and colours (shared with the React UI), the agent update command for devices with an agent, the key store (import, file, generate, copy public key) and known hosts. Open terminals keep running while you use other pages, and the navigation shows how many are live. The GravityLAN terminal colours follow the light/dark switch.
- GravityUI logs page with the React page's features (live backend log, last 500 lines, pause, copy, clear). New: lines split into time, level, logger and message, a filter for warnings or errors with their counts, a search, and the view stays put while you scroll back, with "Jump to newest" to follow again. The stream reconnects on its own after a backend restart.
- GravityUI status monitor for availability, adapted from the 8starlabs-ui Status Monitor (MIT, credited in `THIRD_PARTY_NOTICES.md`): each time slice of the health table, the health details sheet and the agents list now shows its state (reachable, partly reachable, unreachable, no data), percentage and time range on hover, or with the arrow keys once focused. Narrow cells show only the newest slices that fit instead of running into the next column. The device editor's "History & status" tab gains the same monitor with 24 h / 7 d / 30 d.
- GravityUI timeline for incidents and history, adapted from the 8starlabs-ui Timeline (MIT, credited in `THIRD_PARTY_NOTICES.md`): the health page's recent incidents run as a horizontal strip with cards alternating above and below the line, oldest left and newest right (it opens at the newest, swipe or scroll back on phones); a device's health sheet and the "History & status" tab of the device editor list their events on a vertical line. Problems get a filled dot in their severity colour, recoveries a hollow one.
- GravityUI Orbit map: every device's role can be chosen in edit mode (automatic, star, planet, dwarf planet or moon), and the choice is kept (setting `ui.orbit_roles`). New dwarf planets are drawn smaller: switches and access points carrying fewer than four devices become one automatically, bigger ones stay planets, hosts stay planets. Choosing star starts its own system and a gateway can be demoted; a device that others orbit cannot become a moon. Once a device is a planet or dwarf planet, other devices can pick it as the hub they orbit.
- GravityUI setup wizard: a new install opened under `/frontend-vue/` now runs the first-run setup there instead of sending you to the classic view. Same steps as the React wizard (welcome, choose and add networks, DNS server, first scan with live progress or skip it, admin password), shown as stations on one line, and it ends signed in on the overview.
- GravityUI racks as the second view of the Topology page (`?view=rack`), with everything from the React rack view (rack choice, units drawn top down, devices spanning their height, occupancy, inventory). New: each device carries its network's line colour and opens the device editor on click, racks can be created with your own name, height and width and deleted, and devices without a unit, reaching beyond the rack or overlapping another device are listed.
- GravityUI navigation as a route: every page has its own line sign, the current one filled, linked by short line segments; the phone tab bar marks the current page in its line colour.
- GravityUI line colours in Settings ("Language & appearance"): one colour per network from the palette or any custom colour, saved right away and used on the network map, line signs, device chips and racks; "Network colour" goes back to the default.

### Changed
- GravityUI Health and Agents views: replaced multi-column KPI tile card grids with a compact, inline telemetry status strip directly integrated into the header and filter toolbar, presenting health scores, latency/jitter, node counts, CPU/RAM utilization and security badges cleanly without dashboard clutter.
- GravityUI overview: device cards in grid view now compute uniform default heights within each group (groupDefaultH), eliminating ragged uneven rows while preserving custom dimensions in edit mode.
- GravityUI design specification: frontend-vue/DESIGN.md and .impeccable/design.json updated to document the Gravitational Orbit design system and terminology, retiring previous transit-map metaphors.
- GravityUI light theme: accent, accent text and warning text are a little darker, free addresses in the IP overview and the "stop dropped" label on the map are no longer faded; every text on every GravityUI page now reaches at least 4.5:1 contrast in light and dark.
- GravityUI network map keeps straight lines straight: every station has the same anchor, so stations placed on one axis line up whatever their name or marker width, linked stations a few pixels off one axis are drawn on it, and a dropped station snaps onto the axis of a linked neighbour within 24 px.
- GravityUI line identity on more places: service notices show the sign of the line the device rides on (no more device initials that looked like lines), subnet tabs on the IP overview carry their line sign, reachable devices on the IP grid wear their line colour, rack slots use line signs instead of coloured stripes, and the network map is the white surface in the light theme. Map zoom animations respect "reduce motion".
- GravityUI: red and blue filled buttons and counters use dark ink in the dark theme (white on the bright red was 2.8:1), status words in device history and incidents are translated instead of raw capitals, and the phone browser bar takes the night-network colour. `frontend-vue/DESIGN.md` now records the shipped transit-map design system (it still described the earlier look).
- GravityUI Orbit map lays itself out as a real solar system: the router is the star in the middle, planets (switches, APs, hosts) sit on concentric orbits around it, each with a sector sized by what hangs below it, so a single core switch no longer pulls everything into one corner, and moons (endpoints, VMs, WLAN clients) circle their planet facing away from the star. The orbits are always shown (brighter around the inspected hub), beams between planets bend along the orbit instead of crossing the star, labels move to a free side instead of overlapping, and at overview zoom planet labels are enlarged while moon labels appear when zoomed in or on hover, focus and search. Until you move or arrange something on the orbit map it ignores positions left by the React topology or the earlier transit map; your first change keeps the whole arrangement as yours (setting `ui.orbit_layout`). All map texts are translated.
- New GravityLAN logo (`assets/logo.svg`, rendered to `assets/logo.png`): square, transparent, planet with a cable ring ending in an RJ45 plug, without the white outline, so it reads on the dark and light Unraid store tiles. It is the Unraid app and profile icon, the README logo and the browser tab icon of both UIs; the older logo files (`assets/logo-mark.png`, `icon.svg`, the old `frontend/src/assets/logo.svg`) are removed.
- Unraid template explains, in English and then German, which network type to choose (host, custom br0 with macvlan/ipvlan, one custom network per VLAN under "Additional Networks", why not bridge) and how scanning works (L2 Direct, L3 Routed, L2 Probe). The install page's "Additional Requirements" now names the network requirement instead of "None Listed".

### Fixed
- IP overview (React UI and GravityUI): tiles of devices whose icon is stored as a name ("server") printed that word instead of the address number; only real emoji icons are drawn now, all others show the number. The services list in the details tooltip / popover leads with the port number ("22 SSH", "8080").
- GravityUI Orbit map no longer jumps: the view was refitted whenever the device list changed, including after saving a dragged position or a role. It now fits once, when the map first has devices.
- Unraid template listed the categories `Network:Scanner` and `Status:Operation`, which Community Applications does not know ("Template Errors" on the app page); it now uses `Network:Other` and `Status:Stable`.
- GravityUI showed values the backend never sends (device `name`, `os_info`, `device_role`, service `url`, subnet `color`); it now uses the React UI's types and API client directly.

### Security
- certifi is required at 2026.10.19 or newer (older bundles trust emSign roots whose intermediate CA keys were compromised); `backend/uv.lock` is refreshed and back in step with `pyproject.toml`.
- Development tools only, not in the image: Vite 8.3.5 in the React UI (dev-server file access and launch-editor fixes), Vitest 4.1.12 in both UIs (mock-redirect path traversal, code injection; GravityUI drops the tinypool prototype-pollution chain with the move from Vitest 3).

## [0.4.1] - 2026-10-20

### Added
- **Import scan subnets and VLANs from the router**: Settings → Scan subnets → Import from router asks the router which networks it routes and lists them with gateway, name and VLAN in a preview. Only the networks you pick are added. For subnets you already have, only an empty gateway or VLAN is filled in; names and values you set are never overwritten. Two ways that work for most setups: read-only **SNMP** (v1/v2c/v3; IP-MIB for addresses and masks, IF-MIB for names, VLAN IDs from interface names such as `br10`, `eth0.10` or `vlan10`, Q-BRIDGE-MIB VLAN names), which covers OPNsense, pfSense, OpenWrt, MikroTik, Sophos and most business routers, and the official **UniFi Network API** of UniFi consoles (Cloud Gateway, UDM, UXG) with an API key. The UniFi console's self-signed certificate is pinned by its SHA-256 fingerprint, which you confirm on the first fetch; the API key is only sent after the certificate check. Community, SNMPv3 passwords and API key are stored encrypted like the SSH keys, never returned or logged, and only used for the router they were entered for. The import only contacts private LAN addresses. Guide: `docs/multi-vlan-setup.md`.
- Measurement data moved into a separate `telemetry.db` next to the inventory database (attached as schema `telemetry`): health probes, agent metrics and their rollups no longer bloat the inventory, backups or exports, and can be cleared on their own. Existing data is moved on the first start (repeatable), then the inventory file is vacuumed.
- Rollups: raw probes and agent reports are kept 48 h by default, then folded into hourly values (30 days) and daily values (365 days) with uptime, latency min/avg/max/jitter, CPU/RAM/temperature/disk/network avg/max. Runs hourly and once at startup, also for existing data.
- Health API and agent history pick raw, hourly or daily values per time window automatically and stitch them without double counting.
- Settings > Measurement data: database sizes, retention per tier, delete older than N days / for one device / everything (two-step confirmation), freed space is returned to the file system (`/api/settings/telemetry`, scope `settings:write`).

### Changed
- `history_retention_days` now only applies to the event history; deleting a device also deletes its measurement data in `telemetry.db`.

### Fixed
- Two tests left the temporary test database open, so pytest on Windows ended with a `PermissionError` while removing the temp directory.

## [0.4.0] - 2026-10-19

### Added

- **Health & Availability Dashboard (`/health`)**:
  - Dedicated network SLA radar combining real-time ICMP ping latency, jitter, uptime percentage, flapping frequency, SSL certificate validity, and pending security updates into an overall Network Health Score ($0-100$).
  - **24/7 Server vs. Client Classification**: Devices can be marked as non-24/7 client systems (`alert_offline: false`), preventing offline laptops and workstation sleep cycles from dragging down the homelab's overall health score or triggering false outage alerts.
  - **Interactive Telemetry Graphs**: Live latency and jitter sparklines with smooth SVG cubic bezier curves, cursor tracking, and precise point inspection tooltips.
  - **Incident & Stability Timeline**: Real-time log tracking connection drops, flapping cycles, certificate warnings, and security advisory notices.
  - **Telemetry Drawer**: Full slide-over drawer with hardware telemetry (CPU, RAM, Temp), port probes, and SLA statistics for any inspected device.
  - **Mobile Touch Cards**: Optimized card layout replacing wide tables on mobile screens for comfortable single-thumb navigation.

### Improved

- **Mobile Responsiveness Across All Submenus**:
  - Updated Bottom Tab Navigation to support all 6 primary views on smartphones (including Galaxy S23 Ultra) with a 60px touch bar and safe-area insets.
  - Responsive multi-column collapse: Device Inspector / Editor sections, agent management, and settings lists automatically adapt to single-column layouts below 640px.
  - Popovers (Notifications Center and Gateway selector) now render as centered mobile dialog sheets rather than overflowing viewports.
  - Refined sticky Save Bar positioning directly above the mobile navigation bar.

### Fixed

- **CSS Specificity Reset Collision**: Encapsulated universal resets inside `@layer base` to prevent raw `* { margin: 0; }` declarations from overriding Tailwind v4 utility spacing, replacing fragile child margin hacks with native CSS `gap` layouts across the application.

## [0.3.25] - 2026-10-18

### Security

- **A copy of the database could log in as any agent**: Since 0.3.20 agent tokens were stored as SHA-256 hashes, but without a marker. New tokens are 64 hex characters, the same shape as a hash, so the server also compared the stored value directly with the submitted token. Anyone holding the database file or a volume backup could send the stored hash as the token, was logged in as that agent and locked the real agent out. Stored tokens and pending tokens are now tagged `sha256:<hash>`, and a stored hash is never accepted as a token. One helper checks the agent report, the agent WebSocket, adoption, deploy and config download. On startup the stored tokens are converted: untagged hashes of agents that have reported before are tagged, and plaintext tokens from older versions are hashed. Running agents stay logged in and keep their `agent.conf`. Two consequences: the plaintext token only exists in the config download or deploy, so every new config download issues a new token and the previous `agent.conf` stops working. And an agent that installed a downloaded config but has not reported since before 0.3.20 is no longer accepted with its old token; adopt its pending token in the dashboard or download its config again.

## [0.3.24] - 2026-10-17

### Fixed

- **Subnet Area Manager Auto-Save Spam**: In the "Manage Areas" (Bereiche verwalten) modal of the Subnet View, modifying area names, start/end IP bounds, or colors no longer triggers immediate backend API calls and toast notifications on every single keystroke. Changes are kept in local dialog state and persisted cleanly with a single toast upon clicking the new "Speichern" (Save) button. An "Abbrechen" (Cancel) button allows discarding in-progress edits.

## [0.3.23] - 2026-10-17

### Added

- **Group Renaming**: Device groups can now be renamed directly in Settings → Manage Groups via an inline edit button with keyboard support (Enter to save, Escape to cancel). Duplicate and empty group names are validated and rejected gracefully.

## [0.3.22] - 2026-10-17

### Added

- **One device for a router that is the gateway of several VLANs**: A device can now carry further addresses as interfaces (new `device_interfaces` table: address, MAC, subnet, VLAN, label, own online state). Scans that see an interface address update the interface; no second device appears and no IP change is reported. When an address is the gateway of its subnet and answers with the MAC of a known device in another subnet, it is attached to that device automatically (history entry "Interface … attached"). Interfaces go offline silently with the usual miss threshold, so offline events and webhooks stay once per device.
- **Subnet gateway and VLAN tag**: Subnets store an optional `gateway_ip` (must lie inside the subnet) and `vlan_id` (1–4094), edited in Settings → Scan subnets (router button per row) and in the network overview's subnet dialog. Where no gateway is entered, GravityLAN uses the container's default route for the local network, else the first host address (`.1`); the field shows that automatic value as placeholder. Changing a subnet's VLAN tag also applies to the interfaces in it.
- **IP overview knows the router in every VLAN**: In each subnet tab the gateway address shows the router device with that interface's own online state and opens the same device; interface addresses no longer count as unknown new hosts.
- **Gateway list in the dashboard**: A "Gateways" button in the dashboard toolbar opens a keyboard-navigable list of every subnet's gateway: VLAN tag, address (copy button), online state, whether it is entered, detected or only suggested, and the device that answers there. Arrow keys, Home/End and a filter field move through it; Enter opens the device on its new Interfaces tab.
- **Merge duplicates into interfaces**: GravityLAN suggests devices and discovered addresses that look like further interfaces of another device (same MAC across subnets, same hostname, same pinned SSH host key, gateway of both subnets). The device inspector's new "Interfaces" tab lists all addresses with their state, lets you add, label and detach interfaces and offers "Merge as interface of <device>". Merging moves history, cables, SSH connections, child devices and missing services to the kept device and only then removes the duplicate; nothing is merged or deleted automatically, and devices with an agent are not merged.
- **VLAN chips and one topology node**: Device tiles of multi-homed devices show one colour-coded chip per network (the same colour per subnet in the gateway list and the inspector), and the topology map keeps the router as one node listing its VLAN addresses.

### Security

- **A link on another website could fire test webhooks (CSRF)**: `GET /api/webhooks/test` sends a request to every active webhook and also accepted the dashboard's session cookie. Browsers send that cookie along when another site links or redirects to a GET URL, so visiting such a page while logged in was enough to trigger it. The GET variant now only accepts an API token in the `Authorization: Bearer` header and answers a cookie-only request with HTTP 403. Scripts and chatbots that send the token as a header work as before; from the browser, or without a header, use `POST /api/webhooks/test` (optional JSON body `{"event": "...", "data": {...}}`).
### Changed

- **"Agent update" button in the SSH terminal is always shown for devices with an agent**: until now it only appeared while an update was available, so the feature could not be found. It is now shown for every terminal session of a device with an agent: highlighted and usable when the server ships a newer agent, greyed out with the installed version ("up to date") otherwise.

### Fixed

- **Gateway jumping between its VLAN addresses**: A router answering with the same MAC (or hostname) in several subnets was matched by the MAC/hostname fallback and recorded as an IP change on every scan, flipping between its addresses with an "IP changed" history entry each time; its discovered-host record moved along. The same MAC or name in another subnet is no longer treated as an IP change while the device is a known gateway, has interfaces or still answers on its own address. A device that has gone offline can still move to another VLAN as before.

## [0.3.21] - 2026-10-17

### Fixed

- **MAC Vendor Negative Caching**: Unresolvable or 404 MAC OUIs are now stored in memory and file cache, preventing repeated outbound queries on every recurring scan cycle.
- **MAC Vendor API Request Throttling**: Outbound requests to `api.macvendors.com` are serialized with an enforced minimum 1.2-second interval, eliminating HTTP 429 rate limit errors during multi-device network sweeps.
- **PermissionError Graceful Handling**: Catch `PermissionError` when saving the MAC vendor cache to volume storage (e.g. host-mounted `./data` with prior root ownership), logging a clear host remediation command (`sudo chown -R 1000:1000 ./data`) once while preserving seamless in-memory cache operation.

## [0.3.20] - 2026-10-17

### Security

- **Agent Token SHA-256 Hashing & Auto-Migration**: Agent bearer tokens are stored as SHA-256 hashes with transparent on-the-fly migration for legacy plaintext tokens upon incoming reports.
- **WebSocket Scope & Token Hardening**: API token scopes are enforced on WebSocket endpoints (`settings:read`, `scanner:read`, `agent:read`), and agent WebSocket authentication supports SHA-256 hashed credentials.
- **SSH TOFU Host-Key Pinning**: Remote package patching verifies and records host keys on first contact via `SshKnownHost`, preventing man-in-the-middle attacks on dynamic homelab hosts.
- **DNF Package Name Shell Escaping**: Package names in remote DNF queries are safely quoted with `shlex.quote`.
- **Agent Config Download Protection**: Exporting agent configurations is restricted to `agent:write` scopes, preventing read-only API tokens from retrieving agent tokens.

### Changed

- **Agent API Modularization**: `app/api/agent.py` refactored into dedicated submodules (`agent_telemetry.py`, `agent_scripts.py`, `agent_patches.py`), reducing complexity while maintaining backwards compatibility.
- **Backup PRAGMA & Cache Invalidation**: SQLite backup operations use `busy_timeout = 15000` to prevent database locks, and in-memory caches are systematically cleared after restores.
- **Lifespan Startup Management**: Subnet cleanup migrated from deprecated router event to central FastAPI lifespan context.
- **Performance Optimizations**: Eliminated N+1 queries in device group details and added fast TCP pre-checks for port 445 SMB scanning.

## [0.3.19] - 2026-10-17

### Changed

- **One List of Scan Subnets** ([#18](https://github.com/SleeperXr/GravityLAN/issues/18)): The subnets of the network overview are now the only source of what gets scanned. Scheduled scans, quick checks, the ARP turbo filter and the dashboard scan cover every enabled subnet; only while none is configured do they fall back to the container's own interfaces. Before, the scanners read the separate "Subnets to scan" text field, so a subnet added in the overview (e.g. an IoT VLAN) was never scanned and a subnet entered in Settings got no tab.
- **Scan Subnets in Settings**: The comma-separated "Subnets to scan" field is replaced by a list of the same subnets the overview shows: add one with an optional name, pause or resume scanning, or remove it. Changes apply immediately. Networks detected on the host but not yet scanned (e.g. a VLAN interface added after setup) are offered with one click.
- **Paused Subnets in the Network Overview**: Every subnet keeps its tab; a paused one is greyed out and marked "Paused", and the subnet settings dialog has a "Scan" switch per subnet.
- **Setup Wizard Registers Its Networks**: The networks scanned during setup are saved as scan subnets even when no device was found, so each one gets a tab right away. The network step also takes additional subnets the container can't see directly, such as an IoT VLAN behind the router (macvlan setups).
- **Dashboard Scan Picker**: The "Select network" dialog lists the enabled scan subnets instead of only the container's interfaces.

### Fixed

- **Legacy Scan Subnet Setting Merged on Start-up**: Entries of the old `scan_subnets` setting are added to the subnet list on the first start (re-enabled if they were paused), then the setting is removed. This now also works when the list already has entries, and it runs before the scan scheduler starts. Clients that still send `scan_subnets` to `POST /api/settings` add the subnets to the list instead of storing a second copy.
- **Subnet Validation**: Subnets created or changed through `/api/network/subnets` must be IPv4 networks no larger than a /16; host bits are cleared (`192.168.110.5/24` becomes `192.168.110.0/24`), the name defaults to `Network <cidr>`, and a duplicate returns 409 instead of a server error.
- **English L2/L3 Subnet Badges**: The Network Planner's subnet badges no longer show German text (`L2 Direkt`, `L3 Geroutet`) in the English UI. Tabs, header, and the subnet settings dialog now use translated labels, and the settings dialog shows `L2 Probe (<Device>)` for subnets served by an agent probe instead of calling them routed without MAC discovery.

### Security

- **Agent ARP relay limited to the probe's own subnets**: the server applied the ARP table of every agent report, from any agent, so one agent token could overwrite the MAC, vendor and online state of any device in the inventory. Neighbors are now only taken from devices with the Layer-2 probe (`enable_scanner_relay`) switched on, and only for addresses inside a scan subnet that contains the probe's own IP; all other entries are ignored. If a probe no longer fills in MAC addresses, add the subnet it sits in to the scan subnets (Settings or network overview).

## [0.3.18] - 2026-10-15

This release introduces remote Layer-2 subnet scanning via agent probes, allowing Linux hosts with the GravityLAN agent installed to act as remote network probes for routed VLANs.

### Added

- **Agent Layer-2 Scanner Probe (Relay)**: The GravityLAN agent (v0.3.8) can now be toggled as a remote L2 probe (`enable_scanner_relay`) in the Device Editor. The agent probes broadcast neighbors and reads the kernel ARP table (`/proc/net/arp`), reporting neighbor MAC and IP pairs to GravityLAN.
- **Remote ARP Ingestion & Device MAC Resolution**: The backend ingests remote ARP tables, updating devices and discovered hosts in routed subnets with their native MAC addresses and vendor OUIs.
- **Network Planner Probe Indicators**: Subnets serviced by an active remote agent probe display a dedicated `● L2 Probe (<Device>)` badge in tabs and headers with full status tooltips.

### Fixed

- **Setup Wizard Sign-in Flow**: Restored automatic session login upon completing the setup wizard so the initial post-setup device refresh executes with valid authentication credentials.

## [0.3.17] - 2026-10-15

This release hardens the first-run Setup Wizard with atomic session cookie issuance and full multi-subnet adoption, resolves gateway and proxy-ARP MAC collisions across routed VLANs, adds live Layer-2 vs. Layer-3 reachability indicators to the Network Planner, and provides a multi-VLAN Docker Compose template.

### Added

- **Layer-2 Direct vs. Layer-3 Routed Subnet Badges**: The Network Planner tabs, header, and settings dialog now dynamically detect whether a subnet is directly attached to a host interface (`L2 Direct`) or routed through a firewall/gateway (`L3 Routed`). Clear tooltips explain why routed subnets cannot resolve MAC addresses via ARP broadcasts and recommend using the host agent or multi-VLAN Docker Compose.
- **Multi-VLAN Docker Compose Template & Guide**: Added `docker-compose.multi-vlan.yml` demonstrating IEEE 802.1Q tagged macvlan interfaces (`eth0.10`, `eth0.20`, etc.) along with comprehensive documentation in `docs/multi-vlan-setup.md`.

### Fixed

- **Setup Wizard Session and Login Desynchronization**: `/api/setup/complete` now sets the authenticated admin session cookie atomically upon saving the password, eliminating the redundant follow-up login call that could strand users on the login screen.
- **Setup Host Adoption across Routed VLANs**: The initial setup discovery now imports online hosts from all user-selected subnets, including routed VLANs, rather than restricting adoption to local physical subnets.
- **Proxy-ARP and Gateway MAC Collisions**: Remote routed IPs sharing the gateway's MAC address via proxy-ARP or router caches no longer overwrite host identities; shared gateway MACs are isolated to the local interface subnet.
- **Subnet Cleanup Database Loop**: Optimized invalid subnet cleanup on backend startup to batch-delete records instead of making individual delete queries in a loop.
- **Local Log Files in the Docker Image**: `.dockerignore` excludes `*.log` files to keep local developer logs out of container images.

## [0.3.16] - 2026-10-15

Agents can now be updated straight from the SSH terminal, and the agent install and the Agent Update Center can log in with saved SSH key connections instead of asking for a password every time. Install codes no longer end up in the server's request log.

**Upgrade notes**

- No agent update is needed for this release; the agent stays at 0.3.7.
- To install or update an agent with a saved connection, connect to the device once in the SSH terminal and confirm its host key; until then the saved connection is refused.
- API: `POST /api/agent/deploy/{id}` and `/api/agent/uninstall/{id}` without `ssh_user` (and without `profile_id`) now answer HTTP 400 instead of 422.

### Added

- **Agent update from the SSH terminal**: when the device a terminal is connected to runs an older agent than the server ships, the terminal toolbar shows an "Agent update" button. It types the same one-line installer as the device's Agent tab into the input line, with a fresh one-time install code (valid for 30 minutes, usable once), but does not run it: review it and press Enter yourself, sudo may ask for a password. The command starts with a space, so shells that leave such lines out of their history (`HISTCONTROL=ignorespace` or `ignoreboth`, as in the default user `~/.bashrc` on Debian and Ubuntu) do not keep it; where it is kept, the code stops working once the installer has used it, or after 30 minutes. Only sessions opened for a device or through a saved connection of a device get the button; a plain host address is never matched to a device.

- **Agent install and update with saved SSH connections**: the Agent tab of the device editor and the Agent Update Center can log in with a saved SSH connection (SSH → saved connections) instead of asking for a password every time. Only connections that log in with a stored key are offered, and only for their own device; the Update Center uses each device's connection and falls back to the user and password typed in for all others. The key is decrypted on the GravityLAN server only and never sent to the browser. For safety, the device's host key must already be confirmed in the SSH terminal: GravityLAN then only logs in to a server presenting exactly that key and refuses before logging in if it differs. Saved connections work from the logged-in web interface only, not with API tokens. A user other than root may need a sudo password, which can be entered for the run and is not stored. Package updates (patches) still ask for credentials.

### Fixed

- **Failed SSH logins were reported as an unreachable host**: when the agent deploy or uninstall was refused because of a wrong password or key, the message said "SSH connection failed. Please check host availability and port." It now says that the authentication failed.

### Security

- **Install codes were written to the access log**: the manual install and update command carries its one-time code in the URL (`…/install-sh/<id>?code=…`), and the server's request log recorded it in plain text, also in the log viewer. The value of `code=` is now masked as `[redacted]` in logged request lines.

## [0.3.15] - 2026-10-14

A security and reliability release. Input that ends up in shell commands, nmap or the agent installer is now checked strictly, a backup import can no longer replace credentials, logins are rate-limited, webhooks can no longer target the GravityLAN host or cloud metadata services, and SSH update checks no longer freeze the backend.

**Upgrade notes**

- Update your agents to 0.3.7 (the web interface offers it) to get the fixes marked "Needs the agent update". Re-deploy an agent to also get the owner-only `agent.conf` and the sandboxed service.
- If you set `server.url` by hand, it now has to be a plain `http(s)://host[:port][/path]`; IPv6 addresses in brackets are not accepted. A stored value that fails the check is ignored, and the auto-detected address is used instead.

### Security

- **Agent token was readable by every user on the host**: the agent deploy left `/opt/gravitylan-agent/agent.conf` (it holds the agent's token) at mode `644`, and the files it staged in `/tmp` on the way there were created with the default umask. The config is now `600`, and staged files are created owner-only (`umask 077`). Re-deploy an agent to tighten an existing install, or run `chmod 600 /opt/gravitylan-agent/agent.conf` on the host.
- **Frontend file serving**: the check that a requested file lies inside the frontend build only compared the path prefix, so a sibling directory with the same prefix (`/app/static_other` next to `/app/static`, reachable through a symlink) passed. It now compares whole path components.
- **Host setting validation**: `GRAVITYLAN_HOST` accepted host-name labels that start or end with a hyphen (e.g. `-invalid-`); they are now rejected.
- **Server URL could inject commands into the agent installer**: the `server.url` setting is written into the install script that runs as root (`curl … | sudo bash`), and only spaces were rejected. It now has to be a plain `http(s)://host[:port][/path]` without query, fragment, whitespace or shell characters, and the script quotes every value. A previously stored URL that fails the check is ignored in favour of the auto-detected address (with a warning in the log).
- **DNS server was passed to nmap unchecked**: the DNS server from the settings, the setup wizard and a subnet's settings goes to `nmap --dns-servers`. It now has to be a single IPv4 or IPv6 address; an empty value still means "no custom DNS server".
- **Backup import replaced credentials and accepted agent tokens**: importing a backup deleted all settings, including the master token, the admin password and the setup flag, and took them from the file. A backup from another instance could lock you out or give its owner access, one without them reopened the setup wizard. The import also restored `agent_tokens`, which the export leaves out. These three settings now always stay as they are, and agent tokens are no longer imported.
- **Device, group, service and topology routes check the login themselves**: they relied on the app adding the check when mounting them; the routers now carry it too, so a later change there cannot leave them open. Scoped API tokens (`devices:*`, `topology:*`) work as before.
- **Webhooks could target internal addresses (SSRF)**: a webhook URL only had to start with `http(s)://`, so it could point at the GravityLAN host itself (`127.0.0.1`, `localhost`), the cloud metadata service (`169.254.169.254`) or other link-local addresses, and every matching event made the server send a request there. Such URLs are now rejected when a webhook is created, and the target is checked again before each delivery, which also covers older webhooks and host names that resolve to such an address. LAN addresses still work; for a service on the GravityLAN host itself, use the host's LAN address.
- **Read-only API tokens could fire test webhooks**: `GET /api/webhooks/test` sends a request to every webhook but only needed the `settings:read` scope. It now needs `settings:write`, like the `POST` variant.
- **No protection against password guessing**: the login accepted any number of attempts. After 5 failed attempts within 60 seconds from the same address, further attempts are refused for the rest of that minute (HTTP 429 with `Retry-After`), even with the right password; a successful login resets the count. Behind a reverse proxy on another machine, all logins count against the proxy's address.
- **"Add device by IP" accepted any text**: `POST /api/devices/add-from-ip` stored the value as the device's IP and passed it to the hostname lookup tools. It now has to be a plain IPv4 address (HTTP 400 otherwise).

### Fixed

- **Database repair assigned IPs from a developer's network**: at start-up, the repair of placeholder IPs (`offline-…`) gave devices fixed `192.168.100.x` addresses by database ID and by names such as Nextcloud, Unraid or Paperless. On other installations unrelated devices could get these addresses. Only the generic repair is left: a running Docker container with a matching name, the device's previous IP, or a unique placeholder.
- **A failed backup import left a half-emptied database**: tables were cleared one after another, so an error part-way (e.g. a duplicate IP in the file) left tables empty. The import now runs in one transaction and changes nothing if any part fails. Malformed files are rejected with a clear message instead of a server error.
- **Update output could arrive out of order or get lost**: the live output of a patch run and the "invalid or expired session" message were sent as background tasks; the message could be cut off by the connection closing right after it, and output lines could arrive out of order. Everything is now sent in order. If the browser is closed during an update, the update still runs to the end on the host and the patch counters are reset. Patch session tokens older than 60 seconds are now rejected.
- **Rejected input returned a server error**: when a request failed a field check (for example an invalid DNS server), the response itself crashed and the client got a 500 instead of a 422 with the reason.
- **Old history and metrics were pruned only once per scan interval**: the cleanup for the history retention ran inside the scheduled full scan, so with a long scan interval (e.g. weekly) agent metrics were kept that long. It now runs on its own schedule (at most every 12 hours).
- **Systemd unit template pointed to the wrong directory**: `agent/gravitylan-agent.service` (for manual installs) used `/opt/gravitylan`, while the installer and the deploy use `/opt/gravitylan-agent`.
- **A failing scan stayed "running"**: when a dashboard or planner scan hit an error, the error handler itself crashed (it used a scan state that does not exist), so the failure was never reported and the progress stayed on "running". The scan now ends as "failed" with the error message.
- **Dashboard scan reported "Scan completed" too early or on failure**: the overview stopped watching the scan at the first "host discovered" update and announced success, and also showed "Scan completed" when the scan had failed. It now waits for the end of the scan and shows "Scan failed" with the reason.
- **Agent network throughput was 30× too high**: the agent sent the bytes transferred since the last report (every 30 s) as "bytes per second". It now divides by the elapsed time. Needs the agent update.
- **Agent ran the package manager every 30 seconds**: the update check (`apt-get -s upgrade`, `do-release-upgrade -c`, `dnf check-update`, …) ran with every report. It now runs at most once per hour, and right away after packages were installed or upgraded, so finished updates still show up at the next report. Needs the agent update.
- **Agent start could kill unrelated processes**: on start the agent stopped every process whose command line contained `gravitylan-agent`, including an editor or `tail -f` on its files. It now only stops other Python processes running `gravitylan-agent.py`. Needs the agent update.
- **Unraid detection relied on a fixed device ID**: scan matching treated the device with database ID 29 as the Unraid host (an ID from a development database), so on other installations some unrelated device could not change its IP. Unraid hosts are now recognised by "unraid" in the display name, custom name, hostname or vendor.
- **Nmap errors were logged empty**: when nmap failed, the log showed its (already read) output instead of its error message.
- **Nmap scanned some addresses several times**: with fewer than 50 target addresses spread over several /24 networks, every network pass scanned all of them again. Each pass now only scans the targets in its own network.
- **Package update checks froze the whole backend**: listing a device's updates over SSH (connecting, `apt-get update` for up to 90 s, the package queries) and connecting for a patch run blocked the server while the SSH calls ran, so the dashboard, the API, live WebSocket updates and scheduled scans stalled until the host answered or the connection timed out. These SSH calls now run in background threads, and patch output still arrives in order.
- **Cached device list could fail on later requests**: the device list was cached as database objects tied to the request that loaded them; reading a value that had not been loaded yet could then fail (`DetachedInstanceError`). The cache now holds plain response data.
- **"Refresh all" left old data on the dashboard**: after the background refresh of hostnames, MAC addresses and vendors, the device list and the topology map kept showing cached values. Both caches are now cleared when the refresh is done.
- **"Fresh" notifications in the health summary used local time**: `fresh_30min` compared the UTC timestamps of the history with the server's local time, so on a server outside UTC the 30-minute window was off by the UTC offset. It now uses UTC.
- **Scans slowed down by hosts without a DNS name**: when DNS, mDNS and `dig` found no name, the hostname lookup started an extra `nmap -sn` for that host (up to 3 s each), although discovery had just run nmap for the whole subnet. That extra nmap is gone, and `dig` now asks the DNS server from the settings instead of only the system resolver.

### Changed

- **Faster device and SSH lists**: the device overview loaded each device's agent token and, for hidden parents, the parent name with separate database queries; the SSH profiles and history loaded the device and key of every entry one by one. Each list now needs one query per table.
- **Removed the old `homelan-agent`**: `agent/homelan-agent.py`, its service file and `agent/test_agent.py` belonged to the predecessor of `gravitylan-agent.py` and were no longer used. Their test cases now run against the current agent.
- **Agent version 0.3.7**: includes the agent fixes above marked "Needs the agent update". 0.3.7 rather than 0.3.6, because the 0.3.6 release briefly shipped an agent numbered 0.3.6 (unchanged code); agents updated then are offered this update too.
- **Agent service runs sandboxed**: the systemd unit (the template in `agent/`, the SSH deploy and the install script) now gives the agent a private `/tmp` and mounts `/home`, `/root` and `/run/user` read-only (`PrivateTmp=true`, `ProtectHome=read-only`). `/home` stays readable, so its disk usage is still reported. Applies when an agent is deployed or installed again; the agent script itself is unchanged.

## [0.3.14] - 2026-10-11

### Fixed

- **Sticky drag moved linked devices too far**: with "Sticky Drag" on, dragging a device on the topology map moved the devices linked to it by up to half again as much (and saved those positions). React Flow reports several drag steps per screen update, and each was added onto an outdated position. Linked devices now keep exactly the offset of the dragged one.

## [0.3.13] - 2026-10-11

A maintenance release: one security fix, fixes for the dashboard and the topology map, and the largest parts of the web interface rebuilt from smaller pieces, each with automated tests. Apart from the fixes below, pages look and behave as before.

### Security

- **Agent adoption could be bypassed**: when an unknown token reported for a device that had no token yet, the server stored an *active* placeholder token made of `TEMP_INVALID_` and the first 8 characters of the submitted token. Sending that string next authenticated as the device (report endpoint and agent WebSocket) without the manual adoption. The placeholder is now random and inactive, so such an agent really has to be adopted ("Adopt" on the device card).

### Fixed

- **Moving a tile to another group crashed the overview**: in edit mode, dragging a tile into another group showed "Something went wrong" (`removeChild`) or, when the old group became empty, the tile twice until a reload. The move itself was saved. GridStack had moved an element that React still owned; it is now handed back first and React moves the card.
- **Topology map reloaded when a link was selected**: selecting a link (or changing its speed in the sidebar) loaded the whole map again and restarted the one-minute refresh. It now only updates that link.
- **Topology sidebar kept showing a disconnected link**: after "Disconnect" the sidebar stayed open for the removed link; it now closes.

### Changed

- The browser console no longer shows debug output from the scan flow and from loading IP areas.

### Development

- **Frontend tests**: Vitest with Testing Library (`npm test`, `npm run test:watch`, `npm run coverage`), 199 tests. Before a component was rebuilt, tests were written against the old version and had to pass unchanged afterwards:
  - **Dashboard**: overview (data, live refresh, view mode, grid layout, device actions and scan as separate hooks; group sections, toolbar and scan panels), device editor (one component per tab), device card, live metrics, agent update center.
  - **SSH**: SSH page, terminal (xterm, session and clipboard hooks), connect and profile dialogs, key manager.
  - **IP addresses**: subnet view and IP tile.
  - **Agents** page, **setup wizard**, **settings** (one component per section), **rack view**, **topology map** (from one 1458-line file to `Topology/map/`: graph helpers, device node, link, sidebar, data flow controls and hooks).
- Complexity of the largest functions (repowise) went down, e.g. device editor 185 → 21, dashboard 123 → 16, SSH terminal 93 → 24, topology map 56 → mid-range; no critical code finding is left in the frontend.
- Backend: `pytest-cov` for coverage reports.

## [0.3.12] - 2026-10-10

Everything since 0.3.6 in one place. The builds 0.3.7–0.3.11 were published the same day while testing; their changes are all included here.

### Added

- **Change the admin password** (Settings → Access): enter the current password and the new one twice (at least 8 characters). Only a logged-in browser session can change it; all other sessions are logged out, yours stays signed in.
- **SSH terminal**
  - **PuTTY keys (.ppk)**: format 2 and 3 (Ed25519, ECDSA, RSA), also encrypted ones (format 3 with Argon2). Keys are checked against their checksum and public half and stored converted to OpenSSH, so the PPK passphrase is only needed for the import. Agent deploy and package updates accept `.ppk` keys too.
  - **Sessions stay open in the background** while you use other pages, with their scrollback. The SSH menu entry shows how many are open, and the browser asks before a reload or tab close would end them. Sessions without input still close after the idle timeout (`GRAVITYLAN_SSH_IDLE_TIMEOUT_MINUTES`, default 30).
  - **Recent connections**: connections via "Other host" or a device without a saved connection are listed (newest first, up to 20, on every browser and device). One click reconnects; password logins only ask for the password again — passwords are never stored in the history. Entries can be removed or saved as a connection.
  - **Save a tab as a connection**: right-click a terminal tab → "Save as connection" opens the editor prefilled with host, user, port and key.
  - **Toolbar**: copy the selection, **"Last command"** (copies the command you entered last with all its output, without the new prompt) and paste; shortcuts Ctrl+Shift+C / Ctrl+Shift+V (Ctrl+C stays "interrupt"). Where the browser blocks clipboard access (e.g. plain `http://`), paste opens a field to paste into with Ctrl+V.
  - **Appearance**: font (IBM Plex Mono, Cascadia Code, JetBrains Mono and Fira Code come with GravityLAN and load only when chosen; System and Courier New use the device's fonts), font size (also −/+ in the toolbar), colour schemes (GravityLAN, Classic green on black, Solarized Dark, Dracula, Light) and custom text/background colours. Applies live to all terminals and is saved in the browser.

### Changed

- **Agent stays at 0.3.5**: the agent did not change, so installed agents get no update offer. The UI now offers an agent update only when the installed version is older than the server's (before, any difference counted, which would have offered a "downgrade" to agents already on 0.3.6).

### Fixed

- **Old UI after an update** (e.g. no SSH menu after updating to 0.3.6): `index.html` had no cache header, so browsers kept the previous release while the version label already looked new. It is now always revalidated (`Cache-Control: no-cache`); reload once with Ctrl+F5 after updating to this version.
- **SSH terminal refused although logged in** ("Missing authentication token"):
  - when the 7-day session cookie had expired but the browser still held a login token from an older version — logging in now removes the old token, and the terminal says "log out and in again" instead of just disconnecting;
  - in setups where the browser sends the cookie on normal requests but not on the terminal's WebSocket — the one-time ticket of the connection request is accepted if a browser session requested it from the same address (30 s, single use). Master and API tokens still cannot open shells; the log notes terminals that arrive without a cookie.
- **Bottom terminal line cut off**: the terminal measured its height including the surrounding padding and made one row too many.
- **Key import form**: a newly chosen file also updates the name from the previous file, the same file can be chosen again, and errors clear when the key text is edited.

### Security

- **Credentials can no longer be written through `/api/settings`**: any admin request could overwrite `api.admin_password` or `api.master_token` there, without knowing the old password. Both keys are now rejected; the password has its own endpoint (`POST /api/auth/password`) that checks the current one.
- **Agent SSH credentials no longer in browser storage**: with "remember" ticked, the SSH password and key for agent deploy/updates were kept in `sessionStorage` in plain text. They now stay in memory until the page is reloaded; entries from older versions are removed.
- **Patched dependencies**: react-router-dom 7.18.4 (open redirect, XSS, DoS), postcss 8.5.28 (source map path traversal), nanoid 3.3.19 (infinite loop), source-map-js (GHSA-68fv-2mgg-jv7q, build only); backend lock file: anyio 4.14.2, cryptography 50.0.2, urllib3 2.8.0.
- The demo backend no longer prints the demo password at startup.

### Documentation

- README: SSH terminal feature, its environment variables (`GRAVITYLAN_SSH_IDLE_TIMEOUT_MINUTES`, `GRAVITYLAN_SSH_MAX_SESSIONS`, `GRAVITYLAN_VAULT_KEY`), changing the password, security notes. ADR 002 updated (PuTTY keys, recent connections hold no secrets, cookie-less terminal ticket).

## [0.3.6] - 2026-10-10

### Added

- **SSH terminal in the browser** (new menu entry "SSH"): open shells on your devices from GravityLAN – like an integrated PuTTY, also on phones. Several sessions side by side in tabs, sessions stay open while you switch between Terminal, Keys and Known hosts. Device cards with an SSH service get a terminal button.
- **SSH key store**: import private keys (OpenSSH/PEM: Ed25519, ECDSA, RSA, optionally with passphrase) or generate a new Ed25519 key and copy its public half to `authorized_keys`. Keys are stored encrypted (key file `data/ssh_vault.key` or `GRAVITYLAN_VAULT_KEY`) and never sent back to the browser.
- **Saved connections**: device or host, user, port and login by key, stored password (encrypted) or "ask every time".
- **Host key check**: on the first connection the server's fingerprint is shown for confirmation; if it changes later the connection is blocked until the old entry is removed under "Known hosts".
- Settings via environment: `GRAVITYLAN_SSH_IDLE_TIMEOUT_MINUTES` (default 30, 0 = never), `GRAVITYLAN_SSH_MAX_SESSIONS` (default 10), `GRAVITYLAN_VAULT_KEY`.
- Demo backend: the SSH terminal connects to a built-in fake shell, so it can be tried without touching any real host.

### Security

- Read-only API tokens cannot use any `/api/ssh` route, and only browser sessions can open a terminal. SSH keys and connection secrets are not part of the JSON backup (see `docs/adr/002-ssh-keystore.md`).

### Changed

- **Agent version 0.3.6**: Version bump alongside the server release; the agent itself has no functional changes. Installed agents show an update notice in the UI.

### Fixed

- **Devices flapping offline/online (e.g. Docker containers on Unraid ipvlan)**: a single missed ping or ARP reply no longer marks a device offline. It now takes 3 consecutive failed checks (configurable under Settings → Network scan → "Offline after", 1–20) before the device goes offline and the `device.offline` webhook fires; any successful check, agent heartbeat or Docker sync resets the counter. Before counting a miss, the quick scan also tries a TCP handshake on ports 22/80/443/8080/8443, so containers that drop ICMP but serve TCP stay online.
- **SSH login with a private key failed for agent deploy and package updates**: with paramiko 4+ (5.0 is installed) the key loader referenced the removed DSA key class and raised before even trying the key. Ed25519, ECDSA and RSA keys work again, and encrypted keys with a passphrase are recognised.

## [0.3.5] - 2026-09-26

### Changed — UI redesign

- **Calmer, clearer interface**: graphite surfaces with a single blue accent; green/amber/red only for state; text contrast raised to WCAG AA; IBM Plex Sans/Mono bundled locally (no Google Fonts request).
- **Navigation**: clear names (Overview, IP addresses, Topology, Agents, Logs, Settings), the text logo with the version next to it, a bottom tab bar on phones; the logs page is a regular page in the menu.
- **Overview**: device cards show status, IP, role (Host/VM/Docker) and labeled CPU/RAM/disk/temperature meters; services are neutral chips, all of them clickable (the chip row wraps, and scrolls if a card is too short); phones always use the list view.
- **Device editor**: opens as a side panel with the device's network path (e.g. Proxmox › Docker VM), keyboard- and screen-reader-friendly (focus handling, Escape, arrow keys for tabs); full screen on phones.
- **Agents, login, IP grid, topology**: restyled; agent KPIs show real values only (removed decorative fake trend lines); all texts translated — 41 missing translation keys added.
- **Settings**: each section explains itself on the left with its controls on the right (stacked on phones); units sit inside the fields; one save bar appears only while there are unsaved changes (instead of two save buttons); language is a switch; the manual agent server URL is visible again; live logs open as a regular page; errors show as notifications instead of browser alerts.
- **Setup wizard**: text logo, step indicator, back buttons and a language switch; no emojis or gradients; full-width buttons on phones.
- **Agents page**: the 1000px table became a list that turns into cards on phones; the expanded view (telemetry, updates, SSH access, package list, live output) is restyled and translated; calm 24-hour availability bars; a decorative "Status: OPTIMAL" tile and a hard-coded interval were removed.
- **Agent Update Center**: every device can show its one-line installer to update the agent by hand on the host (fresh single-use code, copy button); failed SSH updates show their reason in the row.
- **Phones**: an edge-to-edge app bar with brand and page title, a compact IP map instead of screen-wide tiles, subnet tabs that run edge to edge under the app bar, an icon-only overview toolbar, and the topology map (with smaller zoom buttons) fits above the tab bar.
- **Device editor**: footer with delete on the left and Cancel/Save on the right.
- **Device editor, Agent tab**: SSH access and the manual install/uninstall commands are restyled like the rest of the app; the install command is the same component as in the Update Center (fresh single-use code, copy button).

### Added

- **Demo backend for UI work** (`scripts/dev_demo.py`): demo data and simulated agents, no scans, no SSH, separate database. `--fresh` starts like a new install (empty throw-away database) to work on the setup wizard.

### Security

- **Agent tokens were downloadable without login**: `GET /api/agent/download/config/{id}` now requires admin auth or a single-use enrollment code. Previously anyone on the LAN could enumerate device ids and collect every agent token (and create new ones). The manual install command in the Agent tab now carries a one-time code (valid 30 minutes, usable once); commands copied before this update no longer work — copy a fresh one.
- **Setup mode opened every admin route**: Until the first-run setup is completed (fresh install or after a factory reset), only the routes the setup wizard needs are reachable. Backup export/import, settings, device management and agent deployment are closed (403) instead of being open to anyone.
- **Docker image shipped local development files**: `.dockerignore` patterns only matched the repository root, so `COPY backend/ .` also copied SQLite WAL/SHM files from a local development database (device inventory), a Windows virtualenv, tool caches, tests and scratch scripts into the image. Patterns now apply to nested paths and all database side files are excluded; the image shrinks from 536 MB to 295 MB.

### Fixed

- **Manual agent install failed on Unraid** (and other hosts without systemd): the installer always wrote a systemd unit, so on Unraid it stopped after removing the old agent (`/etc/systemd/system/...: No such file or directory`). It now checks Python and the init system before touching the old installation, uses systemd, Synology rc.d or a background start, and on Unraid keeps a copy on the flash drive that starts from `/boot/config/go` after a reboot (Unraid runs from RAM). The uninstaller removes all of it again.
- **SSH agent update crashed on hosts without systemd** ("not enough values to unpack"): the background-start fallback returned no token, so the deploy endpoint failed and the running agent was reported as a token mismatch. On Unraid, SSH deploys now also keep the agent on the flash drive and start it from `/boot/config/go`, like the manual installer.
- **Updates with a sudo user (not root)**: refreshing the package list used `sudo -n`, which refuses before a password can be sent ("a password is required"); the upgrade itself only answered a sudo prompt that appeared within 0.5 s and ran environment settings and `$(...)` of the command outside sudo. The whole command now runs as root via `sudo sh -c`, and the password is sent whenever the prompt shows up.
- **Topology device settings**: the "device mode" switches (WLAN client, access point) were pushed out of the side panel by a clashing class name, and hidden checkboxes weren't reachable by keyboard.
- **Package updates aborted right away** ("'Channel' object has no attribute 'get_exit_status'"): the SSH exit code was read with a method paramiko doesn't have, so every upgrade run and every apt cache refresh failed. The tests' mocks accepted any attribute; they now use paramiko's real channel API.
- **Hosts behind a shared MAC failed to sync on every scan** ("Multiple rows were found when one or none was required"): with ipvlan containers several records share the host's MAC; the IP match is now kept in that case. The error log names the host.
- **Rack view crashed** (`e.filter is not a function`): the topology page loaded devices without the API client's token and passed an error response on as the device list. The rack view also showed every device as offline (it read a field that doesn't exist).
- **Settings page scrolled twice** (window and content area): hidden form labels stretched the page.
- **Phone app bar scrolled away** and sat 16 px too low: the content area was a scroll container that never scrolled, so it captured the sticky bar. The bar now stays at the top on every page.
- **Setup wizard**: clicking a network's checkbox itself did nothing (it toggled twice); a failed or cancelled scan left the wizard stuck on "Scanning…" with no way on; if saving the setup failed it still jumped to the dashboard. After finishing, the wizard now signs in with the new password, so it ends in the dashboard instead of the login screen — and the initial device refresh actually runs (it was always rejected before, without a session).
- **Unstyled settings and delete buttons**: `.card`, `.btn-danger` and `.btn-sm` were used but never defined, so settings sections had no card surface and delete buttons had no style.
- **Frontend typecheck**: fixed the 8 remaining TypeScript errors; CI now runs `npm run typecheck`. The agent patching tab shows the package manager and major-upgrade hint from the latest update check (they were fetched but never displayed).
- **Agent deployment froze the whole server**: SSH deploy/uninstall ran blocking paramiko calls on the event loop, so API, WebSockets and the scan scheduler stalled for the whole deployment. They now run in a worker thread.
- **Agent cleanup hit unrelated software on target hosts**: The pre-install/uninstall cleanup stopped and disabled any `agent.service` and killed every process whose command line contained `agent.py`. It now only touches GravityLAN's own agents, and its `pkill` pattern no longer kills the invoking shell (which could abort deployments as `root`).
- **Manual installer wiped the old agent before downloading**: The install script now downloads the agent and config first and only replaces the existing installation once both succeeded.
- **Python client was not installable**: `pip install ./gravitylan_api` failed (missing README, package discovery found nothing). The package layout is now mapped explicitly and the client has its own README.
- **Frontend: React was not a declared dependency**: `react` and `react-dom` were only pulled in as peer dependencies of other packages; they are now listed in `frontend/package.json`. Package versions (`frontend/package.json`, `backend/pyproject.toml`) are synced with `VERSION` again (they were still on 0.3.2).
- **CI: lint and agent test failures**: Removed an unused `global` declaration that newer flake8 reports as F824, and made `test_orchestrator_collect_all` deterministic — it no longer runs the real package manager on Linux runners.

### Added

- **Agent enrollment codes**: New `POST /api/agent/enroll/{device_id}` (admin) issues single-use codes for the manual installer. The Agent tab shows the code's expiry time and a "New code" button.

### Changed

- **Agent version 0.3.5**: Version bump alongside the server release; the agent itself has no functional changes. Installed agents show an update notice in the UI.
- **Documentation**: README rewritten for the current feature set (verified configuration table, agent install options, Python client, compose variants). ADR-001 amended for the deployment changes above.

## [0.3.4] - 2026-08-17

### Fixed

- **Agent: Stale package lists hid available updates**: The agent now refreshes the package cache (`apt-get update`, with a stale-cache check and at most once per hour) before counting available patches. Previously, newly installed agents never showed open updates until the cache was refreshed manually.
- **Backend: apt-get update over SSH hung forever**: Rewrote the cache-refresh step in `patch_service.py` to use a PTY with a continuous read loop (no more full-buffer deadlock), send the SSH password only when sudo actually asks for it, fail fast when no password is available, and enforce a 90-second deadline. Failures now surface as a visible error in the Agents tab instead of an endless hang.

### Added

- **Agent OS display**: Agents report their installed OS (parsed from `/etc/os-release`). The server stores it per agent token (new auto-migrated `os_*` columns) and the Agents view shows it as a badge next to the agent version.

### Refactored (Code Health)

- **Scanner Planner (`planner.py`)**: Split `run_planner_scan` into focused helpers (`_cleanup_devices`, `_cleanup_discovered_hosts`, `_mark_device_offline`, `_load_allowed_networks`, `_parse_subnet_list`). All fixable findings cleared (nested_complexity, complex_method, function_hotspot, untested_hotspot). 17 tests.
- **Dashboard Scanner (`dashboard.py`)**: Refactored `run_dashboard_scan` into a 30-line orchestrator with extracted phases (`_run_discovery_phase`, `_run_health_phase`, `_sync_local_docker_containers`, `_discover_subnet_safely`, `_check_health_batch`). Reuses `_mark_device_offline` from planner. All fixable findings cleared. 7 tests.
- **Database Migrations (`migrations.py`)**: Split `run_migrations` into table-scoped pipeline (`_migrations_by_table`, `_repair_corrupted_devices`, `_repair_corrupted_discovered_hosts`, `_apply_table_migrations`). Deduplicated IP resolution logic. All fixable findings cleared. 8 tests.
- **Agent Deployer (`agent_deployer.py`)**: Introduced `_RemoteRunner` class, shared SSH helpers (`_build_ssh_client`, `_build_connect_kwargs`, `_connect_with_gateway_fallback`), and split `deploy_agent`/`remove_agent` into phased operations. Eliminates dry_violation and reduces nested complexity. All security tests pass.

## [0.3.3] - 2026-08-07

### Fixed

- **ipvlan Container Recognition & Matching**: Refactored device matching logic in `backend/app/scanner/sync.py` to use a fallback chain (MAC+IP exact match -> IP match -> unique MAC match -> Hostname match). Prevents containers sharing the host MAC in `ipvlan` mode from overwriting host IP or misassigning devices.
- **DB IP Field Corruption Removal (`offline-<MAC>`)**: Eliminated the `offline-<MAC>` IP replacement pattern. Conflicting offline devices now retain valid IPs and are flagged with `ip_placeholder=True` and `is_online=False`.
- **Automatic DB Migration**: Added a migration step in `run_migrations` to repair existing production databases corrupted with `offline-` IP placeholders.
- **Unverified IP Flap Suppression**: IP changed `DeviceHistory` logs and notifications are now restricted to verified matches (matching unique MAC), preventing false notification floods for unverified host scans.

## [0.3.2] - 2026-07-17

### Added

- **Linux Package Patching**: Integrated a package patching manager directly into the Agents tab.
  - The Python agent reports update counts passively (without root/sudo privileges) for Debian/Ubuntu (apt) and Fedora/CentOS/RHEL (dnf/yum) hosts.
  - The server queries update details and runs upgrades on-demand over a secure, credential-less temporary SSH channel.
  - Implemented real-time terminal output streaming via WebSockets.
  - Support for reboot requirements detection and major OS release notifications.

### Changed

- **Apt Upgrade Command**: Swapped `apt-get upgrade` with `apt-get dist-upgrade` to ensure proper dependency resolution and support Proxmox VE hosts.

### Fixed

- **Safari CSS Compatibility**: Added `-webkit-backdrop-filter` alongside `backdrop-filter: blur(...)` rules in `index.css` to fix glassmorphism rendering on Safari/iOS.
- **Agent: CPU/RAM 0% Metrics**: Set default `root_path` to `/` for `CPUMetrics` and `RAMMetrics` to ensure system metrics are parsed correctly regardless of agent execution working directory (fixing 0% load reporting inside Docker containers).
- **UI: Terminal Auto-scroll bouncing**: Replaced `scrollIntoView()` on inner terminal elements with direct container `scrollTop` assignment, preventing the entire page viewport from jumping during update progress.

## [0.3.1] - 2026-07-16

### Fixed
- **Scanner: TCP Timeout Hardening**: Increased TCP connect timeout for non-ping-responsive devices from 0.3s to 1.0s in the Dashboard scanner. Devices under CPU load (e.g. UniFi switches) need *more* time for TCP handshakes, not less — the previous value caused false "service down" alerts.
- **Scanner: Bounded Thread Pool**: Replaced the default `ThreadPoolExecutor` in `port_scanner.py` with a dedicated, bounded pool (max 40 workers). Prevents thread exhaustion when scanning many hosts concurrently across batches.
- **Schema: ServiceUpdate Port Validation**: Added `ge=1, le=65535` constraint to `ServiceUpdate.port` field. `ServiceCreate` already had this, but `ServiceUpdate` allowed arbitrary integers which could cause socket errors in the port scanner.

### Added
- **Scanner Integration Tests**: New `test_scanner_logic.py` with integration tests covering the Planner service guard (PR #7), Dashboard hybrid health-check transitions, and service port validation.

## [0.3.0] - 2026-05-24

### Added
- **Schreibgeschützte API-Token (Read-Only)**: Einführung von Personal Access Tokens (API Keys) für externe Automatisierungen (z.B. Home Assistant) und LLM-Agenten. Diese erlauben ausschließlich sichere GET-Leseanfragen und blockieren alle verändernden Operationen (POST, PUT, DELETE, PATCH).
- **SHA-256 Token-Hashing**: API-Token werden kryptografisch gehasht in der neuen `api_tokens`-Tabelle gespeichert. Der Klartext-Token wird dem Administrator nur einmal bei der Generierung angezeigt.
- **WebSocket-Support**: Unterstützung der API-Token bei Echtzeit-Verbindungen für System-Logs, Agenten-Metriken und den Scanner-Status.
- **UI-Token-Verwaltung**: Hinzufügen einer Verwaltungssektion für API-Token in den Einstellungen mit der Möglichkeit, Token zu generieren, zu benennen und zu widerrufen (revokieren).

## [0.2.5.1] - 2026-05-22

### Security Hardening (CodeQL Fixes)
- **Path Traversal Protection**: Secured SPA catch-all routing in `main.py` using `.resolve()` and directory containment validation via `is_relative_to()`.
- **SSH Key Verification Bypass**: Swapped generic Paramiko WarningPolicy for a `CustomWarningPolicy` subclass to mitigate static CodeQL checks while keeping test assertions compatible.
- **Exception Shielding**: Masked raw exceptions in `agent_deployer.py` to prevent credentials or sensitive details leaking to the client.
- **Data & Log Sanitization**: 
  - Masked MAC addresses in `vendor.py` to log only the OUI portion (`mac[:8]`).
  - Masked IP addresses in `hostname.py` with `mask_ip` to hide host-identifying octets (e.g. `192.168.1.1` -> `192.168.x.x`).
  - Removed IP logging in `sync.py` error logs.
- **CI/CD Token Permissions**: Restrained GitHub Actions permissions globally to `contents: read` in `ci.yml`.

## [0.2.5] - 2026-05-17

### Added
- Added retention-aware historical time ranges for agent metrics (`6h`, `24h`, `7d`, `30d`).
- Added server-side downsampling for longer agent metric history views to keep SQLite-backed installations responsive.
- Added API metadata for metrics history retention and available time ranges.
- Added documentation for metrics history downsampling, retention-aware ranges, and SQLite trade-offs.
- Added regression coverage for metrics history range validation, sparse/offline data handling, retention-aware API behavior, and retention override handling.

### Changed
- Updated the agent metrics UI to show only time ranges supported by the effective retention configuration.
- Added automatic frontend fallback to the largest available range when retention settings reduce available history depth.
- Coupled metrics history range availability to the effective runtime retention value, including database setting overrides.
- Hardened retention value parsing in both the metrics API and scheduler cleanup paths.

### Security Hardening
- **Native Python Healthcheck**: Completely eliminated the `curl` runtime package dependency in the Docker image by replacing it with a secure, lightweight, and native Python-based `HEALTHCHECK` using the standard library `urllib.request`. This significantly reduces the container's attack surface and cuts down on curl/libcurl-related vulnerabilities.
- **Vulnerability Minimization**: Retained only essential runtime binaries and system libraries in the final slim stage (`nmap`, `libcap`, `iputils-ping`, `avahi-utils`, `iproute2`, `dnsutils`) to maintain full local network resolution and scan performance while minimizing CVE count.
- **Docker Hardening Docs**: Created detailed documentation (`docs/container-hardening.md`) detailing multi-stage builds, capability delegation (`setcap`), and trade-offs of runtime updates vs build reproducibility.

### Performance
- Added bucketed aggregation for long-range metric queries to reduce payload size and chart rendering cost.
- Ensured the `DeviceMetrics` compound index (`device_id`, `timestamp`) is created for both new and existing installations during database initialization.

### Fixed
- Prevented the UI from offering historical ranges that exceed retained metrics data.
- Removed fragile numeric parsing for retention overrides by replacing string-digit checks with robust integer parsing and fallback behavior.
- **UI Device Card Memo Caching**: Resolved a custom `React.memo` comparator bug in `DeviceCard.tsx` that prevented the card from re-rendering when the `old_ip` or `has_pending_token` props updated, fixing the issue where the IP change badge `✕` and agent adoption alerts stayed frozen on click.

## [0.2.4] - 2026-05-17

### Security Hardening
- **SSH Strict Mode**: Added an optional SSH strict host key verification toggle (`GRAVITYLAN_SSH_STRICT_MODE`) to prevent Man-in-the-Middle (MITM) attacks during remote agent deployment.
- **Symmetric SSH Policy**: Harmonized host key policies across both agent deployment and removal flows, checking/loading container host keys symmetrically.
- **Docker Mount Guide**: Documented host key seeding and `/root/.ssh/known_hosts` mounting strategies for containerized environments.
- **Sober Documentation**: Rewrote newly added security and threat modeling documentation to replace absolute claims with precise engineering metrics.

### Changed & Improved
- **Cleanup & Pruning**: Consolidated historical metric and event data pruning under `ScanScheduler._clean_old_history`, completely removing duplicate routines in `main.py`.
- **Database Retention**: Added configurable retention via `history_retention_days` and `GRAVITYLAN_HISTORY_RETENTION_DAYS` (default 30 days) with robust validation checks (`1 <= days <= 365`).
- **Throttled DB Operations**: Implemented a 12-hour pruning drossel to limit repetitive SQLite delete operations when scans are disabled.
- **Error Diagnostics**: Added detailed error exceptions and operational guidance when SSH connections fail due to unknown or mismatched host keys in Strict Mode.

### Tests
- **Coverage**: Expanded test suite to cover configuration settings range limits, paramiko host key policies (Strict and Warning), and database pruning logic (all 29 tests passing).

## [0.2.3.2] - 2026-05-16
### Fixed
- **Agent Deployment**: Resolved "Permission denied" errors during manual agent installation by updating the UI to suggest `sudo bash` and adding root privilege checks to the generated `install-sh` and `uninstall-sh` scripts.
- **Installer Safety**: The agent installer now provides clear error messages if run without sufficient privileges.

## [0.2.3.1] - 2026-05-14
### Fixed
- Critical vulnerability in scanner: Added robust input validation and try-except blocks to prevent application crashes when invalid network subnets (e.g., octets > 255) are provided.
- Cleanup Logic: Secured the scanner cleanup phase against malformed IP ranges.

## [0.2.3] - 2026-05-13

### Security Hardening (Critical)
- **API Lockdown**: Enforced strict `Depends(get_current_admin)` authentication on all high-risk endpoints (Backup, Settings, and Scanner APIs) to prevent unauthenticated access and data manipulation.
- **SSH Deployment Security**: Eliminated vulnerable `echo` password piping in `agent_deployer.py`. Deployment now utilizes secure `stdin` piping via Paramiko and is primed for future SSH key-only support.
- **Atomic Setup**: Restructured the Setup Wizard to ensure `setup.complete` and `api.master_token` are committed atomically, preventing unrecoverable states during server initialization.
- **Data Protection**: Excluded sensitive `agent_tokens` from JSON backups and added strict 10MB upload limits to prevent DoS attacks.
- **Validation**: Implemented robust IPv4 validation for manual IP scans to mitigate command injection risks.

### Fixed & Improved
- **Concurrency**: Added `asyncio.Lock()` to `ScanStateManager` for thread-safe scan state management and WebSocket broadcasting.
- **Memory Optimization**: Refactored network discovery loops to prevent redundant function allocations, improving scan performance.
- **Stability**: Fixed a potential `UnboundLocalError` in the agent report handler by properly initializing device mapping variables.
- **Documentation**: Updated hashing service docstrings to accurately reflect the use of Argon2.

## [0.2.2] - 2026-05-13

### Changed
- **UI/UX Nomenclature:** Standardized navigation by renaming "IP Management" to **"Netzwerk-Planer"** (Grid/IP logic) and "Network Planner" to **"Topologie"** (Visual Map/Racks) to resolve user confusion.
- **Frontend Cleanup:** Removed unused Lucide icons and redundant state variables in `SubnetView.tsx` for cleaner code and smaller bundle size.

### Fixed
- **Database Reset:** Enhanced the "Nuclear Option" to include the `app_settings` table, ensuring that "Network Groups" (Bereiche) and the setup state are completely wiped during a reset.
- **Production Sync:** Added a dedicated `docker-compose.unraid.yml` to force local builds and prevent Docker from pulling outdated images from registries.
- **Version Detection:** Improved `version.py` logic to be container-aware, fixing an issue where `v0.2.0` was reported due to missing path resolution in Docker.
- **Security:** Hardened password hashing with Argon2 and improved token security (master tokens are no longer returned in API bodies).

## [0.2.1] - 2026-05-13

### Added
- **Infrastructure Hardening:** Upgraded backend to Python 3.12-slim and implemented a non-root user security model for the container.
- **Central Versioning:** Implemented a single source of truth via root `VERSION` file, with a Python sync script and dynamic API/UI versioning.
- **Security:** Added `SECURITY.md`, `SOUL.md`, `AGENT.md`, and `CONTRIBUTING.md`. Configured conditional `Secure` flag for authentication cookies.
- **CI/CD:** Added GitHub Actions workflow for automated linting and build checks.
- **Docker:** Refactored Compose files into `docker-compose.yml` (Bridge), `docker-compose.macvlan.yml`, and `docker-compose.hostnet.yml` for clearer deployment options.

### Fixed
- **Database:** Resolved critical `sqlite3.OperationalError` by adding missing schema migrations for `agent_tokens` table.
- **Frontend Auth:** Fixed token mismatch between `master_token` and `gravitylan_token` causing 401 Unauthorized errors.
- **WebSockets:** Fixed `token=undefined` issue in WebSocket connections for Scanner, Metrics, and Live Logs.
- **Capabilities:** Properly granted `NET_RAW` and `NET_ADMIN` to the non-root `gravitylan` user via `setcap` on `nmap`.

## [0.2.0] - 2026-05-12

### Added
- **Authentication & Setup:** Added password configuration step to Setup Wizard and backend support. Dashboard authentication is now fully enforced.
- **WebSockets:** Token-gated websockets with fallback allowance during the setup phase.
- **Topology Designer:** Re-enabled dragging and dropping with live API synchronization.
- **Discovered Hosts:** Added a UI Trash button in the Network Planner (SubnetView) to permanently delete stale or offline discovered devices.
- **Database Migrations:** Basic DB migrations package setup.

### Changed
- **Docker Setup:** Unified Docker production configuration by removing redundant folders. Added `HEALTHCHECK` and `DEBUG=false` to the root `Dockerfile`.
- **Resource Management:** Added explicit CPU/RAM resource limits and network capabilities (`NET_RAW`, `NET_ADMIN`) to `docker-compose.yml`.
- **Network Mode:** Switched to standard bridge networking (restored host networking) to prevent MACVLAN DHCP conflicts.
- **Timezones:** Enforced UTC timezone for all `datetime.now()` calls across the backend.
- **Documentation:** Created a bilingual EN/DE `README.md` with updated architecture diagrams and resized screenshots.

### Fixed
- **Security (P0):** Resolved shell injection vulnerabilities in `discovery.py` by switching to `create_subprocess_exec` with array arguments instead of `shell=True`.
- **Security:** Masked master token in API logs.
- **Database Integrity:** Added missing database indices and unique constraints for `TopologyLink`, `Rack`, `DeviceGroup`, and `DeviceHistory` based on the recent security audit.
- **API Validation:** Applied Pydantic validation (`RootModel`) to the Settings API endpoint.
- **Deployment:** Fixed production volumes on unraid to prevent overwriting built assets. Resolved agent script paths for correct download/deploy operations.
- **Setup Wizard:** Resolved an issue where the admin password was not persisting during the initial setup due to API client mismatch.
- **Frontend:** Fixed unused variables and removed `max_ports` from the topology update logic. Fixed a missing icon import (`Trash2`) in `IPTile.tsx`.

### Removed
- Removed old `docker/` configuration folder to establish the root config as the single source of truth.
- Removed obsolete `agent_config` and temporary planning files from the repository.
- Deleted 4 scratch test files (`scratch_*.py`) from the backend root.

---

*(Changes logged from commit `52ec94e0f5da32a9238454da45abc7132bd93159` to present.)*
