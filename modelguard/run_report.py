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


class Drift(BaseModel):
    model_config = _LENIENT_PRESENCE

    psi: float | None = Field(default=None, ge=0)


class ReportData(BaseModel):
    model_config = _LENIENT_PRESENCE

    dataset_hash: str | None = Field(default=None, pattern=SHA256)


class RunReport(BaseModel):
    model_config = _LENIENT_PRESENCE

    model: ReportModel | None = None
    metrics: Metrics | None = None
    drift: Drift | None = None
    data: ReportData | None = None
    fairness: dict[str, FairnessValue] | None = None

    def to_opa_input(self) -> dict[str, Any]:
        # exclude_none turns an explicit null into "absent", so Rego sees one shape.
        return self.model_dump(mode="json", exclude_none=True)


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"non-finite number {token} is not allowed")


def load_report(path: Path) -> RunReport:
    path = Path(path)
    try:
        text = path.read_text()
    except OSError as e:
        raise InputError(f"{path}: cannot read report ({e.strerror or e})") from e
    try:
        # parse_constant sees NaN/Infinity/-Infinity anywhere, including extra
        # keys that pydantic would not validate.
        data = json.loads(text, parse_constant=_reject_non_finite)
    except ValueError as e:  # JSONDecodeError is a ValueError subclass
        raise InputError(f"{path}: invalid report JSON\n  {e}") from e
    if not isinstance(data, dict):
        raise InputError(f"{path}: report must be a JSON object, got {type(data).__name__}")
    try:
        return RunReport.model_validate(data)
    except ValidationError as e:
        raise InputError(describe_validation_error(path, "report", e)) from e
