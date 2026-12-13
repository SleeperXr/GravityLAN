"""Tests for the log streaming handler (app/services/log_streamer.py)."""

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.log_streamer import (
    CorrelationIdFilter,
    LogStreamerHandler,
    SafeCorrelationIdFormatter,
    apply_log_level,
    correlation_id_ctx,
    log_handler,
)


# --- CorrelationIdFilter ----------------------------------------------------

def test_correlation_id_filter_injects_id():
    filt = CorrelationIdFilter()
    token = correlation_id_ctx.set("abc-123")
    try:
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "msg", (), None)
        assert filt.filter(record) is True
        assert record.correlation_id == "abc-123"
    finally:
        correlation_id_ctx.reset(token)


def test_correlation_id_filter_default():
    filt = CorrelationIdFilter()
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "msg", (), None)
    assert filt.filter(record) is True
    assert record.correlation_id == "-"


# --- SafeCorrelationIdFormatter ---------------------------------------------

def test_formatter_defaults_missing_correlation_id():
    formatter = SafeCorrelationIdFormatter("%(correlation_id)s")
    # Fresh record without correlation_id attribute
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "msg", (), None)
    assert formatter.format(record) == "-"


# --- LogStreamerHandler -----------------------------------------------------

def test_handler_buffers_messages():
    handler = LogStreamerHandler(capacity=3)
    handler.setFormatter(logging.Formatter("%(message)s"))
    for i in range(5):
        handler.emit(logging.LogRecord("t", logging.INFO, __file__, 1, f"msg{i}", (), None))
    assert handler.get_history() == ["msg2", "msg3", "msg4"]  # ring buffer


def test_handler_pages_backwards_by_sequence_number():
    """The live view opens with the newest lines and fetches older ones before its oldest on demand."""
    handler = LogStreamerHandler(capacity=10)
    handler.setFormatter(logging.Formatter("%(message)s"))
    for i in range(1, 13):  # seq 1..12, the buffer keeps 3..12
        handler.emit(logging.LogRecord("t", logging.INFO, __file__, 1, f"msg{i}", (), None))

    newest = handler.page(limit=4)
    assert newest == {"lines": [{"seq": s, "line": f"msg{s}"} for s in (9, 10, 11, 12)], "more": True, "stream": handler.stream_id}
    # A restarted backend counts from 1 again under another stream id
    assert LogStreamerHandler().stream_id != handler.stream_id
    older = handler.page(before=9, limit=4)
    assert [entry["seq"] for entry in older["lines"]] == [5, 6, 7, 8] and older["more"] is True
    oldest = handler.page(before=5, limit=4)
    assert [entry["seq"] for entry in oldest["lines"]] == [3, 4] and oldest["more"] is False
    assert handler.page(before=3)["lines"] == [] and handler.page(before=3)["more"] is False


@pytest.mark.asyncio
async def test_handler_broadcasts_each_line_with_its_sequence_number():
    import asyncio
    import json

    handler = LogStreamerHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    ws = MagicMock()
    ws.send_text = AsyncMock()
    handler.subscribe(ws)
    handler.emit(logging.LogRecord("t", logging.INFO, __file__, 1, "live", (), None))
    for _ in range(3):
        await asyncio.sleep(0)
    assert json.loads(ws.send_text.await_args.args[0]) == {"seq": 1, "line": "live"}


def test_handler_no_loop_no_crash():
    handler = LogStreamerHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    ws = MagicMock()
    handler.subscribers.add(ws)
    handler._loop = None  # no running loop context
    handler.emit(logging.LogRecord("t", logging.INFO, __file__, 1, "hi", (), None))
    # Should not raise; no broadcast scheduled
    assert "hi" in handler.get_history()


@pytest.mark.asyncio
async def test_handler_broadcast_removes_dead_links():
    handler = LogStreamerHandler()
    ws_alive = MagicMock()
    ws_alive.send_text = AsyncMock()
    ws_dead = MagicMock()
    ws_dead.send_text = AsyncMock(side_effect=RuntimeError("gone"))
    handler.subscribers.update({ws_alive, ws_dead})

    await handler._broadcast("hello")
    assert ws_alive.send_text.await_count == 1
    assert ws_dead.send_text.await_count == 1
    assert handler.subscribers == {ws_alive}


@pytest.mark.asyncio
async def test_handler_broadcast_empty():
    handler = LogStreamerHandler()
    await handler._broadcast("hello")  # no subscribers, must not raise


def test_handler_subscribe_unsubscribe():
    handler = LogStreamerHandler()
    ws = MagicMock()
    handler.subscribe(ws)
    assert ws in handler.subscribers
    handler.unsubscribe(ws)
    assert ws not in handler.subscribers
    handler.unsubscribe(ws)  # idempotent


# --- apply_log_level --------------------------------------------------------

def test_apply_log_level_info():
    # Use real loggers and restore levels afterwards
    root = logging.getLogger()
    app_logger = logging.getLogger("app")
    sql_logger = logging.getLogger("sqlalchemy.engine")
    sqlite_logger = logging.getLogger("aiosqlite")

    saved = (root.level, app_logger.level, sql_logger.level, sqlite_logger.level)
    try:
        apply_log_level("INFO")
        assert root.level == logging.INFO
        apply_log_level("debug_sql")
        assert root.level == logging.DEBUG
        apply_log_level("bogus")  # falls back to INFO
        assert root.level == logging.INFO
    finally:
        root.setLevel(saved[0])
        app_logger.setLevel(saved[1])
        sql_logger.setLevel(saved[2])
        sqlite_logger.setLevel(saved[3])


# --- global instance --------------------------------------------------------

def test_global_handler_configured():
    assert isinstance(log_handler, LogStreamerHandler)
    assert len(log_handler.filters) == 1
    assert log_handler.formatter is not None


# --- UtcIsoFormatter ----------------------------------------------------------

def test_live_log_times_are_utc_iso_whatever_the_server_zone(monkeypatch):
    """Regression: the live log showed the container's clock without a zone, an hour off in Germany."""
    import time
    from app.services.log_streamer import UtcIsoFormatter

    if hasattr(time, "tzset"):
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
    try:
        record = logging.LogRecord("app.x", logging.INFO, __file__, 1, "hi", (), None)
        record.created = 1794732336.123  # 2026-11-15 08:45:36.123 UTC
        line = UtcIsoFormatter("%(asctime)s [%(levelname)s] [%(correlation_id)s] %(name)s: %(message)s").format(record)
        assert line == "2026-11-15T08:45:36.123Z [INFO] [-] app.x: hi"
    finally:
        if hasattr(time, "tzset"):
            monkeypatch.delenv("TZ")
            time.tzset()


def test_the_global_live_log_handler_uses_utc_iso():
    from app.services.log_streamer import UtcIsoFormatter
    assert isinstance(log_handler.formatter, UtcIsoFormatter)
