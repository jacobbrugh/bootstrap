"""Guided human steps: wait for a checkable state, or for Enter.

Every step is idempotent by the same rule: a check that already passes logs
`✓ <title>` and returns without prompting.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from rich.markup import escape

_log = logging.getLogger(__name__)

# Module-level so a test replaces them with a fake clock (monkeypatch.setattr).
_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
_clock: Callable[[], float] = time.monotonic


@dataclass(frozen=True, slots=True)
class CheckResult:
    ok: bool
    #: Why the check is not satisfied yet (a tool's stderr), shown with each reminder.
    detail: str = ""


Check = Callable[[], Awaitable[CheckResult]]


def _done(title: str) -> None:
    _log.info("[bold green]✓ %s[/]", title)


async def wait_until(
    check: Check,
    *,
    title: str,
    instructions: str,
    poll_s: float = 2.0,
    remind_s: float = 10.0,
) -> None:
    """Block until `check` passes, telling the human what it is waiting for."""
    start = _clock()
    result = await check()
    if result.ok:
        _done(title)
        return

    _log.info("[bold yellow]waiting for: %s[/]", title)
    _log.info("    %s", instructions)
    _log.info("    (checked every %gs; Ctrl-C aborts)", poll_s)
    last_detail = result.detail.strip()
    next_reminder = start + remind_s
    while True:
        await _sleep(poll_s)
        result = await check()
        if result.ok:
            _done(title)
            return
        last_detail = result.detail.strip() or last_detail
        now = _clock()
        if now >= next_reminder:
            _log.info("still waiting for: %s (%ds)", title, int(now - start))
            if last_detail:
                # Tool output is not markup, whatever brackets it carries.
                _log.info("    %s", escape(last_detail))
            next_reminder = now + remind_s


async def confirm(title: str, instructions: str) -> None:
    """Show a step no command can check, and wait for Enter."""
    _log.info("[bold yellow]%s[/]", title)
    _log.info("    %s", instructions)
    _log.info("    press Enter when done")
    await asyncio.to_thread(sys.stdin.readline)
    _done(title)
