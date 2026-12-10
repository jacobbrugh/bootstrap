from __future__ import annotations

import logging
from pathlib import Path

from bootstrap.lib import sh
from bootstrap.lib.runtime import Context

NAME = "post"

_log = logging.getLogger(__name__)

# The gate runner the host's own configuration installs. The gates (the
# post-switch human actions) are declared there, beside what needs them.
_SETUP_GATES = Path("/run/current-system/sw/bin/setup-gates")


async def run(ctx: Context) -> None:
    # No secret cleanup on darwin: the bootstrap age key lives only in
    # process memory (lib/secrets.py) and dies with the run.
    if not _SETUP_GATES.exists():
        _log.info(
            "[bold green]bootstrap complete[/] — this host declares no setup gates (%s is absent)",
            _SETUP_GATES,
        )
        return

    _log.info("[bold green]switch complete[/] — handing off to `%s run`", _SETUP_GATES)
    # capture=False: the runner prompts and waits on this terminal.
    result = await sh.run(
        [str(_SETUP_GATES), "run"],
        check=False,
        capture=False,
        dry_run=ctx.dry_run,
        destructive=True,
    )
    if result.dry_run_skipped:
        return
    if result.ok():
        _log.info("[bold green]bootstrap complete[/] — every setup gate is satisfied")
        return
    # Not an error of the bootstrap: the system is switched.
    _log.warning(
        "`%s run` exited %d: the switch succeeded, but setup gates remain. "
        "Run it again to finish them.",
        _SETUP_GATES,
        result.returncode,
    )
