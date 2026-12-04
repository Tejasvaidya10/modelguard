"""outcome.json: what the gate job tells the audit job. Facts only, never a message."""

from __future__ import annotations

import json
import re

import pytest

from modelguard.errors import GateError, InputError, ModelGuardError, PipelineError
from modelguard.outcome import OUTCOME_KEYS, error_kind_of, utc_timestamp, write_outcome


@pytest.mark.parametrize(("exc", "kind"), [
    (InputError("bad manifest"), "input"),
    (GateError("opa failed"), "gate"),
    (PipelineError("fetch failed"), "pipeline"),
    (SystemExit(143), "cancelled"),
    (KeyboardInterrupt(), "cancelled"),
    (ModelGuardError("base"), "unexpected"),
    (RuntimeError("boom"), "unexpected"),
])
def test_error_kind_of(exc, kind):
    assert error_kind_of(exc) == kind


def test_write_outcome_has_exactly_the_keys(tmp_path):
    path = tmp_path / "nested" / "outcome.json"
    write_outcome(path, exit_code=2, error_kind="pipeline", registered=None, run_attempt=3,
                  decided_at=utc_timestamp(), model={"name": "m", "version": "1", "risk_tier": 1})
    data = json.loads(path.read_text())
    assert set(data) == set(OUTCOME_KEYS) == {
        "exit_code", "error_kind", "registered", "run_attempt", "decided_at", "model",
    }
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", data["decided_at"])
    assert (data["exit_code"], data["error_kind"], data["registered"], data["run_attempt"]) == (2, "pipeline", None, 3)
    assert data["model"] == {"name": "m", "version": "1", "risk_tier": 1}


def test_utc_timestamp_format():
    from datetime import UTC, datetime

    assert utc_timestamp(datetime(2026, 12, 4, 9, 5, 7, 999, tzinfo=UTC)) == "2026-12-04T09:05:07Z"
