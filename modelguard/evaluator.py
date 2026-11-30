"""The independent evaluator: every gated number is computed here, never by the owner.

Inputs are ModelGuard's own train and holdout frames and a `predict` callable
(the owner's model). The output is the report's metrics, drift, evaluation,
and fairness sections. A value that can't be computed (AUC on a one-class
holdout, parity with one qualifying segment) is left out, so the policy
denies it as missing. Malformed model output is an error (exit 2).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, roc_auc_score

from modelguard.drift import feature_psi_top, population_stability_index
from modelguard.errors import PipelineError

MISSING_SEGMENT = "<missing>"
# Excluded segments are listed by name up to this many (largest first); the
# report is public, so a high-cardinality column never becomes a value dump.
EXCLUDED_NAMES_MAX = 20


@dataclass(frozen=True)
class ThresholdMeta:
    threshold: float | None
    selection: dict[str, str | int | float | bool] | None


def _is_real(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def read_threshold_meta(metadata: Mapping[str, Any] | None) -> ThresholdMeta:
    """The threshold and its selection criterion from model metadata, each kept only if valid."""
    metadata = metadata if isinstance(metadata, Mapping) else {}
    t = metadata.get("decision_threshold")
    threshold = float(t) if _is_real(t) and 0 < t < 1 else None

    s = metadata.get("threshold_selection")
    selection = None
    if (
        isinstance(s, Mapping)
        and isinstance(s.get("method"), str)
        and s["method"].strip()
        and all(isinstance(k, str) for k in s)
        and all(isinstance(v, str | bool) or _is_real(v) for v in s.values())
    ):
        selection = dict(s)
    return ThresholdMeta(threshold, selection)


def to_scores(raw: Any, n_rows: int) -> np.ndarray:
    """Positive-class probabilities from model output: 1-D, or the last column of N×2."""
    try:
        arr = np.asarray(raw, dtype=float)
    except (TypeError, ValueError) as e:
        raise PipelineError(f"model predictions are not numeric ({e})") from e
    if arr.ndim == 2 and arr.shape == (n_rows, 2):
        arr = arr[:, -1]
    if arr.ndim != 1 or arr.shape[0] != n_rows:
        raise PipelineError(
            "model predictions must be a 1-D array or an N×2 array of probabilities; "
            f"got shape {arr.shape} for {n_rows} rows"
        )
    if not np.isfinite(arr).all() or (arr < 0).any() or (arr > 1).any():
        raise PipelineError("model predictions must be finite probabilities in [0, 1]")
    return arr


def evaluate_model(
    predict: Callable[[pd.DataFrame], Any],
    train: pd.DataFrame,
    holdout: pd.DataFrame,
    *,
    label_column: str,
    time_column: str,
    segment_column: str,
    threshold: ThresholdMeta,
    min_segment_size: int | None,
    latency_rows: int = 200,
    warmup: int = 10,
    seed: int = 0,
) -> dict[str, Any]:
    if segment_column not in holdout.columns:
        raise PipelineError(f"holdout has no segment column {segment_column!r}")
    x_train = train.drop(columns=[label_column])
    x_holdout = holdout.drop(columns=[label_column])
    y = holdout[label_column].astype(int).to_numpy()
    scores = to_scores(predict(x_holdout), len(x_holdout))
    train_scores = to_scores(predict(x_train), len(x_train))

    metrics: dict[str, Any] = {}
    if len(np.unique(y)) == 2:
        metrics["auc"] = float(roc_auc_score(y, scores))
        metrics["pr_auc"] = float(average_precision_score(y, scores))
    metrics["latency_ms_p95"] = _latency_p95(predict, x_holdout, latency_rows, warmup, seed)

    evaluation: dict[str, Any] = {
        "holdout_rows": len(holdout),
        "holdout_positives": int(y.sum()),
        "train_rows": len(train),
        "label_column": label_column,
        "segment_column": segment_column,
    }
    t = threshold.threshold
    if t is not None:
        evaluation["decision_threshold"] = t
        flagged = scores >= t
        metrics["flag_rate"] = float(flagged.mean())
        positives = int(y.sum())
        if positives:
            metrics["recall_at_threshold"] = float((flagged & (y == 1)).sum() / positives)
        if flagged.any():
            metrics["precision_at_threshold"] = float((flagged & (y == 1)).sum() / flagged.sum())
    if threshold.selection is not None:
        evaluation["threshold_selection"] = threshold.selection

    fairness: dict[str, Any] = {}
    if min_segment_size is not None:
        segments, excluded, excluded_share, parity = _segments(holdout[segment_column], scores, t, min_segment_size)
        evaluation.update(
            min_segment_size=min_segment_size,
            excluded_segment_share=excluded_share,
            segments=segments,
            excluded_segments=excluded,
        )
        if parity is not None:
            fairness["approval_rate_parity"] = parity

    drift = {
        "psi": population_stability_index(train_scores, scores),
        "feature_psi_top": feature_psi_top(x_train, x_holdout, exclude={time_column}),
    }
    return {"metrics": metrics, "drift": drift, "evaluation": evaluation, "fairness": fairness}


def _latency_p95(predict: Callable[[pd.DataFrame], Any], x: pd.DataFrame, rows: int, warmup: int, seed: int) -> float:
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(x), size=min(rows, len(x)), replace=False)
    for i in idx[:warmup]:
        to_scores(predict(x.iloc[[i]]), 1)
    timings = []
    for i in idx:
        start = time.perf_counter()
        raw = predict(x.iloc[[i]])
        timings.append((time.perf_counter() - start) * 1000)
        to_scores(raw, 1)
    return float(np.percentile(timings, 95))


def _segments(
    column: pd.Series, scores: np.ndarray, threshold: float | None, min_size: int
) -> tuple[list[dict[str, Any]], dict[str, Any], float, float | None]:
    """Qualified segments with their approval rates; excluded segments by name and size.

    Segments below min_size are listed largest first, without an approval rate,
    up to EXCLUDED_NAMES_MAX names; any beyond that are only counted
    ("unlisted"), since the report is uploaded publicly.
    """
    labels = column.astype(object).where(column.notna(), MISSING_SEGMENT).map(str).to_numpy()
    frame = pd.DataFrame({"segment": labels, "score": scores})
    named = []
    small = []
    rates = []
    for value, group in frame.groupby("segment", sort=False):
        if len(group) < min_size:
            small.append({"value": value, "rows": len(group)})
            continue
        entry: dict[str, Any] = {"value": value, "rows": len(group)}
        if threshold is not None:
            rate = float((group["score"] < threshold).mean())
            entry["approval_rate"] = rate
            rates.append(rate)
        named.append(entry)
    named.sort(key=lambda r: (-r["rows"], r["value"]))
    small.sort(key=lambda r: (-r["rows"], r["value"]))
    excluded_rows = sum(r["rows"] for r in small)
    excluded = {
        "count": len(small),
        "rows": excluded_rows,
        "values": small[:EXCLUDED_NAMES_MAX],
        "unlisted": max(0, len(small) - EXCLUDED_NAMES_MAX),
    }
    parity = None
    if threshold is not None and len(rates) >= 2 and max(rates) > 0:
        parity = min(rates) / max(rates)
    return named, excluded, excluded_rows / len(frame), parity
