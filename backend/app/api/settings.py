import json
import re
from urllib.parse import urlparse
from pydantic import RootModel
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text, update as sa_update
from app.api.policy import policy, NO_API_TOKEN
from app.database import get_db
from app.models.device import Device
from app.models.setting import Setting
from app.schemas.network import normalize_dns_server
from app.scanner.subnets import merge_subnets
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Credentials: never returned by GET, never written through the generic POST
# (the password has its own endpoint, POST /api/auth/password, which checks the old one)
SENSITIVE_KEYS = {"api.master_token", "api.admin_password"}

# The only keys the generic POST may write (#41). Everything else is managed by its own
# endpoint: setup.complete only by the setup wizard and the authenticated reset-db, the
# credentials by /api/auth/password. A settings:write token must not be able to put the
# server back into setup mode, where /api/setup/complete hands out a new admin password.
WRITABLE_KEYS = frozenset({
    # Settings page (GravityUI SettingsView)
    "scan_interval", "quick_scan_interval", "scan_timeout", "scanner.offline_threshold",
    "scanner.health_probe_interval", "dns.server", "dns.server_secondary", "history_retention_days",
    "server_url_override", "server.url", "system.log_level", "ui.start_page",
    "ui.health_resilience",
    # First-visit page tours: which ones were seen, and whether they start on their own
    "ui.tours",
    # Network view groups, topology flow controls, GravityUI appearance
    "network_groups", "ui.line_colors", "ui.orbit_layout", "ui.orbit_roles", "ui.orbit_visibility", "ui.link_type_colors",
    # How long a password confirmation (step-up) lasts, 1-60 minutes
    "security.stepup_minutes",
    # Telemetry retention (clamped when read) and agent adoption
    "telemetry.raw_retention_hours", "telemetry.hourly_retention_days", "telemetry.daily_retention_days",
    "agent.allow_auto_adoption",
    # Legacy comma-separated subnet list, merged into the Subnet table
    "scan_subnets",
})
# Display-only settings stored under a free-form key
WRITABLE_PREFIXES = ("theme.", "topology.")
# Keys that once were writable and now mean nothing. A GravityUI tab opened before the update still
# sends them with the whole settings form, so they are dropped instead of failing the save with 400.
RETIRED_KEYS = frozenset({"ui.default_frontend"})


def is_writable_key(key: str) -> bool:
    """Whether POST /api/settings may write this key."""
    return key in WRITABLE_KEYS or key.startswith(WRITABLE_PREFIXES)


@router.get("", dependencies=[policy(scope="settings:read")])
async def get_all_settings(db: AsyncSession = Depends(get_db)):
    """Fetch all system settings as a key-value dictionary, excluding secrets."""
    result = await db.execute(select(Setting))
    settings = result.scalars().all()
    # Filter out sensitive keys to prevent credentials leakage (P0 security fix)
    data = {s.key: s.value for s in settings if s.key not in SENSITIVE_KEYS}
    if "server.url" in data and "server_url_override" not in data:
        data["server_url_override"] = data["server.url"]
    elif "server_url_override" in data and "server.url" not in data:
        data["server.url"] = data["server_url_override"]
    return data

SettingsUpdate = RootModel[dict[str, str]]


# server.url is embedded into the generated agent install script (run as root via
# `curl | sudo bash`), so beyond being a URL it must not carry anything a shell
# could interpret. Host part: letters, digits, dots, hyphens and the port colon only.
_SERVER_URL_NETLOC_RE = re.compile(r"^[a-zA-Z0-9.\-:]+$")
_SERVER_URL_PATH_RE = re.compile(r"^[a-zA-Z0-9._~/\-]*$")
_SHELL_SPECIAL_CHARS = frozenset("\"'`$;&|\n\r\t \\<>(){}*?!#")


def _validate_url_host(parsed) -> None:
    if not parsed.netloc or not _SERVER_URL_NETLOC_RE.match(parsed.netloc) or not parsed.hostname:
        raise ValueError("host may only contain letters, digits, dots, hyphens and a port")
    _ = parsed.port  # raises ValueError for a non-numeric or out-of-range port


def check_server_url(value: str) -> None:
    """Raise ValueError unless value is a plain http(s)://host[:port][/path] URL."""
    if _SHELL_SPECIAL_CHARS.intersection(value):
        raise ValueError("contains whitespace or shell special characters")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("scheme must be http or https")
    _validate_url_host(parsed)
    if not _SERVER_URL_PATH_RE.match(parsed.path):
        raise ValueError("path contains unsupported characters")


def _validate_server_url(value: str) -> None:
    """Reject server URLs that are not plain HTTP(S) URLs safe to embed in the install script."""
    try:
        check_server_url(value)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid server URL: '{value}'. Must be a plain HTTP or HTTPS URL without query or special characters (e.g. http://192.168.1.100:8000)."
        )


def _validate_dns_server(value: str) -> None:
    """Reject DNS servers that are not a single IP address (the value is passed to nmap)."""
    try:
        normalize_dns_server(value)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _validate_scan_subnets(value: str) -> None:
    """Reject subnet lists containing invalid CIDR entries."""
    import ipaddress
    invalid_subnets = []
    for sub in value.split(","):
        sub = sub.strip()
        if not sub:
            continue
        try:
            ipaddress.ip_network(sub, strict=False)
        except ValueError:
            invalid_subnets.append(sub)

    if invalid_subnets:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid subnets: {', '.join(invalid_subnets)}. Please use a format like 192.168.1.0/24."
        )


def _validate_offline_threshold(value: str) -> None:
    """Reject offline thresholds that are not whole numbers between 1 and 20."""
    if not value.strip().isdigit() or not 1 <= int(value.strip()) <= 20:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid offline threshold: '{value}'. Must be a whole number between 1 and 20."
        )


def _validate_start_page(value: str) -> None:
    """Reject start page settings that are not an approved internal route."""
    if value not in ("/", "/health"):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid start page: '{value}'. Must be '/' or '/health'."
        )


def _validate_health_resilience(value: str) -> None:
    """Reject a single-points-of-failure card mode other than automatic, always or never."""
    if value not in ("auto", "on", "off"):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid health resilience mode: '{value}'. Must be 'auto', 'on' or 'off'."
        )


def _validate_orbit_visibility(value: str) -> None:
    """Orbit map visibility per device: a JSON object {"<device id>": true|false}."""
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict) or not all(
        key.isdigit() and isinstance(shown, bool) for key, shown in parsed.items()
    ):
        raise HTTPException(
            status_code=400,
            detail='Invalid orbit visibility: expected a JSON object {"<device id>": true|false}.'
        )


_TOUR_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def _is_tour_version(version) -> bool:
    """A small whole number (a bool is no version)."""
    return isinstance(version, int) and not isinstance(version, bool) and 0 <= version <= 999


def _is_seen_map(seen) -> bool:
    """At most 64 entries of tour id -> version."""
    return isinstance(seen, dict) and len(seen) <= 64 and all(
        isinstance(key, str) and _TOUR_ID_RE.match(key) and _is_tour_version(version)
        for key, version in seen.items()
    )


def _is_tour_state(parsed) -> bool:
    """Whether a parsed value has the tour state's shape."""
    if not isinstance(parsed, dict) or not set(parsed) <= {"off", "seen"}:
        return False
    if "off" in parsed and not isinstance(parsed["off"], bool):
        return False
    return "seen" not in parsed or _is_seen_map(parsed["seen"])


def _validate_tours(value: str) -> None:
    """Page tour state: {"off": bool, "seen": {"<tour id>": <version>}} with small whole versions."""
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = None
    if not _is_tour_state(parsed):
        raise HTTPException(
            status_code=400,
            detail='Invalid tour state: expected {"off": true|false, "seen": {"<tour id>": <version>}}.'
        )


def _validate_stepup_minutes(value: str) -> None:
    """A whole number of minutes from 1 to 60."""
    from app.services.stepup import MAX_MINUTES, MIN_MINUTES
    if not value.isdigit() or not MIN_MINUTES <= int(value) <= MAX_MINUTES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid step-up duration: '{value}'. Must be {MIN_MINUTES} to {MAX_MINUTES} minutes.",
        )


_VALIDATORS = {
    "server.url": _validate_server_url,
    "server_url_override": _validate_server_url,
    "dns.server": _validate_dns_server,
    "dns.server_secondary": _validate_dns_server,
    "scan_subnets": _validate_scan_subnets,
    "scanner.offline_threshold": _validate_offline_threshold,
    "ui.start_page": _validate_start_page,
    "ui.health_resilience": _validate_health_resilience,
    "ui.orbit_visibility": _validate_orbit_visibility,
    "ui.tours": _validate_tours,
    "security.stepup_minutes": _validate_stepup_minutes,
}


@router.post("", dependencies=[policy(scope="settings:write")])
async def update_settings(settings: SettingsUpdate, request: Request, db: AsyncSession = Depends(get_db)):
    """Update or create system settings."""
    values = {key: value for key, value in settings.root.items() if key not in RETIRED_KEYS}
    _refuse_unwritable_keys(values)
    await _confirm_grant_change(db, request, values)
    _mirror_server_url(values)
    _validate_settings_values(values)
    await _persist_settings(db, values)
    await _apply_post_update_hooks(db, values)
    await db.commit()

    # Apply log level if changed
    if "system.log_level" in values:
        from app.services.log_streamer import apply_log_level
        apply_log_level(values["system.log_level"])
    return {"status": "success"}


def _validate_settings_values(values: dict[str, str]) -> None:
    """Validate known setting keys before persisting."""
    for key, value in values.items():
        validator = _VALIDATORS.get(key)
        if validator and value:
            validator(value)


async def _persist_settings(db: AsyncSession, values: dict[str, str]) -> None:
    """Persist setting updates in bulk, routing legacy scan_subnets to the Subnet table."""
    if "scan_subnets" in values:
        # Scan subnets live in the Subnet table (#18); older clients still send the old
        # comma-separated setting, so its entries are added there instead of stored here
        await merge_subnets(db, [s for s in values["scan_subnets"].split(",") if s.strip()])

    setting_items = {k: v for k, v in values.items() if k != "scan_subnets"}
    if not setting_items:
        return

    result = await db.execute(select(Setting).where(Setting.key.in_(setting_items)))
    existing = {s.key: s for s in result.scalars().all()}
    for key, value in setting_items.items():
        if key in existing:
            existing[key].value = value
        else:
            db.add(Setting(key=key, value=value))


async def _apply_post_update_hooks(db: AsyncSession, values: dict[str, str]) -> None:
    """Clear dependent cached DNS picks when the secondary DNS server is cleared."""
    if "agent.allow_auto_adoption" in values:
        # Read with a five-minute cache: switched off, it must stop at once
        from app.services.agent_telemetry import _setting_cache
        _setting_cache.clear()
    if "dns.server_secondary" in values and not str(values["dns.server_secondary"] or "").strip():
        # Without DNS 2 its kept answers and the picks made from them no longer apply
        from app.services.cache_service import dashboard_cache
        await db.execute(sa_update(Device).values(dns_names=None, hostname_source=None))
        dashboard_cache.invalidate_all()


def _refuse_unwritable_keys(values: dict) -> None:
    """The password and master token have their own flow; everything else must be on the allow-list."""
    protected = SENSITIVE_KEYS.intersection(values)
    if protected:
        raise HTTPException(
            status_code=400,
            detail=f"{', '.join(sorted(protected))} cannot be changed here. Change the password under Settings > Access.",
        )
    rejected = sorted(key for key in values if not is_writable_key(key))
    if rejected:
        raise HTTPException(status_code=400, detail=f"{', '.join(rejected)} cannot be changed through /api/settings.")


async def _confirm_grant_change(db: AsyncSession, request: Request, values: dict) -> None:
    """Lengthening the step-up grant is itself an instance change (AP-12).

    The settings form sends every field on each save, so only an actual change asks for the password.
    """
    from app.services import stepup
    if stepup.SETTING_KEY not in values:
        return
    current = (await db.execute(select(Setting).where(Setting.key == stepup.SETTING_KEY))).scalar_one_or_none()
    stored = current.value if current and current.value else str(stepup.DEFAULT_MINUTES)
    if values[stepup.SETTING_KEY] != stored:
        stepup.check(request, "instance")


def _mirror_server_url(values: dict) -> None:
    """server_url_override and server.url name the same thing: a save of one sets the other too."""
    if "server_url_override" in values and "server.url" not in values:
        values["server.url"] = values["server_url_override"]
    elif "server.url" in values and "server_url_override" not in values:
        values["server_url_override"] = values["server.url"]


async def _store_setting(db: AsyncSession, key: str, value: str) -> None:
    """Store a single setting (delegates to bulk helper)."""
    await _persist_settings(db, {key: value})


def _drop_runtime_credentials() -> None:
    """Forget what grants access outside the database: sessions, codes, tickets, open terminals (#48)."""
    from app.services.session_service import session_store
    from app.services.enrollment_service import enrollment_store
    from app.services.ssh_terminal import close_all_sessions
    from app.api.agent_patches import _temp_patch_tokens
    from app.api.ssh import _tickets
    from app.api.backup import invalidate_all_runtime_caches

    logged_out = session_store.delete_all_except(None)
    from app.services.stepup import store as stepup_grants
    stepup_grants.clear()
    enrollment_store.clear()
    _temp_patch_tokens.clear()
    _tickets.clear()
    closed = close_all_sessions()
    invalidate_all_runtime_caches()
    logger.warning("Database reset: %d browser session(s) logged out, %d terminal session(s) closed", logged_out, closed)


@router.post("/reset-db", status_code=200, dependencies=[policy(callers=NO_API_TOKEN, step_up="instance")])
async def reset_database(request: Request, db: AsyncSession = Depends(get_db)):
    """Wipe all devices, services, and reset setup status for a fresh start."""
    from app.config import settings as app_config

    # The wipe below uses SQLite statements; stop before the scheduler is touched
    if not app_config.uses_sqlite:
        raise HTTPException(
            status_code=400,
            detail="The database reset only works with the built-in SQLite database, not with GRAVITYLAN_DATABASE_URL.",
        )
    try:
        import asyncio
        from app.scanner.scheduler import scheduler

        # Stop scheduler BEFORE deletion to avoid StaleDataError
        logger.info("Stopping scanner scheduler before data wipe...")
        try:
            await asyncio.wait_for(scheduler.stop(), timeout=5.0)
        except (asyncio.TimeoutError, RuntimeError, OSError) as se:
            logger.warning(f"Scheduler stop failed/timed out: {se}")


        # 2. Wipe tables (Nuclear Option: sync_wipe with PRAGMA foreign_keys=OFF)
        logger.info("Wiping database tables...")

        def sync_wipe(sync_conn):
            """Synchronous wipe executed on the raw connection to bypass FK constraints."""
            sync_conn.execute(text("PRAGMA foreign_keys=OFF"))

            # List of tables to clear in order (Leaf to Root)
            # Using raw table names to be independent of model mapping issues
            # Credentials of the old setup go too (#48): after a reset because something leaked,
            # an old API token, webhook or stored SSH key must not work for the new setup.
            tables = [
                "api_tokens", "notification_outbox", "webhook_subscriptions",
                "ssh_history", "ssh_profiles", "ssh_known_hosts", "ssh_keys", "proxmox_integration",
                "topology_links", "agent_tokens", "agent_configs", "device_interfaces",
                # Measurement data in the attached telemetry.db
                "telemetry.device_metrics", "telemetry.device_health_samples",
                "telemetry.device_health_rollups", "telemetry.device_metrics_rollups",
                # Rack cabling before its ports, ports before devices and rack items, items before racks
                "rack_cables", "rack_ports", "rack_items",
                "device_history", "services", "devices", "racks", "discovered_hosts",
                "subnets", "router_import_sources", "app_settings"
            ]

            for table in tables:
                try:
                    sync_conn.execute(text(f"DELETE FROM {table}"))
                    logger.debug(f"Table {table} wiped.")
                except SQLAlchemyError as te:
                    # Ignore errors for tables that might not exist yet
                    logger.debug(f"Skipping table {table}: {te}")

            # Special resets (where we don't want to delete everything)
            sync_conn.execute(text("DELETE FROM device_groups WHERE is_default = 0"))
            sync_conn.execute(text("DELETE FROM app_settings WHERE key = 'setup.complete'"))

            sync_conn.execute(text("PRAGMA foreign_keys=ON"))

        # Run the sync wipe in the async context
        await db.run_sync(sync_wipe)
        await db.commit()
        logger.info("Database objects deleted and changes committed.")
        _drop_runtime_credentials()
        # Old credentials must not survive a reset in a copy either (#48)
        from app.database.migrations import CLEANUP_COPY_GLOB
        for copy in app_config.data_dir.glob(CLEANUP_COPY_GLOB):
            copy.unlink(missing_ok=True)
        from app.services.stream_revocation import close_all_streams
        closed_streams = await close_all_streams()
        logger.warning("Database reset: %d open log, scan or metric stream(s) closed", closed_streams)

        # 3. Restart scheduler
        try:
            await scheduler.start()
            logger.info("Scanner scheduler restarted after database reset.")
        except (RuntimeError, OSError) as se:
            logger.error(f"Failed to restart scheduler: {se}")

        logger.warning("Database reset triggered: All devices and setup status cleared.")
        # The audit log is not wiped: it keeps who reset the instance
        from app.services.audit import record as audit
        await audit(request, "database.reset")
        return {"status": "success", "message": "Database and setup status cleared successfully"}
    except Exception as e:
        await db.rollback()
        logger.error(f"Reset failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
