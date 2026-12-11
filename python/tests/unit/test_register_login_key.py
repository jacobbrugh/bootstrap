"""register records a privileged Mac's login key in its registry entry, and nothing else does."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from ruamel.yaml.comments import CommentedMap

from bootstrap.lib import age_ops, gh, git_ops, registry_toml, sops_ops, sops_yaml
from bootstrap.lib.runtime import Context, Tier
from bootstrap.phases.common import register
from bootstrap.platform import Platform
from tests.unit.conftest import ShRecorder

HOST_PUB = "age1pq1hosthosthosthosthosthost"
SECRETS = Path("secrets.yaml")
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAImac9 jacob@mac9"
SOPS_TEXT = (
    "keys:\n"
    "  - &bootstrap_privileged age1pq1privprivprivprivprivpriv\n"
    "  - &bootstrap_sandbox age1pq1sandboxsandboxsandbox\n"
    f"  - &host_mac9 {HOST_PUB}\n"
    "creation_rules:\n"
    "  - path_regex: '^secrets\\.yaml$'\n"
    "    key_groups:\n"
    "      - age:\n"
    "          - *bootstrap_privileged\n"
    "          - *bootstrap_sandbox\n"
    "          - *host_mac9\n"
)


def _drive(
    monkeypatch: pytest.MonkeyPatch,
    sh_recorder: ShRecorder,
    tmp_path: Path,
    *,
    platform: Platform,
    tier: Tier,
    recorded: str | None,
    key_on_disk: str | None,
) -> Context:
    """A clone where the host is fully sealed, so only the login key can be pending."""
    repo = tmp_path / "dotfiles"
    (repo / ".git").mkdir(parents=True)
    entry = '[mac9]\nsystem = "aarch64-darwin"\n'
    if recorded is not None:
        entry += f'sshPublicKey = "{recorded}"\n'
    (repo / "host_registry.toml").write_text(entry)
    (repo / ".sops.yaml").write_text(SOPS_TEXT)
    (repo / SECRETS).write_text("sops: {}\n")

    age_key = tmp_path / "keys.txt"
    age_key.write_text("AGE-SECRET-KEY-1HOST\n")
    ssh_key = tmp_path / "ssh" / "id_ed25519"
    ssh_key.parent.mkdir()
    if key_on_disk is not None:
        ssh_key.with_suffix(".pub").write_text(key_on_disk + "\n")

    ctx = Context(platform=platform, hostname="mac9", canonical_repo=repo)
    ctx.tier = tier
    ctx.github_token = "ghp_token"

    monkeypatch.setattr(register, "DOTFILES_GIT_REMOTE_OVERRIDE", "file:///x")
    monkeypatch.setattr(register, "SOPS_AGE_KEY_FILE", age_key)
    monkeypatch.setattr(register, "SSH_KEY", ssh_key)

    async def noop(*_a: object, **_k: object) -> None:
        return None

    @contextlib.asynccontextmanager
    async def fake_edit(*_a: object, **_k: object) -> AsyncIterator[None]:
        yield

    async def identity(_ctx: Context) -> gh.GitIdentity:
        return gh.GitIdentity(login="jacobbrugh", name="Jacob", email="j@x")

    async def generate(path: Path, *, dry_run: bool = False) -> str:
        return HOST_PUB

    async def decrypts(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(git_ops, "clone_or_pull", noop)
    monkeypatch.setattr(git_ops, "transactional_edit", fake_edit)
    monkeypatch.setattr(register, "_ensure_symlink", noop)
    monkeypatch.setattr(register, "_commit_identity", identity)
    monkeypatch.setattr(age_ops, "generate_keypair", generate)
    monkeypatch.setattr(sops_ops, "verify_decrypt", decrypts)
    sh_recorder.answers[("git", "-C", str(repo), "ls-files", "-z")] = f"{SECRETS.as_posix()}\0"
    sh_recorder.answers[("age-keygen", "-y", str(age_key))] = HOST_PUB
    return ctx


def _commits(sh_recorder: ShRecorder, repo: Path) -> list[tuple[str, ...]]:
    return [c.argv for c in sh_recorder.with_prefix("git", "-C", str(repo), "commit")]


def _added(sh_recorder: ShRecorder, repo: Path) -> list[tuple[str, ...]]:
    return [c.argv for c in sh_recorder.with_prefix("git", "-C", str(repo), "add")]


def _recorded(ctx: Context) -> str | None:
    doc = registry_toml.load(ctx.canonical_repo / "host_registry.toml")
    return registry_toml.get_ssh_public_key(doc, "mac9")


def test_privileged_mac_records_its_key_in_the_same_commit(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ctx = _drive(
        monkeypatch,
        sh_recorder,
        tmp_path,
        platform=Platform.DARWIN,
        tier=Tier.PRIVILEGED,
        recorded=None,
        key_on_disk=KEY,
    )
    asyncio.run(register.run(ctx))
    assert _recorded(ctx) == KEY
    commits = _commits(sh_recorder, ctx.canonical_repo)
    assert len(commits) == 1
    assert "- login key: recorded" in commits[0][-1]
    assert _added(sh_recorder, ctx.canonical_repo) == [
        ("git", "-C", str(ctx.canonical_repo), "add", "--", "host_registry.toml")
    ]


def test_a_changed_key_is_rewritten(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ctx = _drive(
        monkeypatch,
        sh_recorder,
        tmp_path,
        platform=Platform.DARWIN,
        tier=Tier.PRIVILEGED,
        recorded="ssh-ed25519 AAAAold jacob@mac9",
        key_on_disk=KEY,
    )
    assert asyncio.run(register.is_registered(ctx, _sops_doc(ctx), [])) is False
    asyncio.run(register.run(ctx))
    assert _recorded(ctx) == KEY


def test_a_recorded_key_is_registered_and_commits_nothing(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ctx = _drive(
        monkeypatch,
        sh_recorder,
        tmp_path,
        platform=Platform.DARWIN,
        tier=Tier.PRIVILEGED,
        recorded=KEY,
        key_on_disk=KEY,
    )
    assert asyncio.run(register.is_registered(ctx, _sops_doc(ctx), [])) is True
    asyncio.run(register.run(ctx))
    assert _commits(sh_recorder, ctx.canonical_repo) == []


@pytest.mark.parametrize(
    ("platform", "tier"),
    [(Platform.NIXOS, Tier.PRIVILEGED), (Platform.DARWIN, Tier.SANDBOX)],
)
def test_servers_and_sandbox_runs_record_nothing(
    sh_recorder: ShRecorder,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: Platform,
    tier: Tier,
) -> None:
    ctx = _drive(
        monkeypatch,
        sh_recorder,
        tmp_path,
        platform=platform,
        tier=tier,
        recorded=None,
        key_on_disk=KEY,
    )
    asyncio.run(register.run(ctx))
    assert _recorded(ctx) is None
    assert _commits(sh_recorder, ctx.canonical_repo) == []


def test_no_key_file_means_nothing_to_record(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ctx = _drive(
        monkeypatch,
        sh_recorder,
        tmp_path,
        platform=Platform.DARWIN,
        tier=Tier.PRIVILEGED,
        recorded=None,
        key_on_disk=None,
    )
    asyncio.run(register.run(ctx))
    assert _recorded(ctx) is None


def test_dry_run_writes_nothing(
    sh_recorder: ShRecorder, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ctx = _drive(
        monkeypatch,
        sh_recorder,
        tmp_path,
        platform=Platform.DARWIN,
        tier=Tier.PRIVILEGED,
        recorded=None,
        key_on_disk=KEY,
    )
    ctx.dry_run = True
    asyncio.run(register.run(ctx))
    assert _recorded(ctx) is None


def _sops_doc(ctx: Context) -> CommentedMap:
    return sops_yaml.load(ctx.canonical_repo / ".sops.yaml")
