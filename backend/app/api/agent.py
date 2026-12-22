"""Agent API — Handles incoming metrics from deployed agents and provides real-time status."""

import hmac
import logging
from datetime import datetime, timedelta, timezone


from app.api.policy import policy, PUBLIC, SESSION_ONLY
from app.services.audit import device_label, record as audit
from app.scanner.utils import ensure_utc
from app.version import normalize_version

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import PlainTextResponse, FileResponse
from sqlalchemy import delete, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings  # noqa: F401 - patched as agent_module.settings in tests
from app.database import get_db
from app.models.agent import AgentConfig, DeviceMetrics, AgentToken
from app.models.device import Device
from app.models.ssh import SshKnownHost
from app.services.ssh_utils import PinnedHostKey, TofuHostKeyPolicy
from app.api.auth import get_bearer_admin, get_current_admin
from app.schemas.agent import (
    AgentHostAdoptRequest,
    AgentReportPayload,
    AgentReportResponse,
    AgentStatusResponse,
    AgentDeployResponse,
    AgentEnrollmentResponse,
    AgentInstallRequest,
    runner_password,
    AgentConfigUpdate,
    AgentConfigResponse,
    MetricsHistoryResponse,
    AgentsOverviewResponse,
    GlobalMetricsResponse,
)
from app.services.agent_activity import active_window, has_active_token, load_intervals
from app.services.cache_service import dashboard_cache, topology_cache
from app.services.agent_deployer import (
    HOST_KEY_CHANGED, deploy_agent, get_agent_script_sha256, is_host_key_refusal, remove_agent, LATEST_AGENT_VERSION,
)
from app.services.agent_tokens import hash_agent_token, new_agent_token, pending_storage_form
from app.services.enrollment_service import enrollment_store
from app.services.telemetry_query import load_metric_points
from app.services.telemetry_store import get_retention
from app.services.session_service import has_browser_session
from app.services.stream_revocation import close_if_revoked
from app.services.ssh_credentials import StoredLoginError, resolve_key_profile, resolve_stored_key

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/agent", tags=["agent"])

# Telemetry and time-series services re-exported for backwards-compatibility; tests reach them through this module
from app.services.agent_telemetry import (  # noqa: F401
    _latest_metrics,
    _ws_subscribers,
    _setting_cache,
    _setting_cache_time,
    _hash_agent_token,
    _find_and_migrate_agent_token,
    _get_auto_adopt_setting,
    _is_device_stale,
    _resolve_token_mismatch,
    _verify_or_pin_host_uid,
    host_uid_confirmation,
    _persist_device_metadata,
    _build_metrics_row,
    _build_config_payload,
    _persist_agent_report,
    _build_metrics_snapshot,
    _broadcast_metrics,
    downsample_metrics,
    _is_agent_active,
    _compute_uptime_pct,
    _compute_uptime_history,
    _build_agent_summary,
    assemble_agents_overview_data,
    load_hourly_report_counts,
    load_latest_metrics,
    aggregate_global_metrics_buckets,
)
from app.services.agent_scripts import (  # noqa: F401 - re-exported, see above
    INSTALL_CODE_REJECTED_SCRIPT,
    _PREFERRED_IFACE_KEYWORDS,
    _AVOID_IFACE_KEYWORDS,
    _pick_best_subnet,
    _server_url_from_ip,
    _detect_server_url,
    build_agent_config_json,
    build_install_script,
    build_uninstall_script,
)
_INSTALL_CODE_REJECTED_SCRIPT = INSTALL_CODE_REJECTED_SCRIPT


# ---------------------------------------------------------------------------
# Report Endpoint (Agent -> Server)
# ---------------------------------------------------------------------------

@router.post("/report", response_model=AgentReportResponse, dependencies=[policy(callers=PUBLIC, credential="agent token of the device (Authorization header)")])
async def receive_report(
    payload: AgentReportPayload,
    request: Request,
    authorization: str = Header(...),
    db: AsyncSession = Depends(get_db),
) -> AgentReportResponse:
    """
    Receive a metrics report from a deployed agent.
    
    Includes advanced auto-healing logic to recover agent sessions after 
    database resets or device re-discovery.
    
    Args:
        payload: The metrics data from the agent.
        request: FastAPI request object (used for client IP).
        authorization: Bearer token for authentication.
        db: Injected database session.
        
    Returns:
        AgentReportResponse with status and optional command config.
        
    Raises:
        HTTPException: 401 if token is invalid or 404 if device is missing.
    """
    token = authorization.replace("Bearer ", "").strip()
    client_ip = request.client.host if request.client else None

    # 1. Validate token (supports SHA-256 and transparent legacy UUID auto-migration)
    agent_token = await _find_and_migrate_agent_token(db, token)

    # 2. Settings Cache (Global)
    allow_auto_adopt = await _get_auto_adopt_setting(db)

    # 3. Handle Token Mismatch / Pending Adoption
    agent_token = await _resolve_token_mismatch(db, agent_token, token, client_ip, payload.device_id, allow_auto_adopt)

    # 3b. Enforce TOFU Host-UID Pinning (rejects cloned/migrated hosts with 409 until confirmed)
    await _verify_or_pin_host_uid(db, agent_token, payload.host_uid, client_ip)

    # 4. Main Persistence Transaction (with Retry)
    effective_device_id = agent_token.device_id
    config_to_send = await _persist_agent_report(db, agent_token, payload, client_ip)

    # 5. Ingest Layer-2 ARP neighbors if reported by probe (the service drops them
    #    unless this device has the scanner relay on, and keeps only its own subnets)
    if payload.arp_table:
        try:
            from app.services.agent_scanner_relay import ingest_agent_arp_table
            await ingest_agent_arp_table(db, effective_device_id, payload.arp_table)
        except Exception as e:
            logger.warning(f"Failed to ingest agent ARP table: {e}")

    # 8. Broadcast to WebSocket subscribers
    await _broadcast_metrics(payload, effective_device_id)

    return AgentReportResponse(
        status="success",
        config_version=config_to_send["version"],
        config={
            "interval": config_to_send["interval"],
            "disk_paths": config_to_send["disk_paths"],
            "enable_temp": config_to_send["enable_temp"],
            "enable_patch_check": config_to_send["enable_patch_check"],
            "enable_scanner_relay": config_to_send.get("enable_scanner_relay", False),
        },
        commands=[]
    )


@router.get("/config/{device_id}", response_model=AgentConfigResponse, dependencies=[policy(scope="agent:read")])
async def get_agent_config(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
):
    """Get the persistent configuration for a specific agent."""
    config_res = await db.execute(select(AgentConfig).where(AgentConfig.device_id == device_id))
    config = config_res.scalar_one_or_none()
    
    if not config:
        # Create default config if missing
        config = AgentConfig(device_id=device_id)
        db.add(config)
        await db.commit()
        await db.refresh(config)
        
    return AgentConfigResponse(
        device_id=device_id,
        interval=config.interval,
        disk_paths=config.disk_paths,
        enable_temp=config.enable_temp,
        enable_patch_check=config.enable_patch_check,
        enable_scanner_relay=getattr(config, "enable_scanner_relay", False),
    )


@router.patch("/config/{device_id}", response_model=AgentConfigResponse, dependencies=[policy(scope="agent:write")])
async def update_agent_config(
    device_id: int, 
    update: AgentConfigUpdate, 
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
):
    """Update agent configuration and increment version to trigger a push."""
    config_res = await db.execute(select(AgentConfig).where(AgentConfig.device_id == device_id))
    config = config_res.scalar_one_or_none()
    
    if not config:
        config = AgentConfig(device_id=device_id)
        db.add(config)

    if update.interval is not None:
        config.interval = update.interval
    if update.disk_paths is not None:
        config.disk_paths = update.disk_paths
    if update.enable_temp is not None:
        config.enable_temp = update.enable_temp
    if update.enable_patch_check is not None:
        config.enable_patch_check = update.enable_patch_check
    if update.enable_scanner_relay is not None:
        config.enable_scanner_relay = update.enable_scanner_relay
        
    # Increment version so the agent knows to update its local config.json; a config created
    # just above has no version yet (the column default applies on insert), so it starts at 1
    config.version = (config.version or 1) + 1
    
    await db.commit()
    await db.refresh(config)
    
    return AgentConfigResponse(
        device_id=device_id,
        interval=config.interval,
        disk_paths=config.disk_paths,
        enable_temp=config.enable_temp,
        enable_patch_check=config.enable_patch_check,
        enable_scanner_relay=getattr(config, "enable_scanner_relay", False),
    )


@router.get("/overview", response_model=AgentsOverviewResponse, dependencies=[policy(scope="agent:read")])
async def get_agents_overview(
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> AgentsOverviewResponse:
    """Get a summary of all agents for the Agents Tab.

    A few bulk queries for all agents: the newest report, the reports per hour of the last
    24 hours and the total, counted by the database instead of loading every report.
    """
    now = datetime.now(timezone.utc)
    cutoff_24h = now - timedelta(hours=24)

    # 1. Fetch authorized agents plus pending adoption placeholders (revoked tokens without pending stay out)
    res = await db.execute(
        select(Device, AgentToken)
        .join(AgentToken, Device.id == AgentToken.device_id)
        .where(or_(AgentToken.is_active.is_(True), AgentToken.pending_token.isnot(None)))
    )
    results = res.all()

    if not results:
        return AgentsOverviewResponse(
            agents=[], total_agents=0, active_agents=0,
            total_data_points=0, avg_cpu=0.0, avg_ram=0.0
        )

    device_ids = [d.id for d, _ in results]
    token_map = {d.id: t for d, t in results}
    device_map = {d.id: d for d, _ in results}

    # 2. The newest report of each agent, and how many it sent per hour in the last 24h
    latest_metrics = await load_latest_metrics(db, device_ids, cutoff_24h.replace(tzinfo=None))
    report_counts = await load_hourly_report_counts(db, device_ids, cutoff_24h)

    # 3. Bulk-count total metrics per device (single query)
    total_count_res = await db.execute(
        select(DeviceMetrics.device_id, func.count(DeviceMetrics.id).label("cnt"))
        .where(DeviceMetrics.device_id.in_(device_ids))
        .group_by(DeviceMetrics.device_id)
    )
    total_count_map: dict[int, int] = {row.device_id: row.cnt for row in total_count_res.all()}

    agents_list, n, active_count, total_metrics_count, avg_cpu, avg_ram = assemble_agents_overview_data(
        device_ids, device_map, token_map, latest_metrics, total_count_map, now, cutoff_24h,
        intervals=await load_intervals(db), report_counts=report_counts,
    )
    return AgentsOverviewResponse(
        agents=agents_list,
        total_agents=n,
        active_agents=active_count,
        total_data_points=total_metrics_count,
        avg_cpu=avg_cpu,
        avg_ram=avg_ram,
    )


@router.get("/global-metrics", response_model=GlobalMetricsResponse, dependencies=[policy(scope="agent:read")])
async def get_global_metrics(
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> GlobalMetricsResponse:
    """Get aggregated network-wide performance history for the last 24 hours."""
    now = datetime.now(timezone.utc)
    cutoff_24h = now - timedelta(hours=24)
    
    # Fetch all metrics for the last 24h
    res = await db.execute(
        select(DeviceMetrics.timestamp, DeviceMetrics.cpu_percent, DeviceMetrics.ram_percent)
        .where(DeviceMetrics.timestamp >= cutoff_24h.replace(tzinfo=None))
        .order_by(DeviceMetrics.timestamp.asc())
    )
    all_metrics = res.all()
    return GlobalMetricsResponse(history=aggregate_global_metrics_buckets(all_metrics))


# ---------------------------------------------------------------------------
# UI Endpoints (Dashboard -> Server)
# ---------------------------------------------------------------------------

@router.get("/status/{device_id}", response_model=AgentStatusResponse, dependencies=[policy(scope="agent:read")])
async def get_agent_status(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> AgentStatusResponse:
    """Get the current status and latest metrics for a specific agent.

    ``is_installed`` reflects whether the device has an active authorized AgentToken
    (not whether agent software is still present on the remote host).
    """
    # Check Token
    token_res = await db.execute(select(AgentToken).where(AgentToken.device_id == device_id))
    token = token_res.scalar_one_or_none()
    
    if not token:
        return AgentStatusResponse(
            device_id=device_id,
            is_installed=False,
            is_active=False,
            is_healthy=False,
            message="No agent linked",
        )
    if not has_active_token(token):
        return AgentStatusResponse(
            device_id=device_id,
            is_installed=False,
            is_active=False,
            is_healthy=False,
            message="Agent adoption pending" if token.pending_token else "Agent token revoked",
        )

    # Get latest metrics
    metrics_res = await db.execute(
        select(DeviceMetrics)
        .where(DeviceMetrics.device_id == device_id)
        .order_by(desc(DeviceMetrics.timestamp))
        .limit(1)
    )
    last_metrics = metrics_res.scalar_one_or_none()
    
    # Calculate health (Healthy if seen within last 5 minutes)
    is_healthy = False
    last_seen = ensure_utc(token.last_seen)
    if last_seen:
        intervals = await load_intervals(db)
        window = max(300, active_window(intervals.get(device_id)))
        is_healthy = (datetime.now(timezone.utc) - last_seen).total_seconds() < window

    return AgentStatusResponse(
        device_id=device_id,
        is_installed=True,
        is_active=token.is_active and is_healthy,
        is_healthy=is_healthy,
        last_seen=token.last_seen,
        agent_version=normalize_version(token.agent_version),
        latest_version=normalize_version(LATEST_AGENT_VERSION),
        latest_metrics=last_metrics.to_dict() if last_metrics else None,
        has_pending_host_uid=bool(token.pending_host_uid),
    )


@router.get("/metrics/{device_id}", response_model=MetricsHistoryResponse, dependencies=[policy(scope="agent:read")])
async def get_metrics_history(
    device_id: int, 
    limit: int = Query(60, ge=1, le=5000),
    range: str | None = None,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> MetricsHistoryResponse:
    """Get the recent metrics history for a specific device, supporting dynamic ranges and downsampling.

    6h/24h come from the raw reports, 7d/30d from the hourly rollups of the telemetry
    database (stitched with raw rows for the newest hour), so long ranges stay cheap.
    """
    retention = await get_retention(db)
    if range is not None:
        windows = {"6h": timedelta(hours=6), "24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}
        if range not in windows:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid range '{range}'. Valid ranges are: 6h, 24h, 7d, 30d."
            )

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        points = await load_metric_points(db, device_id, now - windows[range], now, retention)
        snapshots = downsample_metrics(points, range)
    else:
        # Legacy fallback logic: latest limit metrics in chronological order
        result = await db.execute(
            select(DeviceMetrics)
            .where(DeviceMetrics.device_id == device_id)
            .order_by(desc(DeviceMetrics.timestamp))
            .limit(limit)
        )
        metrics = result.scalars().all()
        snapshots = [m.to_dict() for m in reversed(list(metrics))]

    # The longest span any telemetry tier still covers bounds the offered ranges
    retention_days = retention.history_days
    available_ranges = ["6h"]
    if retention_days >= 1:
        available_ranges.append("24h")
    if retention_days >= 7:
        available_ranges.append("7d")
    if retention_days >= 30:
        available_ranges.append("30d")

    return MetricsHistoryResponse(
        device_id=device_id,
        snapshots=snapshots,
        retention_days=retention_days,
        available_ranges=available_ranges
    )


@router.get("/download/agent", dependencies=[policy(callers=PUBLIC, note="the agent script itself; carries no secret")])
async def download_agent_file():
    from app.services.agent_deployer import AGENT_SCRIPT_PATH
    agent_path = AGENT_SCRIPT_PATH
    
    if not agent_path.exists():
        raise HTTPException(status_code=404, detail="Agent script not found on server")
        
    return FileResponse(
        path=str(agent_path), 
        media_type="text/x-python",
        filename="gravitylan-agent.py"
    )


@router.post("/enroll/{device_id}", response_model=AgentEnrollmentResponse, dependencies=[policy(callers=SESSION_ONLY, step_up="remote")])
async def create_enrollment_code(
    device_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin),
) -> AgentEnrollmentResponse:
    """Issue a single-use code that authorises the manual install script for one device."""
    device = await db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    code = enrollment_store.issue(device_id)
    server_url = await _detect_server_url(db)
    await audit(request, "agent.install_code", device_id=device_id, target=device_label(device))
    return AgentEnrollmentResponse(
        code=code,
        expires_in=int(enrollment_store.ttl_seconds),
        server_url=server_url,
        insecure=not server_url.lower().startswith("https://"),
        insecure_allowed=settings.allow_insecure_install,
        agent_version=LATEST_AGENT_VERSION,
        agent_sha256=get_agent_script_sha256(),
    )


async def _issue_agent_config(db: AsyncSession, device_id: int) -> PlainTextResponse:
    """A fresh agent.conf for ``device_id``; replaces (and so invalidates) the device's agent token."""
    device = await db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    # Only the hash is stored, so the plaintext token exists once: every
    # download issues a fresh token and invalidates the previous one.
    raw_token, stored_token = new_agent_token()
    token_res = await db.execute(select(AgentToken).where(AgentToken.device_id == device_id))
    token_obj = token_res.scalar_one_or_none()

    if not token_obj:
        db.add(AgentToken(device_id=device_id, token=stored_token, is_active=True))
    else:
        token_obj.token = stored_token
        token_obj.is_active = True
        token_obj.last_seen = None
        token_obj.pending_token = None
        token_obj.pending_at = None
        token_obj.reset_host_pin()
    device.has_agent = True
    await db.commit()
    dashboard_cache.invalidate_all()
    topology_cache.invalidate()

    # Detect Server URL (same logic as in deploy)
    server_url = await _detect_server_url(db)

    # Generate JSON config via service builder
    return PlainTextResponse(build_agent_config_json(server_url, raw_token, device_id))


@router.get("/download/config/{device_id}", dependencies=[policy(callers=PUBLIC, credential="single-use install code, or the master token in the Authorization header (API tokens refused)")])
async def download_agent_config(
    device_id: int,
    request: Request,
    code: str | None = None,
    authorization: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """Generate and download the agent.conf for a specific device.

    The config carries the agent token, so it needs a single-use enrollment code
    (redeemed by the manual install script) or the master token in the
    Authorization header. Every download replaces the device's agent token, so a
    browser session cookie is not enough here: SameSite=Lax still sends it when
    another site links to this URL, which would lock the running agent out.
    Browser sessions use POST with password confirmation instead.
    """
    if code is not None:
        if not enrollment_store.consume(code, device_id):
            raise HTTPException(status_code=403, detail="Invalid, expired or already used enrollment code")
        response = await _issue_agent_config(db, device_id)
        await audit(request, "agent.config_download", device_id=device_id, detail="install code", actor="install script")
        return response

    if not (authorization and authorization.startswith("Bearer ")):
        if request.cookies.get("gravitylan_token"):
            raise HTTPException(
                status_code=403,
                detail="Browser sessions download the agent configuration with POST and password confirmation.",
            )
        raise HTTPException(status_code=401, detail="Not authenticated")
    # Only the header counts: a valid session cookie next to an invalid token must not pass
    caller = await get_bearer_admin(conn=request, authorization=authorization, db=db)
    if caller.startswith("api_token:"):
        raise HTTPException(status_code=403, detail="Read-only API tokens cannot export agent configurations")

    response = await _issue_agent_config(db, device_id)
    await audit(request, "agent.config_download", device_id=device_id, detail="master token")
    return response


@router.post(
    "/download/config/{device_id}",
    dependencies=[policy(callers=SESSION_ONLY, step_up="remote")],
)
async def download_agent_config_session(device_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    """agent.conf for a browser session that confirmed its password; replaces the agent token."""
    response = await _issue_agent_config(db, device_id)
    device = await db.get(Device, device_id)
    await audit(request, "agent.config_download", device_id=device_id, target=device_label(device))
    return response


@router.get("/download/install-sh/{device_id}", dependencies=[policy(callers=PUBLIC, credential="install code (checked, not used up)")])
async def download_install_script(device_id: int, code: str | None = None, db: AsyncSession = Depends(get_db)):
    """Generate a shell script for easy 'curl | bash' installation.

    ``code`` is a single-use enrollment code from ``POST /enroll/{device_id}``.
    It is only checked here (not used up) and embedded into the script, which
    redeems it when downloading the agent config.
    """
    if not enrollment_store.is_valid(code, device_id):
        # Served as a script so `curl ... | sudo bash` prints a readable error instead of feeding JSON to bash.
        return PlainTextResponse(_INSTALL_CODE_REJECTED_SCRIPT, status_code=403)

    device = await db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    # Detect Server URL
    server_url = await _detect_server_url(db)

    return PlainTextResponse(build_install_script(server_url, device_id, code))


async def _ssh_login(db: AsyncSession, device: Device, req: AgentInstallRequest, http_request: Request) -> dict:
    """SSH arguments for deploy/uninstall: the typed-in credentials, or a saved key connection of the device.

    Saved connections follow the SSH terminal's rules (ADR-002): browser sessions
    only, never API or master tokens, and only to a host whose key the user has
    already confirmed there. Typed-in credentials use the stored key of the host as
    well; without one the first key is trusted and stored (TOFU, #45), so a changed
    key is refused before any password is sent.
    """
    if req.profile_id is None:
        return await _typed_in_login(db, device, req, http_request)
    return await _saved_connection_login(db, device, req, http_request)


async def _known_host_policy(db: AsyncSession, host: str, port: int) -> tuple[PinnedHostKey | None, TofuHostKeyPolicy | None]:
    """The stored key of host:port to pin, or (outside strict mode) a policy that learns the first one."""
    stmt = select(SshKnownHost).where(SshKnownHost.host == host, SshKnownHost.port == port)
    known = (await db.execute(stmt)).scalar_one_or_none()
    pinned = PinnedHostKey(key_type=known.key_type, fingerprint=known.fingerprint) if known else None
    tofu = TofuHostKeyPolicy() if pinned is None and not settings.ssh_strict_mode else None
    return pinned, tofu


async def _typed_in_login(db: AsyncSession, device: Device, req: AgentInstallRequest, http_request: Request) -> dict:
    """Login from typed-in credentials, optionally with a stored key (browser sessions only)."""
    if not req.ssh_user:
        raise HTTPException(status_code=400, detail="Enter an SSH user or choose a saved connection.")
    pinned, tofu = await _known_host_policy(db, device.ip, req.ssh_port)

    ssh_key = req.ssh_key
    ssh_passphrase = req.key_passphrase
    if req.key_id is not None:
        if not has_browser_session(http_request):
            raise HTTPException(status_code=403, detail="Saved SSH keys can only be used from a logged-in browser session.")
        try:
            ssh_key, ssh_passphrase = await resolve_stored_key(db, req.key_id, req.key_passphrase)
        except StoredLoginError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        await db.commit()

    return dict(
        host_ip=device.ip, ssh_user=req.ssh_user,
        ssh_password=runner_password(req),
        ssh_key=ssh_key, ssh_key_passphrase=ssh_passphrase, ssh_port=req.ssh_port, pinned_host_key=pinned,
        tofu_policy=tofu,
    )


async def _saved_connection_login(db: AsyncSession, device: Device, req: AgentInstallRequest, http_request: Request) -> dict:
    """Login through a saved key connection of the device (browser sessions only, host key already confirmed)."""
    if not has_browser_session(http_request):
        raise HTTPException(status_code=403, detail="Saved SSH connections can only be used from a logged-in browser session.")
    try:
        login = await resolve_key_profile(db, req.profile_id, device)
    except StoredLoginError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    await db.commit()  # the key's last use
    logger.info(
        "Agent SSH login for device %d via saved connection '%s' (%s@%s:%d, key %s)",
        device.id, login.profile_name, login.username, login.host, login.port, login.key_fingerprint,
    )
    return dict(
        host_ip=login.host, ssh_user=login.username, ssh_password=req.sudo_password,
        ssh_key=login.private_key, ssh_key_passphrase=login.passphrase, ssh_port=login.port,
        pinned_host_key=login.pinned,
    )


async def _remember_first_host_key(db: AsyncSession, login: dict) -> None:
    """Store the host key learned on first contact, so later logins are pinned to it."""
    tofu = login.get("tofu_policy")
    if tofu is not None and tofu.captured:
        from app.api.agent_patches import _persist_captured_host_key
        await _persist_captured_host_key(db, login["host_ip"], login["ssh_port"], tofu.captured)
        logger.info("SSH host key of %s:%d stored on first contact (%s)", login["host_ip"], login["ssh_port"], tofu.captured.fingerprint)


def _ssh_error_code(success: bool, message: str) -> str | None:
    return HOST_KEY_CHANGED if not success and is_host_key_refusal(message) else None


@router.post("/deploy/{device_id}", response_model=AgentDeployResponse, dependencies=[policy(callers=SESSION_ONLY, step_up="remote")])
async def deploy_agent_endpoint(
    device_id: int,
    request: AgentInstallRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> AgentDeployResponse:
    """
    Deploy the GravityLAN Agent to a remote device via SSH.

    Typed-in credentials are used exclusively for this request and are never
    stored; a saved key connection (``profile_id``) is decrypted on the server
    and never leaves it.
    """
    device = await db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    try:
        login = await _ssh_login(db, device, request, http_request)
    except HTTPException as exc:
        if exc.status_code == 403:
            await audit(http_request, "agent.deploy", "denied", device_id=device_id, target=device_label(device), detail=str(exc.detail))
        raise

    # 1. Determine Server URL
    # Strategy: Check settings first, then fall back to detecting local IP
    server_url = await _detect_server_url(db)

    # 2. Run Deployment
    logger.info("Starting agent deployment for device %d (%s) to server %s",
                device_id, login["host_ip"], server_url)

    success, message, token = await deploy_agent(**login, server_url=server_url, device_id=device_id)
    await _remember_first_host_key(db, login)
    await audit(
        http_request, "agent.deploy", "ok" if success else "failed", device_id=device_id,
        target=device_label(device), detail=_ssh_error_code(success, message) or "",
    )

    if success:
        # Save or update the token in the database
        # We delete any old tokens first to ensure a clean start
        await db.execute(delete(AgentToken).where(AgentToken.device_id == device_id))
        
        new_token = AgentToken(
            device_id=device_id,
            token=hash_agent_token(token),
            is_active=True,
            last_seen=None
        )
        db.add(new_token)
        
        # Ensure we have a default config for the agent
        config_res = await db.execute(select(AgentConfig).where(AgentConfig.device_id == device_id))
        if not config_res.scalar_one_or_none():
            db.add(AgentConfig(device_id=device_id))

        device.has_agent = True
        await db.commit()
        dashboard_cache.invalidate_all()
        topology_cache.invalidate()
        return AgentDeployResponse(status="success", message=message)
    else:
        return AgentDeployResponse(status="failed", message=message, error_code=_ssh_error_code(success, message))


@router.post("/uninstall/{device_id}", dependencies=[policy(callers=SESSION_ONLY, step_up="remote")])
async def uninstall_agent_endpoint(
    device_id: int,
    request: AgentInstallRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_admin: str = Depends(get_current_admin)
) -> dict:
    """
    Uninstall the GravityLAN Agent from a remote device.
    """
    device = await db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    try:
        login = await _ssh_login(db, device, request, http_request)
    except HTTPException as exc:
        if exc.status_code == 403:
            await audit(http_request, "agent.uninstall", "denied", device_id=device_id, target=device_label(device), detail=str(exc.detail))
        raise
    success, message = await remove_agent(**login)
    await _remember_first_host_key(db, login)
    await audit(
        http_request, "agent.uninstall", "ok" if success else "failed", device_id=device_id,
        target=device_label(device), detail=_ssh_error_code(success, message) or "",
    )

    if success:
        # Remove token and clear the device's agent flag while keeping historical metrics intact
        await db.execute(
            delete(AgentToken).where(AgentToken.device_id == device_id)
        )
        device.has_agent = False
        _latest_metrics.pop(device_id, None)
        await db.commit()
        dashboard_cache.invalidate_all()
        topology_cache.invalidate()
        return {"status": "success", "message": message}
    else:
        return {"status": "failed", "message": message, "error_code": _ssh_error_code(success, message)}


@router.websocket("/ws/{device_id}", dependencies=[policy(scope="agent:read", channel="agent", agent_token=True)])
async def agent_websocket(websocket: WebSocket, device_id: int):
    """WebSocket for real-time metric streaming to the dashboard with authentication."""
    await websocket.accept()
    if device_id not in _ws_subscribers:
        _ws_subscribers[device_id] = set()
    _ws_subscribers[device_id].add(websocket)
    if await close_if_revoked(websocket, lambda: _ws_subscribers.get(device_id, set()).discard(websocket)):
        return

    try:
        if device_id in _latest_metrics:
            await websocket.send_json({"type": "metrics", "data": _latest_metrics[device_id]})
            
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        if device_id in _ws_subscribers:
            _ws_subscribers[device_id].discard(websocket)


@router.get("/download/uninstall-sh/{device_id}", dependencies=[policy(callers=PUBLIC, note="the same script for every device id")])
async def download_uninstall_script(device_id: int, db: AsyncSession = Depends(get_db)):
    """Generate a shell script for easy 'curl | bash' uninstallation.

    The script is the same for every device and this route needs no login: it answers alike for
    any id, so it does not tell which device ids exist (it looked the device up and answered 404).
    """
    return PlainTextResponse(build_uninstall_script())
    
# Adopting a pending token lets that host report as this device, like enrolling it: the same
# password confirmation as the other agent credential actions
@router.post("/adopt/{device_id}", dependencies=[policy(callers=SESSION_ONLY, step_up="remote")])
async def adopt_agent_token(device_id: int, db: AsyncSession = Depends(get_db), current_user: str = Depends(get_current_admin)):
    """Manually adopt a pending token for a device."""
    token_res = await db.execute(select(AgentToken).where(AgentToken.device_id == device_id))
    token_obj = token_res.scalar_one_or_none()
    
    if not token_obj or not token_obj.pending_token:
        raise HTTPException(status_code=400, detail="No pending token found for this device")
    
    # Move pending token to active token (pending tokens from before 0.3.25 are plaintext)
    token_obj.token = pending_storage_form(token_obj.pending_token)
    token_obj.pending_token = None
    token_obj.pending_at = None
    token_obj.reset_host_pin()
    token_obj.is_active = True
    device = await db.get(Device, device_id)
    if device:
        device.has_agent = True

    await db.commit()
    dashboard_cache.invalidate_all()
    topology_cache.invalidate()
    logger.info("Device %d adopted its pending agent token", device_id)
    
    return {"status": "ok", "message": "Token adopted successfully"}


@router.post("/adopt-host/{device_id}", dependencies=[policy(callers=SESSION_ONLY, step_up="remote")])
async def adopt_agent_host_uid(
    device_id: int,
    req: AgentHostAdoptRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: str = Depends(get_current_admin),
):
    """Confirm a pending host identity change (e.g. after migrating a VM) for an existing agent token.

    Only the host the admin was shown: ``req.pending`` has to be the confirmation of the pending host.
    """
    token_res = await db.execute(select(AgentToken).where(AgentToken.device_id == device_id))
    token_obj = token_res.scalar_one_or_none()

    if not token_obj or not token_obj.pending_host_uid:
        raise HTTPException(status_code=400, detail="No pending host identity change found for this device")
    if not hmac.compare_digest(host_uid_confirmation(token_obj.pending_host_uid), req.pending):
        raise HTTPException(
            status_code=409,
            detail="The host waiting for confirmation changed since you looked at it. Reload and check it again.",
        )

    token_obj.host_uid = token_obj.pending_host_uid
    token_obj.clear_pending_host()
    await db.commit()
    dashboard_cache.invalidate_all()
    device = await db.get(Device, device_id)
    await audit(http_request, "agent.adopt_host", device_id=device_id, target=device_label(device))
    logger.info("Device %d adopted its pending agent host UID", device_id)
    return {"status": "ok", "message": "Agent host identity confirmed"}


@router.post("/dismiss-host/{device_id}", dependencies=[policy(callers=SESSION_ONLY, step_up="remote")])
async def dismiss_agent_host_uid(
    device_id: int,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: str = Depends(get_current_admin),
):
    """Dismiss a pending host identity change while keeping the currently pinned host UID."""
    token_res = await db.execute(select(AgentToken).where(AgentToken.device_id == device_id))
    token_obj = token_res.scalar_one_or_none()

    if not token_obj or not token_obj.pending_host_uid:
        raise HTTPException(status_code=400, detail="No pending host identity change found for this device")

    token_obj.clear_pending_host()
    await db.commit()
    dashboard_cache.invalidate_all()
    device = await db.get(Device, device_id)
    await audit(http_request, "agent.dismiss_host", device_id=device_id, target=device_label(device))
    logger.info("Device %d dismissed its pending agent host UID", device_id)
    return {"status": "ok", "message": "Pending agent host identity dismissed"}


# ---------------------------------------------------------------------------
# Linux Package Patching Endpoints (Delegated to app.api.agent_patches)
# ---------------------------------------------------------------------------

from app.api.agent_patches import (  # noqa: F401 - re-exported, see above
    patch_router,
    _temp_patch_tokens,
    PATCH_TOKEN_TTL_SECONDS,
    query_device_patches,
    prepare_patch_action,
    _send_ws_text,
    _consume_patch_session,
    _build_update_command,
    _push_metrics_to_subscribers,
    _clear_device_patch_state,
    run_patches_websocket,
)
from app.services.patch_service import list_device_updates, run_ssh_command_stream  # noqa: F401 - re-exported

router.include_router(patch_router)
