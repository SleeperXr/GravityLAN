import asyncio
import logging
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, delete
from app.database import async_session
from app.models.setting import Setting
from app.models.device import DeviceHistory
from app.models.webhook import NotificationOutbox
from app.scanner.planner import run_planner_scan, run_arp_only_scan
from app.scanner.dashboard import run_dashboard_scan
from app.scanner.discovery import ScanCancelled
from app.scanner.scan_slot import SCHEDULED, scan_slot
from app.scanner.subnets import get_enabled_subnets
from app.scanner.utils import get_auto_scan_subnets
from app.config import settings

logger = logging.getLogger(__name__)

# How often the retention loop checks; _clean_old_history itself prunes at most every 12 h
RETENTION_CHECK_SECONDS = 3600
# Proxmox VE guest names (Settings > Proxmox VE)
PROXMOX_SYNC_SECONDS = 300

# A full scan that found another scan running, or had to make way for one, tries again after this
FULL_SCAN_RETRY_SECONDS = 60

def _get_auto_scan_subnets():
    """Backwards-compatible alias for :func:`app.scanner.utils.get_auto_scan_subnets`."""
    return get_auto_scan_subnets()

async def _get_setting_value(db, key: str) -> str | None:
    """Read a single setting value (or None when unset)."""
    result = await db.execute(select(Setting).where(Setting.key == key))
    setting = result.scalar_one_or_none()
    return setting.value if setting else None

async def _get_setting_int(db, key: str, default: int) -> int:
    """Read an integer setting, falling back to ``default`` for missing/invalid values."""
    value = await _get_setting_value(db, key)
    return int(value) if value and value.isdigit() else default

async def _get_retention_days(db) -> int:
    """Read the history retention setting with a sane fallback to the app default."""
    value = await _get_setting_value(db, "history_retention_days")
    if value is not None:
        try:
            return int(value)
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid history_retention_days %r; using the default", value)
    return settings.history_retention_days

async def _get_scan_subnets(db, auto_subnets: list[str]) -> list[str]:
    """Return the enabled subnets of the Subnet table, falling back to auto-detected local subnets."""
    return await get_enabled_subnets(db) or auto_subnets

async def _run_in_scan_slot(label: str, scan) -> bool:
    """Run a scheduled subnet scan only while no other scan does (see app.scanner.scan_slot).

    ``scan(cancel_event)`` is skipped when the slot is taken; a scan someone starts meanwhile
    stops it (ScanCancelled), and the round simply ends.

    Returns False when another scan got in the way, so a caller with a long interval can try again
    soon. A scan someone stopped with the Stop button counts as done.
    """
    cancel = await scan_slot.try_acquire(SCHEDULED)
    if cancel is None:
        logger.info("%s skipped: another scan is running", label)
        return False
    try:
        await scan(cancel)
    except ScanCancelled:
        if cancel.preempted:
            logger.info("%s stopped to make way for a requested scan", label)
            return False
        logger.info("%s stopped", label)
    finally:
        await scan_slot.release(cancel)
    return True


class ScanScheduler:
    def __init__(self):
        self._task = None
        self._quick_task = None
        self._arp_task = None
        self._docker_task = None
        self._retention_task = None
        self._health_probe_task = None
        self._outbox_task = None
        self._proxmox_task = None
        self._running = False
        self._last_cleanup_time = None

    @property
    def running(self) -> bool:
        return self._running

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        self._quick_task = asyncio.create_task(self._quick_loop())
        self._arp_task = asyncio.create_task(self._arp_loop())
        self._docker_task = asyncio.create_task(self._docker_loop())
        self._retention_task = asyncio.create_task(self._retention_loop())
        self._health_probe_task = asyncio.create_task(self._health_probe_loop())
        self._outbox_task = asyncio.create_task(self._outbox_loop())
        self._proxmox_task = asyncio.create_task(self._proxmox_loop())
        logger.info("Scan scheduler started (Full + Quick + ARP Turbo + Docker Sync + Retention + Health Probe)")

    async def stop(self):
        self._running = False
        tasks = [self._task, self._quick_task, self._arp_task, self._docker_task, self._retention_task, self._health_probe_task, self._outbox_task, self._proxmox_task]
        for task in tasks:
            if task:
                task.cancel()

        # Wait for tasks to exit
        await asyncio.gather(*(t for t in tasks if t), return_exceptions=True)
        logger.info("Scan scheduler stopped")

    async def _is_setup_complete(self) -> bool:
        """Checks if the system setup is marked as complete."""
        try:
            async with async_session() as db:
                result = await db.execute(select(Setting).where(Setting.key == "setup.complete"))
                setting = result.scalar_one_or_none()
                return setting is not None and setting.value == "true"
        except Exception:
            return False

    async def _loop(self):
        while self._running:
            try:
                if not await self._is_setup_complete():
                    await asyncio.sleep(10)
                    continue

                # Read the settings, then let the session go: it used to stay open (and hold a
                # pool connection) through the whole scan and the minutes-long sleep after it
                async with async_session() as db:
                    # Get interval from settings (in minutes)
                    interval = await _get_setting_int(db, "scan_interval", 0)
                    # Get subnets to scan (fallback to all if not set)
                    subnets = await _get_scan_subnets(db, _get_auto_scan_subnets()) if interval > 0 else []

                if interval > 0:
                    pause = interval * 60
                    logger.info(f"Scheduled scan starting (Interval: {interval}m)")
                    if subnets:
                        logger.info(f"Scheduled Full Scan (Dashboard) starting for: {subnets}")
                        done = await _run_in_scan_slot(
                            "Scheduled full scan", lambda cancel: run_dashboard_scan(subnets, cancel_event=cancel)
                        )
                        if not done:
                            # With a long interval (a day, a week) the scan would otherwise silently not happen
                            pause = min(pause, FULL_SCAN_RETRY_SECONDS)

                    # Wait for the next interval
                    await asyncio.sleep(pause)
                else:
                    await asyncio.sleep(60)

            except Exception as e:
                logger.error(f"Error in scan scheduler loop: {e}")
                await asyncio.sleep(60)

    async def _arp_loop(self) -> None:
        """Passive ARP monitoring loop (Turbo Mode: 10s interval)."""
        logger.info("ARP Turbo loop started (Interval: 10s)")
        while self._running:
            if not await self._is_setup_complete():
                await asyncio.sleep(10)
                continue
            try:
                await run_arp_only_scan()
            except Exception as e:
                logger.error(f"ARP loop error: {e}")
            
            await asyncio.sleep(10)

    async def _quick_loop(self):
        """High-frequency status check for known devices."""
        while self._running:
            if not await self._is_setup_complete():
                await asyncio.sleep(10)
                continue
            try:
                # Get quick scan interval (default 300s / 5m)
                async with async_session() as db:
                    interval = await _get_setting_int(db, "quick_scan_interval", 300)
                    subnets = await _get_scan_subnets(db, _get_auto_scan_subnets())

                if interval > 0:
                    logger.info(f"Scheduled Quick Scan (Planner) starting (Interval: {interval}s)")

                    if subnets:
                        await _run_in_scan_slot(
                            "Scheduled quick check",
                            lambda cancel: run_planner_scan(subnets, announce=False, cancel_event=cancel),
                        )

                    await asyncio.sleep(interval)
                else:
                    await asyncio.sleep(60)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in quick scan loop: {e}")
                await asyncio.sleep(60)

    async def _docker_loop(self):
        """Sync local Docker container status (1m interval)."""
        from app.services.docker_service import docker_service
        from app.scanner.sync import sync_docker_containers
        
        while self._running:
            if not await self._is_setup_complete():
                await asyncio.sleep(10)
                continue
            try:
                if docker_service.is_available():
                    # The Docker SDK blocks on the socket; keep it off the event loop
                    containers = await asyncio.to_thread(docker_service.get_local_containers)
                    if containers:
                        logger.info(f"Docker Sync: Syncing {len(containers)} local containers...")
                        await sync_docker_containers(containers)
                
                # Sleep for 1 minute
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in docker sync loop: {e}")
                await asyncio.sleep(60)

    async def _retention_loop(self) -> None:
        """Prune history and metrics on its own schedule.

        The cleanup used to run inside the full-scan loop, i.e. once per scan
        interval: with a long interval (e.g. weekly) agent metrics piled up far
        beyond history_retention_days.
        """
        while self._running:
            if await self._is_setup_complete():
                await self._clean_old_history()  # catches its own errors, rate-limited to 12 h
                await self._telemetry_maintenance()  # hourly: rollups + per-tier retention
            await asyncio.sleep(RETENTION_CHECK_SECONDS)

    async def _telemetry_maintenance(self) -> None:
        """Fold raw measurements into hourly/daily rollups and prune each tier (telemetry.db)."""
        try:
            from app.services.telemetry_rollups import run_telemetry_maintenance
            async with async_session() as db:
                stats = await run_telemetry_maintenance(db)
            if any(stats.values()):
                logger.info("Telemetry maintenance: %s", {k: v for k, v in stats.items() if v})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Telemetry maintenance failed: {e}", exc_info=True)

    async def _health_probe_loop(self) -> None:
        """High-precision latency and service health probe loop (default 60s)."""
        logger.info("Health probe loop started (Interval: 60s)")
        while self._running:
            if not await self._is_setup_complete():
                await asyncio.sleep(10)
                continue
            try:
                from app.scanner.health_probe import run_health_probe_pass
                await run_health_probe_pass()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Health probe loop error: {e}", exc_info=True)

            try:
                async with async_session() as db:
                    interval = await _get_setting_int(db, "scanner.health_probe_interval", 60)
                await asyncio.sleep(max(15, interval))
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(60)

    async def _proxmox_loop(self) -> None:
        """Read guest names from Proxmox VE every five minutes, independently of network scans."""
        from app.models.proxmox import ProxmoxIntegration
        from app.services import proxmox as proxmox_service

        while self._running:
            if not await self._is_setup_complete():
                await asyncio.sleep(10)
                continue
            try:
                await self._proxmox_pass(ProxmoxIntegration, proxmox_service)
                await asyncio.sleep(PROXMOX_SYNC_SECONDS)
            except asyncio.CancelledError:
                break

    @staticmethod
    async def _proxmox_pass(integration_model, proxmox_service) -> None:
        """One Proxmox sync when the connection is enabled; errors are logged, never raised (except cancellation)."""
        try:
            async with async_session() as db:
                connection = await db.get(integration_model, 1)
                if connection and connection.enabled:
                    await proxmox_service.sync_proxmox(db)
        except asyncio.CancelledError:
            raise
        except proxmox_service.ProxmoxError as exc:
            logger.warning("Proxmox sync: %s", exc)
        except Exception:
            # No exception text: it could carry the request and with it the API token
            logger.warning("Proxmox sync failed; retrying in five minutes.")

    async def _outbox_loop(self):
        """Periodically process retries for pending notification outbox items."""
        while self._running:
            try:
                from app.services.webhook_service import process_outbox
                await process_outbox()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Scheduler: Error in notification outbox loop: {e}", exc_info=True)
            try:
                await asyncio.sleep(15)
            except asyncio.CancelledError:
                break

    async def _clean_old_history(self, force: bool = False):
        """Delete device history events older than history_retention_days.

        Health samples and agent metrics have their own per-tier retention in the
        telemetry database (see _telemetry_maintenance).
        """
        try:
            # Enforce 12-hour rate limit on cleanup unless forced (e.g. in tests)
            now = datetime.now(timezone.utc)
            if not force and self._last_cleanup_time and (now - self._last_cleanup_time).total_seconds() < 43200:
                return

            self._last_cleanup_time = now

            async with async_session() as db:
                # Get retention period (in days)
                days = await _get_retention_days(db)

                # Guardrail: only clean up if days is a positive value within 1-365
                if 1 <= days <= 365:
                    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
                    cutoff_naive = cutoff.replace(tzinfo=None)

                    await db.execute(delete(DeviceHistory).where(DeviceHistory.timestamp < cutoff_naive))
                    await db.execute(
                        delete(NotificationOutbox).where(
                            NotificationOutbox.created_at < cutoff_naive,
                            NotificationOutbox.status.in_(("delivered", "failed")),
                        )
                    )
                    await db.commit()
                    logger.info(f"Cleaned up device history and notification outbox older than {days} days")

                # The audit log keeps its own fixed retention (90 days)
                from app.services.audit import prune as prune_audit
                removed = await prune_audit(db)
                if removed:
                    logger.info("Removed %d audit entries older than 90 days", removed)
        except Exception as e:
            logger.error(f"Failed to clean up old history: {e}", exc_info=True)

# Global instance
scheduler = ScanScheduler()
