"""The `model.yaml` onboarding contract.

This module answers one question: is this a well-formed manifest? Whether
the model may ship is decided by the Rego policies, never here.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError, field_validator, model_validator

from modelguard.errors import InputError, describe_validation_error

_STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

SLUG = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
SEMVER = r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
SHA256 = r"^sha256:[0-9a-f]{64}$"


class FairnessCheck(StrEnum):
    APPROVAL_RATE_PARITY = "approval_rate_parity"


class ModelInfo(BaseModel):
    model_config = _STRICT

    name: str = Field(pattern=SLUG)
    version: str = Field(pattern=SEMVER)
    owner: str
    validator: str | None = None
    intended_use: str | None = None
    out_of_scope: str | None = None
    risk_tier: Literal[1, 2, 3]

    @field_validator("owner")
    @classmethod
    def _owner_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v

    @field_validator("validator", "intended_use", "out_of_scope", mode="before")
    @classmethod
    def _blank_is_absent(cls, v: Any) -> Any:
        # Whether these are required depends on tier, which is policy, so a
        # blank value is reported as "missing" by Rego rather than here.
        if isinstance(v, str) and not v.strip():
            return None
        return v


class TableRef(BaseModel):
    """One raw CSV the fetch command writes, and the column that keys its rows."""

    model_config = _STRICT

    file: str
    key: str

    @field_validator("file")
    @classmethod
    def _file_is_a_plain_relative_csv_path(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        if "\\" in v:
            raise ValueError("must use forward slashes")
        path = PurePosixPath(v)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("must be a path inside the raw directory (relative, no '..')")
        # The unlisted-file check compares exact paths, so only the canonical spelling is accepted.
        if path.as_posix() != v:
            raise ValueError("must be a plain path (no '.' parts, empty parts or trailing slash)")
        if not v.endswith(".csv"):
            raise ValueError("must name a .csv file")
        return v

    @field_validator("key")
    @classmethod
    def _key_not_blank(cls, v: str) -> str:
        return _not_blank(v)


class DataInfo(BaseModel):
    model_config = _STRICT

    training_dataset: str
    dataset_hash: str = Field(pattern=SHA256)
    contains_pii: bool
    # The one time-stamped table: ModelGuard splits it by time, and joined tables follow by key.
    event_table: TableRef
    joined_tables: list[TableRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def _each_file_listed_once(self) -> DataInfo:
        files = [self.event_table.file, *(t.file for t in self.joined_tables)]
        repeated = sorted({f for f in files if files.count(f) > 1})
        if repeated:
            raise ValueError(f"raw file listed more than once (event_table, joined_tables): {', '.join(repeated)}")
        return self


class Requirements(BaseModel):
    model_config = _STRICT

    min_auc: float = Field(ge=0, le=1)
    max_psi: float = Field(ge=0)
    max_latency_ms_p95: float = Field(gt=0)
    # Recall at the model's own decision threshold; may be stricter than the tier floor.
    min_recall: float = Field(ge=0, le=1)
    # Items are lax only so YAML strings convert to the enum; unknown names still fail.
    fairness_checks: list[Annotated[FairnessCheck, Strict(False)]] = Field(default_factory=list)


def _not_blank(v: str) -> str:
    if not v.strip():
        raise ValueError("must not be blank")
    return v


class FeatureCommands(BaseModel):
    """Fit sees the training period and writes fitted state; transform builds holdout features from it."""

    model_config = _STRICT

    fit: str
    transform: str

    _commands_not_blank = field_validator("fit", "transform")(_not_blank)


class Training(BaseModel):
    """Owner commands, run with `sh -c` from the manifest's directory, in order."""

    model_config = _STRICT

    fetch: str
    features: FeatureCommands
    train: str

    _commands_not_blank = field_validator("fetch", "train")(_not_blank)

    @field_validator("features", mode="before")
    @classmethod
    def _features_is_fit_and_transform(cls, v: Any) -> Any:
        if isinstance(v, str):
            raise ValueError(
                "since ModelGuard 0.3 this takes two commands, {fit: ..., transform: ...}: "
                "fit builds features and fitted state from the training rows, transform builds "
                "holdout features from that state (see the README)"
            )
        return v


class Split(BaseModel):
    model_config = _STRICT

    method: Literal["temporal"]
    time_column: str
    train_fraction: float = Field(gt=0, lt=1)

    _time_column_not_blank = field_validator("time_column")(_not_blank)


class Evaluation(BaseModel):
    """How ModelGuard evaluates the model. The segment size floor is risk-owned, not here."""

    model_config = _STRICT

    label_column: str
    split: Split
    fairness_segment_column: str

    _columns_not_blank = field_validator("label_column", "fairness_segment_column")(_not_blank)


class Monitoring(BaseModel):
    model_config = _STRICT

    drift_metric: Literal["psi", "ks"]
    alert_threshold: float = Field(gt=0)
    rollback_on_alert: bool


class Manifest(BaseModel):
    model_config = _STRICT

    model: ModelInfo
    data: DataInfo
    requirements: Requirements
    monitoring: Monitoring
    training: Training
    evaluation: Evaluation

    def to_opa_input(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of keeping the last."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
            except TypeError:  # unhashable key: let SafeLoader report it
                continue
            if duplicate:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_manifest(path: Path) -> Manifest:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise InputError(f"{path}: manifest is not valid UTF-8 (byte {e.start}: {e.reason})") from e
    except OSError as e:
        raise InputError(f"{path}: cannot read manifest ({e.strerror or e})") from e
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as e:
        raise InputError(f"{path}: invalid YAML\n  {e}") from e
    except RecursionError as e:
        raise InputError(f"{path}: manifest is nested too deeply") from e
    if not isinstance(data, dict):
        raise InputError(f"{path}: manifest must be a YAML mapping, got {type(data).__name__}")
    try:
        return Manifest.model_validate(data)
    except ValidationError as e:
        raise InputError(describe_validation_error(path, "manifest", e)) from e
