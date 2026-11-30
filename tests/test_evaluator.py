"""The independent evaluator, on small hand-checked frames and a fake model."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from conftest import POLICIES
from modelguard.drift import feature_psi_top, population_stability_index
from modelguard.errors import PipelineError
from modelguard.evaluator import (
    EXCLUDED_NAMES_MAX,
    ThresholdMeta,
    _segments,
    evaluate_model,
    read_threshold_meta,
    to_scores,
)
from modelguard.risk_config import read_min_segment_size

# Holdout: 4 positives. At threshold 0.5 rows 0,1,2,4 are flagged: TP=3, FN=1, FP=1.
HOLDOUT = pd.DataFrame({
    "t": range(11, 21),
    "s": [0.9, 0.8, 0.6, 0.2, 0.7, 0.1, 0.1, 0.1, 0.1, 0.1],
    "seg": ["a"] * 5 + ["b"] * 4 + [None],
    "y": [1, 1, 1, 1, 0, 0, 0, 0, 0, 0],
})
TRAIN = HOLDOUT.assign(t=range(1, 11))
SELECTION = {"method": "fixed"}


def score_column(X: pd.DataFrame) -> np.ndarray:
    assert "y" not in X.columns  # the model never sees the label
    return X["s"].to_numpy()


def _evaluate(threshold=ThresholdMeta(0.5, SELECTION), min_segment_size=3, holdout=HOLDOUT, predict=score_column, **kw):
    return evaluate_model(
        predict, TRAIN, holdout, label_column="y", time_column="t", segment_column="seg",
        threshold=threshold, min_segment_size=min_segment_size, latency_rows=5, warmup=2, **kw,
    )


# --- threshold metrics --------------------------------------------------------


def test_threshold_metrics():
    out = _evaluate()
    assert out["metrics"]["recall_at_threshold"] == 0.75
    assert out["metrics"]["precision_at_threshold"] == 0.75
    assert out["metrics"]["flag_rate"] == 0.4
    assert out["evaluation"]["decision_threshold"] == 0.5
    assert out["evaluation"]["threshold_selection"] == SELECTION


def test_no_threshold_omits_threshold_metrics():
    out = _evaluate(threshold=ThresholdMeta(None, None))
    for key in ("recall_at_threshold", "precision_at_threshold", "flag_rate"):
        assert key not in out["metrics"]
    assert out["fairness"] == {}
    assert "decision_threshold" not in out["evaluation"]
    assert "threshold_selection" not in out["evaluation"]
    assert out["evaluation"]["excluded_segment_share"] == pytest.approx(0.1)  # sizes don't need a threshold


def test_counts_and_columns_always_reported():
    ev = _evaluate()["evaluation"]
    assert (ev["holdout_rows"], ev["holdout_positives"], ev["train_rows"]) == (10, 4, 10)
    assert (ev["label_column"], ev["segment_column"]) == ("y", "seg")


# --- ranking metrics ------------------------------------------------------------


def test_auc_on_holdout():
    # Positives .9,.8,.6,.2 vs negatives .7,.1x5: .6 and .2 each lose only to .7, so 22 of 24.
    assert _evaluate()["metrics"]["auc"] == pytest.approx(22 / 24)


def test_single_class_holdout_omits_auc():
    out = _evaluate(holdout=HOLDOUT.assign(y=0))
    assert "auc" not in out["metrics"] and "pr_auc" not in out["metrics"]
    assert "recall_at_threshold" not in out["metrics"]
    assert out["evaluation"]["holdout_positives"] == 0


# --- fairness -------------------------------------------------------------------


def test_parity_and_excluded_share():
    out = _evaluate()
    assert out["fairness"]["approval_rate_parity"] == pytest.approx(0.2)  # a: 1/5 approved, b: 4/4
    assert out["evaluation"]["excluded_segment_share"] == pytest.approx(0.1)  # "<missing>": 1 row
    assert out["evaluation"]["min_segment_size"] == 3
    segments = {s["value"]: s for s in out["evaluation"]["segments"]}
    assert set(segments) == {"a", "b"}
    assert segments["a"] == {"value": "a", "rows": 5, "approval_rate": 0.2}
    # Small segments are listed by name and size, without an approval rate.
    assert out["evaluation"]["excluded_segments"] == {
        "count": 1, "rows": 1, "values": [{"value": "<missing>", "rows": 1}], "unlisted": 0,
    }


def test_parity_missing_when_all_flagged():
    out = _evaluate(threshold=ThresholdMeta(0.05, SELECTION))
    assert "approval_rate_parity" not in out["fairness"]


def test_parity_missing_with_one_qualified_segment():
    out = _evaluate(min_segment_size=5)
    assert "approval_rate_parity" not in out["fairness"]
    assert out["evaluation"]["excluded_segment_share"] == pytest.approx(0.5)
    # Listed largest first, then by name.
    assert out["evaluation"]["excluded_segments"]["values"] == [
        {"value": "b", "rows": 4}, {"value": "<missing>", "rows": 1},
    ]


def test_excluded_segment_names_are_capped():
    # The report is public: a high-cardinality segment column must not turn
    # into a list of every raw value.
    column = pd.Series([f"v{i:02d}" for i in range(25)] + ["big"] * 30)
    _, excluded, share, _ = _segments(column, np.full(len(column), 0.1), 0.5, 10)
    assert excluded["count"] == 25 and excluded["rows"] == 25
    assert len(excluded["values"]) == EXCLUDED_NAMES_MAX == 20
    assert excluded["values"][0] == {"value": "v00", "rows": 1}
    assert excluded["unlisted"] == 5
    assert share == pytest.approx(25 / 55)


def test_no_segment_size_omits_segments():
    out = _evaluate(min_segment_size=None)
    for key in ("min_segment_size", "excluded_segment_share", "segments"):
        assert key not in out["evaluation"]
    assert out["fairness"] == {}


def test_missing_segment_column_raises():
    with pytest.raises(PipelineError, match="seg"):
        _evaluate(holdout=HOLDOUT.drop(columns=["seg"]))


# --- scores and latency ---------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "ok"),
    [
        (np.array([0.1, 0.9]), True),
        (np.array([[0.9, 0.1], [0.2, 0.8]]), True),
        (np.zeros((2, 3)), False),
        (np.zeros((2, 1)), False),
        (np.array([0.1, 0.2, 0.3]), False),
        (np.array([0.1, math.nan]), False),
        (np.array([0.1, 1.2]), False),
    ],
    ids=["1d", "nx2", "nx3", "nx1", "wrong-length", "nan", "above-1"],
)
def test_to_scores_shapes(raw, ok):
    if ok:
        assert to_scores(raw, 2).shape == (2,)
    else:
        with pytest.raises(PipelineError):
            to_scores(raw, 2)


def test_to_scores_takes_last_column():
    assert list(to_scores(np.array([[0.9, 0.1], [0.2, 0.8]]), 2)) == [0.1, 0.8]


def test_wrong_prediction_shape_names_contract():
    with pytest.raises(PipelineError, match="N×2"):
        _evaluate(predict=lambda X: np.zeros((len(X), 3)))


def test_latency_uses_single_rows():
    sizes: list[int] = []

    def recording(X):
        sizes.append(len(X))
        return score_column(X)

    out = _evaluate(predict=recording)
    assert sizes.count(1) >= 5 + 2
    assert out["metrics"]["latency_ms_p95"] > 0


# --- drift ----------------------------------------------------------------------


def test_psi_matches_sentrynet_reference():
    # Reference value from SentryNet's own population_stability_index, same inputs.
    rng = np.random.default_rng(0)
    a, b = rng.normal(0, 1, 5000), rng.normal(0.3, 1, 5000)
    assert population_stability_index(a, b) == pytest.approx(0.10751054001458613, rel=1e-12)
    assert population_stability_index(np.arange(1000.0), np.arange(1000.0)) == 0.0


def test_score_psi_reported():
    assert _evaluate()["drift"]["psi"] == pytest.approx(0.0)  # same scores on both sides


def test_feature_psi_top_excludes_label_time_and_text():
    rng = np.random.default_rng(1)
    train = pd.DataFrame({"x": rng.normal(0, 1, 2000), "z": rng.normal(0, 1, 2000),
                          "t": range(2000), "y": [0, 1] * 1000, "seg": ["a"] * 2000})
    holdout = pd.DataFrame({"x": rng.normal(1, 1, 2000), "z": rng.normal(0, 1, 2000),
                            "t": range(2000, 4000), "y": [0, 1] * 1000, "seg": ["a"] * 2000})
    top = feature_psi_top(train, holdout, exclude={"t", "y"})
    assert [f["feature"] for f in top] == ["x", "z"]
    assert top[0]["psi"] > 0.25 > top[1]["psi"]


# --- metadata and risk config readers -------------------------------------------


@pytest.mark.parametrize(
    ("metadata", "threshold", "selection"),
    [
        ({"decision_threshold": 0.34, "threshold_selection": {"method": "min_expected_cost", "cost_fp": 5.0}},
         0.34, {"method": "min_expected_cost", "cost_fp": 5.0}),
        (None, None, None),
        ({"decision_threshold": True}, None, None),
        ({"decision_threshold": 1.0}, None, None),
        ({"decision_threshold": 0}, None, None),
        ({"decision_threshold": math.nan}, None, None),
        ({"decision_threshold": "0.3"}, None, None),
        ({"decision_threshold": 0.3, "threshold_selection": {"cost_fp": 5.0}}, 0.3, None),
        ({"threshold_selection": {"method": "  "}}, None, None),
        ({"threshold_selection": {"method": "x", "w": {"fp": 1}}}, None, None),
        ({"threshold_selection": {"method": "x", "w": math.inf}}, None, None),
        ({"threshold_selection": "min_expected_cost"}, None, None),
    ],
    ids=["valid", "none", "bool", "one", "zero", "nan", "string", "no-method", "blank-method",
         "nested", "inf", "selection-str"],
)
def test_read_threshold_meta(metadata, threshold, selection):
    assert read_threshold_meta(metadata) == ThresholdMeta(threshold, selection)


def _config(tmp_path, value):
    path = tmp_path / "modelguard" / "config"
    path.mkdir(parents=True)
    (path / "data.json").write_text(json.dumps({"evaluation_floors": {"min_segment_size": value}}))
    return tmp_path


def test_read_min_segment_size_from_real_config():
    assert read_min_segment_size(POLICIES) == 1000


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1000.0, 1000), (25, 25), ("1000", None), (0, None), (True, None), (1000.5, None)],
)
def test_read_min_segment_size(tmp_path, value, expected):
    assert read_min_segment_size(_config(tmp_path, value)) == expected


def test_read_min_segment_size_missing_file(tmp_path):
    assert read_min_segment_size(tmp_path) is None
