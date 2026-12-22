"""Less database work per pass: the Turbo throttle, the MAC conflict close only where one is open,
and agent reports that leave a device's interfaces and services unloaded."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event, inspect, select

import app.scanner.planner as planner
import app.scanner.sync as sync_mod
from app.models.agent import AgentToken
from app.models.device import Device, DeviceMacObservation
from app.models.network import Subnet
from app.services import agent_telemetry

MAC_A = "00:11:22:33:44:aa"
MAC_B = "00:11:22:33:44:bb"


class _SameSession:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *exc):
        return False


async def _scan(db, *hosts):
    with patch("app.scanner.sync.async_session", return_value=_SameSession(db)), \
            patch("app.scanner.sync.detect_default_gateways", return_value=[]), \
            patch("app.services.webhook_service.trigger_webhooks", new=AsyncMock()):
        return await sync_mod.sync_hosts_batch(list(hosts))


# --- Turbo throttle ---------------------------------------------------------

@pytest.fixture
def turbo(monkeypatch, db):
    """run_arp_only_scan against a fixed ARP table and clock; returns the sync mock and the state."""

    @asynccontextmanager
    async def fake_session():
        yield db

    state = {"table": {"192.168.1.10": MAC_A, "192.168.1.11": MAC_B}, "now": 1000.0}
    monkeypatch.setattr(planner, "async_session", fake_session)
    monkeypatch.setattr(planner, "get_local_arp_table", lambda: dict(state["table"]))
    monkeypatch.setattr(planner, "get_linux_stale_ips", lambda: set())
    monkeypatch.setattr(planner.time, "monotonic", lambda: state["now"])

    def save(hosts, *, on_saved, **kw):
        on_saved(hosts)
        return [object() for _ in hosts]

    sync_mock = AsyncMock(side_effect=save)
    monkeypatch.setattr("app.scanner.sync.sync_hosts_batch", sync_mock)
    return sync_mock, state


def _saved_ips(sync_mock) -> set[str]:
    return {h["ip"] for h in sync_mock.await_args.args[0]}


async def _lan(db):
    db.add(Subnet(cidr="192.168.1.0/24", name="LAN"))
    await db.commit()


async def test_turbo_skips_unchanged_entries_until_the_resync_interval(turbo, db):
    sync_mock, state = turbo
    await _lan(db)

    assert await planner.run_arp_only_scan() == 2
    assert _saved_ips(sync_mock) == {"192.168.1.10", "192.168.1.11"}

    state["now"] += 10
    assert await planner.run_arp_only_scan() == 2  # still counted, nothing new to save
    assert sync_mock.await_count == 1

    state["now"] += planner.TURBO_RESYNC_SECONDS
    await planner.run_arp_only_scan()
    assert sync_mock.await_count == 2
    assert _saved_ips(sync_mock) == {"192.168.1.10", "192.168.1.11"}


async def test_turbo_saves_a_new_address_or_changed_mac_at_once(turbo, db):
    sync_mock, state = turbo
    await _lan(db)
    await planner.run_arp_only_scan()

    state["now"] += 10
    state["table"]["192.168.1.11"] = "00:11:22:33:44:cc"  # another box at .11
    state["table"]["192.168.1.12"] = "00:11:22:33:44:dd"  # a new address
    await planner.run_arp_only_scan()
    assert _saved_ips(sync_mock) == {"192.168.1.11", "192.168.1.12"}


async def test_turbo_saves_again_after_a_failed_save(turbo, db):
    sync_mock, state = turbo
    await _lan(db)
    sync_mock.side_effect = RuntimeError("database is locked")
    with pytest.raises(RuntimeError):
        await planner.run_arp_only_scan()

    sync_mock.side_effect = lambda hosts, **kw: [object() for _ in hosts]
    state["now"] += 10
    await planner.run_arp_only_scan()
    assert _saved_ips(sync_mock) == {"192.168.1.10", "192.168.1.11"}


# --- MAC conflict close only where one is open --------------------------------

def _record_observation_deletes(db):
    statements = []

    def before(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith("DELETE FROM DEVICE_MAC_OBSERVATIONS"):
            statements.append(statement)

    target = db.bind.sync_engine
    event.listen(target, "before_cursor_execute", before)
    return statements, lambda: event.remove(target, "before_cursor_execute", before)


async def test_clean_sighting_without_open_conflict_deletes_nothing(db):
    db.add(Device(ip="192.168.1.10", mac=MAC_A, display_name="NAS", is_online=True))
    await db.commit()

    deletes, stop = _record_observation_deletes(db)
    try:
        await _scan(db, {"ip": "192.168.1.10", "mac": MAC_A, "l2_verified": True})
    finally:
        stop()
    assert deletes == []


async def test_clean_verified_sighting_still_closes_an_open_conflict(db):
    dev = Device(ip="192.168.1.10", mac=MAC_A, display_name="NAS", is_online=True)
    db.add(dev)
    await db.flush()
    now = datetime.now(UTC)
    db.add(DeviceMacObservation(
        device_id=dev.id, observed_mac=MAC_B, source="scan", first_seen=now, last_seen=now, state="open",
    ))
    await db.commit()

    await _scan(db, {"ip": "192.168.1.10", "mac": MAC_A, "l2_verified": True})
    rows = (await db.execute(select(DeviceMacObservation).where(DeviceMacObservation.device_id == dev.id))).all()
    assert rows == []


async def test_unverified_sighting_keeps_a_recent_conflict_open(db):
    dev = Device(ip="192.168.1.10", mac=MAC_A, display_name="NAS", is_online=True)
    db.add(dev)
    await db.flush()
    recent = datetime.now(UTC) - timedelta(minutes=5)
    db.add(DeviceMacObservation(
        device_id=dev.id, observed_mac=MAC_B, source="scan", first_seen=recent, last_seen=recent, state="open",
    ))
    await db.commit()

    await _scan(db, {"ip": "192.168.1.10", "mac": MAC_A})
    rows = (await db.execute(select(DeviceMacObservation).where(DeviceMacObservation.device_id == dev.id))).all()
    assert len(rows) == 1


def test_context_tracks_conflicts_opened_and_closed_in_the_batch():
    ctx = sync_mod.SyncContext(open_conflict_ids=set())
    assert not ctx.may_have_open_conflict(7)
    ctx.note_open_conflict(7)
    assert ctx.may_have_open_conflict(7)
    ctx.note_conflicts_closed(7)
    assert not ctx.may_have_open_conflict(7)
    # Without the batch's set (other callers) every device is asked for, as before
    assert sync_mod.SyncContext().may_have_open_conflict(7)


# --- Agent report ------------------------------------------------------------

async def test_agent_report_loads_the_device_without_interfaces_and_services(db):
    dev = Device(ip="192.168.1.20", display_name="srv", is_online=False)
    db.add(dev)
    await db.flush()
    token = AgentToken(device_id=dev.id, token="t-load", is_active=True)
    db.add(token)
    await db.commit()
    token_id, dev_id = token.id, dev.id
    db.expunge_all()  # fresh session state, as in a request

    loaded_token, device = await agent_telemetry._load_report_targets(db, token_id, dev_id, "192.168.1.20")
    assert device.id == dev_id and loaded_token.id == token_id
    unloaded = inspect(device).unloaded
    assert "interfaces" in unloaded and "services" in unloaded


async def test_turbo_saves_again_after_a_rolled_back_batch(turbo, db):
    """Stale data rolls the batch back and returns no records: nothing was saved, nothing is throttled."""
    sync_mock, state = turbo
    await _lan(db)
    sync_mock.side_effect = lambda hosts, **kw: []
    await planner.run_arp_only_scan()

    state["now"] += 10
    await planner.run_arp_only_scan()
    assert sync_mock.await_count == 2
    assert _saved_ips(sync_mock) == {"192.168.1.10", "192.168.1.11"}


# --- Quick scan batch: one load per table instead of queries per host ------------

def _record_statements(db):
    statements = []

    def before(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    target = db.bind.sync_engine
    event.listen(target, "before_cursor_execute", before)
    return statements, lambda: event.remove(target, "before_cursor_execute", before)


async def _network_of(db, count: int) -> list[dict]:
    from app.models.device import DiscoveredHost, Service
    db.add(Subnet(cidr="192.168.1.0/24", name="LAN"))
    hosts = []
    for n in range(1, count + 1):
        ip, mac = f"192.168.1.{n}", f"02:00:00:00:01:{n:02x}"
        if n % 2:  # every other host is a monitored device with a service
            dev = Device(ip=ip, mac=mac, display_name=f"dev{n}", is_online=True)
            db.add(dev)
            await db.flush()
            db.add(Service(device_id=dev.id, name="ssh", protocol="tcp", port=22))
        db.add(DiscoveredHost(ip=ip, mac=mac, hostname=f"h{n}", is_online=True, is_monitored=bool(n % 2)))
        hosts.append({"ip": ip, "mac": mac, "hostname": f"h{n}"})
    await db.commit()
    return hosts


async def test_a_scan_batch_costs_a_fixed_number_of_statements_not_some_per_host(db):
    hosts = await _network_of(db, 50)
    statements, stop = _record_statements(db)
    try:
        await _scan(db, *hosts)
    finally:
        stop()
    reads = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    # Context, open conflicts and the three tables with their eager collections: about ten,
    # whatever the size of the batch (before: five or six per host, ~280 here)
    assert len(reads) <= 15, f"{len(reads)} SELECTs for 50 hosts"


async def test_the_index_sees_a_record_added_earlier_in_the_same_batch(db):
    db.add(Subnet(cidr="192.168.1.0/24", name="LAN"))
    await db.commit()
    from app.models.device import DiscoveredHost

    # The same new box twice in one batch (two passes of one scan): one record, not two
    await _scan(db, {"ip": "192.168.1.77", "mac": MAC_A}, {"ip": "192.168.1.77", "mac": MAC_A, "hostname": "nas"})
    rows = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == "192.168.1.77"))).scalars().all()
    assert len(rows) == 1 and rows[0].hostname == "nas"


async def test_the_index_is_gone_after_the_batch(db):
    db.add(Subnet(cidr="192.168.1.0/24", name="LAN"))
    await db.commit()
    await _scan(db, {"ip": "192.168.1.5", "mac": MAC_A})
    assert sync_mod._batch_index(db) is None
