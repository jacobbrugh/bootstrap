from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from bootstrap.lib import sh
from bootstrap.lib.errors import ShellError


@dataclass
class Call:
    argv: tuple[str, ...]
    env: dict[str, str] | None
    cwd: Path | None
    input_text: str | None
    capture: bool = True
    dry_run: bool = False


@dataclass(frozen=True)
class Outcome:
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


@dataclass
class ShRecorder:
    """A `sh.run` stand-in that records every call and answers by argv prefix.

    `answers` maps an argv prefix (tuple) to the stdout the command returns;
    the longest matching prefix wins; an unmatched command returns "".

    `scripted` maps an argv prefix to the outcomes successive calls get, the
    last one repeating — for a command that fails, or that changes its answer
    while something polls it. A scripted non-zero exit raises `ShellError`
    under `check=True`, as the real `sh.run` does.
    """

    calls: list[Call] = field(default_factory=list)
    answers: dict[tuple[str, ...], str] = field(default_factory=dict)
    scripted: dict[tuple[str, ...], list[Outcome]] = field(default_factory=dict)

    @staticmethod
    def _longest(
        argv: tuple[str, ...], prefixes: Mapping[tuple[str, ...], object]
    ) -> tuple[str, ...] | None:
        best: tuple[str, ...] | None = None
        for prefix in prefixes:
            if argv[: len(prefix)] == prefix and (best is None or len(prefix) > len(best)):
                best = prefix
        return best

    def stdout_for(self, argv: tuple[str, ...]) -> str:
        best = self._longest(argv, self.answers)
        return self.answers[best] if best is not None else ""

    def outcome_for(self, argv: tuple[str, ...]) -> Outcome:
        best = self._longest(argv, self.scripted)
        if best is None:
            return Outcome(stdout=self.stdout_for(argv))
        queue = self.scripted[best]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def argvs(self) -> list[tuple[str, ...]]:
        return [c.argv for c in self.calls]

    def with_prefix(self, *prefix: str) -> list[Call]:
        return [c for c in self.calls if c.argv[: len(prefix)] == prefix]


@pytest.fixture
def sh_recorder(monkeypatch: pytest.MonkeyPatch) -> ShRecorder:
    rec = ShRecorder()

    async def fake_run(
        cmd: Sequence[str],
        *,
        check: bool = True,
        capture: bool = True,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input_text: str | None = None,
        dry_run: bool = False,
        destructive: bool = True,
    ) -> object:
        argv = tuple(cmd)
        rec.calls.append(
            Call(
                argv=argv,
                env=dict(env) if env is not None else None,
                cwd=cwd,
                input_text=input_text,
                capture=capture,
                dry_run=dry_run,
            )
        )
        outcome = rec.outcome_for(argv)
        if check and outcome.returncode != 0:
            raise ShellError(list(argv), outcome.returncode, outcome.stderr)
        return SimpleNamespace(
            cmd=argv,
            returncode=outcome.returncode,
            stdout=outcome.stdout,
            stderr=outcome.stderr,
            duration_s=0.0,
            dry_run_skipped=False,
            ok=lambda: outcome.returncode == 0,
        )

    monkeypatch.setattr(sh, "run", fake_run)
    return rec


AnswerSetter = Callable[[tuple[str, ...], str], None]
