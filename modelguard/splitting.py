"""The temporal split ModelGuard does itself, so the owner never chooses the holdout.

Same semantics as SentryNet's `temporal_split`: rows at or before the
`train_fraction` quantile of the time column go to train, later rows to the
holdout. Ties at the cutoff go to train.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from modelguard.errors import PipelineError


@dataclass(frozen=True)
class SplitCounts:
    train_rows: int
    holdout_rows: int
    holdout_positives: int


def split_features(
    features_path: Path,
    *,
    label_column: str,
    time_column: str,
    train_fraction: float,
    train_path: Path,
    holdout_path: Path,
) -> SplitCounts:
    try:
        df = pd.read_parquet(features_path)
    except (OSError, ValueError) as e:
        raise PipelineError(f"cannot read features file {features_path} ({e})") from e

    for column in (label_column, time_column):
        if column not in df.columns:
            raise PipelineError(f"features have no column {column!r}")
    labels = df[label_column]
    if labels.isna().any() or not labels.isin([0, 1]).all():
        raise PipelineError(f"label column {label_column!r} must contain only 0/1 (or booleans), with no missing values")
    times = df[time_column]
    if pd.api.types.is_bool_dtype(times) or not pd.api.types.is_numeric_dtype(times) or times.isna().any():
        raise PipelineError(f"time column {time_column!r} must be numeric with no missing values")

    cutoff = times.quantile(train_fraction)
    train = df[times <= cutoff]
    holdout = df[times > cutoff]
    for name, part in (("train", train), ("holdout", holdout)):
        if part.empty:
            raise PipelineError(f"the {name} split is empty (time column {time_column!r}, train_fraction {train_fraction})")

    train.to_parquet(train_path, index=False)
    holdout.to_parquet(holdout_path, index=False)
    # The full features file contains the holdout rows; don't leave it next to
    # the owner's train file.
    features_path.unlink()
    return SplitCounts(
        train_rows=len(train),
        holdout_rows=len(holdout),
        holdout_positives=int(holdout[label_column].astype(int).sum()),
    )
