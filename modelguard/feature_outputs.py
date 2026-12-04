"""Checks on the owner's feature outputs, and the labels ModelGuard attaches to them.

Each output must hold one row per event key of the raw data its command was
given, in any order. Keys are matched as text: the owner usually re-reads the
CSV with pandas, which turns a key like `TransactionID` into an integer, so
integers (and floats with no fractional part) become their decimal text.
Labels always come from ModelGuard's split, never from the owner's output.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

from modelguard.errors import PipelineError

_KEY_TYPES = "keys must be integers or text"


def key_text(values: pd.Series, *, what: str) -> pd.Series:
    """The keys as Python strings (object dtype), or a PipelineError naming `what`."""
    dtype = values.dtype
    if pd.api.types.is_bool_dtype(dtype):
        raise PipelineError(f"{what} holds booleans; {_KEY_TYPES}")
    if values.isna().any():
        raise PipelineError(f"{what} has {int(values.isna().sum())} missing values")
    if dtype == object:
        return pd.Series([_one_key(v, what) for v in values], index=values.index, dtype=object)
    if pd.api.types.is_integer_dtype(dtype):  # numpy ints and pandas' nullable Int64
        return values.astype("int64").astype(str).astype(object)
    if pd.api.types.is_float_dtype(dtype):
        arr = values.to_numpy(dtype="float64")
        if not (np.isfinite(arr).all() and (arr == np.floor(arr)).all() and (np.abs(arr) < 2**63).all()):
            raise PipelineError(f"{what} holds numbers with a fractional part; {_KEY_TYPES}")
        return pd.Series(arr.astype("int64"), index=values.index).astype(str).astype(object)
    if pd.api.types.is_string_dtype(dtype):  # pandas' string dtypes, python or pyarrow backed
        return values.astype(object)
    raise PipelineError(f"{what} has dtype {dtype}; {_KEY_TYPES}")


def _one_key(value: object, what: str) -> str:
    if isinstance(value, (bool, np.bool_)):
        raise PipelineError(f"{what} holds booleans; {_KEY_TYPES}")
    if isinstance(value, str):
        return value
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, (float, np.floating)) and math.isfinite(value) and float(value).is_integer():
        return str(int(value))
    raise PipelineError(f"{what} holds a {type(value).__name__} value; {_KEY_TYPES}")


def read_owner_output(path: Path, *, key_column: str, expected_keys: pd.Index, step: str) -> pd.DataFrame:
    """The owner's frame, columns unchanged, indexed by key text in `expected_keys` order."""
    path = Path(path)
    if not path.is_file():
        raise PipelineError(f"{step} command did not write $MODELGUARD_FEATURES_PATH")
    try:
        frame = pd.read_parquet(path)
    except Exception as e:  # any failure means the owner's file isn't a readable parquet file
        raise PipelineError(f"cannot read the {step} output as parquet ({type(e).__name__}: {e})") from e
    if key_column not in frame.columns:
        raise PipelineError(f"{step} output has no key column {key_column!r}")
    keys = pd.Index(key_text(frame[key_column], what=f"{step} output's key column {key_column!r}"))
    if keys.has_duplicates:
        raise PipelineError(
            f"{step} output has duplicate keys ({int(keys.duplicated().sum())} rows repeat a key "
            f"in column {key_column!r}); it must have one row per event"
        )
    missing = int((~expected_keys.isin(keys)).sum())
    if missing:
        raise PipelineError(
            f"{step} output is missing {missing} of the {len(expected_keys)} event keys it was given "
            "(keys are matched as text: the integer 7 matches '7', not '007')"
        )
    extra = int((~keys.isin(expected_keys)).sum())
    if extra:
        raise PipelineError(f"{step} output has {extra} keys that are not in the raw data it was given")
    frame.index = keys
    return frame.reindex(expected_keys)


def with_training_labels(
    features: pd.DataFrame, labels: pd.Series, *, label_column: str, step: str
) -> pd.DataFrame:
    """A copy of `features` with ModelGuard's labels (0/1, indexed by key text) as `label_column`.

    An owner label column may stay (SentryNet passes raw columns through), but
    only if it equals ModelGuard's labels row for row.
    """
    aligned = labels.reindex(features.index)
    if aligned.isna().any():
        raise PipelineError(f"{step}: no label for {int(aligned.isna().sum())} rows")
    out = features.copy()
    if label_column in out.columns:
        owner = out[label_column].astype(object).where(out[label_column].notna(), None)
        same = [a is not None and not isinstance(a, str) and bool(a == b) for a, b in zip(owner, aligned)]
        differ = len(same) - sum(same)
        if differ:
            raise PipelineError(
                f"{step} output's label column {label_column!r} doesn't match ModelGuard's labels "
                f"({differ} of {len(same)} rows); leave it out or pass the raw label through unchanged"
            )
    out[label_column] = aligned.astype("int64").to_numpy()
    return out


def check_transform_output(features: pd.DataFrame, *, label_column: str, segment_column: str, step: str) -> None:
    if label_column in features.columns:
        # Transform never sees labels, so a label column here would be made up.
        raise PipelineError(f"{step} output must not contain the label column {label_column!r}")
    if segment_column not in features.columns:
        raise PipelineError(f"{step} output has no fairness segment column {segment_column!r}")
