"""The ssh phase: a host key, and — for a privileged host only — its upload.

Every host gets an ed25519 key and a `Host github.com` stanza. What happens
next is decided by the tier the loaded bootstrap age key proved
(lib/secrets.py):

* sandbox — nothing. No SSH key of a sandbox host is uploaded to any GitHub
  account; register reaches dotfiles over https with the bot token instead.
* privileged — the key is uploaded to the `jacobbrugh` account, with the
  token only the privileged age key can decrypt (secrets-privileged.yaml).
  The token's owner is checked first, so a token minted under the bot or
  any other account is refused before anything is uploaded. A token GitHub
  refuses (HTTP 401: expired or revoked) turns the upload into a guided
  step: the public key is shown and the phase waits until GitHub greets
  this host as `jacobbrugh` over SSH.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from bootstrap.lib import gh, interact, secrets, sh, ssh_ops
from bootstrap.lib.errors import BootstrapError, GitHubTokenRefused, PrereqMissing
from bootstrap.lib.interact import CheckResult
from bootstrap.lib.paths import SSH_CONFIG, SSH_KEY
from bootstrap.lib.runtime import Context

NAME = "ssh"

_log = logging.getLogger(__name__)

_GITHUB_SSH_STANZA = """\
Host github.com
  StrictHostKeyChecking accept-new\
"""


_NEW_KEY_URL = "https://github.com/settings/ssh/new"

#: Opens a URL in the host's browser; the orchestrator supplies the platform's way.
OpenUrl = Callable[[str], Awaitable[None]]


async def _github_greets() -> CheckResult:
    """GitHub authenticates this host's SSH key as the privileged account.

    `ssh -T git@github.com` has no shell to give, so it exits 1 on success
    and says who it authenticated on stderr.
    """
    result = await sh.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "git@github.com"],
        check=False,
        destructive=False,
    )
    output = f"{result.stdout}\n{result.stderr}"
    return CheckResult(ok=f"Hi {gh.PRIVILEGED_LOGIN}!" in output, detail=result.stderr.strip())


async def _guided_upload(pubkey_path: Path, open_url: OpenUrl | None) -> None:
    title = f"this host's SSH key is on the {gh.PRIVILEGED_LOGIN} GitHub account"
    if not (await _github_greets()).ok:
        _log.info("this host's public key (%s):", pubkey_path)
        _log.info("%s", pubkey_path.read_text().strip())
        if open_url is not None:
            await open_url(_NEW_KEY_URL)
    await interact.wait_until(
        _github_greets,
        title=title,
        instructions=(
            f"Signed in to GitHub as {gh.PRIVILEGED_LOGIN}, add the public key above "
            f"at {_NEW_KEY_URL} as an authentication key."
        ),
    )


async def run(ctx: Context, *, open_url: OpenUrl | None = None) -> None:
    if not ctx.dry_run and ctx.github_token is None:
        raise PrereqMissing(
            "ctx.github_token",
            where="wrap in `secrets.ephemeral_secrets(ctx)`",
        )

    comment = f"{ctx.hostname}-bootstrap"
    await ssh_ops.keygen(SSH_KEY, comment, dry_run=ctx.dry_run)

    ssh_ops.merge_config_stanza(SSH_CONFIG, _GITHUB_SSH_STANZA, dry_run=ctx.dry_run)

    if ctx.dry_run:
        _log.info(
            "[dry-run] no key loaded, so the tier is unknown: a privileged host "
            "would upload %s to the %s GitHub account, a sandbox host uploads nothing",
            SSH_KEY.with_suffix(".pub"),
            gh.PRIVILEGED_LOGIN,
        )
        return

    if ctx.is_sandbox:
        _log.info("sandbox tier — no GitHub SSH key upload")
        return

    pubkey_path = SSH_KEY.with_suffix(".pub")
    today = datetime.now(tz=UTC).strftime("%Y-%m-%d")
    title = f"bootstrap:{ctx.hostname}:{today}"

    token = await secrets.privileged_github_token(ctx)
    try:
        owner = await gh.get_git_identity(token)
    except GitHubTokenRefused as exc:
        # No opener means no person at this host (a NixOS first boot): fail,
        # so the unit that runs the bootstrap retries, instead of waiting on
        # a prompt nobody sees.
        if open_url is None:
            raise
        _log.warning(
            "GitHub refused the privileged SSH-key token (expired or revoked), "
            "so the key cannot be uploaded for you: %s",
            exc.stderr.strip(),
        )
        await _guided_upload(pubkey_path, open_url)
        return
    if owner.login != gh.PRIVILEGED_LOGIN:
        raise BootstrapError(
            f"the privileged GitHub token belongs to {owner.login!r}, not "
            f"{gh.PRIVILEGED_LOGIN!r} — refusing to upload this host's SSH key "
            "anywhere but the privileged account"
        )
    if await gh.ssh_key_registered(token, pubkey_path):
        _log.info("GitHub (%s) already has this public key — skipping upload", owner.login)
    else:
        await gh.ssh_key_add(token, pubkey_path, title, dry_run=ctx.dry_run)
