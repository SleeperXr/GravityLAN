"""Lock order of transactions that write both files (app.database): inventory first, telemetry after.

An agent report used to insert its metrics row (telemetry.db) before it updated the token and
device (gravitylan.db), a health probe pass the other way round. During a scan both could meet:
each held one file and waited for the other until busy_timeout (30 s), the pass was dropped
("Health probe pass not saved (locked)") and every other write to the inventory waited as well.
"""

from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.services.agent_telemetry as at
from app.models.agent import AgentToken
from app.models.device import Device
from app.scanner import health_probe as hp
from app.scanner import sync


@contextmanager
def _writes(db):
    """Collect the target schema ('telemetry' or 'main') of every INSERT/UPDATE/DELETE, in order."""
    seen: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        verb = statement.lstrip().split(None, 1)[0].upper()
        if verb in ("INSERT", "UPDATE", "DELETE"):
            seen.append("telemetry" if "telemetry." in statement.split("(", 1)[0] else "main")

    target = db.bind.sync_engine
    event.listen(target, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(target, "before_cursor_execute", record)


def _assert_inventory_first(seen: list[str]) -> None:
    assert "main" in seen and "telemetry" in seen, seen
    first_telemetry = seen.index("telemetry")
    assert "main" not in seen[first_telemetry:], f"inventory written after telemetry: {seen}"


def _payload() -> SimpleNamespace:
    return SimpleNamespace(
        agent_version="1.0.0",
        system={"os": "Debian 12"},
        cpu_percent=10.0,
        ram=SimpleNamespace(used_mb=1, total_mb=2, percent=50.0),
        disk=[],
        temperature=None,
        network=None,
        patches=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("first_report", [True, False])
async def test_an_agent_report_writes_the_inventory_before_its_metrics_row(db, first_report):
    db.add(Device(id=1, ip="10.0.0.5", display_name="dev", is_online=True))
    await db.commit()
    token = AgentToken(device_id=1, token="t", is_active=True)
    db.add(token)
    await db.commit()
    if not first_report:  # the AgentConfig exists already: no insert of it in this transaction
        await at._persist_agent_report(db, token, _payload(), "10.0.0.5")

    with _writes(db) as seen:
        await at._persist_agent_report(db, token, _payload(), "10.0.0.5")

    _assert_inventory_first(seen)


@pytest.mark.asyncio
async def test_a_health_probe_pass_writes_the_inventory_before_its_samples(db, monkeypatch):
    @asynccontextmanager
    async def same_session():
        yield db

    async def ping(ip, timeout):
        return 1.0

    db.add_all([Device(ip="192.0.2.21", display_name="a"), Device(ip="192.0.2.22", display_name="b")])
    await db.commit()
    monkeypatch.setattr(hp, "async_session", same_session)
    monkeypatch.setattr(hp, "measure_ping_latency_ms", ping)

    with _writes(db) as seen:
        assert await hp.run_health_probe_pass() == 2

    _assert_inventory_first(seen)


@pytest.mark.asyncio
async def test_a_scan_batch_that_moves_devices_writes_the_inventory_only(db, monkeypatch):
    """A move is flushed at once and holds the inventory's write lock until the batch commits.

    That is only safe while the batch never waits for telemetry.db, which an agent report or a
    health probe pass may hold by then.
    """
    db.add_all([
        Device(ip="192.0.2.21", mac="00:11:22:33:44:aa", display_name="a", is_online=True),
        Device(ip="192.0.2.22", mac="00:11:22:33:44:bb", display_name="b", is_online=True),
    ])
    await db.commit()
    monkeypatch.setattr(sync, "async_session", async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False))
    monkeypatch.setattr(sync, "detect_default_gateways", lambda: [])

    with _writes(db) as seen:
        await sync.sync_hosts_batch([
            {"ip": "192.0.2.22", "mac": "00:11:22:33:44:aa"}, {"ip": "192.0.2.21", "mac": "00:11:22:33:44:bb"},
        ])

    assert set(seen) == {"main"}
