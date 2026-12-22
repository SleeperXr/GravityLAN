"""Authentication and token scopes give the same answer as before the auth.py refactor.

Frozen copies of _required_scope_for, _enforce_token_scopes, _resolve_admin and
_authenticate_websocket_impl as of 0.7.0-rc.7, and of login, change_password and
_admin_password_matches as of 0.7.0, are run next to the live code over every app route
and a grid of cookies, headers, query tokens, setup states, token scopes and stored passwords.
Since 0.8.0 the scope, caller and step-up rules are declared per route (app.api.policy); the
frozen path-prefix rules are compared with those declarations route by route.
"""

import hashlib
import itertools
import logging
import re
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import delete, select

import app.api.auth as auth
from app.models.agent import AgentToken
from app.models.api_token import ApiToken
from app.models.device import Device
from app.models.setting import Setting
from app.services.agent_tokens import hash_agent_token, verify_agent_token
from app.services.auth_service import secure_compare
from app.services.session_service import session_store

logger = logging.getLogger(__name__)

# Backup import is refused to scoped tokens like export and reset-db
_READONLY_FORBIDDEN_PATHS = ("/api/backup/export", "/api/backup/import", "/api/settings/reset-db")
_READONLY_DEFAULT_SCOPES = {
    "devices:read", "topology:read", "network:read", "agent:read",
    "settings:read", "backup:read", "scanner:read"
}


# --- frozen copies (0.7.0-rc.7) -------------------------------------------------

# Routes the first-run wizard calls before any admin credential exists (0.8.0: policy setup="open")
_SETUP_WIZARD_ROUTES = frozenset({
    ("GET", "/api/scanner/subnets"),
    ("GET", "/api/scanner/discovered"),
    ("POST", "/api/scanner/start"),
    ("POST", "/api/scanner/stop"),
    ("WEBSOCKET", "/api/scanner/ws"),
})


def _old_is_setup_wizard_route(conn) -> bool:
    method = conn.scope.get("method") or conn.scope.get("type", "").upper()
    return (method, conn.url.path) in _SETUP_WIZARD_ROUTES


def _old_required_scope_for(path: str, method: str) -> str | None:
    read_methods = ("GET", "HEAD")
    if path.startswith(("/api/devices", "/api/groups", "/api/services", "/api/interfaces")):
        return "devices:read" if method in read_methods else "devices:write"
    if path.startswith("/api/topology"):
        return "topology:read" if method in read_methods else "topology:write"
    if path.startswith("/api/network"):
        return "network:read" if method in read_methods else "network:write"
    if path.startswith("/api/agent"):
        if path.startswith("/api/agent/download/config") or path.startswith("/api/agent/token") or path.startswith("/api/agent/enroll"):
            return "agent:write"
        return "agent:read" if method in read_methods else "agent:write"
    if path.startswith("/api/settings"):
        return "settings:read" if method in read_methods else "settings:write"
    if path.startswith("/api/backup"):
        return "backup:read" if method in read_methods else "backup:write"
    if path.startswith("/api/scanner"):
        if path.rstrip("/") in ("/api/scanner/live-discovery", "/api/scanner/scan-ip"):
            return "scanner:start"
        return "scanner:read" if method in read_methods else "scanner:start"
    if path.startswith("/api/webhooks"):
        if path.rstrip("/") == "/api/webhooks/test":
            return "settings:write"
        return "settings:read" if method in read_methods else "settings:write"
    if path.startswith("/api/summary") or path.startswith("/api/issues"):
        return "devices:read"
    if path.startswith("/api/auth/tokens") or path.startswith("/api/logs") or path.startswith("/api/audit"):
        return "settings:read" if method in read_methods else "settings:write"
    if path.startswith("/api/agents"):
        return "agent:read" if method in read_methods else "agent:write"
    if path.startswith("/api/notifications") or path.startswith("/api/health"):
        return "devices:read" if method in read_methods else "devices:write"
    return None


def _old_enforce_token_scopes(db_token, conn) -> None:
    if db_token.scopes:
        token_scopes = {s.strip() for s in db_token.scopes.split(",") if s.strip()}
    else:
        token_scopes = _READONLY_DEFAULT_SCOPES

    if conn.scope.get("type") != "http":
        return

    method = conn.method
    path = conn.url.path

    if path in ("/api/auth/check", "/api/auth/me") or path == "/api/ssh/sessions/prepare" or path.startswith(("/api/agent/enroll/", "/api/agent/deploy/", "/api/agent/uninstall/", "/api/agent/patches/")):
        return

    if (
        path in _READONLY_FORBIDDEN_PATHS
        or path.startswith("/api/auth/tokens")
        or path.startswith("/api/ssh")
        or path.startswith("/api/agent/download/config")
        or path.startswith("/api/agent/enroll")
        or path.startswith("/api/agent/adopt")
        or path.startswith("/api/agent/deploy")
        or path.startswith("/api/agent/uninstall")
        or path.startswith("/api/agent/patches")
    ):
        raise HTTPException(
            status_code=403,
            detail="Read-only token is not authorized for this administrative action. Token is not authorized for sensitive administrative actions."
        )

    required_scope = _old_required_scope_for(path, method)
    if required_scope and required_scope not in token_scopes:
        if method not in ("GET", "HEAD"):
            raise HTTPException(
                status_code=403,
                detail=f"Read-only token cannot perform state-modifying actions. Token is missing the required scope '{required_scope}'."
            )
        raise HTTPException(
            status_code=403,
            detail=f"Token is missing the required scope '{required_scope}'."
        )


async def _old_resolve_admin(conn, authorization, token, db) -> str:
    setup_res = await db.execute(select(Setting).where(Setting.key == "setup.complete"))
    setup_setting = setup_res.scalar_one_or_none()
    is_setup_done = setup_setting is not None and setup_setting.value == "true"

    if not is_setup_done:
        if _old_is_setup_wizard_route(conn):
            return "setup_mode"
        raise HTTPException(status_code=403, detail="Initial setup not completed.")

    cookie_token = conn.cookies.get("gravitylan_token")
    if cookie_token:
        if cookie_token.startswith("session_"):
            session = session_store.get_session(cookie_token)
            if session:
                req_ua = conn.headers.get("user-agent")
                if session.user_agent and req_ua and session.user_agent != req_ua:
                    logger.warning("Session User-Agent mismatch: expected '%s', got '%s'", session.user_agent, req_ua)
                return cookie_token
            raise HTTPException(status_code=401, detail="Session expired or invalid")
        else:
            res_token = await db.execute(select(Setting).where(Setting.key == "api.master_token"))
            master_setting = res_token.scalar_one_or_none()
            if master_setting and secure_compare(cookie_token, master_setting.value):
                return cookie_token
            raise HTTPException(status_code=401, detail="Invalid token")

    if authorization and authorization.startswith("Bearer "):
        return await auth._authenticate_bearer(db, authorization, conn)

    if token:
        return await auth._authenticate_query_param(db, token, conn)

    raise HTTPException(status_code=401, detail="Missing authentication token")


async def _old_auth_query_by_endpoint(db, endpoint_type, query_token, device_id, websocket):
    if endpoint_type not in ("logs", "agent", "scanner"):
        return None
    master_token = await auth._load_master_token(db)
    if master_token and secure_compare(query_token, master_token):
        return {"authenticated": True, "auth_type": "master", "identity": query_token}
    if endpoint_type == "agent" and device_id is not None:
        agent_token = (
            await db.execute(select(AgentToken).where(AgentToken.device_id == device_id, AgentToken.is_active.is_(True)))
        ).scalar_one_or_none()
        if agent_token and await verify_agent_token(db, agent_token, query_token):
            return {"authenticated": True, "auth_type": "agent", "identity": query_token}
    await websocket.close(code=4003, reason="Unauthorized")
    return {"authenticated": False}


async def _old_authenticate_websocket_impl(websocket, endpoint_type, device_id, db) -> dict:
    setup_res = await db.execute(select(Setting).where(Setting.key == "setup.complete"))
    setup_setting = setup_res.scalar_one_or_none()
    is_setup_done = setup_setting is not None and setup_setting.value == "true"

    if not is_setup_done:
        if endpoint_type == "scanner":
            return {"authenticated": True, "auth_type": "setup_bypass", "identity": "anonymous"}
        await websocket.close(code=4003, reason="Setup incomplete")
        return {"authenticated": False}

    cookie_token = websocket.cookies.get("gravitylan_token")
    query_token = websocket.query_params.get("token")

    if query_token and query_token.startswith("session_"):
        await websocket.close(code=4003, reason="Query-based session auth forbidden")
        return {"authenticated": False}

    if cookie_token and cookie_token.startswith("session_"):
        session = session_store.get_session(cookie_token)
        if session:
            return {"authenticated": True, "auth_type": "session", "identity": cookie_token}
        await websocket.close(code=4003, reason="Session expired or invalid")
        return {"authenticated": False}

    if query_token:
        h = hashlib.sha256(query_token.encode()).hexdigest()
        token_res = await db.execute(select(ApiToken).where(ApiToken.token_hash == h, ApiToken.is_active == True))
        db_token = token_res.scalar_one_or_none()

        if db_token:
            if db_token.scopes:
                token_scopes = {s.strip() for s in db_token.scopes.split(",") if s.strip()}
            else:
                token_scopes = _READONLY_DEFAULT_SCOPES
            ws_scope_map = {"logs": "settings:read", "scanner": "scanner:read", "agent": "agent:read"}
            required_scope = ws_scope_map.get(endpoint_type)
            if required_scope and required_scope not in token_scopes:
                await websocket.close(code=4003, reason="Insufficient token scopes")
                return {"authenticated": False}
            await auth._touch_api_token(db, db_token)
            return {"authenticated": True, "auth_type": "api_token", "identity": f"api_token:{db_token.name}"}

        channel_auth = await _old_auth_query_by_endpoint(db, endpoint_type, query_token, device_id, websocket)
        if channel_auth is not None:
            return channel_auth
        await websocket.close(code=4003, reason="Unauthorized")
        return {"authenticated": False}

    if cookie_token:
        master_token = await auth._load_master_token(db)
        if master_token and secure_compare(cookie_token, master_token):
            return {"authenticated": True, "auth_type": "master_legacy", "identity": cookie_token}

    await websocket.close(code=4001, reason="Missing authentication token")
    return {"authenticated": False}


async def _old_login(request, response, password, db):
    client_ip = auth._client_ip(request)
    retry_after = auth._reserve_login_attempt(client_ip)
    if retry_after is not None:
        await auth.audit(request, "auth.login", "denied", detail="too many failed attempts", actor="anonymous")
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed login attempts. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    res_token = await db.execute(select(Setting).where(Setting.key == "api.master_token"))
    master_setting = res_token.scalar_one_or_none()
    if not master_setting:
        raise HTTPException(status_code=500, detail="System not initialized. Run setup first.")

    res_pass = await db.execute(select(Setting).where(Setting.key == "api.admin_password"))
    admin_pass_setting = res_pass.scalar_one_or_none()
    required_pass = admin_pass_setting.value if admin_pass_setting else master_setting.value

    is_valid = False
    needs_migration = False
    if auth.looks_hashed(required_pass):
        is_valid = auth.verify_password(password, required_pass)
    else:
        is_valid = secure_compare(password, required_pass)
        if is_valid:
            needs_migration = True

    if is_valid:
        auth._login_attempts.pop(client_ip, None)
        if needs_migration:
            hashed = auth.hash_password(password)
            if admin_pass_setting:
                admin_pass_setting.value = hashed
            else:
                db.add(Setting(key="api.admin_password", value=hashed, category="system"))
            await db.commit()
        auth.issue_session_cookie(response, request.headers.get("user-agent"))
        await auth.audit(request, "auth.login", actor="session")
        return {"status": "ok", "message": "Login successful", "secure_cookie_over_http": auth.secure_cookie_dropped(request)}

    await auth.audit(request, "auth.login", "failed", detail="wrong password", actor="anonymous")
    raise HTTPException(status_code=401, detail="Invalid password")


async def _old_change_password(req, request, token, db):
    if not (token.startswith("session_") and session_store.get_session(token)):
        await auth.audit(request, "auth.password", "denied", detail="not a browser session")
        raise HTTPException(status_code=403, detail="Only a logged-in browser session can change the password.")

    master_setting = (await db.execute(select(Setting).where(Setting.key == "api.master_token"))).scalar_one_or_none()
    admin_setting = (await db.execute(select(Setting).where(Setting.key == "api.admin_password"))).scalar_one_or_none()
    required = admin_setting.value if admin_setting else (master_setting.value if master_setting else "")
    if not required:
        raise HTTPException(status_code=500, detail="System not initialized. Run setup first.")

    current_ok = (
        auth.verify_password(req.current_password, required) if auth.looks_hashed(required)
        else secure_compare(req.current_password, required)
    )
    if not current_ok:
        await auth.audit(request, "auth.password", "failed", detail="current password wrong")
        raise HTTPException(status_code=400, detail="The current password is wrong.")
    if req.new_password == req.current_password:
        raise HTTPException(status_code=400, detail="Choose a password that differs from the current one.")
    if not req.new_password.strip():
        raise HTTPException(status_code=400, detail="The new password must not be blank.")

    hashed = auth.hash_password(req.new_password)
    if admin_setting:
        admin_setting.value = hashed
    else:
        db.add(Setting(key="api.admin_password", value=hashed, category="system",
                       description="Administrator password for dashboard login"))
    await db.commit()

    ended = session_store.delete_all_except(token)
    await auth.audit(request, "auth.password", detail=f"{ended} other session(s) logged out")
    return {"status": "ok", "other_sessions_ended": ended}


async def _old_admin_password_matches(db, password) -> bool:
    master_setting = (await db.execute(select(Setting).where(Setting.key == "api.master_token"))).scalar_one_or_none()
    admin_setting = (await db.execute(select(Setting).where(Setting.key == "api.admin_password"))).scalar_one_or_none()
    required = admin_setting.value if admin_setting else (master_setting.value if master_setting else "")
    if not required:
        return False
    return auth.verify_password(password, required) if auth.looks_hashed(required) else secure_compare(password, required)


# --- inputs -----------------------------------------------------------------------

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")


def _router_paths() -> set[str]:
    """Paths of every APIRouter in app.api, read from the routers rather than the assembled app."""
    import importlib
    import pkgutil

    import app.api
    from fastapi import APIRouter

    paths = set()
    for info in pkgutil.iter_modules(app.api.__path__):
        module = importlib.import_module(f"app.api.{info.name}")
        for obj in vars(module).values():
            if isinstance(obj, APIRouter):
                paths.update(getattr(r, "path", "") for r in obj.routes)
    return {p for p in paths if p.startswith("/api")}


def _all_paths() -> list[str]:
    routes = {re.sub(r"\{[^}]+\}", "1", p) for p in _router_paths()}
    extras = {
        "/api/scanner/live-discovery/", "/api/scanner/scan-ip/", "/api/webhooks/test/", "/api/agents",
        "/api/agentsx", "/api/agent/token/rotate", "/api/agent/adopt/1", "/api/agent/enroll", "/api/agent/deploy",
        "/api/ssh", "/api/auth/tokens", "/api/issues/x", "/api/unknown", "/", "/api", "/api/backup/export/",
    }
    return sorted(routes | extras)


TOKEN_SCOPES = [None, "", " , ", "devices:read", "settings:read, scanner:start", "devices:write,agent:write ,backup:read"]


def _http_conn(path, method="GET", kind="http", cookies=None, headers=None):
    scope = {"type": kind}
    if kind == "http":
        scope["method"] = method
    return SimpleNamespace(scope=scope, method=method, url=SimpleNamespace(path=path), cookies=cookies or {}, headers=headers or {})


class _FakeWs:
    def __init__(self, cookie, query, ua):
        self.cookies = {"gravitylan_token": cookie} if cookie else {}
        self.query_params = {"token": query} if query else {}
        self.headers = {"user-agent": ua}
        self.closed = None

    async def close(self, code=1000, reason=None):
        self.closed = (code, reason)


async def _outcome(coro):
    try:
        return ("ok", await coro)
    except HTTPException as exc:
        return ("http", exc.status_code, exc.detail, exc.headers)


def _sync_outcome(fn, *args):
    try:
        return ("ok", fn(*args))
    except HTTPException as exc:
        return ("http", exc.status_code, exc.detail)


# --- the comparisons ---------------------------------------------------------------

def _route_policies():
    """(method, concrete path, policy) of every logged-in HTTP route of the app."""
    from app.api.policy import iter_route_policies
    from app.main import app

    return [
        (e.method, re.sub(r"\{[^}]+\}", "1", e.path), e.policy)
        for e in iter_route_policies(app)
        if e.method != "WS" and not e.policy.public
    ]


# Routes that refused API tokens (and master tokens) in their own code before 0.8.0
_OLD_IN_ROUTE_SESSION_ONLY = {("POST", "/api/auth/password"), ("POST", "/api/auth/step-up"), ("POST", "/api/auth/master-token/rotate")}
_OLD_IN_ROUTE_NO_TOKEN = {("GET", "/api/auth/tokens"), ("POST", "/api/auth/tokens"), ("DELETE", "/api/auth/tokens/1")}


def _old_api_token_outcome(method, path, policy, scopes) -> int:
    """200 or 403 for an API token with ``scopes`` under the frozen rules (scopes, then step-up, then route code)."""
    token = SimpleNamespace(scopes=scopes)
    if _sync_outcome(_old_enforce_token_scopes, token, _http_conn(path, method))[0] != "ok":
        return 403
    if policy.step_up:  # step-up classes are unchanged; every class refuses API tokens since #268
        return 403
    if (method, path) in _OLD_IN_ROUTE_SESSION_ONLY | _OLD_IN_ROUTE_NO_TOKEN:
        return 403
    return 200


def _new_api_token_outcome(policy, scopes) -> int:
    from app.api.policy import API_TOKEN

    granted = auth._token_scopes(SimpleNamespace(scopes=scopes))
    if API_TOKEN not in policy.callers:
        return 403
    return 403 if policy.scope and policy.scope not in granted else 200


def test_required_scope_matches_for_every_route_and_method():
    from app.api.policy import API_TOKEN

    routes = _route_policies()
    assert len(routes) > 100
    diffs = [
        (m, p, policy.scope, _old_required_scope_for(p, m))
        for m, p, policy in routes
        if API_TOKEN in policy.callers and policy.scope != _old_required_scope_for(p, m)
        and (m, p) not in {("POST", "/api/auth/check"), ("GET", "/api/auth/me")}  # exempt: any token
    ]
    assert diffs == []


def test_token_scope_enforcement_matches_for_every_route_method_and_scope_set():
    diffs = []
    for (method, path, policy), scopes in itertools.product(_route_policies(), TOKEN_SCOPES):
        before = _old_api_token_outcome(method, path, policy, scopes)
        now = _new_api_token_outcome(policy, scopes)
        if before != now:
            diffs.append((method, path, scopes, before, now))
    assert diffs[:3] == []


@pytest.fixture
async def credentials(db):
    dev = Device(ip="192.0.2.77", display_name="agent-host")
    db.add(dev)
    await db.flush()
    db.add_all([
        Setting(key="setup.complete", value="true"),
        Setting(key="api.master_token", value="master-secret"),
        AgentToken(device_id=dev.id, token=hash_agent_token("agent-raw"), is_active=True),
    ])
    for raw, scopes, active in [
        ("tok-full", None, True), ("tok-noscan", "devices:read", True),
        ("tok-logs", "settings:read", True), ("tok-off", None, False),
    ]:
        db.add(ApiToken(name=raw, token_hash=hashlib.sha256(raw.encode()).hexdigest(), prefix=raw[:8], scopes=scopes, is_active=active))
    await db.commit()
    return SimpleNamespace(session=session_store.create_session(user_agent="UA1"), device_id=dev.id)


async def _set_setup(db, done: bool):
    row = (await db.execute(select(Setting).where(Setting.key == "setup.complete"))).scalar_one()
    row.value = "true" if done else "false"
    await db.commit()


@pytest.mark.asyncio
async def test_admin_resolution_matches_for_every_credential_combination(db, credentials):
    cookies = [None, credentials.session, "session_bogus", "master-secret", "wrong"]
    headers = [None, "Bearer master-secret", "Bearer session_x", "Bearer tok-full", "Bearer tok-noscan",
               "Bearer tok-off", "Bearer garbage", "Basic abc"]
    queries = [None, "master-secret", credentials.session, "session_bogus", "garbage"]
    conns = [("http", "GET", "/api/devices"), ("http", "POST", "/api/devices"), ("http", "GET", "/api/scanner/subnets"),
             ("http", "POST", "/api/settings/reset-db"), ("websocket", None, "/api/scanner/ws"), ("websocket", None, "/api/logs/ws")]

    diffs, count = [], 0
    for done in (True, False):
        await _set_setup(db, done)
        for (kind, method, path), cookie, header, query, ua in itertools.product(conns, cookies, headers, queries, ("UA1", "UA2")):
            def conn():
                return _http_conn(path, method, kind, {"gravitylan_token": cookie} if cookie else {}, {"user-agent": ua})
            before = await _outcome(_old_resolve_admin(conn(), header, query, db))
            now = await _outcome(auth._resolve_admin(conn(), header, query, db, setup_open=_old_is_setup_wizard_route(conn())))
            count += 1
            if before != now:
                diffs.append((done, kind, method, path, cookie, header, query, before, now))
    assert count > 4000
    assert diffs[:3] == []


@pytest.mark.asyncio
async def test_websocket_auth_matches_for_every_credential_combination(db, credentials):
    cookies = [None, credentials.session, "session_bogus", "master-secret", "wrong"]
    queries = [None, "session_x", "master-secret", "tok-full", "tok-noscan", "tok-logs", "tok-off", "agent-raw", "garbage"]

    diffs, count = [], 0
    for done in (True, False):
        await _set_setup(db, done)
        for endpoint, device_id, cookie, query, ua in itertools.product(
            ("logs", "scanner", "agent", "other"), (None, credentials.device_id, 999), cookies, queries, ("UA1", "UA2")
        ):
            old_ws, new_ws = _FakeWs(cookie, query, ua), _FakeWs(cookie, query, ua)
            before = await auth_outcome(_old_authenticate_websocket_impl(old_ws, endpoint, device_id, db), old_ws)
            scope = {"logs": "settings:read", "scanner": "scanner:read", "agent": "agent:read"}.get(endpoint)
            now = await auth_outcome(auth._authenticate_websocket_impl(new_ws, endpoint, device_id, db, scope), new_ws)
            count += 1
            if before != now:
                diffs.append((done, endpoint, device_id, cookie, query, before, now))
    assert count > 2000
    assert diffs[:3] == []


async def auth_outcome(coro, ws):
    result = await coro
    return result, ws.closed


# --- stored passwords: login, change, step-up ---------------------------------------

FAKE_HASH = "$argon2$fake$"
PASSWORD_KEYS = ("api.master_token", "api.admin_password")
STORED_MASTERS = (None, "", "master-plain", f"{FAKE_HASH}hashed-pw")
STORED_ADMINS = (None, "", "admin-plain", f"{FAKE_HASH}hashed-pw")
CLIENT_IP = "192.0.2.9"


def _fake_hash(password: str) -> str:
    return f"{FAKE_HASH}{password}"


def _fake_verify(password: str, stored: str) -> bool:
    return stored == _fake_hash(password)


def _password_request():
    return SimpleNamespace(client=SimpleNamespace(host=CLIENT_IP), url=SimpleNamespace(scheme="http"), headers={"user-agent": "UA1"})


@pytest.fixture
def audits(monkeypatch):
    """Repeatable hashing and a recorded audit trail, shared by the old and the new code."""
    entries = []

    async def record(_request, *args, **kwargs):
        entries.append((args, kwargs))

    monkeypatch.setattr(auth, "hash_password", _fake_hash)
    monkeypatch.setattr(auth, "verify_password", _fake_verify)
    monkeypatch.setattr(auth, "audit", record)
    return entries


async def _seed_passwords(db, master, admin):
    await db.execute(delete(Setting).where(Setting.key.in_(PASSWORD_KEYS)))
    for key, value in zip(PASSWORD_KEYS, (master, admin)):
        if value is not None:
            db.add(Setting(key=key, value=value))
    await db.commit()


async def _password_rows(db):
    rows = (await db.execute(select(Setting).where(Setting.key.in_(PASSWORD_KEYS)).order_by(Setting.key))).scalars().all()
    return [(row.key, row.value, row.category, row.description) for row in rows]


async def _login_outcome(fn, db, audits, master, admin, password, rate_limited):
    await _seed_passwords(db, master, admin)
    auth.reset_login_rate_limit()
    if rate_limited:
        auth._login_attempts[CLIENT_IP] = [time.monotonic()] * auth.LOGIN_MAX_FAILURES
    audits.clear()
    response = Response()
    result = await _outcome(fn(_password_request(), response, password, db))
    cookie = re.sub(r"session_[0-9a-f]+", "session_X", response.headers.get("set-cookie", ""))
    attempts = {ip: len(times) for ip, times in auth._login_attempts.items()}
    return result, cookie, await _password_rows(db), list(audits), attempts


@pytest.mark.asyncio
async def test_login_matches_for_every_stored_password_combination(db, audits):
    passwords = ("master-plain", "admin-plain", "hashed-pw", "wrong", "")
    cases = list(itertools.product(STORED_MASTERS, STORED_ADMINS, passwords, (False, True)))
    assert len(cases) == 160

    diffs = []
    for case in cases:
        before = await _login_outcome(_old_login, db, audits, *case)
        now = await _login_outcome(auth.login, db, audits, *case)
        if before != now:
            diffs.append((case, before, now))
    assert diffs[:3] == []


async def _change_outcome(fn, db, audits, master, admin, token_kind, current, new):
    await _seed_passwords(db, master, admin)
    auth.reset_login_rate_limit()  # wrong passwords count since 0.8.2, see test_password_change
    session_store.delete_all_except(None)
    session = session_store.create_session(user_agent="UA1")
    session_store.create_session(user_agent="UA2")
    token = {"session": session, "bogus": "session_bogus", "master": "master-plain"}[token_kind]
    audits.clear()
    req = auth.PasswordChange(current_password=current, new_password=new)
    result = await _outcome(fn(req, _password_request(), token, db))
    return result, await _password_rows(db), list(audits), len(session_store._sessions)


@pytest.mark.asyncio
async def test_password_change_matches_for_every_stored_password_combination(db, audits):
    diffs, count = [], 0
    currents = ("master-plain", "admin-plain", "hashed-pw", "wrong-password")
    # Only browser sessions reach change_password since 0.8.0: its policy refuses the others
    # (test_password_change_is_declared_for_browser_sessions_only)
    for master, admin, token_kind, current in itertools.product(
        STORED_MASTERS, STORED_ADMINS, ("session",), currents
    ):
        for new in ("        ", "new-password-1", current):
            case = (master, admin, token_kind, current, new)
            before = await _change_outcome(_old_change_password, db, audits, *case)
            now = await _change_outcome(auth.change_password, db, audits, *case)
            count += 1
            if before != now:
                diffs.append((case, before, now))
    session_store.delete_all_except(None)
    assert count == 192
    assert diffs[:3] == []


def test_password_change_is_declared_for_browser_sessions_only():
    from app.api.policy import SESSION_ONLY, iter_route_policies
    from app.main import app

    policy = next(e.policy for e in iter_route_policies(app) if (e.method, e.path) == ("POST", "/api/auth/password"))
    assert policy.callers == SESSION_ONLY
    assert policy.denied == "Only a logged-in browser session can change the password."
    assert policy.audit_action == "auth.password"


@pytest.mark.asyncio
async def test_step_up_password_check_matches_for_every_stored_password_combination(db, audits):
    diffs = []
    passwords = ("master-plain", "admin-plain", "hashed-pw", "wrong", "")
    for master, admin, password in itertools.product(STORED_MASTERS, STORED_ADMINS, passwords):
        await _seed_passwords(db, master, admin)
        before = await _old_admin_password_matches(db, password)
        now = await auth._admin_password_matches(db, password)
        if before != now:
            diffs.append((master, admin, password, before, now))
    assert diffs[:3] == []
