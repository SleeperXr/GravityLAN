"""Edges of the scan sync (app/scanner/sync.py): records with gaps, MAC conflicts at a known IP,
several records behind one MAC, moved discovered hosts, commit retries and bad input."""

import asyncio
from datetime import datetime, timedelta, timezone
from itertools import permutations
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.device import Device, DeviceHistory, DeviceInterface, DeviceMacObservation, DiscoveredHost
from app.models.network import Subnet
from app.scanner import l2_duplicates, planner, sync
from app.scanner.sync import (
    SyncContext,
    commit_or_discard,
    _find_safe_placeholder_ip,
    _should_apply_custom_name,
    _sync_host_internal,
    load_sync_context,
    sync_docker_containers,
    sync_hosts_batch,
)
from app.services.mac_observations import CONFLICT_QUIET_PERIOD

MAC_A = "00:11:22:33:44:aa"
MAC_B = "00:11:22:33:44:bb"


class Session:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def scan(db):
    async def run(*hosts):
        with patch("app.scanner.sync.async_session", return_value=Session(db)), \
                patch("app.scanner.sync.detect_default_gateways", return_value=[]):
            return await sync_hosts_batch(list(hosts))
    return run


def locked(message="database is locked"):
    return OperationalError("COMMIT", {}, Exception(message))


async def add(db, *records):
    db.add_all(records)
    await db.commit()


def test_context_treats_non_addresses_as_unknown():
    ctx = SyncContext()
    assert ctx.subnet_for("not-an-ip") is None
    assert ctx.subnet_for(None) is None
    assert ctx.segment("not-an-ip") is None
    assert ctx.segment("192.0.2.9") == "192.0.2.0/24"
    assert ctx.is_cross_segment("not-an-ip", "192.0.2.9") is False


async def test_context_skips_an_invalid_subnet(db):
    await add(db, Subnet(cidr="not-a-network", name="broken"), Subnet(cidr="192.0.2.0/24", name="lan"))
    with patch("app.scanner.sync.detect_default_gateways", return_value=[]):
        ctx = await load_sync_context(db)
    assert [str(net) for net, _ in ctx.networks] == ["192.0.2.0/24"]


def test_custom_name_needs_a_discovery_with_a_name_and_a_nameless_device():
    nameless = SimpleNamespace(display_name="Unknown")
    assert _should_apply_custom_name(None, nameless) is False
    assert _should_apply_custom_name(SimpleNamespace(custom_name=None), nameless) is False
    assert _should_apply_custom_name(SimpleNamespace(custom_name="NAS"), nameless) is True
    assert _should_apply_custom_name(SimpleNamespace(custom_name="NAS"), SimpleNamespace(display_name="Mine")) is False


async def test_a_locked_commit_is_rolled_back_and_reported():
    db = SimpleNamespace(commit=AsyncMock(side_effect=locked()), rollback=AsyncMock())
    assert await commit_or_discard(db) == "locked"
    db.rollback.assert_awaited_once()


async def test_commit_raises_on_other_errors():
    db = SimpleNamespace(commit=AsyncMock(side_effect=locked("disk I/O error")), rollback=AsyncMock())
    with pytest.raises(OperationalError):
        await commit_or_discard(db)
    assert db.commit.await_count == 1


async def test_a_locked_batch_is_redone_not_committed_empty(db, scan):
    """The rollback after a lock drops the session's changes; the batch is applied again, so the host is saved."""
    real_commit = db.commit
    calls = 0

    async def commit_locked_once():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise locked()
        await real_commit()

    with patch.object(db, "commit", new=commit_locked_once), \
            patch("app.scanner.sync.asyncio.sleep", new=AsyncMock()) as sleep:
        await scan({"ip": "192.0.2.50", "mac": MAC_A})

    sleep.assert_awaited_once_with(0.2)
    saved = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == "192.0.2.50"))).scalar_one_or_none()
    assert saved is not None


async def test_a_lock_inside_one_host_redoes_the_batch_instead_of_skipping_the_host(db, scan):
    """A flush or DELETE can meet the lock before the commit; the host must not just be logged and dropped."""
    real = sync._sync_host_internal
    calls = 0

    async def locked_once(session, host, ctx):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise locked()
        return await real(session, host, ctx)

    with patch("app.scanner.sync._sync_host_internal", new=locked_once), \
            patch("app.scanner.sync.asyncio.sleep", new=AsyncMock()):
        results = await scan({"ip": "192.0.2.52", "mac": MAC_A})

    assert [r.ip for r in results] == ["192.0.2.52"]
    saved = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == "192.0.2.52"))).scalar_one_or_none()
    assert saved is not None


async def test_a_lock_after_staged_changes_redoes_the_whole_batch_in_a_new_session(db):
    """Host 1 stages its changes, host 2 meets the lock: the next attempt, in its own session,
    saves both, and each webhook goes out once (the first attempt's were never committed)."""
    real = sync._sync_host_internal
    calls = []
    sessions = []

    async def lock_second_host_once(session, host, ctx):
        calls.append(host["ip"])
        sessions.append(session)
        if host["ip"] == "192.0.2.62" and calls.count("192.0.2.62") == 1:
            raise locked()
        return await real(session, host, ctx)

    hooks = AsyncMock()
    # A real new session per attempt, on the test database
    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    with patch("app.scanner.sync.async_session", new=new_session), \
            patch("app.scanner.sync.detect_default_gateways", return_value=[]), \
            patch("app.scanner.sync._sync_host_internal", new=lock_second_host_once), \
            patch("app.scanner.sync.asyncio.sleep", new=AsyncMock()), \
            patch("app.services.webhook_service.trigger_webhooks", new=hooks):
        results = await sync_hosts_batch([{"ip": "192.0.2.61", "mac": MAC_A}, {"ip": "192.0.2.62", "mac": MAC_B}])

    assert calls == ["192.0.2.61", "192.0.2.62", "192.0.2.61", "192.0.2.62"]
    assert sessions[0] is not sessions[2]
    assert sorted(r.ip for r in results) == ["192.0.2.61", "192.0.2.62"]
    saved = (await db.execute(select(DiscoveredHost.ip).where(DiscoveredHost.ip.in_(["192.0.2.61", "192.0.2.62"])))).scalars().all()
    assert sorted(saved) == ["192.0.2.61", "192.0.2.62"]
    sent = [(c.kwargs.get("event_type"), str(c.kwargs.get("data"))) for c in hooks.await_args_list]
    assert len(sent) == len(set(sent))


async def test_a_lock_while_loading_the_context_is_retried(db, scan):
    real = sync.load_sync_context
    calls = 0

    async def locked_once(session):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise locked("database is busy")
        return await real(session)

    with patch("app.scanner.sync.load_sync_context", new=locked_once), \
            patch("app.scanner.sync.asyncio.sleep", new=AsyncMock()):
        await scan({"ip": "192.0.2.63", "mac": MAC_A})

    assert calls == 2
    saved = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == "192.0.2.63"))).scalar_one_or_none()
    assert saved is not None


async def test_a_batch_that_stays_locked_raises_and_sends_no_webhooks(db, scan):
    commit = AsyncMock(side_effect=locked())
    with patch.object(db, "commit", new=commit), \
            patch("app.scanner.sync.asyncio.sleep", new=AsyncMock()), \
            patch("app.services.webhook_service.trigger_webhooks", new=AsyncMock()) as hooks, \
            pytest.raises(OperationalError):
        await scan({"ip": "192.0.2.51", "mac": MAC_B})
    assert commit.await_count == sync.BATCH_ATTEMPTS
    hooks.assert_not_awaited()


async def test_one_failing_host_does_not_stop_the_batch(db, scan):
    real = sync._sync_host_internal

    async def fail_first(session, host, ctx):
        if host["ip"] == "192.0.2.1":
            raise ValueError("bad host")
        return await real(session, host, ctx)

    with patch("app.scanner.sync._sync_host_internal", new=fail_first):
        results = await scan({"ip": "192.0.2.1", "mac": MAC_A}, {"ip": "192.0.2.2", "mac": MAC_B})
    assert [r.ip for r in results] == ["192.0.2.2"]


async def test_loads_the_context_itself_when_called_without_one(db):
    with patch("app.scanner.sync.detect_default_gateways", return_value=[]):
        disc = await _sync_host_internal(db, {"ip": "192.0.2.3", "mac": MAC_A})
    assert disc.ip == "192.0.2.3"


async def test_device_at_the_ip_gets_its_gaps_filled(db, scan):
    dev = Device(ip="192.0.2.10", mac=None, display_name="Unknown", ip_placeholder=True, is_online=False, missed_scans=3)
    disc = DiscoveredHost(ip="192.0.2.10", mac=None, custom_name="Backup NAS", ip_placeholder=True, is_online=False)
    await add(db, dev, disc)

    await scan({"ip": "192.0.2.10", "mac": MAC_A, "vendor": "Acme", "ports": [22, 443]})
    await db.refresh(dev)
    await db.refresh(disc)

    assert (dev.mac, dev.display_name, dev.ip_placeholder, dev.is_online, dev.missed_scans) == (MAC_A, "Backup NAS", False, True, 0)
    assert (disc.mac, disc.vendor, disc.ports, disc.ip_placeholder, disc.is_online) == (MAC_A, "Acme", "[22, 443]", False, True)


async def test_ip_match_stands_when_no_record_holds_the_scanned_mac(db, scan):
    dev = Device(ip="192.0.2.20", mac=MAC_B, display_name="Printer")
    await add(db, dev)
    await scan({"ip": "192.0.2.20", "mac": MAC_A})
    await db.refresh(dev)
    assert (dev.ip, dev.mac) == ("192.0.2.20", MAC_B)


async def test_ip_match_stands_when_an_unraid_host_holds_the_mac(db, scan):
    container = Device(ip="192.0.2.30", mac=MAC_B, display_name="Container")
    host = Device(ip="192.0.2.31", mac=MAC_A, display_name="Tower", hostname="unraid")
    await add(db, container, host)
    await scan({"ip": "192.0.2.30", "mac": MAC_A})
    await db.refresh(container)
    await db.refresh(host)
    assert (container.ip, host.ip) == ("192.0.2.30", "192.0.2.31")
    assert container.old_ip is None


async def test_rejected_ip_match_moves_the_mac_owner_and_removes_the_stale_record(db, scan):
    owner = DiscoveredHost(ip="192.0.2.40", mac=MAC_A, is_online=False)
    stale = DiscoveredHost(ip="192.0.2.41", mac=MAC_B, is_online=False)
    await add(db, owner, stale)
    owner_id = owner.id

    await scan({"ip": "192.0.2.41", "mac": MAC_A})

    rows = (await db.execute(select(DiscoveredHost))).scalars().all()
    assert [(r.id, r.ip) for r in rows] == [(owner_id, "192.0.2.41")]


async def test_mac_match_ignores_case_of_older_relay_rows(db, scan):
    """The agent relay used to store upper-case MACs; the scanner reports lower case."""
    owner = DiscoveredHost(ip="192.0.2.40", mac=MAC_A.upper(), is_online=False)
    stale = DiscoveredHost(ip="192.0.2.41", mac=MAC_B, is_online=False)
    await add(db, owner, stale)
    owner_id = owner.id

    await scan({"ip": "192.0.2.41", "mac": MAC_A})

    rows = (await db.execute(select(DiscoveredHost))).scalars().all()
    assert [(r.id, r.ip) for r in rows] == [(owner_id, "192.0.2.41")]


async def test_occupied_address_stands_when_the_mac_owner_is_live_in_another_subnet(db, scan):
    """A second row at the address broke the unique IP and lost the whole scan batch."""
    router = DiscoveredHost(ip="192.0.2.1", mac=MAC_A, is_online=True)
    occupant = DiscoveredHost(ip="198.51.100.5", mac=MAC_B, custom_name="Old printer", is_online=False)
    await add(db, router, occupant)

    results = await scan({"ip": "198.51.100.5", "mac": MAC_A}, {"ip": "192.0.2.77", "mac": "00:11:22:33:44:cc"})

    assert sorted(r.ip for r in results) == ["192.0.2.77", "198.51.100.5"]
    await db.refresh(router)
    await db.refresh(occupant)
    assert (router.ip, router.mac) == ("192.0.2.1", MAC_A)
    assert (occupant.ip, occupant.mac, occupant.custom_name, occupant.is_online) == ("198.51.100.5", MAC_B, "Old printer", True)
    rows = (await db.execute(select(DiscoveredHost.ip).order_by(DiscoveredHost.ip))).scalars().all()
    assert rows == ["192.0.2.1", "192.0.2.77", "198.51.100.5"]


async def test_several_devices_behind_one_mac_are_no_mac_match(db, scan):
    await add(
        db,
        Device(ip="192.0.2.50", mac=MAC_A, display_name="c1"),
        Device(ip="192.0.2.51", mac=MAC_A, display_name="c2"),
        DiscoveredHost(ip="192.0.2.50", mac=MAC_A),
        DiscoveredHost(ip="192.0.2.51", mac=MAC_A),
    )
    await scan({"ip": "192.0.2.52", "mac": MAC_A})

    devices = (await db.execute(select(Device.ip).order_by(Device.ip))).scalars().all()
    assert devices == ["192.0.2.50", "192.0.2.51"]
    discovered = (await db.execute(select(DiscoveredHost.ip).order_by(DiscoveredHost.ip))).scalars().all()
    assert discovered == ["192.0.2.50", "192.0.2.51", "192.0.2.52"]


async def test_discovered_host_is_found_again_by_name(db, scan):
    known = DiscoveredHost(ip="192.0.2.60", mac=None, hostname="camera", is_online=False)
    await add(db, known)
    await scan({"ip": "192.0.2.61", "mac": None, "hostname": "camera"})
    await db.refresh(known)
    assert known.ip == "192.0.2.61"


PI_HIT = {"ip": "192.0.2.10", "mac": MAC_A, "hostname": "raspberrypi"}


async def add_documented_pi(db, is_online=True):
    dev = Device(ip="192.0.2.10", mac=MAC_A, hostname="raspberrypi", display_name="Pi-hole",
                 notes="DNS", is_online=is_online)
    disc = DiscoveredHost(ip="192.0.2.10", mac=MAC_A, hostname="raspberrypi", custom_name="Pi-hole",
                          is_online=is_online, is_monitored=True)
    await add(db, dev, disc)
    return dev, disc


async def ip_changes(db):
    return (await db.execute(select(DeviceHistory).where(DeviceHistory.status == "ip_changed"))).scalars().all()


@pytest.mark.parametrize("other_ip, other_first", [("192.0.2.50", False), ("192.0.2.5", True)])
async def test_same_name_with_another_mac_does_not_take_over_the_device(db, scan, other_ip, other_first):
    """A second box with the same hostname took over the record, its notes and probes, and in
    every later scan the MAC match pulled it back: an ip_changed event per scan, and the second
    box never got a record of its own."""
    dev, disc = await add_documented_pi(db)
    other = {"ip": other_ip, "mac": MAC_B, "hostname": "raspberrypi"}
    batch = (other, PI_HIT) if other_first else (PI_HIT, other)

    for _ in range(2):
        await scan(*batch)

    await db.refresh(dev)
    await db.refresh(disc)
    assert (dev.ip, dev.mac, dev.old_ip, dev.notes) == ("192.0.2.10", MAC_A, None, "DNS")
    assert (disc.ip, disc.mac) == ("192.0.2.10", MAC_A)
    assert await ip_changes(db) == []
    candidate = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == other_ip))).scalar_one()
    assert (candidate.mac, candidate.hostname, candidate.is_monitored) == (MAC_B, "raspberrypi", False)


async def test_same_name_with_another_mac_leaves_an_offline_device_where_it_is(db, scan):
    """The other box must not make the documented one look online at its address."""
    dev, _ = await add_documented_pi(db, is_online=False)

    await scan({"ip": "192.0.2.50", "mac": MAC_B, "hostname": "raspberrypi"})

    await db.refresh(dev)
    assert (dev.ip, dev.is_online, dev.old_ip) == ("192.0.2.10", False, None)
    candidate = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == "192.0.2.50"))).scalar_one()
    assert (candidate.mac, candidate.is_monitored) == (MAC_B, False)


async def test_a_user_given_name_does_not_pull_in_another_box_with_that_hostname(db, scan):
    nas = Device(ip="192.0.2.20", mac=MAC_A, hostname="ds920.lan", display_name="nas", is_online=True)
    await add(db, nas)

    await scan({"ip": "192.0.2.60", "mac": MAC_B, "hostname": "nas"})

    await db.refresh(nas)
    assert (nas.ip, nas.old_ip) == ("192.0.2.20", None)


@pytest.mark.parametrize("model", [Device, DiscoveredHost])
async def test_name_match_is_literal_not_a_like_pattern(db, scan, model):
    """With ilike, "_" in a scanned name matched any character of a stored one."""
    fields = {"display_name": "Sensor"} if model is Device else {}
    record = model(ip="192.0.2.30", mac=None, hostname="esp-01", is_online=False, **fields)
    await add(db, record)

    await scan({"ip": "192.0.2.70", "mac": None, "hostname": "esp_01"})

    await db.refresh(record)
    assert record.ip == "192.0.2.30"


async def test_name_match_ignores_case(db, scan):
    known = DiscoveredHost(ip="192.0.2.62", mac=None, hostname="Camera", is_online=False)
    await add(db, known)
    await scan({"ip": "192.0.2.63", "mac": None, "hostname": "camera"})
    await db.refresh(known)
    assert known.ip == "192.0.2.63"


async def test_device_name_still_follows_a_dhcp_move_without_any_mac(db, scan):
    dev = Device(ip="192.0.2.40", mac=None, hostname="camera", display_name="Camera", is_online=False)
    await add(db, dev)

    await scan({"ip": "192.0.2.41", "mac": None, "hostname": "camera"})

    await db.refresh(dev)
    assert (dev.ip, dev.old_ip) == ("192.0.2.41", "192.0.2.40")


async def test_a_hit_without_mac_still_follows_the_name_of_a_device_with_one(db, scan):
    """Accepted on purpose: a routed scan sees no MAC, so nothing contradicts the name."""
    dev = Device(ip="192.0.2.42", mac=MAC_A, hostname="camera", display_name="Camera", is_online=False)
    await add(db, dev)

    await scan({"ip": "192.0.2.43", "mac": None, "hostname": "camera"})

    await db.refresh(dev)
    assert (dev.ip, dev.mac) == ("192.0.2.43", MAC_A)


async def test_placeholder_prefers_a_free_old_ip_and_otherwise_counts_up(db):
    taken = Device(ip="0.0.0.0", display_name="placeholder")
    moved = Device(ip="192.0.2.70", old_ip="192.0.2.71", display_name="moved")
    offline = Device(ip="192.0.2.72", old_ip="offline-1", display_name="offline")
    await add(db, taken, moved, offline)
    assert await _find_safe_placeholder_ip(db, moved) == "192.0.2.71"
    assert await _find_safe_placeholder_ip(db, offline) == "0.0.0.1"


async def test_running_container_at_a_known_ip_comes_online(db):
    disc = DiscoveredHost(ip="192.0.2.90", is_online=False, custom_name="Unknown", ip_placeholder=True)
    dev = Device(ip="192.0.2.90", display_name="web", is_online=False, missed_scans=2, ip_placeholder=True,
                 last_seen=datetime(2026, 1, 1, tzinfo=timezone.utc))
    await add(db, disc, dev)

    with patch("app.scanner.sync.async_session", return_value=Session(db)):
        await sync_docker_containers([{"ips": ["192.0.2.90"], "status": "running", "name": "web"}])
    await db.refresh(disc)
    await db.refresh(dev)

    assert (disc.is_online, disc.custom_name, disc.ip_placeholder) == (True, "web", False)
    assert (dev.is_online, dev.missed_scans, dev.ip_placeholder, dev.ip) == (True, 0, False, "192.0.2.90")


@pytest.fixture
def docker(db):
    async def run(*containers):
        with patch("app.scanner.sync.async_session", return_value=Session(db)):
            await sync_docker_containers(list(containers))
    return run


def running(name, ip):
    return {"name": name, "ips": [ip], "status": "running"}


@pytest.mark.parametrize("is_online", [True, False])
async def test_a_container_name_containing_a_device_name_does_not_take_the_device(db, docker, scan, is_online):
    """"AP" is part of "grafana-api": the AP was moved to the container's bridge address, marked online there
    (also while it was down), and a scan that saw it at its own address made that a second host."""
    ap = Device(ip="192.0.2.2", mac=MAC_A, display_name="AP", is_online=is_online, missed_scans=0 if is_online else 5)
    await add(db, ap)

    await docker(running("grafana-api", "172.18.0.5"))
    if is_online:
        await scan({"ip": "192.0.2.2", "mac": MAC_A})

    await db.refresh(ap)
    assert (ap.ip, ap.old_ip, ap.is_online) == ("192.0.2.2", None, is_online)


async def test_a_container_in_the_lan_does_not_take_a_live_device_with_a_similar_name(db, docker, scan):
    """Same subnet: every scan pulled the device back by its MAC, reported an IP change, and lost it again."""
    nextcloud = Device(ip="192.0.2.30", mac=MAC_A, display_name="Nextcloud", is_online=True)
    await add(db, nextcloud)

    for _ in range(2):
        await docker(running("nextcloud-db", "192.0.2.70"))
        await scan({"ip": "192.0.2.30", "mac": MAC_A}, {"ip": "192.0.2.70", "mac": MAC_B})

    await db.refresh(nextcloud)
    assert (nextcloud.ip, nextcloud.old_ip) == ("192.0.2.30", None)
    assert (await db.execute(select(DeviceHistory).where(DeviceHistory.status == "ip_changed"))).first() is None
    container = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == "192.0.2.70"))).scalar_one()
    assert container.mac == MAC_B


async def test_a_device_at_the_container_address_is_not_pushed_aside(db, docker):
    printer = Device(ip="192.0.2.60", mac=MAC_B, display_name="Printer", is_online=False)
    pi = Device(ip="192.0.2.40", mac=MAC_A, display_name="Pi", is_online=True)
    await add(db, printer, pi)

    # The container runs at the printer's address: before, "Pi" was moved there and the printer
    # pushed aside to a 0.0.0.N placeholder
    await docker(running("pi-backup", "192.0.2.60"))

    await db.refresh(printer)
    await db.refresh(pi)
    assert (printer.ip, printer.ip_placeholder, printer.old_ip) == ("192.0.2.60", False, None)
    assert (pi.ip, pi.old_ip) == ("192.0.2.40", None)


async def test_a_container_without_a_record_at_its_address_changes_nothing(db, docker):
    disc = DiscoveredHost(ip="192.0.2.91", hostname="plex", custom_name="Unknown", is_online=False)
    await add(db, disc)

    await docker(running("plex", "192.0.2.92"))

    await db.refresh(disc)
    assert (disc.ip, disc.is_online, disc.custom_name) == ("192.0.2.91", False, "Unknown")


async def test_no_containers_is_a_no_op():
    with patch("app.scanner.sync.async_session") as session:
        await sync_docker_containers([])
    session.assert_not_called()


# --- addresses changing hands within one batch ---------------------------------------------------

MAC_C = "00:11:22:33:44:cc"


async def _sync_after(db, devices: dict, hits: list[tuple[str, str]]) -> dict:
    """{name: (ip, online)} after one batch with real sessions; ``devices`` is {name: (ip, mac)}."""
    await add(
        db,
        *(Device(display_name=name, ip=ip, mac=mac, is_online=True) for name, (ip, mac) in devices.items()),
        *(DiscoveredHost(ip=ip, mac=mac, is_online=True) for ip, mac in devices.values()),
    )
    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    with patch("app.scanner.sync.async_session", new=new_session), \
            patch("app.scanner.sync.detect_default_gateways", return_value=[]), \
            patch("app.scanner.sync.get_vendor", return_value=None):
        for _ in range(2):  # the next scan finds everything in place
            results = await sync_hosts_batch([{"ip": ip, "mac": mac} for ip, mac in hits])
            assert len(results) == len(hits)
    db.expire_all()
    found = {d.display_name: (d.ip, d.is_online) for d in (await db.execute(select(Device))).scalars()}
    hosts = {(h.ip, h.mac) for h in (await db.execute(select(DiscoveredHost))).scalars()}
    assert hosts == set(hits)
    return found


@pytest.mark.parametrize("hits", [
    [("192.0.2.2", MAC_A), ("192.0.2.1", MAC_B)],
    [("192.0.2.1", MAC_B), ("192.0.2.2", MAC_A)],
])
async def test_two_devices_that_swap_addresses_are_both_moved(db, hits):
    found = await _sync_after(db, {"A": ("192.0.2.1", MAC_A), "B": ("192.0.2.2", MAC_B)}, hits)
    assert found == {"A": ("192.0.2.2", True), "B": ("192.0.2.1", True)}


@pytest.mark.parametrize("hits", [
    [("192.0.2.2", MAC_A), ("192.0.2.1", MAC_C)],
    [("192.0.2.1", MAC_C), ("192.0.2.2", MAC_A)],
])
async def test_a_device_takes_the_address_another_one_just_left(db, hits):
    found = await _sync_after(db, {"A": ("192.0.2.1", MAC_A), "C": ("192.0.2.3", MAC_C)}, hits)
    assert found == {"A": ("192.0.2.2", True), "C": ("192.0.2.1", True)}


async def test_three_devices_rotate_their_addresses(db):
    devices = {"A": ("192.0.2.1", MAC_A), "B": ("192.0.2.2", MAC_B), "C": ("192.0.2.3", MAC_C)}
    found = await _sync_after(db, devices, [("192.0.2.2", MAC_A), ("192.0.2.3", MAC_B), ("192.0.2.1", MAC_C)])
    assert found == {"A": ("192.0.2.2", True), "B": ("192.0.2.3", True), "C": ("192.0.2.1", True)}


async def test_a_host_the_database_refuses_does_not_cost_the_others_their_sighting(db, caplog):
    real = sync._sync_host_internal

    async def breaks_a_constraint(session, host, ctx=None):
        if host["ip"] == "192.0.2.92":
            session.add_all([DiscoveredHost(ip=host["ip"]), DiscoveredHost(ip=host["ip"])])
            await session.flush()
        return await real(session, host, ctx)

    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    hooks = AsyncMock()
    with patch("app.scanner.sync.async_session", new=new_session), \
            patch("app.scanner.sync.detect_default_gateways", return_value=[]), \
            patch("app.scanner.sync._sync_host_internal", new=breaks_a_constraint), \
            patch("app.scanner.sync.is_initial_inventory", new=AsyncMock(return_value=False)), \
            patch("app.services.webhook_service.trigger_webhooks", new=hooks):
        results = await sync_hosts_batch([{"ip": f"192.0.2.9{n}", "mac": f"00:11:22:33:55:0{n}"} for n in (1, 2, 3)])

    assert [r.ip for r in results] == ["192.0.2.91", "192.0.2.93"]
    saved = (await db.execute(select(DiscoveredHost.ip).order_by(DiscoveredHost.ip))).scalars().all()
    assert saved == ["192.0.2.91", "192.0.2.93"]
    assert [c.kwargs["data"]["ip"] for c in hooks.await_args_list] == ["192.0.2.91", "192.0.2.93"]
    assert "Failed to save host 2 of 3 (IntegrityError)" in caplog.text
    assert "192.0.2.92" not in caplog.text


async def test_hosts_saved_before_a_lock_are_announced(db):
    """One by one: the second host is refused, the fourth meets a locked database, the fifth is never reached."""
    real = sync._sync_batch_once

    async def once(hosts, pass_macs=None):
        ips = [h["ip"] for h in hosts]
        if len(hosts) > 1 or ips == ["192.0.2.92"]:
            raise sync.IntegrityError("insert", None, Exception("constraint"))
        if ips == ["192.0.2.94"]:
            raise sync.OperationalError("insert", None, Exception("database is locked"))
        return await real(hosts, pass_macs)

    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    hooks = AsyncMock()
    with patch("app.scanner.sync.async_session", new=new_session), \
            patch("app.scanner.sync.detect_default_gateways", return_value=[]), \
            patch("app.scanner.sync._sync_batch_once", new=once), \
            patch("app.scanner.sync.asyncio.sleep", new=AsyncMock()), \
            patch("app.scanner.sync.is_initial_inventory", new=AsyncMock(return_value=False)), \
            patch("app.services.webhook_service.trigger_webhooks", new=hooks):
        with pytest.raises(sync.OperationalError):
            await sync_hosts_batch([{"ip": f"192.0.2.9{n}", "mac": f"00:11:22:33:55:0{n}"} for n in range(1, 6)])

    saved = (await db.execute(select(DiscoveredHost.ip).order_by(DiscoveredHost.ip))).scalars().all()
    assert saved == ["192.0.2.91", "192.0.2.93"]
    assert [c.kwargs["data"]["ip"] for c in hooks.await_args_list] == ["192.0.2.91", "192.0.2.93"]


# --- a further arping answer (l2_duplicate) while addresses change hands ----------------------------


async def _pass(db, *hosts: dict, **options) -> None:
    """One scan pass with real sessions, as the scanner runs it."""
    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    with patch("app.scanner.sync.async_session", new=new_session), \
            patch("app.scanner.sync.detect_default_gateways", return_value=[]), \
            patch("app.scanner.sync.get_vendor", return_value=None), \
            patch("app.services.webhook_service.trigger_webhooks", new=AsyncMock()):
        await sync_hosts_batch(list(hosts), **options)
    db.expire_all()


async def _devices(db) -> list[tuple]:
    """(id, name, address, MAC, placeholder) of every device: a lost, doubled or parked one shows here."""
    rows = (await db.execute(select(Device).order_by(Device.id))).scalars()
    return [(d.id, d.display_name, d.ip, d.mac, bool(d.ip_placeholder)) for d in rows]


async def _open_conflicts(db) -> set[tuple[int, str]]:
    """(device id, foreign MAC) of every open MAC conflict."""
    rows = (await db.execute(select(DeviceMacObservation).where(DeviceMacObservation.state == "open"))).scalars()
    return {(o.device_id, o.observed_mac) for o in rows}


KNOWN = [(1, "A", "192.0.2.1", MAC_A, False), (2, "B", "192.0.2.2", MAC_B, False), (3, "C", "192.0.2.3", MAC_C, False)]
SWAPPED = [(1, "A", "192.0.2.2", MAC_A, False), (2, "B", "192.0.2.1", MAC_B, False), KNOWN[2]]


async def _three_known_devices(db) -> None:
    for device_id, name, ip, mac, _ in KNOWN:
        await add(
            db, Device(id=device_id, display_name=name, ip=ip, mac=mac, is_online=True),
            DiscoveredHost(ip=ip, mac=mac, is_online=True),
        )


def _hits(devices: list[tuple], **extra) -> list[dict]:
    return [{"ip": ip, "mac": mac, **extra} for _, _, ip, mac, _ in devices]


@pytest.mark.parametrize("reverse", [False, True], ids=["A first", "B first"])
@pytest.mark.parametrize("ip, mac, conflict", [
    ("192.0.2.1", MAC_A, (2, MAC_A)),  # A still answers at the address it left
    ("192.0.2.2", MAC_B, (1, MAC_B)),  # so does B
    ("192.0.2.1", MAC_C, (2, MAC_C)),  # C, which was not part of the swap, answers there too
    ("192.0.2.2", MAC_C, (1, MAC_C)),
])
async def test_a_swap_with_a_further_arping_answer_from_a_known_device(db, ip, mac, conflict, reverse):
    """The swap goes through, the extra answer is a conflict of the device now at that address, a clean scan closes it."""
    await _three_known_devices(db)
    hits = _hits(SWAPPED)
    if reverse:
        hits.reverse()
    extra = {"ip": ip, "mac": mac, "l2_duplicate": True}  # l2_duplicates appends it after the regular hosts

    for _ in range(2):  # and it stays that way while the extra answer keeps coming
        await _pass(db, *hits, extra)
        assert await _devices(db) == SWAPPED
        assert await _open_conflicts(db) == {conflict}

    await _pass(db, *_hits(SWAPPED, l2_verified=True))
    assert await _devices(db) == SWAPPED
    assert await _open_conflicts(db) == set()
    hosts = {(h.ip, h.mac) for h in (await db.execute(select(DiscoveredHost))).scalars()}
    assert hosts == {(ip, mac) for _, _, ip, mac, _ in SWAPPED}


@pytest.mark.parametrize("reverse", [False, True], ids=["A first", "B first"])
async def test_a_swap_only_arping_hears_moves_nothing_until_the_arp_table_follows(db, reverse):
    """The ARP table still names the old boxes while arping hears the new ones."""
    await _three_known_devices(db)
    stale, now = _hits(KNOWN), _hits(SWAPPED)
    if reverse:
        stale.reverse()
        now.reverse()
    await _pass(
        db, *stale,
        {"ip": "192.0.2.1", "mac": MAC_B, "l2_duplicate": True}, {"ip": "192.0.2.2", "mac": MAC_A, "l2_duplicate": True},
    )
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B), (2, MAC_A)}

    await _pass(db, *now)
    assert await _devices(db) == SWAPPED
    assert await _open_conflicts(db) == set()


async def test_a_further_arping_answer_saved_one_by_one_moves_nothing(db):
    """The database refuses the batch and its hosts are saved singly: the extra answer is still only a conflict."""
    await _three_known_devices(db)
    real = sync._sync_batch_once

    async def refuses_batches(hosts, pass_macs=None):
        if len(hosts) > 1:
            raise sync.IntegrityError("insert", None, Exception("constraint"))
        return await real(hosts, pass_macs)

    with patch("app.scanner.sync._sync_batch_once", new=refuses_batches):
        await _pass(db, *_hits(KNOWN), {"ip": "192.0.2.1", "mac": MAC_B, "l2_duplicate": True})
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B)}


@pytest.mark.parametrize("reverse", [False, True], ids=["A's address first", "B's address first"])
async def test_a_device_that_also_answers_at_anothers_address_does_not_take_it_over(db, reverse):
    """The ARP table names B at A's address while B answers at its own too: a conflict of A, nobody moves."""
    await _three_known_devices(db)
    hits = [{"ip": "192.0.2.1", "mac": MAC_B}, {"ip": "192.0.2.2", "mac": MAC_B}]
    if reverse:
        hits.reverse()
    for _ in range(2):
        await _pass(db, *hits, {"ip": "192.0.2.1", "mac": MAC_A, "l2_duplicate": True})
        assert await _devices(db) == KNOWN
        assert await _open_conflicts(db) == {(1, MAC_B)}

    await _pass(db, *_hits(KNOWN, l2_verified=True))
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == set()


# --- two boxes at one address over several scans ---------------------------------------------------

A_IP, B_IP, C_IP, FREE_IP = "192.0.2.1", "192.0.2.2", "192.0.2.3", "192.0.2.9"


async def _arping_pass(db, table: list[tuple], answers: dict[str, set[str]], reverse: bool = False) -> None:
    """One scan: what the ARP table holds, completed by the real add_duplicate_answers, then saved."""
    hosts = [{"ip": ip, "mac": mac} for ip, mac in table]
    if reverse:
        hosts.reverse()
    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    with patch.object(l2_duplicates, "async_session", new=new_session), \
            patch.object(l2_duplicates, "arping_path", return_value="/usr/bin/arping"), \
            patch.object(l2_duplicates, "get_vendor", return_value=None), \
            patch.object(l2_duplicates, "probe_answering_macs", new=AsyncMock(
                side_effect=lambda ips, cancel=None: {ip: set(answers[ip]) for ip in ips if ip in answers})):
        await l2_duplicates.add_duplicate_answers(hosts)
    with patch("app.scanner.sync.arping_usable", return_value=True):
        await _pass(db, *hosts, active_scan=True)


DOUBLED = [(A_IP, MAC_B), (B_IP, MAC_B)]
DOUBLED_ANSWERS = {A_IP: {MAC_A, MAC_B}, B_IP: {MAC_B}}


@pytest.mark.parametrize("reverse", [False, True], ids=["A's address first", "B's address first"])
@pytest.mark.parametrize("gap", [[(A_IP, MAC_B)], [(A_IP, MAC_B), (B_IP, None)]], ids=["B missing", "B without MAC"])
@pytest.mark.parametrize("arping", [True, False], ids=["arping", "ARP table only"])
async def test_a_gap_in_one_scan_does_not_push_a_known_device_aside(db, gap, reverse, arping):
    """B answers at A's address too and is once not seen at its own: A stays, the conflict stays at A."""
    await _three_known_devices(db)
    scans = [DOUBLED, gap, DOUBLED, DOUBLED, DOUBLED]
    for number, table in enumerate(scans):
        # The passes every 10 s read only the ARP table: they neither ask arping nor hear A
        asked = DOUBLED_ANSWERS if arping or number != 1 else {}
        await _arping_pass(db, table, asked, reverse)
        assert await _devices(db) == KNOWN, f"scan {number + 1}"
        assert await _open_conflicts(db) == {(1, MAC_B)}, f"scan {number + 1}"

    await _arping_pass(db, [(ip, mac) for _, _, ip, mac, _ in KNOWN], {A_IP: {MAC_A}, B_IP: {MAC_B}, C_IP: {MAC_C}})
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == set()


async def test_a_gap_in_the_very_first_scan_moves_nothing_either(db):
    await _three_known_devices(db)
    await _arping_pass(db, [(A_IP, MAC_B)], DOUBLED_ANSWERS)
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B)}


async def test_a_pass_without_arping_leaves_the_decision_to_the_next_scan(db):
    """The passes every 10 s come before the first scan that asks: no move and no alarm until then."""
    await _three_known_devices(db)
    for _ in range(3):
        await _arping_pass(db, [(A_IP, MAC_B)], {})
        assert await _devices(db) == KNOWN
        assert await _open_conflicts(db) == set()
    await _arping_pass(db, [(A_IP, MAC_B)], DOUBLED_ANSWERS)  # both answer: a conflict
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B)}


async def test_a_dhcp_change_to_the_address_of_a_device_that_is_off_waits_for_arping(db):
    await _three_known_devices(db)
    await _arping_pass(db, [(A_IP, MAC_B)], {})
    assert await _devices(db) == KNOWN
    await _arping_pass(db, [(A_IP, MAC_B)], {A_IP: {MAC_B}})
    assert (await _devices(db))[1][2] == A_IP
    assert await _open_conflicts(db) == set()


async def test_both_boxes_at_both_addresses_are_no_swap(db):
    """Each still answers at its own address, the ARP table happens to name the other one."""
    await _three_known_devices(db)
    both = {A_IP: {MAC_A, MAC_B}, B_IP: {MAC_A, MAC_B}}
    for table in ([(A_IP, MAC_B), (B_IP, MAC_A)], [(A_IP, MAC_A), (B_IP, MAC_B)], [(A_IP, MAC_B), (B_IP, MAC_A)]):
        await _arping_pass(db, table, both)
        assert await _devices(db) == KNOWN
        assert await _open_conflicts(db) == {(1, MAC_B), (2, MAC_A)}


async def test_a_stale_arp_entry_loses_against_what_arping_hears(db):
    """Only A answers at its address, but the ARP table still names B there."""
    await _three_known_devices(db)
    await _arping_pass(db, DOUBLED, DOUBLED_ANSWERS)
    await _arping_pass(db, [(A_IP, MAC_B)], {A_IP: {MAC_A}})
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == set()


async def test_the_address_is_taken_over_once_arping_no_longer_hears_the_other_box(db):
    """A real DHCP change after a conflict: A is gone and B left its own address."""
    await _three_known_devices(db)
    await _arping_pass(db, DOUBLED, DOUBLED_ANSWERS)
    await _arping_pass(db, [(A_IP, MAC_B)], {A_IP: {MAC_B}})
    found = {name: (ip, placeholder) for _, name, ip, _, placeholder in await _devices(db)}
    assert found["B"] == (A_IP, False)
    assert found["A"][1] is True
    assert await _open_conflicts(db) == set()


async def test_without_arping_the_address_is_taken_over_after_the_quiet_period(db):
    await _three_known_devices(db)
    await _pass(db, *({"ip": ip, "mac": mac} for ip, mac in DOUBLED))
    await _pass(db, {"ip": A_IP, "mac": MAC_B})
    assert await _devices(db) == KNOWN

    b = (await db.execute(select(Device).where(Device.id == 2))).scalar_one()
    b.last_seen = datetime.now(timezone.utc) - CONFLICT_QUIET_PERIOD
    await db.commit()
    await _pass(db, {"ip": A_IP, "mac": MAC_B})
    assert (await _devices(db))[1][2] == A_IP


async def test_a_dhcp_change_to_an_address_another_device_left_needs_no_waiting(db):
    """No contradiction anywhere: B takes A's address in the same pass, whether A moved on or is off."""
    await _three_known_devices(db)
    await _arping_pass(db, [(A_IP, MAC_B), (FREE_IP, MAC_A)], {})
    assert [(d[1], d[2], d[4]) for d in await _devices(db)] == [("A", FREE_IP, False), ("B", A_IP, False), ("C", C_IP, False)]
    await _pass(db, {"ip": A_IP, "mac": MAC_C})
    assert (await _devices(db))[2][2] == A_IP


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("own", [True, False], ids=["own address too", "own address gone"])
async def test_a_box_at_two_addresses_ends_at_the_same_one_in_any_order(db, own, reverse):
    """Its own address wins, then a free one; that of another device is no candidate."""
    await _three_known_devices(db)
    hosts = [{"ip": A_IP, "mac": MAC_B}, {"ip": FREE_IP, "mac": MAC_B}] + ([{"ip": B_IP, "mac": MAC_B}] if own else [])
    if reverse:
        hosts.reverse()
    for _ in range(3):
        await _pass(db, *hosts)
        assert [d[2] for d in await _devices(db)] == [A_IP, B_IP if own else FREE_IP, C_IP]
        assert await _open_conflicts(db) == {(1, MAC_B)}


async def test_the_own_interface_of_a_device_is_no_sign_that_it_moved(db):
    """A (two addresses in one subnet) answers at both; B at A's first address does not push A aside."""
    await _three_known_devices(db)
    await add(db, DeviceInterface(device_id=1, ip=FREE_IP, mac=MAC_A))
    await _arping_pass(db, [(A_IP, MAC_B), (FREE_IP, MAC_A)], {A_IP: {MAC_A, MAC_B}})
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B)}


async def test_an_ipvlan_twin_is_no_sign_that_its_host_moved(db):
    """The container shares A's MAC and answers at its own address; A stays where it is."""
    await _three_known_devices(db)
    twin = (4, "A container", FREE_IP, MAC_A, False)
    await add(db, Device(id=4, display_name="A container", ip=FREE_IP, mac=MAC_A, is_online=True))
    await _arping_pass(db, [(A_IP, MAC_B), (FREE_IP, MAC_A)], {A_IP: {MAC_A, MAC_B}, FREE_IP: {MAC_A}})
    assert await _devices(db) == [*KNOWN, twin]
    assert await _open_conflicts(db) == {(1, MAC_B)}


async def test_the_macs_of_a_pass_are_collected_once_when_saved_one_by_one(db):
    real = sync._sync_batch_once

    async def refuses_batches(hosts, pass_macs=None):
        if len(hosts) > 1:
            raise sync.IntegrityError("insert", None, Exception("constraint"))
        return await real(hosts, pass_macs)

    hosts = [{"ip": f"192.0.2.{n}", "mac": f"00:11:22:33:55:{n:02x}"} for n in range(1, 21)]
    with patch("app.scanner.sync._sync_batch_once", new=refuses_batches), \
            patch.object(sync.PassMacs, "of", wraps=sync.PassMacs.of) as collected:
        await _pass(db, *hosts)
    assert collected.call_count == 1


# --- conflicts an active scan confirmed, and what the passive ARP passes make of them ----------------


async def _arp_turbo(db, table: list[tuple]) -> None:
    """The real pass every ten seconds with a simulated ARP table."""
    if not (await db.execute(select(Subnet))).scalars().first():
        await add(db, Subnet(name="LAN", cidr="192.0.2.0/24", is_enabled=True))
    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    with patch("app.scanner.planner.async_session", new=new_session), \
            patch("app.scanner.sync.async_session", new=new_session), \
            patch("app.scanner.planner.get_local_arp_table", return_value=dict(table)), \
            patch("app.scanner.planner.get_linux_stale_ips", return_value=set()), \
            patch("app.scanner.sync.detect_default_gateways", return_value=[]), \
            patch("app.scanner.sync.get_vendor", return_value=None), \
            patch("app.scanner.sync.arping_usable", return_value=True), \
            patch("app.services.webhook_service.trigger_webhooks", new=AsyncMock()):
        assert await planner.run_arp_only_scan() == len(table)
    db.expire_all()


STRAIGHT, CROSSED = [(A_IP, MAC_A), (B_IP, MAC_B)], [(A_IP, MAC_B), (B_IP, MAC_A)]
BOTH = {A_IP: {MAC_A, MAC_B}, B_IP: {MAC_A, MAC_B}}


@pytest.mark.parametrize("reverse", [False, True], ids=["A's address first", "B's address first"])
@pytest.mark.parametrize("age", [timedelta(0), timedelta(days=3)], ids=["new", "days old"])
async def test_the_arp_table_alone_does_not_undo_a_confirmed_mutual_conflict(db, reverse, age):
    """Both boxes answer at both addresses. However the table names them, nobody moves and both conflicts stay."""
    await _three_known_devices(db)
    conflicts = {(1, MAC_B), (2, MAC_A)}
    await _arping_pass(db, STRAIGHT, BOTH, reverse)
    assert await _open_conflicts(db) == conflicts
    for device in (await db.execute(select(Device))).scalars():
        device.last_seen = datetime.now(timezone.utc) - age  # an open conflict freezes it
    await db.commit()

    for table in (CROSSED, STRAIGHT, CROSSED):
        await _arp_turbo(db, table[::-1] if reverse else table)
        assert await _devices(db) == KNOWN
        assert await _open_conflicts(db) == conflicts
        await _arping_pass(db, table, BOTH, reverse)
        assert await _devices(db) == KNOWN
        assert await _open_conflicts(db) == conflicts


async def test_nor_does_it_move_anything_once_the_user_dismissed_the_conflicts(db):
    await _three_known_devices(db)
    await _arping_pass(db, STRAIGHT, BOTH)
    for observation in (await db.execute(select(DeviceMacObservation))).scalars():
        observation.state = "dismissed"
    await db.commit()
    await _arp_turbo(db, CROSSED)
    assert await _devices(db) == KNOWN


async def test_a_conflict_on_one_side_holds_both_devices_in_a_passive_pass(db):
    await _three_known_devices(db)
    await _arping_pass(db, STRAIGHT, {A_IP: {MAC_A, MAC_B}, B_IP: {MAC_B}})
    await _arp_turbo(db, CROSSED)
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B)}
    # Nor does a third one take the address of a box in the conflict, or that box leave for a free one
    await _arp_turbo(db, [(A_IP, MAC_B), (B_IP, MAC_C), (C_IP, MAC_A)])
    assert await _devices(db) == KNOWN
    await _arp_turbo(db, [(FREE_IP, MAC_A)])
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B)}


@pytest.mark.parametrize("reverse", [False, True], ids=["A's address first", "B's address first"])
async def test_a_real_swap_after_a_conflict_needs_one_clear_active_scan(db, reverse):
    await _three_known_devices(db)
    await _arping_pass(db, STRAIGHT, BOTH)
    for half in ({A_IP: {MAC_A, MAC_B}}, {A_IP: {MAC_B}}, {B_IP: {MAC_A}}, {}):  # the other address stays silent
        await _arping_pass(db, CROSSED, half, reverse)
        assert await _devices(db) == KNOWN, half
    await _arping_pass(db, CROSSED, {A_IP: {MAC_B}, B_IP: {MAC_A}}, reverse)
    assert await _devices(db) == SWAPPED
    assert await _open_conflicts(db) == set()


async def test_after_a_conflict_a_device_still_moves_to_a_free_address(db):
    """arping asks only at monitored addresses, so the active scan itself has to be enough there."""
    await _three_known_devices(db)
    await _arping_pass(db, STRAIGHT, BOTH)
    await _arping_pass(db, [(A_IP, MAC_A), (FREE_IP, MAC_B)], {A_IP: {MAC_A}})
    assert [d[2] for d in await _devices(db)] == [A_IP, FREE_IP, C_IP]
    assert await _open_conflicts(db) == set()


@pytest.mark.parametrize("reverse", [False, True])
async def test_a_swap_without_a_conflict_goes_through_in_a_passive_pass(db, reverse):
    await _three_known_devices(db)
    await _arp_turbo(db, CROSSED[::-1] if reverse else CROSSED)
    assert await _devices(db) == SWAPPED
    assert await _open_conflicts(db) == set()


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("own", [[], [(B_IP, MAC_B)]], ids=["B unseen", "B at its own address"])
@pytest.mark.parametrize("answers, conflicts", [
    ({MAC_C}, {(1, MAC_C)}),
    ({MAC_A, MAC_C}, {(1, MAC_C)}),
])
async def test_the_answer_of_a_third_box_does_not_confirm_the_arp_table(db, answers, conflicts, own, reverse):
    """The table names B at A's address, but C answers there: B takes nothing over, C is the conflict."""
    await _three_known_devices(db)
    table = [(A_IP, MAC_B), *own, (C_IP, MAC_C)]
    for _ in range(3):
        await _arping_pass(db, table, {A_IP: answers, B_IP: {MAC_B}, C_IP: {MAC_C}}, reverse)
        assert await _devices(db) == KNOWN
        assert await _open_conflicts(db) == conflicts


class _Arping:
    """arping as a process: (exit code, answering MAC or error text), finished after ``delay`` seconds."""

    def __init__(self, ip: str, code: int, text: str, delay: float):
        self.ip, self.code, self.text, self.delay = ip, code, text, delay
        self.returncode = None

    async def communicate(self):
        await asyncio.sleep(self.delay)
        self.returncode = self.code
        answer = f"Unicast reply from {self.ip} [{self.text}]  0.5ms\n" if self.code == 0 else ""
        return answer.encode(), b"" if self.code == 0 else self.text.encode()


@pytest.mark.parametrize("reverse", [False, True], ids=["A's address first", "B's address first"])
@pytest.mark.parametrize("finish", list(permutations([A_IP, B_IP, C_IP])), ids=lambda order: "-".join(ip[-1] for ip in order))
async def test_a_failed_question_about_one_device_leaves_the_others_protected(db, finish, reverse):
    """arping has no route to C. In whatever order the answers come in, A and B stay protected."""
    await _three_known_devices(db)
    await _arping_pass(db, STRAIGHT, BOTH)
    outcome = {A_IP: (0, MAC_B), B_IP: (1, ""), C_IP: (2, "arping: connect: Network is unreachable")}
    hosts = [{"ip": ip, "mac": mac} for ip, mac in [*CROSSED, (C_IP, MAC_C)]]
    if reverse:
        hosts.reverse()

    async def start(*args, **kwargs):
        ip = args[-1]
        return _Arping(ip, *outcome[ip], delay=0.02 * finish.index(ip))

    new_session = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    with patch.object(l2_duplicates, "async_session", new=new_session), \
            patch.object(l2_duplicates, "arping_path", return_value="/usr/bin/arping"), \
            patch.object(l2_duplicates, "get_vendor", return_value=None), \
            patch.object(l2_duplicates, "_arping_runs", True), \
            patch.object(l2_duplicates.asyncio, "create_subprocess_exec", new=start), \
            patch("app.scanner.sync.arping_usable", new=l2_duplicates.arping_usable):
        await l2_duplicates.add_duplicate_answers(hosts)
        assert l2_duplicates.arping_usable()
        await _pass(db, *hosts, active_scan=True)
    assert await _devices(db) == KNOWN
    assert await _open_conflicts(db) == {(1, MAC_B), (2, MAC_A)}


@pytest.mark.parametrize("others", [[], [(C_IP, MAC_C)]], ids=["alone", "with C"])
async def test_a_move_to_a_free_address_does_not_depend_on_other_devices(db, others):
    await _three_known_devices(db)
    await _arping_pass(db, STRAIGHT, BOTH)
    await _arp_turbo(db, [(FREE_IP, MAC_B), *others])  # reads only the ARP table: B waits for a scan
    assert await _devices(db) == KNOWN
    await _arping_pass(db, [(FREE_IP, MAC_B), *others], {ip: {mac} for ip, mac in others})
    assert [d[2] for d in await _devices(db)] == [A_IP, FREE_IP, C_IP]


async def test_a_device_arping_hears_at_its_own_address_has_not_moved_to_a_free_one(db):
    """The ARP table names A at B's address, arping hears both there; B's second address is no move."""
    await _three_known_devices(db)
    await _arping_pass(db, STRAIGHT, BOTH)
    await _arping_pass(db, [(B_IP, MAC_A), (FREE_IP, MAC_B)], {B_IP: {MAC_A, MAC_B}})
    assert await _devices(db) == KNOWN


async def test_a_part_of_a_scan_is_judged_by_the_whole_scan(db):
    """The dashboard scan saves its new finds separately: B's second address with a web page is no move."""
    await _three_known_devices(db)
    scan = [{"ip": B_IP, "mac": MAC_B}, {"ip": FREE_IP, "mac": MAC_B}]
    await _pass(db, *scan, active_scan=True)
    await _pass(db, {**scan[1], "ports": [80]}, active_scan=True, whole_scan=scan)
    assert await _devices(db) == KNOWN
    assert FREE_IP in (await db.execute(select(DiscoveredHost.ip))).scalars().all()


@pytest.mark.parametrize("reverse", [False, True], ids=["in order", "reversed"])
@pytest.mark.parametrize("second", [FREE_IP, C_IP], ids=["free address", "address of C"])
async def test_a_second_address_does_not_cost_a_device_the_one_it_still_answers_at(db, second, reverse):
    """No conflict known yet: the ARP table names A at B's address, but arping hears B there too."""
    await _three_known_devices(db)
    for _ in range(3):
        await _arping_pass(
            db, [(B_IP, MAC_A), (second, MAC_B)], {B_IP: {MAC_A, MAC_B}, C_IP: {MAC_B, MAC_C}}, reverse,
        )
        assert await _devices(db) == KNOWN
        assert (2, MAC_A) in await _open_conflicts(db)


@pytest.mark.parametrize("reverse", [False, True], ids=["in order", "reversed"])
async def test_a_dhcp_chain_goes_through_once_the_old_address_is_quiet(db, reverse):
    """A takes B's address, B a free one; while B still answers at the old one, both wait. Nobody is parked."""
    await _three_known_devices(db)
    chain = [(B_IP, MAC_A), (FREE_IP, MAC_B)]
    await _arping_pass(db, chain, {B_IP: {MAC_A, MAC_B}}, reverse)
    assert await _devices(db) == KNOWN
    # After a conflict one step per scan: B leaves for the free address, then A takes the one it left
    await _arping_pass(db, chain, {B_IP: {MAC_A}}, reverse)
    assert [(d[2], d[4]) for d in await _devices(db)][:2] == [(A_IP, False), (FREE_IP, False)]
    await _arping_pass(db, chain, {FREE_IP: {MAC_B}}, reverse)
    assert [(d[2], d[4]) for d in await _devices(db)][:2] == [(B_IP, False), (FREE_IP, False)]
    assert await _open_conflicts(db) == set()


@pytest.mark.parametrize("reverse", [False, True], ids=["in order", "reversed"])
async def test_a_clear_dhcp_chain_goes_through_at_once(db, reverse):
    await _three_known_devices(db)
    await _arping_pass(db, [(B_IP, MAC_A), (FREE_IP, MAC_B)], {B_IP: {MAC_A}}, reverse)
    assert [(d[2], d[4]) for d in await _devices(db)][:2] == [(B_IP, False), (FREE_IP, False)]
    assert await _open_conflicts(db) == set()
