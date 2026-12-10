from __future__ import annotations

import json

from bootstrap.lib import sh
from bootstrap.lib.interact import CheckResult

# The privileged bootstrap age key (anchor `bootstrap_privileged` in both
# repos' .sops.yaml). The single 1Password item the bootstrap reads at
# runtime — real-device darwin bootstraps hold its value in memory only.
BOOTSTRAP_KEY_ITEM = "op://Personal/bw2otnlpjhm434grbcbpb6dady/credential"


def _json_or_none(text: str) -> object:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


async def accounts_configured() -> CheckResult:
    """An account is signed in to the app and the app shares it with the CLI.

    With "Integrate with 1Password CLI" off, or no account in the app,
    `op account list` exits 0 with an empty list.
    """
    result = await sh.run(
        ["op", "account", "list", "--format=json"],
        check=False,
        destructive=False,
    )
    accounts = _json_or_none(result.stdout) if result.ok() else None
    if isinstance(accounts, list) and accounts:
        return CheckResult(ok=True)
    return CheckResult(
        ok=False,
        detail=result.stderr.strip() or "`op account list` shows no account",
    )


async def cli_authorised() -> CheckResult:
    """The app has authorised this terminal: `op user get --me` answers."""
    result = await sh.run(
        ["op", "user", "get", "--me", "--format=json"],
        check=False,
        destructive=False,
    )
    user = _json_or_none(result.stdout) if result.ok() else None
    if isinstance(user, dict) and "id" in user:
        return CheckResult(ok=True)
    return CheckResult(ok=False, detail=result.stderr.strip())


async def is_signed_in() -> bool:
    return (await cli_authorised()).ok


async def read(path: str) -> str:
    result = await sh.run(["op", "read", path], destructive=False)
    return result.stdout.rstrip("\n")
