from __future__ import annotations

import logging
from pathlib import Path

from bootstrap.lib import brew, interact, op, secrets, sh
from bootstrap.lib.interact import CheckResult
from bootstrap.lib.runtime import Context

NAME = "secret_zero"

_log = logging.getLogger(__name__)

_APP = Path("/Applications/1Password.app")


async def _app_installed() -> CheckResult:
    return CheckResult(ok=_APP.exists(), detail=f"{_APP} does not exist")


async def run(ctx: Context) -> None:
    """Ensure the 1Password session the memory-tier secrets load needs.

    Darwin holds the bootstrap age key in memory only (see
    lib/secrets.py) — there is nothing to stage on disk and no nix-darwin
    activation here; the first nix-darwin activation happens at the
    switch phase, against the dotfiles config.

    Three states, each waited on by name; one that already holds is a
    single `✓` line.
    """
    if ctx.force_sandbox or secrets.file_tier_active():
        _log.info("file-tier age key seam active — skipping 1Password setup (sandbox/e2e harness)")
        return

    await brew.install_cask("1password", dry_run=ctx.dry_run)

    if ctx.dry_run:
        _log.info(
            "would wait for the 1Password app, then an account shared with the CLI, "
            "then the CLI's authorisation"
        )
        return

    await interact.wait_until(
        _app_installed,
        title="1Password app installed",
        instructions=(
            f"Homebrew installs {_APP}. If it is not there, run "
            "`brew install --cask 1password` in another terminal."
        ),
    )

    if not (await op.accounts_configured()).ok:
        await sh.run(["open", "-a", "1Password"], check=False, destructive=True)
    await interact.wait_until(
        op.accounts_configured,
        title="1Password account signed in and shared with the CLI",
        instructions=(
            "Sign in to 1Password, then open Settings → Developer and turn on "
            '"Integrate with 1Password CLI".'
        ),
    )

    await interact.wait_until(
        op.cli_authorised,
        title="1Password CLI authorised",
        instructions=(
            "Approve the 1Password prompt: the account password, or Touch ID "
            "with a Touch ID keyboard."
        ),
    )
