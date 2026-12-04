"""The past-only check: early holdout rows must come out exactly the same when later rows are added."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from modelguard.pastonly import PastOnlyResult, cells_equal, compare_outputs, not_compared


@pytest.mark.parametrize(
    ("a", "b", "equal"),
    [
        (float("nan"), float("nan"), True),
        (None, float("nan"), True),
        (pd.NA, None, True),
        (3, 3.0, True),
        (np.int64(3), 3.0, True),
        (0.1 + 0.2, 0.3, False),
        (1.0, np.nextafter(1.0, 2.0), False),  # one ulp: no tolerance, ever
        (2**53 + 1, float(2**53), False),  # exact even where float64 can't hold the int
        ("a", "a", True),
        ("3", 3, False),
        (1.0, float("nan"), False),
        (None, "a", False),
        ([1, 2], [1, 2], True),
        ([1, 2], [1, 2, 3], False),
        (np.array([1.0, np.nan]), np.array([1.0, np.nan]), True),
        (np.array([1.0, 2.0]), np.array([1.0, 2.5]), False),
        (np.float32(0.5), 0.5, True),
    ],
)
def test_cells_equal(a, b, equal):
    assert cells_equal(a, b) is equal


KEYS = ["k1", "k2", "k3"]
TIMES = pd.Series([1.0, 2.0, 3.0], index=KEYS)


def _compare(early, full, times=TIMES):
    return compare_outputs(early, full, times=times, cut_fraction=0.5, cut_time=3.0, rows_after_cut=2)


def _frames(early_cols, full_cols, full_extra=None):
    early = pd.DataFrame(early_cols, index=KEYS)
    full = pd.DataFrame(full_cols, index=[*KEYS, "k4", "k5"])
    return early, full


def test_identical_outputs_pass():
    early, full = _frames({"f": [1.0, 2.0, 3.0], "s": ["a", "b", "c"]},
                          {"f": [1.0, 2.0, 3.0, 4.0, 5.0], "s": ["a", "b", "c", "d", "e"]})
    r = _compare(early, full)
    assert r.passed and r.compared
    assert (r.changed_rows, r.changed_columns, r.first_change) == (0, (), None)
    assert (r.rows_before_cut, r.rows_after_cut) == (3, 2)


def test_full_rows_matched_by_key_not_position():
    early = pd.DataFrame({"f": [1.0, 2.0, 3.0]}, index=KEYS)
    full = pd.DataFrame({"f": [5.0, 3.0, 2.0, 4.0, 1.0]}, index=["k5", "k3", "k2", "k4", "k1"])
    assert _compare(early, full).passed


def test_last_bit_change_fails_and_names_cell():
    early, full = _frames({"f": [1.0, 2.0, 3.0]}, {"f": [1.0, np.nextafter(2.0, 3.0), 3.0, 4.0, 5.0]})
    r = _compare(early, full)
    assert not r.passed
    assert (r.changed_rows, r.changed_columns, r.first_change) == (1, ("f",), ("k2", "f"))


def test_int_early_float_full_same_values_pass():
    # A later row's missing value turns the column float in the full run (Review Focus 3).
    early, full = _frames({"n": [1, 2, 3]}, {"n": [1.0, 2.0, 3.0, np.nan, 5.0]})
    assert early["n"].dtype == "int64" and full["n"].dtype == "float64"
    assert _compare(early, full).passed


def test_large_int_compared_exactly_across_dtypes():
    early, full = _frames({"n": [1, 2, 2**53 + 1]}, {"n": [1.0, 2.0, float(2**53), np.nan, 5.0]})
    r = _compare(early, full)
    assert (r.passed, r.first_change) == (False, ("k3", "n"))


@pytest.mark.parametrize("dtype", [object, "str"])
def test_all_missing_float_early_text_full_pass(dtype):
    early, full = _frames({"s": [np.nan, np.nan, np.nan]}, {"s": [None, None, None, "abc", None]})
    full["s"] = full["s"].astype(dtype)
    assert early["s"].dtype == "float64" and full["s"].dtype == dtype
    assert list(full["s"].isna()) == [True, True, True, False, True]
    assert _compare(early, full).passed


def test_missing_early_present_full_is_a_change():
    early, full = _frames({"s": [np.nan, np.nan, np.nan]}, {"s": [None, "abc", None, "d", None]})
    full["s"] = full["s"].astype(object)
    assert full["s"].dtype == object
    r = _compare(early, full)
    assert (r.passed, r.changed_rows, r.first_change) == (False, 1, ("k2", "s"))


def test_nullable_and_string_dtypes():
    early, full = _frames(
        {"n": pd.array([1, None, 3], dtype="Int64"), "s": pd.array(["a", None, "c"], dtype="string")},
        {"n": pd.array([1, None, 3, 4, 5], dtype="Int64"), "s": pd.array(["a", None, "x", "d", "e"], dtype="string")},
    )
    r = _compare(early, full)
    assert (r.changed_columns, r.first_change) == (("s",), ("k3", "s"))


def test_list_cells():
    early, full = _frames({"l": [[1, 2], [3], []]}, {"l": [[1, 2], [3], [9], [4], [5]]})
    assert _compare(early, full).first_change == ("k3", "l")


def test_column_in_only_one_output_changes_every_row():
    early, full = _frames({"f": [1.0, 2.0, 3.0]}, {"f": [1.0, 2.0, 3.0, 4.0, 5.0], "g": [0, 0, 0, 0, 0]})
    r = _compare(early, full)
    assert (r.changed_columns, r.changed_rows, r.first_change) == (("g",), 3, ("k1", "g"))


def test_column_only_in_early_output_is_a_change():
    early, full = _frames({"f": [1.0, 2.0, 3.0], "h": [0, 0, 0]}, {"f": [1.0, 2.0, 3.0, 4.0, 5.0]})
    assert _compare(early, full).changed_columns == ("h",)


def test_first_change_is_earliest_time_then_key_then_full_column_order():
    keys = ["c", "z", "a", "b"]
    times = pd.Series([1.0, 3.0, 5.0, 5.0], index=keys)
    early = pd.DataFrame({"col1": [0, 0, 0, 0], "col2": [0, 0, 0, 0], "col3": [0, 0, 0, 0]}, index=keys)
    full = early[["col3", "col2", "col1"]].copy()  # full's column order: col3, col2, col1
    full.loc["b", "col2"] = 1
    full.loc["a", "col3"] = 1
    full.loc["a", "col1"] = 1
    full.loc["z", "col3"] = 1

    def first(f):
        return compare_outputs(early, f, times=times, cut_fraction=0.5, cut_time=5.0, rows_after_cut=1).first_change

    assert first(full) == ("z", "col3")
    full.loc["z", "col3"] = 0
    assert first(full) == ("a", "col3")  # ties on time go by key; within the row, full's column order


def test_report_dict_shape():
    early, full = _frames({"f": [1.0, 2.0, 3.0]}, {"f": [1.0, 2.0, 9.0, 4.0, 5.0]})
    assert _compare(early, full).report_dict() == {
        "cut_fraction": 0.5,
        "cut_time": 3.0,
        "rows_before_cut": 3,
        "rows_after_cut": 2,
        "passed": False,
        "changed_rows": 1,
        "changed_columns": ["f"],
        "first_change": {"key": "k3", "column": "f"},
    }


def test_report_dict_passing_has_null_first_change():
    early, full = _frames({"f": [1.0, 2.0, 3.0]}, {"f": [1.0, 2.0, 3.0, 4.0, 5.0]})
    d = _compare(early, full).report_dict()
    assert (d["passed"], d["changed_columns"], d["first_change"]) == (True, [], None)


def test_not_compared_does_not_pass():
    r = not_compared(cut_fraction=0.5, cut_time=7.0, rows_before_cut=4, rows_after_cut=0)
    assert isinstance(r, PastOnlyResult)
    assert not r.passed and not r.compared
    assert r.report_dict() == {
        "cut_fraction": 0.5,
        "cut_time": 7.0,
        "rows_before_cut": 4,
        "rows_after_cut": 0,
        "passed": False,
        "changed_rows": 0,
        "changed_columns": [],
        "first_change": None,
    }


def test_no_tolerance_parameter():
    import inspect

    params = set(inspect.signature(compare_outputs).parameters) | set(inspect.signature(cells_equal).parameters)
    assert not params & {"tol", "tolerance", "rtol", "atol", "eps", "epsilon"}
