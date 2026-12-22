"""The metrics report a training run produces (hand-written fixtures in Phase 1).

Strict about types, lenient about presence: a value that is present must be
well-formed (otherwise exit 2), but a missing value is passed through so the
policy can deny it with a clear reason (exit 1).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from modelguard.errors import InputError, describe_validation_error

_LENIENT_PRESENCE = ConfigDict(strict=True, allow_inf_nan=False, extra="allow")

SHA256 = r"^sha256:[0-9a-f]{64}$"
FairnessValue = Annotated[float, Field(ge=0, le=1)]


class ReportModel(BaseModel):
    model_config = _LENIENT_PRESENCE

    name: str | None = None
    version: str | None = None


class Metrics(BaseModel):
    model_config = _LENIENT_PRESENCE

    auc: float | None = Field(default=None, ge=0, le=1)
    latency_ms_p95: float | None = Field(default=None, ge=0)
    recall_at_threshold: float | None = Field(default=None, ge=0, le=1)
    flag_rate: float | None = Field(default=None, ge=0, le=1)


class Drift(BaseModel):
    model_config = _LENIENT_PRESENCE

    psi: float | None = Field(default=None, ge=0)


class ReportData(BaseModel):
    model_config = _LENIENT_PRESENCE

    dataset_hash: str | None = Field(default=None, pattern=SHA256)


Count = Annotated[int, Field(ge=0)]


class JoinedTableCounts(BaseModel):
    model_config = _LENIENT_PRESENCE

    file: str | None = None
    train_rows: Count | None = None
    holdout_rows: Count | None = None
    dropped_rows: Count | None = None  # keyed to no event at all


class RawSplit(BaseModel):
    """How ModelGuard split the raw data by time before any feature code ran."""

    model_config = _LENIENT_PRESENCE

    event_table: str | None = None
    skipped_blank_lines: dict[str, Count] | None = None
    cutoff: float | None = None
    train_events: Count | None = None
    holdout_events: Count | None = None
    joined_tables: list[JoinedTableCounts] | None = None


class FirstChange(BaseModel):
    model_config = _LENIENT_PRESENCE

    key: str | None = None
    column: str | None = None


class PastOnlyCheck(BaseModel):
    """Did early holdout rows' features change when later rows were added? Rego judges the values."""

    model_config = _LENIENT_PRESENCE

    cut_fraction: float | None = None  # the range is policy's to check
    cut_time: float | None = None
    rows_before_cut: Count | None = None
    rows_after_cut: Count | None = None
    passed: bool | None = None
    changed_rows: Count | None = None
    changed_columns: list[str] | None = None
    first_change: FirstChange | None = None


class ReportEvaluation(BaseModel):
    """How the evaluation was done: the threshold, its origin, the holdout, segments, and the split."""

    model_config = _LENIENT_PRESENCE

    decision_threshold: float | None = Field(default=None, ge=0, le=1)
    threshold_selection: dict[str, str | int | float | bool] | None = None
    holdout_rows: int | None = Field(default=None, ge=0)
    holdout_positives: int | None = Field(default=None, ge=0)
    train_rows: int | None = Field(default=None, ge=0)
    label_column: str | None = None
    segment_column: str | None = None
    min_segment_size: int | None = Field(default=None, ge=1)
    excluded_segment_share: float | None = Field(default=None, ge=0, le=1)
    raw_split: RawSplit | None = None
    past_only_check: PastOnlyCheck | None = None


class RunReport(BaseModel):
    model_config = _LENIENT_PRESENCE

    model: ReportModel | None = None
    metrics: Metrics | None = None
    drift: Drift | None = None
    data: ReportData | None = None
    evaluation: ReportEvaluation | None = None
    # null = "couldn't compute" = missing (policy deny), not malformed (exit 2).
    fairness: dict[str, FairnessValue | None] | None = None

    def to_opa_input(self) -> dict[str, Any]:
        # exclude_none turns an explicit null into "absent", so Rego sees one shape.
        out = self.model_dump(mode="json", exclude_none=True)
        # ...but it doesn't reach inside dict values, so drop null results here.
        if "fairness" in out:
            out["fairness"] = {k: v for k, v in out["fairness"].items() if v is not None}
        return out


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"non-finite number {token} is not allowed")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # json.loads would silently keep the last value; a reader sees the first.
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def load_report(path: Path) -> RunReport:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise InputError(f"{path}: report is not valid UTF-8 (byte {e.start}: {e.reason})") from e
    except OSError as e:
        raise InputError(f"{path}: cannot read report ({e.strerror or e})") from e
    try:
        # parse_constant sees NaN/Infinity/-Infinity anywhere, including extra
        # keys that pydantic would not validate.
        data = json.loads(text, parse_constant=_reject_non_finite, object_pairs_hook=_reject_duplicate_keys)
    except ValueError as e:  # JSONDecodeError is a ValueError subclass
        raise InputError(f"{path}: invalid report JSON\n  {e}") from e
    except RecursionError as e:
        raise InputError(f"{path}: report is nested too deeply") from e
    if not isinstance(data, dict):
        raise InputError(f"{path}: report must be a JSON object, got {type(data).__name__}")
    try:
        return RunReport.model_validate(data)
    except ValidationError as e:
        raise InputError(describe_validation_error(path, "report", e)) from e
