"""Checks on the owner's feature outputs: one row per event key, keys as text, labels from ModelGuard."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from modelguard.errors import PipelineError
from modelguard.feature_outputs import (
    check_transform_output,
    key_text,
    read_owner_output,
    with_training_labels,
)

# --- key_text ------------------------------------------------------------------


def test_key_text_conversions():
    assert list(key_text(pd.Series([7, 2987000]), what="k")) == ["7", "2987000"]
    assert list(key_text(pd.Series([-3], dtype="int32"), what="k")) == ["-3"]
    assert list(key_text(pd.Series([3.0, 2987000.0]), what="k")) == ["3", "2987000"]
    assert list(key_text(pd.Series([7], dtype="Int64"), what="k")) == ["7"]
    assert list(key_text(pd.Series(["007"], dtype="string[pyarrow]"), what="k")) == ["007"]
    assert list(key_text(pd.Series(["007"], dtype="string[python]"), what="k")) == ["007"]
    assert list(key_text(pd.Series(["a", "café"]), what="k")) == ["a", "café"]
    assert list(key_text(pd.Series([7, "x", np.int64(8), 9.0], dtype=object), what="k")) == ["7", "x", "8", "9"]


def test_key_text_returns_plain_strings():
    out = key_text(pd.Series([7], dtype="Int64"), what="k")
    assert out.dtype == object and type(out.iloc[0]) is str


@pytest.mark.parametrize(
    "values",
    [[3.5], [float("nan")], [True], [np.True_], [None], [b"x"], [float("inf")]],
    ids=["fraction", "nan", "bool", "numpy-bool", "none", "bytes", "inf"],
)
def test_key_text_rejects(values):
    with pytest.raises(PipelineError, match="the-key"):
        key_text(pd.Series(values, dtype=object), what="the-key")


@pytest.mark.parametrize(
    "series",
    [
        pd.Series([True, False]),
        pd.Series([1.0, 2.5]),
        pd.Series([1.0, np.nan]),
        pd.Series([1, None], dtype="Int64"),
        pd.Series(["a", None], dtype="string[pyarrow]"),
        pd.Series(pd.to_datetime(["2020-01-01"])),
    ],
    ids=["bool-dtype", "fraction-float", "nan-float", "nullable-int-na", "string-na", "datetime"],
)
def test_key_text_rejects_typed_columns(series):
    with pytest.raises(PipelineError, match="the-key"):
        key_text(series, what="the-key")


# --- read_owner_output -----------------------------------------------------------

EXPECTED = pd.Index(["1", "2", "3"])


def _write(tmp_path, frame):
    path = tmp_path / "out.parquet"
    frame.to_parquet(path, index=False)
    return path


def _read(path, expected=EXPECTED):
    return read_owner_output(path, key_column="id", expected_keys=expected, step="features-fit")


def test_shuffled_rows_come_back_in_expected_order(tmp_path):
    frame = _read(_write(tmp_path, pd.DataFrame({"id": [3, 1, 2], "f": [30.0, 10.0, 20.0]})))
    assert list(frame.index) == ["1", "2", "3"]
    assert list(frame["f"]) == [10.0, 20.0, 30.0]
    assert list(frame.columns) == ["id", "f"]  # the owner's columns, unchanged


def test_missing_output_file(tmp_path):
    with pytest.raises(PipelineError, match="features-fit.*did not write"):
        _read(tmp_path / "nope.parquet")


def test_unreadable_output_file(tmp_path):
    path = tmp_path / "out.parquet"
    path.write_text("not parquet")
    with pytest.raises(PipelineError, match="features-fit"):
        _read(path)


def test_no_key_column(tmp_path):
    with pytest.raises(PipelineError, match="'id'"):
        _read(_write(tmp_path, pd.DataFrame({"other": [1, 2, 3]})))


def test_duplicate_keys(tmp_path):
    with pytest.raises(PipelineError, match="duplicate"):
        _read(_write(tmp_path, pd.DataFrame({"id": [1, 2, 3, 3]})))


def test_missing_expected_key(tmp_path):
    with pytest.raises(PipelineError, match="missing 1 "):
        _read(_write(tmp_path, pd.DataFrame({"id": [1, 2]})))


def test_extra_key(tmp_path):
    with pytest.raises(PipelineError, match="not in the raw data"):
        _read(_write(tmp_path, pd.DataFrame({"id": [1, 2, 3, 4]})))


def test_key_text_errors_name_the_step(tmp_path):
    with pytest.raises(PipelineError, match="features-fit"):
        _read(_write(tmp_path, pd.DataFrame({"id": [1.5, 2.0, 3.0]})))


# --- with_training_labels ------------------------------------------------------

LABELS = pd.Series([0, 1, 0], index=EXPECTED, dtype="int64")


def _attach(frame):
    return with_training_labels(frame, LABELS, label_column="y", step="features-fit")


def test_labels_attached_when_absent():
    out = _attach(pd.DataFrame({"f": [1.0, 2.0, 3.0]}, index=EXPECTED))
    assert list(out["y"]) == [0, 1, 0] and out["y"].dtype == "int64"


@pytest.mark.parametrize(
    "owner",
    [[False, True, False], [0, 1, 0], [0.0, 1.0, 0.0], pd.array([0, 1, 0], dtype="Int64")],
    ids=["bool", "int", "float", "nullable-int"],
)
def test_matching_owner_labels_pass(owner):
    out = _attach(pd.DataFrame({"f": [1.0, 2.0, 3.0], "y": owner}, index=EXPECTED))
    assert list(out["y"]) == [0, 1, 0] and out["y"].dtype == "int64"
    assert list(out.columns) == ["f", "y"]


@pytest.mark.parametrize(
    "owner",
    [[0, 0, 0], ["0", "1", "0"], [0.0, np.nan, 0.0], pd.array([0, None, 0], dtype="Int64")],
    ids=["one-differs", "strings", "nan", "nullable-na"],
)
def test_mismatched_owner_labels_fail(owner):
    with pytest.raises(PipelineError, match="label column.*doesn't match"):
        _attach(pd.DataFrame({"f": [1.0, 2.0, 3.0], "y": owner}, index=EXPECTED))


def test_attach_does_not_modify_the_input():
    frame = pd.DataFrame({"f": [1.0, 2.0, 3.0]}, index=EXPECTED)
    _attach(frame)
    assert list(frame.columns) == ["f"]


# --- check_transform_output ----------------------------------------------------


def test_transform_output_with_label_rejected():
    frame = pd.DataFrame({"seg": ["a"], "y": [0]})
    with pytest.raises(PipelineError, match="must not contain the label column"):
        check_transform_output(frame, label_column="y", segment_column="seg", step="features-transform-full")


def test_transform_output_without_segment_rejected():
    frame = pd.DataFrame({"f": [1.0]})
    with pytest.raises(PipelineError, match="'seg'"):
        check_transform_output(frame, label_column="y", segment_column="seg", step="features-transform-full")


def test_transform_output_ok():
    check_transform_output(pd.DataFrame({"seg": ["a"], "f": [1.0]}), label_column="y", segment_column="seg",
                           step="features-transform-full")


def test_duplicate_column_names_rejected(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = tmp_path / "out.parquet"
    pq.write_table(pa.table([[1, 2, 3], [0.1, 0.2, 0.3], [0.4, 0.5, 0.6]], names=["id", "f", "f"]), path)
    with pytest.raises(PipelineError, match="features-fit"):  # pyarrow refuses them on read
        _read(path)
