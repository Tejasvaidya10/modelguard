"""outcome.json: how `modelguard run` ended, for the audit job.

Facts only: the exit code, the kind of error, the registered version, the run
attempt, when the gate finished, and the model. It never holds an error
message, owner output or anything from the data.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from modelguard.errors import GateError, InputError, PipelineError

OUTCOME_KEYS = ("exit_code", "error_kind", "registered", "run_attempt", "decided_at", "model")
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utc_timestamp(when: datetime | None = None) -> str:
    return (when or datetime.now(UTC)).astimezone(UTC).strftime(TIMESTAMP_FORMAT)


def error_kind_of(exc: BaseException) -> str:
    if isinstance(exc, InputError):
        return "input"
    if isinstance(exc, GateError):
        return "gate"
    if isinstance(exc, PipelineError):
        return "pipeline"
    if isinstance(exc, SystemExit | KeyboardInterrupt):
        return "cancelled"
    return "unexpected"


def write_outcome(
    path: Path,
    *,
    exit_code: int,
    error_kind: str | None,
    registered: str | None,
    run_attempt: int | None,
    decided_at: str,
    model: dict | None,
) -> None:
    outcome = {
        "exit_code": exit_code,
        "error_kind": error_kind,
        "registered": registered,
        "run_attempt": run_attempt,
        "decided_at": decided_at,
        "model": model,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(outcome, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
