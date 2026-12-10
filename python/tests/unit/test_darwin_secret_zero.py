"""Darwin secret_zero waits on three named states in order — the app, an
account the app shares with the CLI, the CLI's authorisation — and a state
that already holds costs one check and no prompt."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest

from bootstrap.lib import brew, interact
from bootstrap.lib.runtime import Context
from bootstrap.phases.darwin import secret_zero
from bootstrap.platform import Platform
from tests.unit.conftest import Outcome, ShRecorder

_ACCOUNT_LIST = ("op", "account", "list")
_USER_GET = ("op", "user", "get")
_OPEN_APP = ("open", "-a", "1Password")

_NO_ACCOUNT = Outcome(stdout="[]")
_ONE_ACCOUNT = Outcome(stdout=json.dumps([{"url": "my.1password.com", "user_uuid": "U"}]))
_NOT_AUTHORISED = Outcome(returncode=1, stderr="[ERROR] authorization prompt dismissed")
_AUTHORISED = Outcome(stdout=json.dumps({"id": "U", "name": "Jacob"}))


class Wiring:
    def __init__(self, app: Path) -> None:
        self.app = app
        self.casks: list[tuple[str, bool]] = []
        self.sleeps = 0
        #: The poll ticks at which the app appears.
        self.on_sleep: list[int] = []


@pytest.fixture
def wiring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Wiring:
    w = Wiring(tmp_path / "1Password.app")
    w.app.mkdir()

    async def fake_install_cask(name: str, *, dry_run: bool = False) -> None:
        w.casks.append((name, dry_run))

    async def fake_sleep(_seconds: float) -> None:
        w.sleeps += 1
        if w.sleeps in w.on_sleep:
            w.app.mkdir()

    monkeypatch.delenv("BOOTSTRAP_AGE_KEY_FILE", raising=False)
    monkeypatch.setattr(secret_zero, "_APP", w.app)
    monkeypatch.setattr(brew, "install_cask", fake_install_cask)
    monkeypatch.setattr(interact, "_sleep", fake_sleep)
    return w


def _ctx(tmp_path: Path, *, dry_run: bool = False, force_sandbox: bool = False) -> Context:
    return Context(
        platform=Platform.DARWIN,
        hostname="mac9",
        canonical_repo=tmp_path / "dotfiles",
        dry_run=dry_run,
        force_sandbox=force_sandbox,
    )


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records]


def _waited_for(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for m in _messages(caplog) if "waiting for:" in m and "still" not in m]


def test_every_state_already_satisfied_prompts_for_nothing(
    wiring: Wiring, sh_recorder: ShRecorder, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.INFO)
    sh_recorder.scripted[_ACCOUNT_LIST] = [_ONE_ACCOUNT]
    sh_recorder.scripted[_USER_GET] = [_AUTHORISED]

    asyncio.run(secret_zero.run(_ctx(tmp_path)))

    assert wiring.casks == [("1password", False)]
    assert [m for m in _messages(caplog) if "✓" in m] == [
        "[bold green]✓ 1Password app installed[/]",
        "[bold green]✓ 1Password account signed in and shared with the CLI[/]",
        "[bold green]✓ 1Password CLI authorised[/]",
    ]
    assert _waited_for(caplog) == []
    assert wiring.sleeps == 0
    assert sh_recorder.with_prefix("open") == []
    # One authorisation probe: each one can raise an approval prompt.
    assert len(sh_recorder.with_prefix(*_USER_GET)) == 1


def test_waits_for_the_app(
    wiring: Wiring, sh_recorder: ShRecorder, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.INFO)
    wiring.app.rmdir()
    wiring.on_sleep = [3]
    sh_recorder.scripted[_ACCOUNT_LIST] = [_ONE_ACCOUNT]
    sh_recorder.scripted[_USER_GET] = [_AUTHORISED]

    asyncio.run(secret_zero.run(_ctx(tmp_path)))

    assert wiring.sleeps == 3
    waited = _waited_for(caplog)
    assert len(waited) == 1 and "1Password app installed" in waited[0]
    assert any("brew install --cask 1password" in m for m in _messages(caplog))


def test_waits_for_the_account_and_opens_the_app_once(
    wiring: Wiring, sh_recorder: ShRecorder, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.INFO)
    sh_recorder.scripted[_ACCOUNT_LIST] = [_NO_ACCOUNT, _NO_ACCOUNT, _NO_ACCOUNT, _ONE_ACCOUNT]
    sh_recorder.scripted[_USER_GET] = [_AUTHORISED]

    asyncio.run(secret_zero.run(_ctx(tmp_path)))

    argvs = sh_recorder.argvs()
    assert argvs.count(_OPEN_APP) == 1
    # Opened after the first probe found no account, before any authorisation probe.
    assert argvs.index(_OPEN_APP) == 1
    assert argvs[0][:3] == _ACCOUNT_LIST
    assert [argv[:3] for argv in argvs].index(_USER_GET) == len(argvs) - 1
    waited = _waited_for(caplog)
    assert len(waited) == 1 and "account signed in and shared with the CLI" in waited[0]
    assert any('"Integrate with 1Password CLI"' in m for m in _messages(caplog))
    assert wiring.sleeps == 2


def test_an_unparseable_account_list_is_not_an_account(
    wiring: Wiring, sh_recorder: ShRecorder, tmp_path: Path
) -> None:
    sh_recorder.scripted[_ACCOUNT_LIST] = [
        Outcome(stdout=""),
        Outcome(stdout="not json"),
        Outcome(stdout=json.dumps({"accounts": 1})),
        Outcome(returncode=1, stdout="[{}]", stderr="[ERROR] cannot connect to the app"),
        _ONE_ACCOUNT,
    ]
    sh_recorder.scripted[_USER_GET] = [_AUTHORISED]

    asyncio.run(secret_zero.run(_ctx(tmp_path)))

    assert len(sh_recorder.with_prefix(*_ACCOUNT_LIST)) == 5


def test_waits_for_the_cli_authorisation(
    wiring: Wiring, sh_recorder: ShRecorder, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.INFO)
    sh_recorder.scripted[_ACCOUNT_LIST] = [_ONE_ACCOUNT]
    sh_recorder.scripted[_USER_GET] = [_NOT_AUTHORISED, _NOT_AUTHORISED, _AUTHORISED]

    asyncio.run(secret_zero.run(_ctx(tmp_path)))

    assert sh_recorder.with_prefix("open") == []
    waited = _waited_for(caplog)
    assert len(waited) == 1 and "1Password CLI authorised" in waited[0]
    assert any("Approve the 1Password prompt" in m for m in _messages(caplog))
    assert wiring.sleeps == 2
    assert "✓ 1Password CLI authorised" in _messages(caplog)[-1]


def test_a_forced_sandbox_run_skips_1password(
    wiring: Wiring, sh_recorder: ShRecorder, tmp_path: Path
) -> None:
    asyncio.run(secret_zero.run(_ctx(tmp_path, force_sandbox=True)))
    assert wiring.casks == []
    assert sh_recorder.calls == []


def test_a_staged_key_file_skips_1password(
    wiring: Wiring,
    sh_recorder: ShRecorder,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("BOOTSTRAP_AGE_KEY_FILE", str(tmp_path / "age-key"))
    asyncio.run(secret_zero.run(_ctx(tmp_path)))
    assert wiring.casks == []
    assert sh_recorder.calls == []


def test_dry_run_does_not_wait(
    wiring: Wiring, sh_recorder: ShRecorder, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.INFO)
    wiring.app.rmdir()
    sh_recorder.scripted[_ACCOUNT_LIST] = [_NO_ACCOUNT]
    sh_recorder.scripted[_USER_GET] = [_NOT_AUTHORISED]

    asyncio.run(secret_zero.run(_ctx(tmp_path, dry_run=True)))

    assert wiring.casks == [("1password", True)]
    assert sh_recorder.calls == []
    assert wiring.sleeps == 0
    assert _waited_for(caplog) == []
