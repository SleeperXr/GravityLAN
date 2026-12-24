"""0.8.2: address swaps, second boxes at an address, lock waits, password change, agent 0.3.19, agents overview, access log."""

from __future__ import annotations

import base64
import os
import socket
import time

from ..api import Client
from ..checklist import wait_agent
from ..context import Context
from ..lab import IP, MAC, SUBNET, url
from ..release import Change


def address_swap(ctx: Context) -> None:
    """Two known devices swap their addresses: the scan completes and both devices follow their MAC."""
    rec = ctx.rec
    c = ctx.client("upgrade")
    boxes = ("dev-swap-a", "dev-swap-b")
    ctx.lab.up(*boxes)
    try:
        c.start_scan([SUBNET])
        for box in boxes:
            if not c.device_by_ip(IP[box]):
                c.request("POST", f"/api/devices/add-from-ip?ip={IP[box]}")
        ids = {box: (c.device_by_ip(IP[box]) or {}).get("id") for box in boxes}
        macs = {box: ((c.device_by_ip(IP[box]) or {}).get("mac") or "").lower() for box in boxes}
        if not rec.check(all(ids.values()) and all(macs[b] == MAC[b] for b in boxes),
                         "two devices are known with their address and MAC", f"ids {ids}, MACs {macs}"):
            return
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        for box in boxes:
            ctx.lab.exec(box, "ip", "addr", "flush", "dev", "eth0")
        for box, other in zip(boxes, reversed(boxes)):
            ctx.lab.exec(box, "ip", "addr", "add", f"{IP[other]}/24", "dev", "eth0")
        rec.ok(f"{IP[boxes[0]]} and {IP[boxes[1]]} swapped between them")

        found: dict[str, str] = {}
        wanted = {boxes[0]: IP[boxes[1]], boxes[1]: IP[boxes[0]]}
        for _ in range(3):
            c.start_scan([SUBNET])
            found = {box: c.get(f"/api/devices/{ids[box]}")["ip"] for box in boxes}
            if found == wanted:
                break
        rec.check(found == wanted, "after a scan both devices carry their new address", f"found {found}, wanted {wanted}")
        failed = [ln for ln in ctx.lab.logs("upgrade", "--since", since) if "UNIQUE constraint failed" in ln]
        rec.check(not failed, "no UNIQUE constraint error in the server log", " | ".join(failed[:2])[:300])
        web = c.device_by_ip(IP["dev-web"]) or {}
        rec.check(bool(web.get("is_online")), "the other devices of the subnet stay online")
    finally:
        ctx.lab.rm(*boxes)


def second_box(ctx: Context) -> None:
    """A second box answers at a known device's address for a while: a conflict there, and the device stays the same."""
    rec = ctx.rec
    c = ctx.client("upgrade")
    ip, mac_a, mac_b = IP["dev-twin"], MAC["dev-twin-a"], MAC["dev-twin-b"]

    def conflict_open() -> bool:
        return any((g.get("observed_mac") or "").lower() == mac_b for g in c.get("/api/devices/mac-conflicts"))

    ctx.lab.up("dev-twin-a")
    try:
        c.start_scan([SUBNET])
        if not c.device_by_ip(ip):
            c.request("POST", f"/api/devices/add-from-ip?ip={ip}")
        device = c.device_by_ip(ip) or {}
        if not rec.check((device.get("mac") or "").lower() == mac_a, f"device at {ip} is known with MAC {mac_a}", f"device: {device}"):
            return

        ctx.lab.up("dev-twin-b")
        try:
            c.start_scan([SUBNET])
            rec.check(conflict_open(), f"arping hears the second box (MAC {mac_b}) and the scan reports the conflict")
            during = c.get(f"/api/devices/{device['id']}")
            rec.check((during.get("ip"), (during.get("mac") or "").lower()) == (ip, mac_a),
                      "the device keeps its address and MAC while both answer", f"device: {during}")
        finally:
            ctx.lab.rm("dev-twin-b")

        # The first scan may still find the second box in the kernel's ARP table
        scans = 0
        while scans < 3 and (scans == 0 or conflict_open()):
            c.start_scan([SUBNET])
            scans += 1
        after = c.device_by_ip(ip) or {}
        kept = after.get("id") == device["id"] and (after.get("mac") or "").lower() == mac_a
        rec.check(kept and not conflict_open() and not after.get("presence_frozen"),
                  f"once the second box is gone, the conflict closes by itself (after {scans} scan(s); same device, same MAC)",
                  f"device: {after}, conflicts: {c.get('/api/devices/mac-conflicts')}")
    finally:
        ctx.lab.rm("dev-twin-a")


# Run in a lab device: tells the network every 0.3 s that the address is at this box, so the
# server's ARP table names this box there although the other one answers too; for some seconds only, if given
_ANNOUNCE = """
import socket, sys, time
ip, mac = socket.inet_aton(sys.argv[1]), bytes.fromhex(sys.argv[2].replace(":", ""))
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("eth0", 0))
end = time.time() + float(sys.argv[3]) if len(sys.argv) > 3 else float("inf")
while time.time() < end:
    s.send(b"\\xff" * 6 + mac + b"\\x08\\x06\\x00\\x01\\x08\\x00\\x06\\x04\\x00\\x02" + mac + ip + b"\\xff" * 6 + ip)
    time.sleep(0.3)
"""


def doubled_device(ctx: Context) -> None:
    """Known device B also answers at the address of known device A over several scans, once not at its own."""
    rec = ctx.rec
    c = ctx.client("upgrade")
    a, b = "dev-swap-a", "dev-swap-b"
    ctx.lab.up(a, b)
    try:
        c.start_scan([SUBNET])
        for box in (a, b):
            if not c.device_by_ip(IP[box]):
                c.request("POST", f"/api/devices/add-from-ip?ip={IP[box]}")
        ids = {box: (c.device_by_ip(IP[box]) or {}).get("id") for box in (a, b)}
        if not rec.check(all(ids.values()), "two devices are known", f"ids {ids}"):
            return
        home = {box: (IP[box], MAC[box]) for box in (a, b)}

        def state() -> dict:
            devices = {box: c.get(f"/api/devices/{ids[box]}") for box in (a, b)}
            return {box: (d.get("ip"), (d.get("mac") or "").lower()) for box, d in devices.items()}

        def conflicts() -> set:
            return {(d["id"], (g.get("observed_mac") or "").lower())
                    for g in c.get("/api/devices/mac-conflicts") for d in g["devices"] if d["id"] in ids.values()}

        def addresses_of_b(*ips: str) -> None:
            # All with /24: without a route to the asker the kernel would not answer ARP at all
            ctx.lab.exec(b, "sh", "-c", 'ip addr flush dev eth0; for i; do ip addr add "$i/24" dev eth0; done', "sh", *ips)

        addresses_of_b(IP[b], IP[a])
        ctx.lab.exec(b, "sh", "-c", 'nohup python3 -c "$0" "$1" "$2" >/dev/null 2>&1 &', _ANNOUNCE, IP[a], MAC[b])
        named_b = missed = scans = 0
        wrong = []

        def scan() -> bool:
            """One scan; True when the server's ARP table has the second box at its own address after it."""
            nonlocal named_b, scans
            c.start_scan([SUBNET])
            scans += 1
            # address, type, flags (0x0: nobody answers), MAC
            table = [ln.split() for ln in ctx.lab.exec("upgrade", "cat", "/proc/net/arp").splitlines()[1:]]
            macs = {row[0]: row[3].lower() for row in table if row[2] != "0x0"}
            named_b += macs.get(IP[a]) == MAC[b]
            if (now := (state(), conflicts())) != (home, {(ids[a], MAC[b])}):
                wrong.append(f"scan {scans}: {now}")
            return IP[b] in macs

        scan()
        addresses_of_b(IP[a])
        # The kernel keeps the old entry for up to a minute
        while missed < 3 and scans < 15:
            time.sleep(3)
            missed += not scan()
        addresses_of_b(IP[b], IP[a])
        for _ in range(3):
            scan()
        rec.check(named_b > 0 and missed == 3,
                  f"the server's ARP table names the second box at the first one's address (after {named_b} of {scans} scans) "
                  f"and misses it at its own for a while (after {missed})")
        rec.check(not wrong, "every scan leaves both devices at their address and the conflict at the first",
                  " | ".join(wrong)[:600])

        ctx.lab.compose("restart", "-t", "1", b)  # ends the announcements; docker gives it only its own address again
        scans = 0
        while scans < 3 and (scans == 0 or conflicts()):
            c.start_scan([SUBNET])
            scans += 1
        rec.check((state(), conflicts()) == (home, set()),
                  f"once it answers only at its own address, the conflict closes (after {scans} scan(s)), both devices unchanged",
                  f"{state()}, {conflicts()}")
    finally:
        ctx.lab.rm(a, b)


# The image has no "arp" command, so its pass every ten seconds finds no table. An installation with
# net-tools has one; this stands in for it.
_ARP = """#!/bin/sh
awk 'NR > 1 && $3 != "0x0" {print "? (" $1 ") at " $4 " [ether] on " $6}' /proc/net/arp
"""


def mutual_double(ctx: Context) -> None:
    """Two known devices both answer at both addresses while the ARP table names them crossed; then they really swap."""
    rec = ctx.rec
    c = ctx.client("upgrade")
    a, b = boxes = ("dev-swap-a", "dev-swap-b")
    other = {a: b, b: a}
    ctx.lab.up(*boxes)
    try:
        c.start_scan([SUBNET])
        for box in boxes:
            if not c.device_by_ip(IP[box]):
                c.request("POST", f"/api/devices/add-from-ip?ip={IP[box]}")
        ids = {box: (c.device_by_ip(IP[box]) or {}).get("id") for box in boxes}
        if not rec.check(all(ids.values()), "two devices are known", f"ids {ids}"):
            return

        def state() -> tuple:
            found = {(d["id"], (g.get("observed_mac") or "").lower())
                     for g in c.get("/api/devices/mac-conflicts") for d in g["devices"] if d["id"] in ids.values()}
            return {box: c.get(f"/api/devices/{ids[box]}").get("ip") for box in boxes}, found

        def addresses(box: str, *ips: str) -> None:
            ctx.lab.exec(box, "sh", "-c", 'ip addr flush dev eth0; for i; do ip addr add "$i/24" dev eth0; done', "sh", *ips)

        doubled = {box: IP[box] for box in boxes}, {(ids[a], MAC[b]), (ids[b], MAC[a])}
        for box in boxes:
            addresses(box, IP[box], IP[other[box]])
        c.start_scan([SUBNET])
        rec.check(state() == doubled, "a scan reports a conflict at both", f"{state()}")

        ctx.lab.exec("upgrade", "sh", "-c", 'printf %s "$0" > /usr/local/bin/arp && chmod 755 /usr/local/bin/arp', _ARP)
        crossed, wrong = 0, []
        for second in range(30):  # three passes of the ARP table, then scans
            if second % 6 == 0:  # a later answer of the right box uncrosses the table
                for box in boxes:
                    ctx.lab.exec(box, "sh", "-c", 'python3 -c "$0" "$1" "$2" 1.5 >/dev/null 2>&1', _ANNOUNCE, IP[other[box]], MAC[box])
            for box in boxes:  # those passes leave out entries that are not in use ("stale")
                ctx.lab.exec("upgrade", "ping", "-c", "1", "-W", "1", IP[box], check=False)
            table = {row[0]: row[4].lower() for row in
                     (ln.split() for ln in ctx.lab.exec("upgrade", "ip", "neigh", "show").splitlines())
                     if "lladdr" in row and row[-1] != "STALE"}
            crossed += all(table.get(IP[box]) == MAC[other[box]] for box in boxes)
            if (now := state()) != doubled:
                wrong.append(f"second {second}: {now}")
            time.sleep(1)
        ctx.lab.exec("upgrade", "rm", "-f", "/usr/local/bin/arp")
        for _ in range(3):
            c.start_scan([SUBNET])
            if (now := state()) != doubled:
                wrong.append(f"scan: {now}")
        rec.check(crossed >= 10, f"the server's ARP table names them crossed ({crossed} of 30 looks)")
        rec.check(not wrong, "neither the ARP table nor three more scans move a device or drop a conflict", " | ".join(wrong)[:600])

        for box in boxes:
            addresses(box, IP[other[box]])
        swapped = {box: IP[other[box]] for box in boxes}, set()
        scans = 0
        while scans < 4 and (scans == 0 or state() != swapped):
            c.start_scan([SUBNET])
            scans += 1
        rec.check(state() == swapped, f"a real swap afterwards goes through and closes both conflicts (after {scans} scan(s))", f"{state()}")
    finally:
        ctx.lab.exec("upgrade", "rm", "-f", "/usr/local/bin/arp", check=False)
        ctx.lab.rm(*boxes)


def doubled_devices(ctx: Context) -> None:
    doubled_device(ctx)
    mutual_double(ctx)


def lock_waits(ctx: Context) -> None:
    """The run so far had scans, agent reports and health probe passes at the same time: none waited for a lock in vain."""
    lines = ctx.lab.logs("upgrade")
    lost = [ln for ln in lines if "not saved (locked)" in ln or "database is locked" in ln]
    ctx.rec.check(bool(lines) and not lost, "no write was lost to a locked database in the server log so far", " | ".join(lost[:2])[:300])


def _open_stream(client: Client, path: str) -> socket.socket:
    """A WebSocket opened with the client's session cookie; only the handshake, frames are read raw."""
    host = client.base_url.split("://", 1)[1]
    name, _, port = host.partition(":")
    cookie = "; ".join(f"{c.name}={c.value}" for c in client.jar)
    sock = socket.create_connection((name, int(port or 80)), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: {client.base_url}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                  f"Cookie: {cookie}\r\n\r\n").encode())
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        byte = sock.recv(1)
        if not byte:
            break
        head += byte
    if b" 101 " not in head.split(b"\r\n", 1)[0]:
        sock.close()
        raise RuntimeError(f"no WebSocket at {path}: {head[:80]!r}")
    return sock


def _read_exactly(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


def _closed_within(sock: socket.socket, seconds: float) -> bool:
    """True when the server sends a close frame or hangs up in time; other frames are skipped."""
    deadline = time.monotonic() + seconds
    try:
        while (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            first, second = _read_exactly(sock, 2)
            if first & 0x0F == 0x8:
                return True
            size = second & 0x7F
            if size >= 126:
                size = int.from_bytes(_read_exactly(sock, 2 if size == 126 else 8), "big")
            _read_exactly(sock, size)
    except TimeoutError:
        return False
    except OSError:
        return True
    return False


def password_change(ctx: Context) -> None:
    """Changing the password ends the other sessions, wrong ones are limited; on an instance of its own."""
    rec = ctx.rec
    ctx.lab.up("scratch")
    Client(url("scratch")).wait_healthy()
    keeper = Client(url("scratch"))
    keeper.complete_setup(ctx.password)
    keeper.login(ctx.password)
    other = Client(url("scratch"))
    other.login(ctx.password)
    streams = {who: _open_stream(client, "/api/logs/ws") for who, client in (("own", keeper), ("other", other))}
    try:
        rec.ok("two browser sessions, each with the live log open")
        new_password = ctx.password + "-new"
        r = keeper.request("POST", "/api/auth/password",
                           json_body={"current_password": ctx.password, "new_password": new_password})
        rec.check(r.status == 200, "one of them changes the password", f"HTTP {r.status}")
        rec.check(_closed_within(streams["other"], 10), "the live log of the other session is closed")
        rec.check(not _closed_within(streams["own"], 3), "the own live log stays open")
        rec.check(other.request("GET", "/api/auth/me").status == 401, "the other session is logged out")
    finally:
        for sock in streams.values():
            sock.close()

    # Last: the limit also blocks logins from this address for a minute
    statuses = [keeper.request("POST", "/api/auth/password",
                               json_body={"current_password": f"wrong-{i}", "new_password": "never-set-123"}).status for i in range(6)]
    rec.check(statuses == [400] * 5 + [429], f"five wrong current passwords, then 429 ({statuses})")
    ctx.lab.rm("scratch")


def agents_overview(ctx: Context) -> None:
    rec = ctx.rec
    c = ctx.client("upgrade")
    started = time.monotonic()
    agents = c.get("/api/agent/overview")["agents"]
    took = time.monotonic() - started
    agent = next((a for a in agents if a["device_id"] == ctx.state.get("agent_device_id")), {})
    rec.check(bool(agent.get("metrics_count")) and agent.get("uptime_pct") is not None,
              f"the Agents page shows reports and coverage ({agent.get('metrics_count')} reports, "
              f"{agent.get('uptime_pct') or 0:.0f} %) in {took * 1000:.0f} ms", f"agent: {agent}")
    history = agent.get("uptime_history") or []
    rec.check(len(history) == 24 and history[-1] is not None, "24 hourly values, the running hour has one", f"{history}")


def metrics_limit(ctx: Context) -> None:
    c = ctx.client("upgrade")
    device_id = ctx.state.get("agent_device_id")
    statuses = {n: c.request("GET", f"/api/agent/metrics/{device_id}?limit={n}").status for n in (1, 5000, 0, 5001)}
    ctx.rec.check(statuses == {1: 200, 5000: 200, 0: 422, 5001: 422}, "limit 1 and 5000 work, 0 and 5001 are refused", f"{statuses}")


def agent_disks(ctx: Context) -> None:
    rec = ctx.rec
    device_id = ctx.state.get("agent_device_id")
    c = ctx.client("upgrade")
    agent = wait_agent(c, device_id, lambda a: a.get("agent_version") == ctx.agent_version, 60)
    if not rec.check(agent.get("agent_version") == ctx.agent_version, f"agent {agent.get('agent_version')} runs on the lab host"):
        return
    history = c.get(f"/api/agent/metrics/{device_id}?limit=1")
    points = history["snapshots"]
    disks = points[-1].get("disk") if points else None
    rec.check(bool(disks), "and reports its disks", f"answer: {str(history)[:300]}")
    rec.manual("a host with two disks of the same size (Unraid, NAS): after the agent update both show on the Agents page")


def access_log(ctx: Context) -> None:
    rec = ctx.rec
    c = ctx.client("upgrade")
    device = c.device_by_ip(IP["dev-web"])
    c.patch(f"/api/devices/{device['id']}", {"notes": device.get("notes") or ""})
    time.sleep(1)
    lines = ctx.lab.logs("upgrade", "--tail", "400")
    rec.check(any(f"PATCH /api/devices/{device['id']}" in ln for ln in lines), "a changed device shows in the access log")
    rec.check(not any('"GET /api/devices HTTP' in ln and " 200" in ln for ln in lines), "the polled device list does not")


CHANGES = [
    Change("The Agents page loads much faster", agents_overview),
    Change("`GET /api/agent/metrics/{device_id}` accepts a `limit`", metrics_limit),
    Change("Two monitored devices that swapped their addresses", address_swap),
    Change("The duplicate-IP check of 0.8.1", second_box),
    Change("A monitored device that also answered at the address", doubled_devices),
    Change("GravityLAN could stop answering for up to 30 seconds", lock_waits),
    Change("Settings could be overwritten after they failed to load",
           by_hand="open Settings, stop the container, reload the page: an error with Retry instead of default values; "
                   "start it again, Retry shows your values"),
    Change("Agent `0.3.19`: two disks of the same size", agent_disks),
    Change("Agent `0.3.19`: a network share whose server is gone", covered="unit tests (test_gravitylan_agent)"),
    Change("A scheduled full scan that had to make way", covered="unit tests (test_scheduler_loops); watch a scheduled full scan on :next"),
    Change("Health Radar: a slow answer", covered="unit tests"),
    Change("Racks: a device whose move", covered="unit tests"),
    Change("The scan progress and the live update", covered="unit tests"),
    Change("Package updates over SSH: a host that disappears", covered="unit tests"),
    Change("The access log shows changes", access_log),
    Change("`POST /api/auth/password` counts wrong", password_change),
    Change("Changing the password closes", covered="checked with the password limit above"),
    Change("The image is built anew", covered="image scan (Trivy workflow)"),
    Change("The frontend's test tooling resolves glob", covered="development dependency, never in the image"),
]

MANUAL = [
    "Agents on real hosts report their disks after the update to 0.3.19 (Unraid: the array disks, no RAM disks under /mnt)",
]
