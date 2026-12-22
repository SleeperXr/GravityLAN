"""Changing the admin password (POST /api/auth/password) and protecting it in /api/settings."""

import pytest
from sqlalchemy import select

from app.models.setting import Setting
from app.services.auth_service import hash_password, looks_hashed, verify_password
from app.services.session_service import session_store

OLD = "old-password-1"
NEW = "new-password-2"
MASTER = "master-token-xyz"


@pytest.fixture
async def logged_in(client, db):
    """Admin with a hashed password, logged in through the browser login (session cookie)."""
    db.add(Setting(key="setup.complete", value="true"))
    db.add(Setting(key="api.admin_password", value=hash_password(OLD)))
    db.add(Setting(key="api.master_token", value=MASTER))
    await db.commit()
    res = await client.post("/api/auth/login", json={"password": OLD})
    assert res.status_code == 200
    return client.cookies.get("gravitylan_token")


async def _stored_hash(db) -> str:
    db.expire_all()
    return (await db.execute(select(Setting).where(Setting.key == "api.admin_password"))).scalar_one().value


@pytest.mark.asyncio
async def test_change_password_logs_out_other_sessions(client, db, logged_in):
    other_session = session_store.create_session(user_agent="phone")

    res = await client.post("/api/auth/password", json={"current_password": OLD, "new_password": NEW})

    assert res.status_code == 200, res.text
    assert res.json()["other_sessions_ended"] >= 1
    stored = await _stored_hash(db)
    assert looks_hashed(stored) and verify_password(NEW, stored)
    assert session_store.get_session(other_session) is None
    # The session that changed the password stays logged in
    assert session_store.get_session(logged_in) is not None
    assert (await client.post("/api/auth/check")).status_code == 200

    client.cookies.clear()
    assert (await client.post("/api/auth/login", json={"password": OLD})).status_code == 401
    assert (await client.post("/api/auth/login", json={"password": NEW})).status_code == 200


@pytest.mark.asyncio
async def test_change_password_needs_the_current_password(client, db, logged_in):
    before = await _stored_hash(db)

    res = await client.post("/api/auth/password", json={"current_password": "wrong", "new_password": NEW})
    assert res.status_code == 400  # not 401: a typo must not look like "logged out"
    assert "current password" in res.json()["detail"]

    res = await client.post("/api/auth/password", json={"current_password": OLD, "new_password": OLD})
    assert res.status_code == 400

    res = await client.post("/api/auth/password", json={"current_password": OLD, "new_password": "short"})
    assert res.status_code == 422

    assert await _stored_hash(db) == before
    assert session_store.get_session(logged_in) is not None


@pytest.mark.asyncio
async def test_change_password_requires_a_browser_session(client, db, logged_in):
    client.cookies.clear()
    res = await client.post(
        "/api/auth/password",
        json={"current_password": OLD, "new_password": NEW},
        headers={"Authorization": f"Bearer {MASTER}"},
    )
    assert res.status_code == 403

    client.cookies.clear()
    res = await client.post("/api/auth/password", json={"current_password": OLD, "new_password": NEW})
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_change_password_from_legacy_plaintext(client, db):
    """Older installs may still hold the password in plain text: it is checked and replaced by a hash."""
    db.add(Setting(key="setup.complete", value="true"))
    db.add(Setting(key="api.admin_password", value=OLD))
    db.add(Setting(key="api.master_token", value=MASTER))
    await db.commit()
    # Log in via a session created directly, so the login's own plaintext migration does not run first
    client.cookies.set("gravitylan_token", session_store.create_session(user_agent=None))

    res = await client.post("/api/auth/password", json={"current_password": OLD, "new_password": NEW})

    assert res.status_code == 200, res.text
    assert verify_password(NEW, await _stored_hash(db))


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["api.admin_password", "api.master_token"])
async def test_settings_endpoint_cannot_write_credentials(client, db, logged_in, key):
    before = await _stored_hash(db)

    res = await client.post("/api/settings", json={key: "overwritten", "scan_interval": "5"})

    assert res.status_code == 400
    assert key in res.json()["detail"]
    assert await _stored_hash(db) == before
    # Nothing of the request was applied
    assert (await db.execute(select(Setting).where(Setting.key == "scan_interval"))).scalar_one_or_none() is None


def test_delete_all_except_keeps_one_session():
    keep = session_store.create_session(user_agent=None)
    others = [session_store.create_session(user_agent=None) for _ in range(2)]

    ended = session_store.delete_all_except(keep)

    assert ended >= 2
    assert session_store.get_session(keep) is not None
    assert all(session_store.get_session(s) is None for s in others)


@pytest.mark.asyncio
async def test_wrong_current_passwords_are_limited(client, db, logged_in):
    async def change(current):
        return await client.post("/api/auth/password", json={"current_password": current, "new_password": NEW})

    assert [(await change("wrong")).status_code for _ in range(5)] == [400] * 5
    blocked = await change(OLD)
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0
    assert verify_password(OLD, await _stored_hash(db))


@pytest.mark.asyncio
async def test_a_correct_password_clears_the_count(client, logged_in):
    for current, new in (("wrong", NEW), (OLD, NEW), ("wrong", OLD), ("wrong", OLD), ("wrong", OLD), ("wrong", OLD)):
        await client.post("/api/auth/password", json={"current_password": current, "new_password": new})
    res = await client.post("/api/auth/password", json={"current_password": NEW, "new_password": OLD})
    assert res.status_code == 200


class _Stream:
    def __init__(self, session: str | None):
        self.cookies = {"gravitylan_token": session} if session else {}
        self.closed_with = None

    async def close(self, code=1000, reason=None):
        self.closed_with = code

    async def send_text(self, text):
        pass

    async def send_json(self, data):
        pass


@pytest.mark.asyncio
async def test_open_connections_of_other_sessions_are_closed(client, logged_in, monkeypatch):
    from app.api import ssh
    from app.api.scanner import state as scan_state
    from app.services import ssh_terminal
    from app.services.agent_telemetry import _ws_subscribers
    from app.services.log_streamer import log_handler

    other = session_store.create_session(user_agent="phone")
    own, foreign, by_token = ([_Stream(s) for _ in range(3)] for s in (logged_in, other, None))
    for log, scan, metric in (own, foreign, by_token):
        log_handler.subscribe(log)
        await scan_state.add_client(scan)
    monkeypatch.setitem(_ws_subscribers, 7, {own[2], foreign[2], by_token[2]})
    monkeypatch.setitem(_ws_subscribers, 8, {foreign[2]})
    closed = []

    class Terminal:
        def __init__(self, name):
            self.close = lambda: closed.append(name)

    terminals = {name: Terminal(name) for name in ("own", "foreign", "unknown")}
    monkeypatch.setattr(ssh_terminal, "_active_sessions", set(terminals.values()))
    monkeypatch.setattr(ssh_terminal, "_session_owners", {
        terminals["own"]: logged_in, terminals["foreign"]: other, terminals["unknown"]: None,
    })
    monkeypatch.setattr(ssh, "_tickets", {"pending": object()})

    try:
        res = await client.post("/api/auth/password", json={"current_password": OLD, "new_password": NEW})
        assert res.status_code == 200, res.text

        assert [s.closed_with for s in foreign] == [4003] * 3
        assert [s.closed_with for s in own + by_token] == [None] * 6
        assert _ws_subscribers[7] == {own[2], by_token[2]} and 8 not in _ws_subscribers
        assert foreign[0] not in log_handler.subscribers and foreign[1] not in scan_state.ws_clients
        assert sorted(closed) == ["foreign", "unknown"]
        assert ssh._tickets == {}
    finally:
        for log, scan, _ in (own, foreign, by_token):
            log_handler.unsubscribe(log)
            await scan_state.remove_client(scan)


@pytest.mark.asyncio
async def test_connections_that_register_just_after_the_change_are_closed_too(logged_in, monkeypatch):
    """Let in before the password change, registered after it: the clean-up did not see them."""
    from app.api.agent import agent_websocket
    from app.api.scanner import scan_websocket, state as scan_state
    from app.main import logs_websocket
    from app.services import ssh_terminal
    from app.services.agent_telemetry import _ws_subscribers
    from app.services.log_streamer import log_handler

    other = session_store.create_session()
    session_store.delete_all_except(logged_in)
    assert session_store.was_revoked(other) and not session_store.was_revoked(logged_in) and not session_store.was_revoked(None)

    class Late(_Stream):
        async def accept(self):
            pass

        async def receive_text(self):
            raise AssertionError("the stream was served")

    log, scan, metric = (Late(other) for _ in range(3))
    await logs_websocket(log)
    await scan_websocket(scan)
    await agent_websocket(metric, 7)
    assert [s.closed_with for s in (log, scan, metric)] == [4003] * 3
    assert log not in log_handler.subscribers and scan not in scan_state.ws_clients and not _ws_subscribers.pop(7)

    class Terminal(Late):
        sent = ""

        async def send_text(self, text):
            self.sent += text

    def connect(self):
        raise AssertionError("connected")

    monkeypatch.setattr(ssh_terminal.TerminalSession, "connect", connect)
    terminal = Terminal(other)
    await ssh_terminal.run_terminal(terminal, None)
    assert "password was changed" in terminal.sent
