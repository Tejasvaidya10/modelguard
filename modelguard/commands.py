"""Run the model owner's commands: right cwd and env, a hard timeout, quiet logs.

Owner output goes to log files in the workdir, never to the console, so
nothing the owner's code prints (such as data rows) reaches CI logs through
ModelGuard. On failure only the last lines of stderr are shown.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from modelguard.errors import PipelineError

TAIL_LINES = 20


@dataclass(frozen=True)
class Timeouts:
    """Per-step limits in seconds. Generous enough for SentryNet's graph features."""

    fetch_s: float = 1200
    fit_s: float = 3600
    transform_s: float = 1800  # per run; transform runs twice
    train_s: float = 2700


def run_owner_command(
    step: str,
    command: str,
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    log_dir: Path,
) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    stdout_log = log_dir / f"{step}.stdout.log"
    stderr_log = log_dir / f"{step}.stderr.log"
    print(f"modelguard: {step}: running `{command}`", file=sys.stderr, flush=True)
    started = time.monotonic()
    with stdout_log.open("wb") as out, stderr_log.open("wb") as err:
        try:
            # A new session makes the command its own process group, so a
            # timeout can kill everything it started, not just `sh`.
            proc = subprocess.Popen(
                ["sh", "-c", command], cwd=cwd, env=dict(env),
                stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True,
            )
        except OSError as e:
            raise PipelineError(f"{step} command could not start: {command} ({e})") from e
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            raise PipelineError(
                f"{step} command timed out after {timeout_s:g}s: {command}\n{_tail(stderr_log)}"
            ) from None
        except BaseException:
            # Ctrl-C or SIGTERM (raised as SystemExit by the CLI): the command
            # is in its own session and won't see the signal, so stop it here.
            _kill_group(proc)
            raise
    if code != 0:
        raise PipelineError(f"{step} command failed (exit {code}): {command}\n{_tail(stderr_log)}")
    print(f"modelguard: {step}: done in {time.monotonic() - started:.0f}s", file=sys.stderr, flush=True)


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def _tail(path: Path) -> str:
    try:
        lines = path.read_text(errors="replace").splitlines()[-TAIL_LINES:]
    except OSError:
        return "  | (no stderr captured)"
    return "\n".join(f"  | {line}" for line in lines) or "  | (stderr was empty)"
