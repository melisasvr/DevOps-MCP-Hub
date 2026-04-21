"""
database.py — SQLite audit log for every MCP tool call.

Every tool invocation is recorded with its arguments, result summary,
duration, and outcome. This gives you a full audit trail and makes it
easy to replay or debug past incidents.
"""

import json
import sqlite3
import time
import functools
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


# ─────────────────────────────────────────────
#  Schema
# ─────────────────────────────────────────────

_DDL = """
CREATE TABLE IF NOT EXISTS tool_calls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_name   TEXT    NOT NULL,
    args_json   TEXT    NOT NULL,
    status      TEXT    NOT NULL CHECK(status IN ('success', 'error')),
    result_json TEXT,
    error_msg   TEXT,
    duration_ms REAL    NOT NULL,
    called_at   TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tool_calls_tool_name  ON tool_calls (tool_name);
CREATE INDEX IF NOT EXISTS idx_tool_calls_called_at  ON tool_calls (called_at);
CREATE INDEX IF NOT EXISTS idx_tool_calls_status     ON tool_calls (status);
"""


# ─────────────────────────────────────────────
#  Database manager
# ─────────────────────────────────────────────

class AuditDB:
    """SQLite audit log. Uses a single persistent connection (safe for single-threaded MCP servers)."""

    def __init__(self, db_path: str = "devops_mcp_hub.db"):
        self.db_path = db_path
        self._connection = sqlite3.connect(db_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.executescript(_DDL)

    @contextmanager
    def _conn(self):
        """Yield the shared connection with commit/rollback guard."""
        conn = self._connection
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def log_call(
        self,
        tool_name: str,
        args: dict,
        status: str,
        result: Any = None,
        error_msg: str = None,
        duration_ms: float = 0.0,
    ) -> int:
        """
        Insert one tool call audit record.

        Args:
            tool_name:   Name of the MCP tool invoked.
            args:        Dict of arguments passed to the tool.
            status:      'success' or 'error'.
            result:      Return value (will be JSON-serialized, truncated to 4 KB).
            error_msg:   Exception message if status == 'error'.
            duration_ms: Wall-clock time of the tool execution in milliseconds.

        Returns:
            The auto-incremented row ID of the new record.
        """
        result_str = None
        if result is not None:
            try:
                result_str = json.dumps(result, default=str)[:4096]
            except Exception:
                result_str = str(result)[:4096]

        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO tool_calls
                    (tool_name, args_json, status, result_json, error_msg, duration_ms, called_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tool_name,
                    json.dumps(args, default=str),
                    status,
                    result_str,
                    error_msg,
                    round(duration_ms, 2),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            return cur.lastrowid

    def get_recent(self, limit: int = 20) -> list[dict]:
        """Return the most recent tool calls, newest first."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM tool_calls ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def get_errors(self, limit: int = 50) -> list[dict]:
        """Return the most recent failed tool calls."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM tool_calls WHERE status = 'error' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_stats(self) -> dict:
        """Return aggregate statistics across all tool calls."""
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0]
            errors = conn.execute(
                "SELECT COUNT(*) FROM tool_calls WHERE status = 'error'"
            ).fetchone()[0]
            avg_ms = conn.execute(
                "SELECT AVG(duration_ms) FROM tool_calls"
            ).fetchone()[0]
            by_tool = conn.execute(
                """
                SELECT tool_name,
                       COUNT(*) as calls,
                       SUM(CASE WHEN status='error' THEN 1 ELSE 0 END) as errors,
                       ROUND(AVG(duration_ms), 1) as avg_ms
                FROM tool_calls
                GROUP BY tool_name
                ORDER BY calls DESC
                """
            ).fetchall()
        return {
            "total_calls": total,
            "total_errors": errors,
            "error_rate_pct": round(errors / total * 100, 1) if total else 0.0,
            "avg_duration_ms": round(avg_ms, 1) if avg_ms else 0.0,
            "by_tool": [dict(r) for r in by_tool],
        }


# ─────────────────────────────────────────────
#  Decorator
# ─────────────────────────────────────────────

def audit(db: AuditDB):
    """
    Decorator that wraps any MCP tool function with SQLite audit logging.

    Records tool name, arguments, result, duration, and success/error status
    for every call. Exceptions are re-raised after logging so MCP error
    handling is unaffected.

    Usage:
        @mcp.tool()
        @audit(db)
        def my_tool(arg1: str) -> dict: ...
    """
    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            tool_name = fn.__name__
            # Reconstruct args dict from positional + keyword params
            import inspect
            sig = inspect.signature(fn)
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            args_dict = dict(bound.arguments)

            start = time.perf_counter()
            try:
                result = fn(*args, **kwargs)
                duration_ms = (time.perf_counter() - start) * 1000
                db.log_call(
                    tool_name=tool_name,
                    args=args_dict,
                    status="success",
                    result=result,
                    duration_ms=duration_ms,
                )
                return result
            except Exception as exc:
                duration_ms = (time.perf_counter() - start) * 1000
                db.log_call(
                    tool_name=tool_name,
                    args=args_dict,
                    status="error",
                    error_msg=str(exc),
                    duration_ms=duration_ms,
                )
                raise

        return wrapper
    return decorator