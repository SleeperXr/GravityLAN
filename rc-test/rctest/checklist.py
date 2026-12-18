"""The six lines of the release checklist (docs/RELEASING.md), one function each."""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import time
from pathlib import Path

from . import browser, lab
from .api import Client
from .context import Context
from .lab import IP, SUBNET, url

# Titles as in docs/RELEASING.md, so the report block can replace the one in the pre-release
TITLES = {
    "fresh": "Fresh install:",
    "upgrade": "Upgrade with real data:",
    "backup": "Backup and restore on a fresh host:",
    "changes": "What changed:",
    "agents": "Agents:",
    "tag": "Tag and commit:",
}
KEY_TABLES = ("devices", "device_groups", "subnets", "services", "racks", "rack_items", "rack_ports",
              "rack_cables", "topology_links", "agent_tokens", "app_settings", "ssh_known_hosts",
              "webhook_subscriptions")


def releasing_wording(repo: Path) -> dict[str, str]:
    """Each checklist line of docs/RELEASING.md as written there (title -> text without the box)."""
    text = (repo / "docs" / "RELEASING.md").read_text(encoding="utf-8")
    section = text.split("## Checklist", 1)[-1]
    wording: dict[str, str] = {}
    current = None
    for line in section.splitlines():
        match = re.match(r"^- \[ \] (\*\*(.+?)\*\*.*)$", line)
        if match:
            current = match.group(2)
            wording[current] = match.group(1)
        elif current and line.startswith("      ") and line.strip():
            wording[current] += "\n" + line
        else:
            current = None
    return wording


def scan_target_ips() -> list[str]:
    return [IP[s] for s in lab.SCAN_TARGETS]


# ---------------------------------------------------------------------------------------------
# 1. Fresh install
# ---------------------------------------------------------------------------------------------
def fresh_install(ctx: Context) -> None:
    rec = ctx.rec
    ctx.lab.up("fresh")
    c = Client(url("fresh"))
    health = c.wait_healthy()
    rec.check(health.get("version") == ctx.image_version, f"starts with an empty data directory, reports version {health.get('version')}",
              f"expected {ctx.image_version}")
    status = c.setup_status()
    rec.check(status.get("is_setup_complete") is False, "setup wizard is open on the first start")

    if ctx.browser:
        browser.setup_wizard(rec, url("fresh"), SUBNET, ctx.password, scan_target_ips(), ctx.shots / "fresh")
        c.password = ctx.password
        c.login()
    else:
        rec.manual("no browser in this run: the wizard was driven through its API, click through it once by hand")
        c.scan_before_setup([SUBNET], scan_target_ips())
        c.complete_setup(ctx.password, subnets=[SUBNET])
        rec.ok("setup completed through the wizard's API")

    devices = c.devices()
    seen = {d["ip"] for d in devices}
    missing = [ip for ip in scan_target_ips() if ip not in seen]
    rec.check(not missing, f"first scan put {len(devices)} devices on the dashboard", f"missing {missing}")
    with_mac = [d for d in devices if d["ip"] in scan_target_ips() and d.get("mac")]
    rec.check(len(with_mac) == len(scan_target_ips()), "the scan saw the MAC address of every lab device (L2 in the lab network)")
    subnets = c.get("/api/network/subnets")
    rec.check([s["cidr"] for s in subnets] == [SUBNET], f"the scanned network is saved as scan subnet ({[s['cidr'] for s in subnets]})")

    # Persistence: a restart keeps the setup, the password and the devices
    ctx.lab.compose("restart", "fresh")
    c2 = Client(url("fresh"))
    c2.wait_healthy()
    c2.login(ctx.password)
    rec.check(len(c2.devices()) == len(devices), "after a container restart the setup, password and devices are still there")
    bad = c2.request("POST", "/api/auth/login", json_body={"password": ctx.password + "x"}, cookies=False)
    rec.check(bad.status == 401, "a wrong password is refused", f"HTTP {bad.status}")
    log_errors(ctx, "fresh")


def log_errors(ctx: Context, service: str, since: str | None = None) -> None:
    """No ERROR line or traceback in the server log (since a point in time, e.g. the upgrade)."""
    args = ["docker", "logs"]
    if since:
        args += ["--since", since]
    out = ctx.lab._run([*args, ctx.lab.container(service)], check=False).stdout or b""
    lines = [ln for ln in out.decode("utf-8", "replace").splitlines()
             if "[ERROR]" in ln or "[CRITICAL]" in ln or ln.startswith("Traceback")]
    ctx.rec.check(not lines, f"no ERROR or traceback in the log of '{service}'", " | ".join(lines[:3])[:400])


# ---------------------------------------------------------------------------------------------
# 2. Upgrade (seeded previous release, then the optional real data directory)
# ---------------------------------------------------------------------------------------------
def seed_previous_release(ctx: Context) -> Client:
    """Set up the previous release like a user would: scan, names, group, rack, cabling, links, agent."""
    rec = ctx.rec
    ctx.lab.up("upgrade", env={"GL_UPGRADE_IMAGE": ctx.old_image})
    c = Client(url("upgrade"))
    health = c.wait_healthy()
    rec.check(health.get("version") == ctx.old_version, f"previous release {health.get('version')} starts")
    c.scan_before_setup([SUBNET], scan_target_ips())
    c.complete_setup(ctx.password, subnets=[SUBNET])
    c.wait_scan()
    c.post("/api/settings", {"server_url_override": url("upgrade")})

    by_ip = {d["ip"]: d for d in c.devices()}
    web, nas, host = by_ip[IP["dev-web"]], by_ip[IP["dev-nas"]], by_ip[IP["agent-host"]]
    group = c.post("/api/groups", {"name": "RC Servers", "color": "#3366cc"}, expect=(201,))
    c.patch(f"/api/devices/{web['id']}", {"display_name": "RC Web", "notes": "seeded by rc-test", "group_id": group["id"]})
    rack = c.post("/api/topology/racks", {"name": "RC Rack", "units": 24, "notes": "rc-test"})
    c.patch(f"/api/devices/{nas['id']}", {"display_name": "RC NAS", "rack_id": rack["id"], "rack_unit": 10, "rack_height": 2})
    panel = c.post("/api/topology/rack-items", {"rack_id": rack["id"], "name": "RC Patch Panel", "kind": "patch_copper",
                                                "rack_unit": 1, "port_count": 8})
    nas_ports = c.put("/api/topology/ports", {"owner_type": "device", "owner_id": nas["id"], "count": 2})
    panel_ports = [p for p in c.get("/api/topology/cabling")["ports"] if p["rack_item_id"] == panel["id"]]
    c.post("/api/topology/rack-cables", {"a_port_id": panel_ports[0]["id"], "b_port_id": nas_ports[0]["id"], "cable": "Cat6a"})
    c.post("/api/topology/links", {"source_id": web["id"], "target_id": nas["id"], "link_type": "10GbE"})
    c.step_up("credentials")
    c.post("/api/webhooks", {"name": "rc-test", "url": f"http://{IP['webhook']}/hook", "events": ["device.offline"]})
    rec.ok("seeded: group, renamed devices, rack with device, patch panel and cable, topology link, webhook")

    # The agent of the previous release, deployed over SSH like from the device editor
    c.step_up("remote")
    res = c.post(f"/api/agent/deploy/{host['id']}", {"ssh_user": "root", "ssh_password": ctx.root_password})
    rec.check(res.get("status") == "success", f"previous release deploys its agent over SSH ({res.get('message')})")
    agent = wait_agent(c, host["id"], lambda a: a.get("last_seen") and a.get("agent_version"), 150)
    rec.check(agent.get("agent_version") == ctx.old_agent_version,
              f"agent {agent.get('agent_version')} reports to the previous release")
    ctx.state["agent_device_id"] = host["id"]
    return c


def wait_agent(c: Client, device_id: int, ready, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    agent: dict = {}
    while time.monotonic() < deadline:
        agent = next((a for a in c.get("/api/agent/overview")["agents"] if a["device_id"] == device_id), {})
        if ready(agent):
            return agent
        time.sleep(3)
    return agent


def snapshot(c: Client) -> dict:
    """What a user would compare after an upgrade or a restore, keyed by MAC (ids may change on restore)."""
    devices = c.devices()
    groups = {g["id"]: g["name"] for g in c.get("/api/groups")}
    racks = c.get("/api/topology/racks")
    rack_names = {r["id"]: r["name"] for r in racks}
    key = {d["id"]: d.get("mac") or d["ip"] for d in devices}
    cabling = c.get("/api/topology/cabling")
    port_owner = {}
    items = {i["id"]: i["name"] for i in cabling["items"]}
    for p in cabling["ports"]:
        owner = key.get(p["device_id"]) if p["device_id"] else items.get(p["rack_item_id"])
        port_owner[p["id"]] = f"{owner}#{p['number']}"
    return {
        "devices": {key[d["id"]]: {
            "ip": d["ip"], "name": d["display_name"], "type": d["device_type"], "notes": d.get("notes"),
            "group": groups.get(d.get("group_id")), "rack": rack_names.get(d.get("rack_id")),
            "rack_unit": d.get("rack_unit"), "rack_height": d.get("rack_height"),
        } for d in devices},
        "groups": sorted(groups.values()),
        "racks": sorted((r["name"], r["units"], r.get("notes")) for r in racks),
        "rack_items": sorted(items.values()),
        "cables": sorted(tuple(sorted((port_owner.get(cb["a_port_id"]), port_owner.get(cb["b_port_id"])))) + (cb["cable"],)
                         for cb in cabling["cables"]),
        "links": sorted((key.get(l["source_id"]), key.get(l["target_id"]), l["link_type"]) for l in c.get("/api/topology/links")),
        "subnets": sorted(s["cidr"] for s in c.get("/api/network/subnets")),
    }


def compare(rec, before: dict, after: dict, what: str, parts=("devices", "groups", "racks", "rack_items", "cables", "links", "subnets")) -> None:
    for part in parts:
        a, b = before.get(part), after.get(part)
        if part == "devices":
            _compare_devices(rec, a, b, what)
        else:
            rec.check(a == b, f"{what}: {part.replace('_', ' ')} the same ({len(a)})", f"before {a}, after {b}")


def _compare_devices(rec, a: dict, b: dict, what: str) -> None:
    """Every device kept, with the same name, group and rack place; the detail names the first difference."""
    lost = sorted(set(a) - set(b))
    changed = sorted(k for k in a if k in b and a[k] != b[k])
    detail = f"lost {lost}" if lost else ""
    if changed:
        k = changed[0]
        diff = {f: (a[k][f], b[k][f]) for f in a[k] if a[k][f] != b[k].get(f)}
        detail += f" changed {len(changed)}, e.g. {k}: {diff}"
    rec.check(not lost and not changed, f"{what}: all {len(a)} devices with names, groups and rack places", detail.strip())


def _check_migration_copy(ctx: Context) -> None:
    """An upgrade to another version leaves a copy of the database in data/backups."""
    rec = ctx.rec
    backups = ctx.lab.exec("upgrade", "sh", "-c", "ls /app/data/backups 2>/dev/null || true").split()
    copies = [b for b in backups if b.startswith("gravitylan-") and b.endswith(".db")]
    rec.check(bool(copies), f"copy of the database before the migration in data/backups ({', '.join(backups) or 'none'})")
    if copies and not any(b.startswith(f"gravitylan-{ctx.old_version}-") for b in copies):
        # Releases before 0.8.0 do not write data/.last_version, so the copy cannot name them
        rec.skip(f"the copy does not name {ctx.old_version}: that release did not record its version yet")


def upgrade(ctx: Context) -> None:
    rec = ctx.rec
    c = seed_previous_release(ctx)
    before = snapshot(c)
    ctx.state["webhooks_before"] = [w["url"] for w in c.get("/api/webhooks")]

    ctx.lab.stop("upgrade")
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    ctx.lab.up("upgrade", env={"GL_UPGRADE_IMAGE": ctx.image}, recreate=True)
    ctx.state["upgraded_at"] = time.time()
    c = Client(url("upgrade"))
    health = c.wait_healthy(180)
    rec.check(health.get("version") == ctx.image_version, f"{ctx.old_version} → {health.get('version')} starts on the same data")
    c.login(ctx.password)
    rec.ok("the admin password of the previous release still signs in")
    after = snapshot(c)
    compare(rec, before, after, "after the upgrade")
    webhooks = [w["url"] for w in c.get("/api/webhooks")]
    rec.check(webhooks == ctx.state["webhooks_before"], "webhooks kept")
    if ctx.old_version != ctx.image_version:
        _check_migration_copy(ctx)
    log_errors(ctx, "upgrade", since)
    ctx.state["upgrade_snapshot"] = after
    if ctx.browser:
        browser.open_ui(rec, url("upgrade"), ctx.password, ctx.shots / "upgrade", "upgrade")

    if ctx.real_data:
        real_data_upgrade(ctx)
    else:
        rec.manual("no copy of a real data directory given (-RealData): start your own data with this image once by hand")


def _table_counts(db_file: Path) -> dict[str, int]:
    con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in KEY_TABLES if t in names}
    finally:
        con.close()


_COUNT_SCRIPT = """
import json, sqlite3, sys
con = sqlite3.connect("file:/app/data/gravitylan.db?mode=ro", uri=True)
names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
print(json.dumps({t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in sys.argv[1:] if t in names}))
"""


def real_data_upgrade(ctx: Context) -> None:
    """Your own data directory, copied into a volume and started with the image under test.

    The instance sits on the lab network only, which has no way out: its webhooks, notification
    targets and scans of your real networks reach nothing. Nothing of the copy leaves the volume,
    which is removed at the end of the run. Without your password the check reads the database.
    """
    rec = ctx.rec
    src = ctx.real_data
    db = src / "gravitylan.db"
    if not db.is_file():
        rec.fail(f"real data: {src} holds no gravitylan.db")
        return
    with tempfile.TemporaryDirectory() as tmp:  # read the copy, never the original with -wal open
        copy = Path(tmp) / "gravitylan.db"
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        con.backup(dst := sqlite3.connect(copy))
        dst.close()
        con.close()
        before = _table_counts(copy)
    last_version = (src / ".last_version").read_text().strip() if (src / ".last_version").is_file() else "?"
    ctx.lab.create("real")
    ctx.lab.copy_into(src, "real", "/app/data")
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    ctx.lab.start("real")
    health = Client(url("real")).wait_healthy(240)
    rec.check(health.get("version") == ctx.image_version, f"real data ({last_version}, {before.get('devices', 0)} devices) starts with {health.get('version')}")
    after = json.loads(ctx.lab.exec("real", "python3", "-c", _COUNT_SCRIPT, *KEY_TABLES))
    lost = {t: (n, after.get(t)) for t, n in before.items() if after.get(t, 0) < n and t not in ("app_settings",)}
    rec.check(not lost, "real data: no rows lost in " + ", ".join(f"{t} {before[t]}" for t in ("devices", "racks", "topology_links", "agent_tokens") if t in before),
              f"lost {lost}")
    log_errors(ctx, "real", since)
    rec.manual("real data: sign in once and look at devices, racks, topology and agents (the lab instance has no port; use your :next instance)")


# ---------------------------------------------------------------------------------------------
# 3. Agents: the previous agent keeps reporting, the update from the UI works
# ---------------------------------------------------------------------------------------------
def agents(ctx: Context) -> None:
    rec = ctx.rec
    device_id = ctx.state.get("agent_device_id")
    if not device_id:
        rec.fail("no agent from the upgrade check to work with")
        return
    c = ctx.client("upgrade")
    upgraded_at = ctx.state.get("upgraded_at", time.time())

    def reported_after_upgrade(a: dict) -> bool:
        seen = a.get("last_seen")
        if not seen:
            return False
        from datetime import datetime
        return datetime.fromisoformat(seen.replace("Z", "+00:00")).timestamp() > upgraded_at

    agent = wait_agent(c, device_id, reported_after_upgrade, 150)
    rec.check(reported_after_upgrade(agent), f"agent {agent.get('agent_version')} of the previous release keeps reporting after the upgrade")
    ctx.state["agent_kept_reporting"] = reported_after_upgrade(agent)

    if ctx.old_agent_version == ctx.agent_version:
        rec.skip(f"agent version unchanged ({ctx.agent_version}): no update to try")
        return
    rec.check(agent.get("latest_version") == ctx.agent_version,
              f"the Agents page offers {agent.get('latest_version')} (installed {agent.get('agent_version')})")
    c.step_up("remote")
    res = c.post(f"/api/agent/deploy/{device_id}", {"ssh_user": "root", "ssh_password": ctx.root_password})
    rec.check(res.get("status") == "success", f"update over SSH, as the Agent Update Center does it ({res.get('message')})")
    agent = wait_agent(c, device_id, lambda a: a.get("agent_version") == ctx.agent_version, 150)
    ctx.state["agent_updated"] = rec.check(agent.get("agent_version") == ctx.agent_version,
                                           f"agent reports as {agent.get('agent_version')} after the update")


# ---------------------------------------------------------------------------------------------
# 4. Backup and restore on a fresh host
# ---------------------------------------------------------------------------------------------
def backup_restore(ctx: Context) -> None:
    rec = ctx.rec
    src = ctx.client("upgrade")
    src.step_up("instance")
    exported = src.get("/api/backup/export")
    rec.check(isinstance(exported, dict) and exported.get("devices"), f"backup exported ({len(exported.get('devices', []))} devices)")
    (ctx.out / "backup-upgrade.json").write_text(json.dumps(exported, indent=1))
    before = snapshot(src)

    ctx.lab.up("restore")
    dst = Client(url("restore"))
    dst.wait_healthy()
    result = dst.upload("/api/setup/restore", "file", "gravitylan_backup.json", json.dumps(exported).encode())
    rec.ok(f"restored in the setup wizard of a new instance: {result.get('message', result)}")
    dst.complete_setup(ctx.password, restored=True)
    dst.login(ctx.password)
    after = snapshot(dst)
    compare(rec, before, after, "after the restore")

    dst.step_up("instance")
    again = dst.get("/api/backup/export")
    a, b = _comparable_backup(exported), _comparable_backup(again)
    rec.check(a == b, "a backup of the restored instance has the same content", _first_difference(a, b))

    rec.check(dst.get("/api/webhooks") == [], "webhooks are not part of a backup (as documented)")
    tokens = dst.get("/api/auth/tokens")
    rec.check(tokens == [], "API tokens are not part of a backup (as documented)")
    if ctx.browser:
        browser.open_ui(rec, url("restore"), ctx.password, ctx.shots / "restore", "restore")


_VOLATILE = {"exported_at", "created_at", "updated_at", "last_seen", "first_seen", "status_changed_at", "id",
             "timestamp", "version", "app_version"}


def _comparable_backup(data):
    if isinstance(data, dict):
        return {k: _comparable_backup(v) for k, v in data.items() if k not in _VOLATILE}
    if isinstance(data, list):
        return sorted((_comparable_backup(v) for v in data), key=lambda v: json.dumps(v, sort_keys=True))
    return data


def _first_difference(a, b, path="") -> str:
    if type(a) is not type(b):
        return f"{path}: {str(a)[:80]} vs {str(b)[:80]}"
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if a.get(k) != b.get(k):
                return _first_difference(a.get(k), b.get(k), f"{path}.{k}")
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} vs {len(b)} entries"
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                return _first_difference(x, y, f"{path}[{i}]")
    return f"{path}: {str(a)[:80]} vs {str(b)[:80]}" if a != b else ""


# ---------------------------------------------------------------------------------------------
# 6. Tag and commit
# ---------------------------------------------------------------------------------------------
def _tags(repo: Path, out_root: Path | None = None) -> dict[str, str]:
    """Tags -> commit. The wrappers write `git show-ref --tags -d` to out/tags.txt, which also works for a
    worktree (whose .git points to a path outside the mounted checkout); otherwise .git is read directly."""
    listing = out_root / "tags.txt" if out_root else None
    tags = _listed_tags(listing) if listing and listing.is_file() else {}
    if tags:
        return tags
    git = _git_dir(repo)
    if git is None:
        return {}
    tags = _packed_tags(git / "packed-refs")
    tags.update(_loose_tags(git / "refs" / "tags"))
    return tags


def _loose_tags(loose: Path) -> dict[str, str]:
    """Tag files under refs/tags, by their path with forward slashes."""
    if not loose.is_dir():
        return {}
    return {str(ref.relative_to(loose)).replace("\\", "/"): ref.read_text().strip() for ref in loose.rglob("*") if ref.is_file()}


def _listed_tags(listing: Path) -> dict[str, str]:
    """Tags from `git show-ref --tags -d` output; the peeled commit of an annotated tag wins."""
    tags: dict[str, str] = {}
    for line in listing.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        sha, _, ref = line.strip().partition(" refs/tags/")
        if not ref:
            continue
        if ref.endswith("^{}"):
            tags[ref[:-3]] = sha
        else:
            tags.setdefault(ref, sha)
    return tags


def _git_dir(repo: Path) -> Path | None:
    """The repository's git directory, following a worktree's gitdir and commondir; None without one."""
    git = repo / ".git"
    if git.is_file():  # a worktree: "gitdir: ..."
        git = Path(git.read_text().split(":", 1)[1].strip())
    if not git.is_dir():
        return None
    if (git / "commondir").is_file():
        git = (git / (git / "commondir").read_text().strip()).resolve()
    return git


def _packed_tags(packed: Path) -> dict[str, str]:
    """Tags from packed-refs; a peeled line (^sha) replaces the annotated tag's own object."""
    tags: dict[str, str] = {}
    if not packed.is_file():
        return tags
    last = None
    for line in packed.read_text().splitlines():
        if line.startswith("^") and last:
            tags[last] = line[1:].strip()
        elif " refs/tags/" in line:
            sha, ref = line.split(" ", 1)
            last = ref.removeprefix("refs/tags/")
            tags[last] = sha
    return tags


def _check_rc_tags(ctx: Context, tags: dict[str, str], rcs: list[str], release_name: str, base: str) -> None:
    """The RC under test is tagged, is the newest RC, and the final tag (once set) points at the last RC."""
    rec = ctx.rec
    tag = f"v{release_name}"
    if tag not in tags and not ctx.image.startswith("sleeperxr/"):
        rec.manual(f"{ctx.image} is a local build without tag {tag}: test the published RC image for this line")
        return
    rec.check(tag in tags, f"tag {tag} of the image under test exists")
    if rcs and tag in tags:
        rec.check(rcs[-1] == tag, f"{tag} is the newest release candidate of {base} ({rcs[-1]})")
    final = f"v{base}"
    if final in tags:
        rec.check(tags[final] == tags.get(rcs[-1]), f"{final} points at the commit of {rcs[-1]}")
    else:
        _final_not_tagged_yet(rec, tags, rcs, final)


def _final_not_tagged_yet(rec, tags: dict[str, str], rcs: list[str], final: str) -> None:
    last = rcs[-1] if rcs else None
    rec.manual(f"{final} is not tagged yet: when it is, it must point at {last or 'the last RC'} "
               f"({tags.get(last, '?')[:10] if last else '?'}); run rc-test again then")


def tag_and_commit(ctx: Context) -> None:
    rec = ctx.rec
    if "+" in ctx.version:
        rec.manual("a local build of main is not a release: run this line against the published RC image")
        return
    release_name = ctx.release or ctx.version
    base = release_name.split("-", 1)[0]
    tags = _tags(ctx.repo, ctx.out.parent)
    if not tags:
        rec.manual("no tags found (run.ps1/run.sh list them with git; is git on the PATH?), check by hand")
        return
    rcs = sorted((t for t in tags if t.startswith(f"v{base}-rc.")), key=lambda t: int(t.rsplit(".", 1)[1]))
    if "-rc." in release_name:
        _check_rc_tags(ctx, tags, rcs, release_name, base)
        return
    _check_final_tag(rec, tags, rcs, f"v{release_name}")


def _check_final_tag(rec, tags: dict[str, str], rcs: list[str], final: str) -> None:
    """A release is tagged, at the commit of its last RC when it had any."""
    rec.check(final in tags, f"tag {final} exists")
    if rcs and final in tags:
        rec.check(tags[final] == tags[rcs[-1]], f"{final} ({tags[final][:10]}) points at the commit of {rcs[-1]} ({tags[rcs[-1]][:10]})")
    elif not rcs:
        rec.skip("no release candidate for this version (a patch without RC)")
