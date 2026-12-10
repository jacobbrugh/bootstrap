"""Darwin post hands the terminal to the host's own setup-gates runner, and a
host whose configuration installs none has nothing left to do."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

from bootstrap.lib.runtime import Context
from bootstrap.phases.darwin import post
from bootstrap.platform import Platform
from tests.unit.conftest import Outcome, ShRecorder


def _ctx(tmp_path: Path, *, dry_run: bool = False) -> Context:
    return Context(
        platform=Platform.DARWIN,
        hostname="mac9",
        canonical_repo=tmp_path / "dotfiles",
        dry_run=dry_run,
    )


def _runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, present: bool) -> Path:
    runner = tmp_path / "sw" / "bin" / "setup-gates"
    if present:
        runner.parent.mkdir(parents=True)
        runner.write_text("#!/bin/sh\n")
    monkeypatch.setattr(post, "_SETUP_GATES", runner)
    return runner


def test_runs_the_gate_runner_on_the_terminal(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = _runner(monkeypatch, tmp_path, present=True)

    asyncio.run(post.run(_ctx(tmp_path)))

    assert sh_recorder.argvs() == [(str(runner), "run")]
    call = sh_recorder.calls[0]
    # Not captured: the runner prompts and reads Enter on this terminal.
    assert call.capture is False
    assert call.input_text is None
    assert call.dry_run is False


def test_a_failing_gate_runner_is_reported_not_raised(
    sh_recorder: ShRecorder,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    caplog.set_level(logging.INFO)
    runner = _runner(monkeypatch, tmp_path, present=True)
    sh_recorder.scripted[(str(runner),)] = [Outcome(returncode=3)]

    asyncio.run(post.run(_ctx(tmp_path)))

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "exited 3" in warnings[0] and "the switch succeeded" in warnings[0]


def test_a_host_without_a_gate_runner_says_so(
    sh_recorder: ShRecorder,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    caplog.set_level(logging.INFO)
    _runner(monkeypatch, tmp_path, present=False)

    asyncio.run(post.run(_ctx(tmp_path)))

    assert sh_recorder.calls == []
    assert any("declares no setup gates" in r.getMessage() for r in caplog.records)


def test_dry_run_passes_dry_run_to_the_runner_call(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = _runner(monkeypatch, tmp_path, present=True)

    asyncio.run(post.run(_ctx(tmp_path, dry_run=True)))

    assert [(c.argv, c.dry_run) for c in sh_recorder.calls] == [((str(runner), "run"), True)]
