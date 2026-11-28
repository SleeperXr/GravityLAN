"""0.8.1: agent host pinning, IP/MAC conflict alerts, cross-origin writes, sessions, setup lock."""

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

    events: list = []
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        events = [e for e in Client(f"http://{IP['webhook']}").get("/events") if e["path"] == "/conflict"]
        if events:
            break
        time.sleep(2)
    body = events[0]["body"] if events else {}
    text = str(body)
    rec.check(bool(events) and "mac_conflict" in text, "webhook target receives device.mac_conflict", f"got {text[:200]}")
    rec.check(MAC["dev-conflict-b"] in text.lower() or IP["dev-conflict"] in text, "the event names the address or the foreign MAC")

    device = c.device_by_ip(IP["dev-conflict"])
    rec.check(bool(device and device.get("presence_frozen")), "the device is marked 'Status unconfirmed' (presence_frozen)")
    health = c.get(f"/api/health/device/{device['id']}") if device else {}
    rec.check(bool(health.get("device", {}).get("presence_frozen")), "the health detail marks it too")
    ctx.state["conflict_device_id"] = device["id"] if device else None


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


CHANGES = [
    Change("Agent host-identity pinning", host_pinning),
    Change("Webhook and notification event `device.mac_conflict`", mac_conflict),
    Change("Isolated CI container smoke test", covered="runs in CI (build-docker job)"),
    Change("A device with an open MAC conflict, whose presence is not probed", covered="checked with device.mac_conflict above (presence_frozen)"),
    Change("Security documentation aligned", covered="documentation only"),
    Change("A service outage on a device with an open MAC conflict", conflict_service_outage),
    Change("Staging files on the target host during an agent deploy", deploy_staging),
    Change("A page on another service of the same host", cross_origin_writes),
    Change("Password checks and hashing", responsive_during_logins),
    Change("Expired browser sessions are removed", bounded_sessions),
    Change("First-run setup completion", setup_serialized),
]

MANUAL = [
    "Agents page: the 'new host' banner shows address and fingerprint, and confirming with the password moves the agent",
    "A device with an IP conflict shows 'Status unconfirmed' on its card, in the list and in the health table",
]
