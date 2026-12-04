"""The past-only check: holdout features must not change when later holdout rows are added.

ModelGuard runs the owner's transform on the holdout rows before the cut
(the early run) and on every holdout row (the full run). For each early row,
every cell of its early output must equal the same cell of its full output.
One cut proves that no early row depends on rows after this one boundary; it
doesn't catch a row that depends on later rows within the same half.

The comparison is exact and has no tolerance to turn up. Two missing values
are equal; numbers compare by value (3 equals 3.0, and an int is compared
with a float exactly, not after rounding the int to a float); everything else
must be equal as Python values. The result names a row key and column names,
never a value.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from modelguard.errors import PipelineError


@dataclass(frozen=True)
class PastOnlyResult:
    cut_fraction: float
    cut_time: float
    rows_before_cut: int
    rows_after_cut: int
    compared: bool  # False when one side of the cut was empty, so nothing could be compared
    changed_rows: int
    changed_columns: tuple[str, ...]
    first_change: tuple[str, str] | None  # (key, column)

    @property
    def passed(self) -> bool:
        return self.compared and self.changed_rows == 0

    def report_dict(self) -> dict[str, Any]:
        return {
            "cut_fraction": self.cut_fraction,
            "cut_time": self.cut_time,
            "rows_before_cut": self.rows_before_cut,
            "rows_after_cut": self.rows_after_cut,
            "passed": self.passed,
            "changed_rows": self.changed_rows,
            "changed_columns": list(self.changed_columns),
            "first_change": (
                None if self.first_change is None
                else {"key": self.first_change[0], "column": self.first_change[1]}
            ),
        }


def _missing(x: Any) -> bool:
    if x is None:
        return True
    if not pd.api.types.is_scalar(x):
        return False
    try:
        return bool(pd.isna(x))
    except (TypeError, ValueError):
        return False


def _python(x: Any) -> Any:
    # numpy scalars compare through float64 (np.int64(2**53 + 1) == 2.0**53); Python compares exactly.
    return x.item() if isinstance(x, np.generic) else x


def _real_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def cells_equal(a: Any, b: Any) -> bool:
    """Exact equality of two cells. No tolerance, by design."""
    missing_a, missing_b = _missing(a), _missing(b)
    if missing_a or missing_b:
        return missing_a and missing_b
    a, b = _python(a), _python(b)
    if _real_number(a) and _real_number(b):
        return a == b
    if isinstance(a, (list, tuple, np.ndarray)) and isinstance(b, (list, tuple, np.ndarray)):
        return len(a) == len(b) and all(cells_equal(x, y) for x, y in zip(a, b))
    try:
        return bool(a == b)
    except (TypeError, ValueError):  # an array-valued or undecidable comparison
        return False


def _changed(early: pd.Series, full: pd.Series) -> np.ndarray:
    """Per row: does the early cell differ from the full cell?"""
    missing_early = early.isna().to_numpy(dtype=bool)
    missing_full = full.isna().to_numpy(dtype=bool)
    changed = missing_early != missing_full
    both = ~(missing_early | missing_full)
    if not both.any():
        return changed
    if early.dtype == full.dtype and isinstance(early.dtype, np.dtype) and early.dtype.kind in "iuf":
        # Same numpy numeric dtype: numpy's comparison is exact.
        changed[both] = early.to_numpy()[both] != full.to_numpy()[both]
        return changed
    a = early.to_numpy(dtype=object)[both]
    b = full.to_numpy(dtype=object)[both]
    changed[both] = [not cells_equal(x, y) for x, y in zip(a, b)]
    return changed


def compare_outputs(
    early: pd.DataFrame,
    full: pd.DataFrame,
    *,
    times: pd.Series,
    cut_fraction: float,
    cut_time: float,
    rows_after_cut: int,
) -> PastOnlyResult:
    """Compare the early run's rows with the same keys' rows in the full run.

    Both frames are indexed by key text; `times` maps each early key to its time.
    A column present in only one output counts as changed in every row.
    """
    absent = ~early.index.isin(full.index)
    if absent.any():
        raise PipelineError(f"the full transform output lacks {int(absent.sum())} keys of the early output")
    full = full.reindex(early.index)
    columns = [*full.columns, *(c for c in early.columns if c not in full.columns)]
    changed_by_column: dict[Any, np.ndarray] = {}
    for column in columns:
        if column in early.columns and column in full.columns:
            mask = _changed(early[column], full[column])
        else:
            mask = np.ones(len(early), dtype=bool)
        if mask.any():
            changed_by_column[column] = mask

    first_change = None
    changed_rows = 0
    if changed_by_column:
        row_changed = np.logical_or.reduce(list(changed_by_column.values()))
        changed_rows = int(row_changed.sum())
        order = pd.DataFrame(
            {"time": times.reindex(early.index).to_numpy()[row_changed], "key": early.index[row_changed]}
        )
        if order["time"].isna().any():
            raise PipelineError("the past-only check has no time for some early keys")
        first = order.sort_values(["time", "key"], kind="mergesort").iloc[0]
        position = early.index.get_loc(first["key"])
        column = next(c for c in columns if c in changed_by_column and changed_by_column[c][position])
        first_change = (str(first["key"]), str(column))

    return PastOnlyResult(
        cut_fraction=cut_fraction,
        cut_time=cut_time,
        rows_before_cut=len(early),
        rows_after_cut=rows_after_cut,
        compared=True,
        changed_rows=changed_rows,
        changed_columns=tuple(str(c) for c in changed_by_column),
        first_change=first_change,
    )


def not_compared(*, cut_fraction: float, cut_time: float, rows_before_cut: int, rows_after_cut: int) -> PastOnlyResult:
    """The result when one side of the cut is empty: nothing to compare, so it can't pass."""
    return PastOnlyResult(
        cut_fraction=cut_fraction,
        cut_time=cut_time,
        rows_before_cut=rows_before_cut,
        rows_after_cut=rows_after_cut,
        compared=False,
        changed_rows=0,
        changed_columns=(),
        first_change=None,
    )
