"""0.8.1: agent host pinning, IP/MAC conflict alerts, cross-origin writes, sessions, setup lock, Orbit links."""

from __future__ import annotations

import concurrent.futures
import time

from ..api import Client
from ..checklist import wait_agent
from ..context import Context
from ..lab import IP, MAC, SUBNET, url
from ..release import Change

AGENT_DIR = "/opt/gravitylan-agent"


def host_pinning(ctx: Context) -> None:
    """A copy of agent.conf on another machine is refused with 409 and shown for confirmation."""
    rec = ctx.rec
    device_id = ctx.state.get("agent_device_id")
    c = ctx.client("upgrade")
    agent = wait_agent(c, device_id, lambda a: a.get("agent_version") == ctx.agent_version and a.get("last_seen"), 120)
    if agent.get("agent_version") != ctx.agent_version:
        rec.fail(f"needs the updated agent {ctx.agent_version}, found {agent.get('agent_version')}")
        return
    ctx.lab.up("agent-clone")
    tar = ctx.lab._run(["docker", "exec", ctx.lab.container("agent-host"), "tar", "-C", AGENT_DIR, "-cf", "-",
                        "gravitylan-agent.py", "agent.conf"]).stdout
    ctx.lab.exec("agent-clone", "sh", "-c", f"mkdir -p {AGENT_DIR} && tar -C {AGENT_DIR} -xf -", input_bytes=tar)
    ctx.lab.exec("agent-clone", "sh", "-c",
                 f"cd {AGENT_DIR} && (nohup python3 gravitylan-agent.py > clone.log 2>&1 &)")
    rec.ok("agent.conf of the pinned agent copied to a second machine (other machine-id) and started there")

    status = wait_agent(c, device_id, lambda a: a.get("has_pending_host_uid"), 120)
    rec.check(bool(status.get("has_pending_host_uid")), "the server refuses the copy and holds it as a host to confirm")
    rec.check(status.get("pending_host_ip") == IP["agent-clone"],
              f"the banner names the address of the copy ({status.get('pending_host_ip')})")
    fp = status.get("pending_host_fingerprint") or ""
    rec.check(len(fp.replace(":", "")) >= 12, f"and the first digits of its fingerprint ({fp})")
    log = ctx.lab.exec("agent-clone", "sh", "-c", f"cat {AGENT_DIR}/gravitylan-agent.log {AGENT_DIR}/clone.log 2>/dev/null", check=False)
    rec.check("409" in log, "the copied agent is answered with HTTP 409", (log.strip().splitlines() or [""])[-1][:160])

    before = wait_agent(c, device_id, lambda a: True, 1).get("last_seen")
    after = wait_agent(c, device_id, lambda a: a.get("last_seen") and a.get("last_seen") != before, 90).get("last_seen")
    rec.check(after and after != before, "the original host keeps reporting meanwhile")

    c.step_up("remote")
    res = c.request("POST", f"/api/agent/dismiss-host/{device_id}", json_body={})
    rec.check(res.status in (200, 204), f"dismissing the notice works (HTTP {res.status})")
    ctx.lab.exec("agent-clone", "sh", "-c", "pkill -f gravitylan-agent.py || true", check=False)
    ctx.lab.stop("agent-clone")


def mac_conflict(ctx: Context) -> None:
    """Another box answers at a device's address: webhook event, conflict list, status unconfirmed."""
    rec = ctx.rec
    c = ctx.client("upgrade")
    hook = f"http://{IP['webhook']}/conflict"
    c.step_up("credentials")
    c.post("/api/webhooks", {"name": "rc-conflict", "url": hook, "events": ["device.mac_conflict"]})
    Client(f"http://{IP['webhook']}").request("DELETE", "/events", cookies=False)
    device = c.device_by_ip(IP["dev-conflict"])
    rec.check(device and device.get("mac") == MAC["dev-conflict-a"], f"device at {IP['dev-conflict']} is known with MAC {MAC['dev-conflict-a']}")

    ctx.lab.rm("dev-conflict-a")
    ctx.lab.up("dev-conflict-b")
    rec.ok(f"another box (MAC {MAC['dev-conflict-b']}) took the address {IP['dev-conflict']}")
    c.start_scan([SUBNET])

    conflicts = c.get("/api/devices/mac-conflicts")
    hit = next((g for g in conflicts if g.get("observed_mac", "").lower() == MAC["dev-conflict-b"]), None)
    rec.check(hit is not None, "the scan reports the MAC conflict (Devices → MAC conflicts)", f"conflicts: {conflicts}")

    events = _wait_for_hook_events("/conflict", 60)
    text = str(events[0]["body"] if events else {})
    rec.check(bool(events) and "mac_conflict" in text, "webhook target receives device.mac_conflict", f"got {text[:200]}")
    rec.check(MAC["dev-conflict-b"] in text.lower() or IP["dev-conflict"] in text, "the event names the address or the foreign MAC")
    _check_unconfirmed(ctx, c)


def _wait_for_hook_events(path: str, seconds: float) -> list:
    """Events the lab's webhook target received at ``path``, polled until one arrives or time runs out."""
    events: list = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        events = [e for e in Client(f"http://{IP['webhook']}").get("/events") if e["path"] == path]
        if events:
            break
        time.sleep(2)
    return events


def _check_unconfirmed(ctx: Context, c: Client) -> None:
    """The conflicted device and its health detail are marked 'Status unconfirmed'."""
    rec = ctx.rec
    device = c.device_by_ip(IP["dev-conflict"])
    rec.check(bool(device and device.get("presence_frozen")), "the device is marked 'Status unconfirmed' (presence_frozen)")
    health = c.get(f"/api/health/device/{device['id']}") if device else {}
    rec.check(bool(health.get("device", {}).get("presence_frozen")), "the health detail marks it too")
    ctx.state["conflict_device_id"] = device["id"] if device else None


def two_live_boxes(ctx: Context) -> None:
    """Two boxes keep answering at one address: the conflict is reported, stays open, and closes when one goes."""
    rec = ctx.rec
    c = ctx.client("upgrade")
    ip, mac_a, mac_b = IP["dev-twin"], MAC["dev-twin-a"], MAC["dev-twin-b"]
    ctx.lab.up("dev-twin-a")
    c.start_scan([SUBNET])
    if not c.device_by_ip(ip):
        c.request("POST", f"/api/devices/add-from-ip?ip={ip}")
    device = c.device_by_ip(ip)
    rec.check(bool(device) and _lower_mac(device, "mac") == mac_a, f"device at {ip} is known with MAC {mac_a}",
              f"device: {device}")
    if not device:
        return

    ctx.lab.up("dev-twin-b")
    rec.ok(f"a second box (MAC {mac_b}) answers at {ip} too, the first keeps running")
    try:
        device = _check_twins_conflict(ctx, c, ip, mac_b)
    finally:
        ctx.lab.rm("dev-twin-b")
    _check_twin_gone(ctx, c, ip, mac_a, mac_b, device["id"])
    ctx.lab.rm("dev-twin-a")


def _lower_mac(entry: dict | None, field: str) -> str:
    return ((entry or {}).get(field) or "").lower()


def _check_twins_conflict(ctx: Context, c: Client, ip: str, mac_b: str) -> dict:
    """Both boxes answer: the conflict is reported and stays open over further scans; returns the device."""
    rec = ctx.rec
    c.start_scan([SUBNET])
    conflicts = c.get("/api/devices/mac-conflicts")
    hit = next((g for g in conflicts if _lower_mac(g, "observed_mac") == mac_b), None)
    rec.check(hit is not None, "the scan hears both and reports the MAC conflict", f"conflicts: {conflicts}")
    c.start_scan([SUBNET])
    time.sleep(15)  # a few passes of the ARP-only scan, which sees just one of them
    device = c.device_by_ip(ip) or {}
    rec.check(bool(device.get("presence_frozen")),
              "the conflict stays open over further scans while both still answer (Status unconfirmed)")
    return device


def _check_twin_gone(ctx: Context, c: Client, ip: str, mac_a: str, mac_b: str, device_id: int) -> None:
    """With the second box gone, the next scan closes the conflict and keeps the device and its MAC."""
    c.start_scan([SUBNET])
    after = c.device_by_ip(ip)
    conflicts = c.get("/api/devices/mac-conflicts")
    gone = not any(_lower_mac(g, "observed_mac") == mac_b for g in conflicts)
    kept = bool(after) and after.get("id") == device_id and _lower_mac(after, "mac") == mac_a
    ctx.rec.check(gone and kept and not after.get("presence_frozen"),
                  "once the second box is gone, the next scan closes the conflict by itself (same device, same MAC)",
                  f"device: {after}, conflicts: {conflicts}")


def conflict_service_outage(ctx: Context) -> None:
    """The service of a device with an open conflict is still probed: the new box has no web server."""
    rec = ctx.rec
    device_id = ctx.state.get("conflict_device_id")
    if not device_id:
        rec.fail("needs the conflict of the previous check")
        return
    c = ctx.client("upgrade")
    deadline = time.monotonic() + 240
    service: dict = {}
    while time.monotonic() < deadline:
        device = c.get(f"/api/devices/{device_id}")
        service = next((s for s in device.get("services", []) if s["port"] == 80), {})
        if service and not service.get("is_up"):
            break
        time.sleep(5)
    rec.check(bool(service) and service.get("is_up") is False,
              "the HTTP service of the conflicting device is marked down by the health probe (it does not answer any more)",
              f"service: {service}")


def conflict_presence_in_scans(ctx: Context) -> None:
    """The other box goes quiet: planner and dashboard scans keep the conflicting device's presence frozen."""
    rec = ctx.rec
    device_id = ctx.state.get("conflict_device_id")
    if not device_id:
        rec.fail("needs the conflict of the previous check")
        return
    c = ctx.client("upgrade")
    before = c.get(f"/api/devices/{device_id}")
    threshold = c.get("/api/settings").get("scanner.offline_threshold") or "3"
    c.post("/api/settings", {"scanner.offline_threshold": "1"})
    ctx.lab.stop("dev-conflict-b")
    rec.ok(f"nothing answers at {IP['dev-conflict']} any more (offline threshold set to 1 for this check)")
    try:
        c.start_scan([SUBNET])
        after = c.get(f"/api/devices/{device_id}")
        rec.check(after.get("is_online") == before.get("is_online") and after.get("presence_frozen"),
                  "a planner scan that misses the device keeps its presence (status unconfirmed, last known state)",
                  f"is_online {before.get('is_online')} -> {after.get('is_online')}, presence_frozen {after.get('presence_frozen')}")
        c.post("/api/scanner/start-dashboard", {"subnets": [SUBNET]})
        c.wait_scan()
        after = c.get(f"/api/devices/{device_id}")
        rec.check(after.get("is_online") == before.get("is_online") and after.get("presence_frozen"),
                  "a dashboard scan that misses the device keeps its presence too",
                  f"is_online {before.get('is_online')} -> {after.get('is_online')}, presence_frozen {after.get('presence_frozen')}")
    finally:
        c.post("/api/settings", {"scanner.offline_threshold": str(threshold)})
        ctx.lab.up("dev-conflict-b")


def cross_origin_writes(ctx: Context) -> None:
    rec = ctx.rec
    c = ctx.client("upgrade")
    own = url("upgrade")
    other_port = own.rsplit(":", 1)[0] + ":9999"
    r = c.request("POST", "/api/notifications/read-all", json_body={}, headers={"Origin": other_port})
    rec.check(r.status == 403, f"POST with the session cookie from {other_port} is refused", f"HTTP {r.status}")
    r = c.request("POST", "/api/notifications/read-all", json_body={}, headers={"Origin": "http://evil.example"})
    rec.check(r.status == 403, "POST with the session cookie from a foreign site is refused", f"HTTP {r.status}")
    r = c.request("POST", "/api/notifications/read-all", json_body={}, headers={"Origin": own})
    rec.check(r.status == 200, "POST from GravityLAN's own origin works", f"HTTP {r.status}")
    r = c.request("POST", "/api/notifications/read-all", json_body={})
    rec.check(r.status == 200, "POST without Origin (scripts) works", f"HTTP {r.status}")


def bounded_sessions(ctx: Context) -> None:
    rec = ctx.rec
    first = ctx.client("upgrade")
    rec.check(first.request("GET", "/api/auth/me").status == 200, "a session is signed in")
    started = time.monotonic()
    for _ in range(130):
        Client(url("upgrade")).login(ctx.password)
    took = time.monotonic() - started
    status = first.request("GET", "/api/auth/me").status
    rec.check(status == 401, f"after 130 more logins ({took:.0f}s) the oldest session is gone (at most 128 kept)", f"HTTP {status}")
    rec.check(ctx.client("upgrade").request("GET", "/api/auth/me").status == 200, "a new login still works")


def responsive_during_logins(ctx: Context) -> None:
    rec = ctx.rec
    probe = Client(url("upgrade"))
    probe.wait_healthy()
    stop = time.monotonic() + 8
    latencies: list[float] = []

    def logins() -> int:
        # Four at a time: the login limit reserves an attempt per request in flight (5 per address)
        n = 0
        while time.monotonic() < stop:
            status = Client(url("upgrade")).request("POST", "/api/auth/login", json_body={"password": ctx.password}).status
            n += status == 200
            if status == 429:
                time.sleep(1)
        return n

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(logins) for _ in range(4)]
        while time.monotonic() < stop:
            t = time.monotonic()
            probe.request("GET", "/api/health", cookies=False)
            latencies.append(time.monotonic() - t)
            time.sleep(0.1)
        count = sum(f.result() for f in futures)
    worst = max(latencies)
    rec.check(worst < 1.0, f"/api/health answers within {worst * 1000:.0f} ms (worst of {len(latencies)}) during {count} parallel logins",
              "the server stalls while it checks passwords")


def setup_serialized(ctx: Context) -> None:
    rec = ctx.rec
    ctx.lab.up("scratch")
    Client(url("scratch")).wait_healthy()
    passwords = [f"{ctx.password}-a", f"{ctx.password}-b"]

    def complete(pw: str) -> int:
        return Client(url("scratch")).request("POST", "/api/setup/complete", json_body={"admin_password": pw}).status

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        statuses = list(pool.map(complete, passwords))
    rec.check(sorted(statuses) == [200, 400], f"two setups at once: one wins, the other gets 400 ({statuses})")
    works = [pw for pw in passwords if Client(url("scratch")).request("POST", "/api/auth/login", json_body={"password": pw}).status == 200]
    rec.check(len(works) == 1, "exactly one admin password was set")
    ctx.lab.rm("scratch")


def deploy_staging(ctx: Context) -> None:
    rec = ctx.rec
    rec.check(ctx.state.get("agent_updated", False), "deploy and update over SSH with the new staging work (see Agents)")
    rec.skip("a link planted in /tmp is covered by unit tests (test_agent_deployer_steps)")


# Orbit map (#293, #294): the beams are drawn by GravityUI, so the lab prepares a host with guests on the
# upgraded instance and checks what the API stores; how the map looks and behaves is asked by hand
ORBIT_HINT = "Orbit map of the upgraded instance (http://127.0.0.1:18081)"


def orbit_scenario(ctx: Context) -> dict | None:
    """RC NAS as host with three guests: RC Web (seeded 10GbE beam), the webhook box (Virtual beam), agent host (no beam)."""
    if "orbit" in ctx.state:
        return ctx.state["orbit"]
    rec = ctx.rec
    c = ctx.client("upgrade")
    by_ip = {d["ip"]: d for d in c.devices()}
    try:
        host, web, box, agent = (by_ip[IP[k]] for k in ("dev-nas", "dev-web", "webhook", "agent-host"))
    except KeyError as exc:
        rec.fail(f"the upgraded instance misses a lab device ({exc})")
        ctx.state["orbit"] = None
        return None
    c.patch(f"/api/devices/{host['id']}", {"is_host": True})
    for guest in (web, box, agent):
        c.patch(f"/api/devices/{guest['id']}", {"parent_id": host["id"]})
    links = c.get("/api/topology/links")

    def between(a: int, b: int) -> list[dict]:
        return [l for l in links if {l["source_id"], l["target_id"]} == {a, b}]

    cable = next(iter(between(web["id"], host["id"])), None)
    virtual = next(iter(between(box["id"], host["id"])), None) or c.post(
        "/api/topology/links", {"source_id": box["id"], "target_id": host["id"], "link_type": "Virtual"})
    for link in between(agent["id"], host["id"]):
        c.request("DELETE", f"/api/topology/links/{link['id']}")
    orbit = {"host": host, "web": web, "box": box, "agent": agent, "cable": cable, "virtual": virtual}
    ctx.state["orbit"] = orbit
    rec.ok(f"{host.get('display_name') or host['ip']} is a host; guests: {web.get('display_name') or web['ip']} "
           f"(10GbE beam), {IP['webhook']} (Virtual beam), {IP['agent-host']} (no beam)")
    return orbit


def orbit_multi_select(ctx: Context) -> None:
    rec = ctx.rec
    orbit = orbit_scenario(ctx)
    if not orbit:
        return
    if not orbit["cable"]:
        rec.fail("the seeded 10GbE beam between RC Web and RC NAS is missing after the upgrade")
        return
    c = ctx.client("upgrade")
    # What the link inspector sends for several beams: one PATCH per beam with the shared fields
    ids = [orbit["cable"]["id"], orbit["virtual"]["id"]]
    for link_id in ids:
        c.patch(f"/api/topology/links/{link_id}", {"color": "#ff8800", "role": "backup"})
    stored = {l["id"]: l for l in c.get("/api/topology/links")}
    rec.check(all(stored[i]["color"] == "#ff8800" and stored[i]["role"] == "backup" for i in ids),
              "colour and role set on two beams one after another are stored for both")
    for link_id in ids:
        c.patch(f"/api/topology/links/{link_id}", {"color": None, "role": "primary"})
    stored = {l["id"]: l for l in c.get("/api/topology/links")}
    rec.check(all(stored[i]["color"] is None and stored[i]["role"] == "primary" for i in ids),
              "and both reset again (no colour, primary)")
    rec.manual(f"{ORBIT_HINT}, edit mode: Ctrl+click both beams at RC NAS; the inspector shows the type as mixed, "
               "a colour or role set there changes both, and deleting both asks first (cancel it)")


def orbit_virtual_links(ctx: Context) -> None:
    rec = ctx.rec
    orbit = orbit_scenario(ctx)
    if not orbit:
        return
    c = ctx.client("upgrade")
    stored = {l["id"]: l for l in c.get("/api/topology/links")}
    rec.check(stored.get(orbit["virtual"]["id"], {}).get("link_type") == "Virtual",
              "a beam of type Virtual is stored and listed as Virtual")
    if orbit["cable"]:
        rec.check(stored.get(orbit["cable"]["id"], {}).get("link_type") == "10GbE",
                  "the seeded host-guest beam still carries 10GbE (the map should offer to switch it)")
    rec.manual(f"{ORBIT_HINT}: the Virtual beam at RC NAS is thin and faint, without photons or speed pill; "
               "edit mode offers to switch the 10GbE beam RC Web-RC NAS to Virtual, after a confirmation the beam "
               f"stays and only its type changes; a new beam drawn from {IP['agent-host']} to RC NAS starts as Virtual "
               "(delete it again, the path tracing check needs that guest without a beam); "
               "Settings has a colour for Virtual")


def orbit_trace_guest(ctx: Context) -> None:
    rec = ctx.rec
    orbit = orbit_scenario(ctx)
    if not orbit:
        return
    c = ctx.client("upgrade")
    agent = c.get(f"/api/devices/{orbit['agent']['id']}")
    beams = [l for l in c.get("/api/topology/links")
             if {l["source_id"], l["target_id"]} == {orbit["agent"]["id"], orbit["host"]["id"]}]
    rec.check(agent.get("parent_id") == orbit["host"]["id"] and not beams,
              f"{IP['agent-host']} is a guest of RC NAS without a beam to it")
    rec.manual(f"{ORBIT_HINT}: trace the path from RC Web to {IP['agent-host']}; it is found and its last hop "
               "RC NAS -> guest reads Virtual, and no beam is drawn or saved for it")


CHANGES = [
    Change("Agent host-identity pinning", host_pinning),
    Change("Webhook and notification event `device.mac_conflict`", mac_conflict),
    Change("Isolated CI container smoke test", covered="runs in CI (build-docker job)"),
    Change("Several light beams can be edited at once on the Orbit map", orbit_multi_select),
    Change("Link type **Virtual**", orbit_virtual_links),
    Change("A device with an open MAC conflict, whose presence is not probed", covered="checked with device.mac_conflict above (presence_frozen)"),
    Change("Security documentation aligned", covered="documentation only"),
    Change("A device with an open MAC conflict could still be marked online or offline", conflict_presence_in_scans),
    Change("A service outage on a device with an open MAC conflict", conflict_service_outage),
    Change("Staging files on the target host during an agent deploy", deploy_staging),
    Change("A page on another service of the same host", cross_origin_writes),
    Change("Password checks and hashing", responsive_during_logins),
    Change("Expired browser sessions are removed", bounded_sessions),
    Change("First-run setup completion", setup_serialized),
    Change("Path tracing on the Orbit map", orbit_trace_guest),
    Change("Two devices that answer at one address at the same time", two_live_boxes),
]

MANUAL = [
    "Agents page: the 'new host' banner shows address and fingerprint, and confirming with the password moves the agent",
    "A device with an IP conflict shows 'Status unconfirmed' on its card, in the list and in the health table",
]
