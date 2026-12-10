"""The guided-step primitives: a satisfied check never prompts, an unsatisfied
one says what it waits for once and reminds on a fixed cadence."""

from __future__ import annotations

import asyncio
import io
import logging
import sys

import pytest

from bootstrap.lib import interact
from bootstrap.lib.interact import CheckResult


class FakeTime:
    """A clock that only the fake sleep advances."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(interact, "_sleep", fake.sleep)
    monkeypatch.setattr(interact, "_clock", fake.clock)
    return fake


def _scripted(results: list[CheckResult]) -> interact.Check:
    remaining = list(results)

    async def check() -> CheckResult:
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    return check


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records]


def test_a_satisfied_check_does_not_prompt(
    fake_time: FakeTime, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    asyncio.run(
        interact.wait_until(
            _scripted([CheckResult(ok=True)]), title="the thing", instructions="do the thing"
        )
    )
    messages = _messages(caplog)
    assert len(messages) == 1
    assert "✓ the thing" in messages[0]
    assert fake_time.sleeps == []


def test_polls_until_the_check_passes(
    fake_time: FakeTime, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    fail = CheckResult(ok=False)
    asyncio.run(
        interact.wait_until(
            _scripted([fail, fail, fail, CheckResult(ok=True)]),
            title="the thing",
            instructions="do the thing",
            poll_s=3.0,
        )
    )
    messages = _messages(caplog)
    assert fake_time.sleeps == [3.0, 3.0, 3.0]
    # Title and instructions exactly once, before the tick.
    assert sum("waiting for: the thing" in m for m in messages) == 1
    assert sum("do the thing" in m for m in messages) == 1
    assert "✓ the thing" in messages[-1]
    assert not any("still waiting" in m for m in messages)


def test_reminds_on_a_cadence_with_the_last_detail(
    fake_time: FakeTime, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    # Checks at t=0,2,…,22 fail and the one at t=24 passes: reminders are due
    # at 10s and 20s. The detail goes quiet after t=4; the last one said is kept.
    results = [
        CheckResult(ok=False, detail="[warn] app is locked"),
        CheckResult(ok=False, detail="[warn] prompt dismissed"),
        *[CheckResult(ok=False)] * 10,
        CheckResult(ok=True),
    ]
    asyncio.run(
        interact.wait_until(
            _scripted(results), title="the thing", instructions="do the thing", remind_s=10.0
        )
    )
    messages = _messages(caplog)
    reminders = [m for m in messages if "still waiting for" in m]
    assert reminders == [
        "still waiting for: the thing (10s)",
        "still waiting for: the thing (20s)",
    ]
    for reminder in reminders:
        detail = messages[messages.index(reminder) + 1]
        # Escaped, so the handler's markup pass prints the tool's brackets.
        assert detail.strip() == r"\[warn] prompt dismissed"
    assert not any("app is locked" in m for m in messages)
    assert len(fake_time.sleeps) == 12
    assert "✓ the thing" in messages[-1]


def test_no_detail_line_when_the_check_never_gave_one(
    fake_time: FakeTime, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    asyncio.run(
        interact.wait_until(
            _scripted([*[CheckResult(ok=False)] * 6, CheckResult(ok=True)]),
            title="the thing",
            instructions="do the thing",
        )
    )
    messages = _messages(caplog)
    reminder = messages.index("still waiting for: the thing (10s)")
    assert "✓ the thing" in messages[reminder + 1]


def test_confirm_waits_for_enter(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    stdin = io.StringIO("\nleft unread\n")
    monkeypatch.setattr(sys, "stdin", stdin)
    asyncio.run(interact.confirm("grant the permission", "toggle the app on"))
    messages = _messages(caplog)
    assert any("grant the permission" in m for m in messages)
    assert any("toggle the app on" in m for m in messages)
    assert "✓ grant the permission" in messages[-1]
    # Exactly one line was consumed.
    assert stdin.read() == "left unread\n"
