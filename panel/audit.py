"""Local logs in data/: every change made through the panel, and router restarts."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

from .config import DATA_DIR

REBOOT_LOG = DATA_DIR / "reboots.jsonl"
CHANGE_LOG = DATA_DIR / "changes.jsonl"
CHANGE_LOG_MAX_BYTES = 1_000_000  # above this only the last CHANGE_LOG_KEEP records are kept
CHANGE_LOG_KEEP = 2000

# Parameters that must never reach the change log
SECRET_PARAMS = {"password"}


def _read_lines(path: Path, limit: int) -> list[dict[str, Any]]:
    """The last `limit` records, newest first."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines[-max(1, limit):]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows[::-1]


# ---------------------------------------------------------------------------
# Restarts
# ---------------------------------------------------------------------------
def record_reboot(previous_uptime: int, new_uptime: int) -> dict[str, Any]:
    boot = datetime.now() - timedelta(seconds=new_uptime)
    rec = {"time": boot.strftime("%Y-%m-%d %H:%M:%S"), "previous_uptime_min": round(previous_uptime / 60, 1)}
    REBOOT_LOG.parent.mkdir(exist_ok=True)
    with REBOOT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def read_reboots(limit: int = 50) -> list[dict[str, Any]]:
    return _read_lines(REBOOT_LOG, limit)


class RebootWatcher:
    """Notices router restarts: the uptime falls back.

    `poll` is asked every few seconds; it should return the uptime when the router reports it
    without a login, otherwise None. Uptimes seen elsewhere can be passed to `note()`.
    """

    def __init__(self, poll: Callable[[], Awaitable[int | None]], interval: float = 10.0) -> None:
        self.poll = poll
        self.interval = interval
        self.last: int | None = None
        self._task: asyncio.Task | None = None

    def note(self, uptime: Any) -> None:
        if not isinstance(uptime, int) or isinstance(uptime, bool):
            return
        # Two answers can arrive in the wrong order; only a real step back is a restart.
        if self.last is not None and uptime < self.last - 10:
            record_reboot(self.last, uptime)
        self.last = uptime

    def reset(self) -> None:
        """Another router was selected; its uptime must not be compared with the old one."""
        self.last = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                self.note(await self.poll())
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(self.interval)


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------
# Every write from the panel, MCP or the command line becomes one line: when, from where, what,
# with which values, and the result. In nested calls (preset -> DNS) only the outermost one is
# recorded; the inner ones can add notes, such as the previous DNS servers.
_current: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("audit_current", default=None)


def record_change(source: str, action: str, params: dict[str, Any] | None = None, *, ok: bool = True,
                  message: str | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    rec: dict[str, Any] = {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "source": source, "action": action}
    if params:
        rec["values"] = params
    if extra:
        rec.update(extra)
    rec["result"] = "ok" if ok else "error"
    if message:
        rec["message"] = message
    try:
        CHANGE_LOG.parent.mkdir(exist_ok=True)
        with CHANGE_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        if CHANGE_LOG.stat().st_size > CHANGE_LOG_MAX_BYTES:
            lines = CHANGE_LOG.read_text(encoding="utf-8").splitlines()[-CHANGE_LOG_KEEP:]
            tmp = CHANGE_LOG.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(CHANGE_LOG)
    except OSError:  # a log that cannot be written must not break the action
        pass
    return rec


def read_changes(limit: int = 50) -> list[dict[str, Any]]:
    """Newest first."""
    return _read_lines(CHANGE_LOG, limit)


def note(**values: Any) -> None:
    """Adds details to the action being recorded (for example previous_dns)."""
    cur = _current.get()
    if cur is not None:
        cur.update({k: v for k, v in values.items() if v is not None})


def audited(action: str):
    """Records a RouterService write method in the change log."""

    def deco(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def wrapper(self, *args: Any, **kwargs: Any) -> Any:
            if _current.get() is not None:  # nested: the outer action is being recorded
                return await fn(self, *args, **kwargs)
            params: dict[str, Any] = {}
            try:
                for key, value in sig.bind(self, *args, **kwargs).arguments.items():
                    if isinstance(value, dict):
                        value = {k: v for k, v in value.items()
                                 if k not in SECRET_PARAMS and v not in (None, "", [])}
                    if key != "self" and key not in SECRET_PARAMS and value not in (None, {}, []):
                        params[key] = value
            except TypeError:
                params = {}
            notes: dict[str, Any] = {}
            token = _current.set(notes)
            try:
                result = await fn(self, *args, **kwargs)
            except Exception as ex:
                record_change(self.source, action, params, ok=False, message=self.to_error(ex).message, extra=notes)
                raise
            finally:
                _current.reset(token)
            message = (result.get("message") or result.get("note")) if isinstance(result, dict) else None
            record_change(self.source, action, params, message=message, extra=notes)
            return result

        return wrapper

    return deco
