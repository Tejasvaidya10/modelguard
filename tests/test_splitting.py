"""The temporal split ModelGuard does itself, matching SentryNet's temporal_split."""

from __future__ import annotations

import pandas as pd
import pytest

from modelguard.errors import PipelineError
from modelguard.splitting import SplitCounts, split_features


def _split(tmp_path, df, fraction=0.7):
    features = tmp_path / "features.parquet"
    df.to_parquet(features)
    counts = split_features(features, label_column="y", time_column="t", train_fraction=fraction,
                            train_path=tmp_path / "train.parquet", holdout_path=tmp_path / "holdout.parquet")
    return counts, features


def test_rows_at_cutoff_go_to_train(tmp_path):
    df = pd.DataFrame({"t": range(1, 11), "y": [0, 1] * 5})
    counts, _ = _split(tmp_path, df)  # quantile(0.7) of 1..10 is 7.3
    assert counts == SplitCounts(train_rows=7, holdout_rows=3, holdout_positives=2)  # y at t=8,9,10 is 1,0,1
    holdout = pd.read_parquet(tmp_path / "holdout.parquet")
    assert list(holdout["t"]) == [8, 9, 10]


def test_ties_at_cutoff_go_to_train(tmp_path):
    df = pd.DataFrame({"t": [1, 2, 2, 2, 3], "y": [0, 1, 0, 1, 1]})
    counts, _ = _split(tmp_path, df, fraction=0.5)  # quantile(0.5) is 2
    assert (counts.train_rows, counts.holdout_rows) == (4, 1)


def test_features_file_deleted(tmp_path):
    _, features = _split(tmp_path, pd.DataFrame({"t": range(10), "y": [0, 1] * 5}))
    assert not features.exists()


def test_bool_label_accepted(tmp_path):
    df = pd.DataFrame({"t": range(10), "y": [False] * 8 + [True] * 2})
    counts, _ = _split(tmp_path, df)
    assert counts.holdout_positives == 2


@pytest.mark.parametrize(
    ("df", "match"),
    [
        (pd.DataFrame({"t": range(4), "y": [0, 1, 2, 0]}), "y"),
        (pd.DataFrame({"t": range(4), "y": [0, 1, None, 0]}), "y"),
        (pd.DataFrame({"time": range(4), "y": [0, 1, 1, 0]}), "t"),
        (pd.DataFrame({"t": [1.0, None, 3.0, 4.0], "y": [0, 1, 1, 0]}), "t"),
        (pd.DataFrame({"t": ["a", "b", "c", "d"], "y": [0, 1, 1, 0]}), "t"),
        (pd.DataFrame({"t": [5, 5, 5, 5], "y": [0, 1, 1, 0]}), "holdout"),
    ],
    ids=["label-not-binary", "label-nan", "time-missing", "time-nan", "time-not-numeric", "empty-holdout"],
)
def test_invalid_features_rejected(tmp_path, df, match):
    with pytest.raises(PipelineError, match=match):
        _split(tmp_path, df)


def test_missing_features_file_rejected(tmp_path):
    with pytest.raises(PipelineError, match="features"):
        split_features(tmp_path / "nope.parquet", label_column="y", time_column="t", train_fraction=0.7,
                       train_path=tmp_path / "a.parquet", holdout_path=tmp_path / "b.parquet")
