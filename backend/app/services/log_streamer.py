import asyncio
import contextvars
import itertools
import json
import uuid
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Set
from fastapi import WebSocket

# Async-safe context variable for tracing requests
correlation_id_ctx = contextvars.ContextVar("correlation_id", default="-")

class CorrelationIdFilter(logging.Filter):
    """Filter that injects correlation_id into log records to prevent KeyError in formatters."""
    def filter(self, record):
        record.correlation_id = correlation_id_ctx.get()
        return True

class SafeCorrelationIdFormatter(logging.Formatter):
    """Formatter that safely defaults correlation_id to '-' if missing to prevent KeyError during propagation."""
    def format(self, record):
        if not hasattr(record, "correlation_id"):
            record.correlation_id = "-"
        return super().format(record)


class UtcIsoFormatter(SafeCorrelationIdFormatter):
    """Times as ISO 8601 in UTC with a "Z" (2026-11-15T08:45:36.123Z), whatever TZ the server runs in.

    The browser reads the zone and shows the time in the viewer's chosen time zone, so the live log
    matches every other time in the UI instead of showing the container's clock without an offset.
    """
    def formatTime(self, record, datefmt=None):
        moment = datetime.fromtimestamp(record.created, tz=timezone.utc)
        return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")

# Lines the live log view gets when it opens; older ones it fetches page by page on demand
INITIAL_LINES = 200


def _running_loop() -> asyncio.AbstractEventLoop | None:
    """The running event loop, or None outside one (a log record from a plain thread)."""
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class LogStreamerHandler(logging.Handler):
    """
    Custom logging handler that buffers log records and
    allows them to be streamed via WebSockets.

    Every line gets a sequence number, so the live view can merge what it receives without
    duplicates and ask for the lines before the oldest one it holds (``page``).
    """
    def __init__(self, capacity: int = 2000):
        super().__init__()
        self.buffer: deque[tuple[int, str]] = deque(maxlen=capacity)
        self._seq = itertools.count(1)
        # Sequence numbers start at 1 again after a restart: the view tells the runs apart by this
        self.stream_id = uuid.uuid4().hex[:12]
        self.subscribers: Set[WebSocket] = set()
        self._loop = None

    def emit(self, record: logging.LogRecord):
        try:
            msg = self.format(record)
            seq = next(self._seq)
            self.buffer.append((seq, msg))

            # Broadcast to active WebSocket subscribers
            # We use call_soon_threadsafe because emit might be called from a thread
            if self.subscribers and self._get_loop():
                payload = json.dumps({"seq": seq, "line": msg})
                self._loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(self._broadcast(payload))
                )
        except Exception:
            self.handleError(record)

    def _get_loop(self):
        """Cache the running event loop (or None when none is active)."""
        if self._loop is None:
            self._loop = _running_loop()
        return self._loop

    async def _broadcast(self, msg: str):
        if not self.subscribers:
            return

        dead_links = set()
        for ws in list(self.subscribers):
            try:
                await ws.send_text(msg)
            except Exception:
                dead_links.add(ws)

        for ws in dead_links:
            # discard: detach_all may have emptied the set while we were sending
            self.subscribers.discard(ws)

    def subscribe(self, websocket: WebSocket):
        self.subscribers.add(websocket)
        self._get_loop()

    def unsubscribe(self, websocket: WebSocket):
        if websocket in self.subscribers:
            self.subscribers.remove(websocket)

    def detach_all(self) -> list[WebSocket]:
        """Stop streaming to every subscriber and return them, so the caller can close them."""
        detached = list(self.subscribers)
        self.subscribers.clear()
        return detached

    def get_history(self) -> list[str]:
        """Every buffered line, oldest first."""
        # list() first: a log call on another thread may append while this reads
        return [msg for _, msg in list(self.buffer)]

    def page(self, before: int | None = None, limit: int = INITIAL_LINES) -> dict:
        """The newest ``limit`` lines older than sequence number ``before`` (all lines without it), oldest first.

        ``more`` says whether the buffer still holds lines before the returned ones; ``stream``
        names this run of the backend, whose sequence numbers the cursor refers to.
        """
        entries = list(self.buffer)
        if before is not None:
            entries = [entry for entry in entries if entry[0] < before]
        chosen = entries[-limit:] if limit > 0 else []
        return {
            "lines": [{"seq": seq, "line": msg} for seq, msg in chosen],
            "more": len(entries) > len(chosen),
            "stream": self.stream_id,
        }

# Global instance
log_handler = LogStreamerHandler()
log_handler.addFilter(CorrelationIdFilter())
log_handler.setFormatter(UtcIsoFormatter("%(asctime)s [%(levelname)s] [%(correlation_id)s] %(name)s: %(message)s"))

def apply_log_level(lvl_str: str):
    """
    Apply a log level string to the application loggers.
    Supports DEBUG, INFO, WARNING, ERROR, and the custom DEBUG_SQL.
    """
    lvl_str = lvl_str.upper()
    root_logger = logging.getLogger()
    sql_logger = logging.getLogger("sqlalchemy.engine")
    sqlite_logger = logging.getLogger("aiosqlite")

    # Explicit mapping to avoid getattr pitfalls
    LEVEL_MAP = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "WARN": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL
    }

    if lvl_str == "DEBUG_SQL":
        sql_logger.setLevel(logging.INFO)
        sqlite_logger.setLevel(logging.INFO)
        root_logger.setLevel(logging.DEBUG)
        logging.getLogger("app").setLevel(logging.DEBUG)
    else:
        lvl = LEVEL_MAP.get(lvl_str, logging.INFO)
        root_logger.setLevel(lvl)
        logging.getLogger("app").setLevel(lvl)
        
        # Keep SQL logs suppressed unless in DEBUG_SQL mode
        logging.getLogger("sqlalchemy").setLevel(max(lvl, logging.WARNING))
        sql_logger.setLevel(max(lvl, logging.WARNING))
        sqlite_logger.setLevel(max(lvl, logging.WARNING))
        logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
    
    # Ensure this message is visible even if switching TO a higher level
    root_logger.log(max(logging.INFO, root_logger.level), "Log level updated to: %s", lvl_str)
