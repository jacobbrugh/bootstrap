"""The ssh phase, one tier at a time, down to the exact commands it runs.

The privileged path is the only one that talks to GitHub, and it must do so
with the jacobbrugh-owned token — never the bot token — and only after the
token's owner has been checked. The sandbox path runs no `gh` at all and
never reads the privileged secrets file.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest

from bootstrap.lib import flake_splice, interact
from bootstrap.lib.errors import BootstrapError, GitHubTokenRefused, ShellError
from bootstrap.lib.runtime import Context, Tier
from bootstrap.phases.common import ssh
from bootstrap.platform import Platform
from tests.unit.conftest import Outcome, ShRecorder

BOT_TOKEN = "ghp_bot_token_value"
PRIV_TOKEN = "github_pat_privileged_value"


def _ctx(tmp_path: Path, tier: Tier, *, force_sandbox: bool = False) -> Context:
    ctx = Context(
        platform=Platform.NIXOS,
        hostname="rtr9",
        canonical_repo=tmp_path / "dotfiles",
        force_sandbox=force_sandbox,
    )
    ctx.tier = tier
    ctx.github_token = BOT_TOKEN
    ctx.bootstrap_age_key_file = tmp_path / "age-key"
    return ctx


def _stage_ssh_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An existing keypair, so keygen is a no-op and the phase goes straight to GitHub."""
    ssh_dir = tmp_path / "ssh"
    ssh_dir.mkdir()
    key = ssh_dir / "id_ed25519"
    key.write_text("PRIVATE")
    key.with_suffix(".pub").write_text("ssh-ed25519 AAAAtest rtr9-bootstrap\n")
    monkeypatch.setattr(ssh, "SSH_KEY", key)
    monkeypatch.setattr(ssh, "SSH_CONFIG", ssh_dir / "config")
    return key.with_suffix(".pub")


def _stage_flake_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    src = tmp_path / "flake-src"
    src.mkdir()

    async def fake_source_path(_ref: str) -> Path:
        return src

    monkeypatch.setattr(flake_splice, "flake_ref", lambda: "path:/nowhere")
    monkeypatch.setattr(flake_splice, "source_path", fake_source_path)
    return src


def _answer_privileged(rec: ShRecorder, login: str, token: str = PRIV_TOKEN) -> None:
    rec.answers[("sops", "-d")] = token + "\n"
    rec.answers[("gh", "api", "user")] = json.dumps(
        {"login": login, "id": 1, "name": "Jacob Brugh", "email": None}
    )
    rec.answers[("gh", "api", "/user/keys")] = ""


def test_privileged_uploads_with_the_privileged_token_only(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pub = _stage_ssh_dir(monkeypatch, tmp_path)
    src = _stage_flake_source(monkeypatch, tmp_path)
    _answer_privileged(sh_recorder, "jacobbrugh")

    asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED)))

    argvs = sh_recorder.argvs()
    # The exact sequence: decrypt the token, check its owner, dup-check, upload.
    assert argvs[0][:3] == ("sops", "-d", "--extract")
    assert argvs[0][3] == '["github_ssh_key_token"]'
    assert argvs[0][4] == str(src / "secrets-privileged.yaml")
    assert argvs[1] == ("gh", "api", "user")
    assert argvs[2] == ("gh", "api", "/user/keys", "--jq", ".[].key")
    add = argvs[3]
    assert add[:4] == ("gh", "ssh-key", "add", str(pub))
    assert add[4:6] == ("--title", f"bootstrap:rtr9:{add[5].split(':')[-1]}")
    assert add[5].startswith("bootstrap:rtr9:20")
    assert add[6:] == ("--type", "authentication")
    assert len(argvs) == 4

    # Every gh call authenticates with the privileged token; the bot token
    # reaches none of them.
    for call in sh_recorder.with_prefix("gh"):
        assert call.env is not None
        assert call.env["GITHUB_TOKEN"] == PRIV_TOKEN
        assert BOT_TOKEN not in call.env.values()
    # The age key, not the bot token, is what unlocks the file.
    sops_env = sh_recorder.calls[0].env
    assert sops_env is not None
    assert sops_env["SOPS_AGE_KEY_FILE"] == str(tmp_path / "age-key")


def test_privileged_skips_upload_when_key_already_registered(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    _answer_privileged(sh_recorder, "jacobbrugh")
    sh_recorder.answers[("gh", "api", "/user/keys")] = "ssh-ed25519 AAAAtest other-title\n"

    asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED)))

    assert sh_recorder.with_prefix("gh", "ssh-key") == []


def test_privileged_refuses_a_token_owned_by_another_account(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A bot-owned token would upload the key to the bot account; refuse first."""
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    _answer_privileged(sh_recorder, "jacobbrugh-bot")

    with pytest.raises(BootstrapError, match="belongs to 'jacobbrugh-bot'"):
        asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED)))

    assert sh_recorder.with_prefix("gh", "ssh-key") == []
    assert sh_recorder.with_prefix("gh", "api", "/user/keys") == []


def test_privileged_refuses_the_committed_placeholder(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    _answer_privileged(sh_recorder, "jacobbrugh", token="unset")

    with pytest.raises(BootstrapError, match="placeholder"):
        asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED)))

    assert sh_recorder.with_prefix("gh") == []


def test_sandbox_runs_no_gh_and_never_reads_the_privileged_file(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ssh_dir = tmp_path / "ssh"
    monkeypatch.setattr(ssh, "SSH_KEY", ssh_dir / "id_ed25519")
    monkeypatch.setattr(ssh, "SSH_CONFIG", ssh_dir / "config")
    _stage_flake_source(monkeypatch, tmp_path)

    asyncio.run(ssh.run(_ctx(tmp_path, Tier.SANDBOX)))

    argvs = sh_recorder.argvs()
    # The key is still generated locally…
    assert argvs[0][:2] == ("ssh-keygen", "-t")
    # …and that is the only command: nothing reaches GitHub, nothing decrypts
    # the privileged file.
    assert len(argvs) == 1
    assert sh_recorder.with_prefix("gh") == []
    assert sh_recorder.with_prefix("sops") == []
    assert (ssh_dir / "config").read_text().count("Host github.com") == 1


def test_forced_sandbox_overrides_a_privileged_key(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BOOTSTRAP_SANDBOX=1 lowers the tier: the e2e harness never uploads."""
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    _answer_privileged(sh_recorder, "jacobbrugh")

    asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED, force_sandbox=True)))

    assert sh_recorder.calls == []


def test_dry_run_uploads_nothing(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_ssh_dir(monkeypatch, tmp_path)
    ctx = _ctx(tmp_path, Tier.PRIVILEGED)
    ctx.dry_run = True
    ctx.github_token = None
    ctx.tier = None

    asyncio.run(ssh.run(ctx))

    assert sh_recorder.calls == []


_SSH_PROBE = ("ssh", "-T", "-o", "BatchMode=yes", "git@github.com")
_REFUSED = Outcome(
    returncode=1, stdout='{"message":"Bad credentials"}', stderr="gh: Bad credentials (HTTP 401)\n"
)
_DENIED = Outcome(returncode=255, stderr="git@github.com: Permission denied (publickey).\n")
_GREETED = Outcome(
    returncode=1,
    stderr=(
        "Hi jacobbrugh! You've successfully authenticated, "
        "but GitHub does not provide shell access.\n"
    ),
)


def _refuse_token(
    rec: ShRecorder, monkeypatch: pytest.MonkeyPatch, probes: list[Outcome]
) -> tuple[list[str], list[float]]:
    """A decryptable token GitHub answers with 401, and a scripted `ssh -T`."""
    rec.answers[("sops", "-d")] = PRIV_TOKEN + "\n"
    rec.scripted[("gh", "api", "user")] = [_REFUSED]
    rec.scripted[_SSH_PROBE] = probes
    opened: list[str] = []
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(interact, "_sleep", fake_sleep)
    return opened, sleeps


def test_a_refused_token_becomes_a_guided_key_upload(
    sh_recorder: ShRecorder,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    caplog.set_level(logging.INFO)
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    opened, sleeps = _refuse_token(sh_recorder, monkeypatch, [_DENIED, _DENIED, _DENIED, _GREETED])

    async def open_url(url: str) -> None:
        opened.append(url)

    asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED), open_url=open_url))

    messages = [record.getMessage() for record in caplog.records]
    # The human gets the key text, the page to paste it into, and one wait.
    assert "ssh-ed25519 AAAAtest rtr9-bootstrap" in messages
    assert opened == ["https://github.com/settings/ssh/new"]
    assert sum("waiting for: this host's SSH key is on the jacobbrugh" in m for m in messages) == 1
    assert any("https://github.com/settings/ssh/new" in m for m in messages)
    assert "✓ this host's SSH key is on the jacobbrugh GitHub account" in messages[-1]
    assert len(sleeps) == 2
    # The refused token is used for nothing further.
    assert sh_recorder.with_prefix("gh", "ssh-key") == []
    assert sh_recorder.with_prefix("gh", "api", "/user/keys") == []
    assert [c.argv for c in sh_recorder.with_prefix("ssh")] == [_SSH_PROBE] * 4


def test_a_refused_token_with_the_key_already_on_the_account_does_not_prompt(
    sh_recorder: ShRecorder,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    caplog.set_level(logging.INFO)
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    opened, sleeps = _refuse_token(sh_recorder, monkeypatch, [_GREETED])

    async def open_url(url: str) -> None:
        opened.append(url)

    asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED), open_url=open_url))

    messages = [record.getMessage() for record in caplog.records]
    assert opened == []
    assert sleeps == []
    assert not any("waiting for:" in m for m in messages)
    assert "✓ this host's SSH key is on the jacobbrugh GitHub account" in messages[-1]


def test_a_refused_token_without_an_opener_fails_the_phase(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A platform that passes no opener has nobody at it to answer a prompt."""
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    _, sleeps = _refuse_token(sh_recorder, monkeypatch, [_DENIED])

    with pytest.raises(GitHubTokenRefused):
        asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED)))

    assert sleeps == []
    assert sh_recorder.with_prefix("ssh", "-T") == []


def test_another_account_greeting_is_not_the_privileged_one(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    other = Outcome(returncode=1, stderr="Hi jacobbrugh-bot! You've successfully authenticated\n")
    _, sleeps = _refuse_token(sh_recorder, monkeypatch, [other, other, _GREETED])

    async def open_url(_url: str) -> None:
        return None

    asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED), open_url=open_url))

    assert len(sleeps) == 1


def test_a_gh_failure_that_is_not_a_401_still_fails_the_phase(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_ssh_dir(monkeypatch, tmp_path)
    _stage_flake_source(monkeypatch, tmp_path)
    sh_recorder.answers[("sops", "-d")] = PRIV_TOKEN + "\n"
    sh_recorder.scripted[("gh", "api", "user")] = [
        Outcome(returncode=1, stderr="gh: Server Error (HTTP 502)\n")
    ]

    with pytest.raises(ShellError) as raised:
        asyncio.run(ssh.run(_ctx(tmp_path, Tier.PRIVILEGED)))

    assert not isinstance(raised.value, GitHubTokenRefused)
    assert sh_recorder.with_prefix("ssh") == []
