"""The raw split: ModelGuard splits the owner's CSVs by time before any feature code runs."""

from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd
import pytest

from modelguard.errors import PipelineError
from modelguard.manifest import TableRef
from modelguard.rawsplit import CUT_FRACTION, JoinedCounts, split_raw

EVENTS = TableRef(file="events.csv", key="k")
EXTRA = TableRef(file="extra.csv", key="k")


def write_csv(path: Path, rows, **writer_args) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8", errors="surrogateescape") as f:
        csv.writer(f, **writer_args).writerows(rows)
    return path


def read_rows(path: Path) -> list[list[str]]:
    with path.open(newline="", encoding="utf-8", errors="surrogateescape") as f:
        return list(csv.reader(f))


def as_bytes(rows) -> list[list[bytes]]:
    return [[cell.encode("utf-8", "surrogateescape") for cell in row] for row in rows]


def run_split(tmp_path: Path, *, joined=(), train_fraction=0.5, cut_fraction=CUT_FRACTION):
    out = tmp_path / "out"
    return split_raw(
        tmp_path / "raw",
        event_table=EVENTS,
        joined_tables=list(joined),
        time_column="t",
        label_column="y",
        train_fraction=train_fraction,
        cut_fraction=cut_fraction,
        train_dir=out / "train",
        holdout_dir=out / "holdout",
        early_dir=out / "early",
        events_path=out / "events.parquet",
    )


def event_rows(times, labels=None):
    labels = labels or ["0"] * len(times)
    return [["k", "t", "y", "v"], *[[f"k{i + 1}", str(t), lab, "x"] for i, (t, lab) in enumerate(zip(times, labels))]]


def split(tmp_path: Path, *, times, train_fraction, labels=None):
    write_csv(tmp_path / "raw" / "events.csv", event_rows(times, labels))
    return run_split(tmp_path, train_fraction=train_fraction)


def test_ties_at_cutoff_go_to_train(tmp_path):
    # quantile(0.4) of 1,2,2,3,4 is 2.0
    r = split(tmp_path, times=[1, 2, 2, 3, 4], train_fraction=0.4)
    assert (r.cutoff, r.train_events, r.holdout_events) == (2.0, 3, 2)


def test_early_cut_ties_go_early(tmp_path):
    # cutoff quantile(0.3) of 1,2,5,6,6,7 is 3.5; the holdout 5,6,6,7 cuts at its median 6.0
    r = split(tmp_path, times=[1, 2, 5, 6, 6, 7], train_fraction=0.3)
    assert (r.cut_time, r.early_events, r.holdout_events - r.early_events) == (6.0, 3, 1)


def test_label_column_only_in_training_file(tmp_path):
    split(tmp_path, times=[1, 2, 3, 4, 5, 6], train_fraction=0.5)
    out = tmp_path / "out"
    assert read_rows(out / "train" / "events.csv")[0] == ["k", "t", "y", "v"]
    assert read_rows(out / "holdout" / "events.csv")[0] == ["k", "t", "v"]
    assert read_rows(out / "early" / "events.csv")[0] == ["k", "t", "v"]


ODD_CELLS = [
    "a,b",
    'say "hi"',
    "line1\nline2",
    "line1\r\nline2",
    "  padded  ",
    "",
    "1.0",
    "1e5",
    "007",
    "-0",
    "NaN",
    "café",
    b"\xe9".decode("utf-8", "surrogateescape"),  # not valid UTF-8
]


def _is_utf8(cell: str) -> bool:
    try:
        cell.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def test_cells_byte_identical_after_round_trip(tmp_path):
    times = [str(i + 1) for i in range(len(ODD_CELLS))]
    times[1], times[2], times[3] = "2.0", "3e0", " 4 "
    header = ["k", "t", "y", "c"]
    # Keys are odd too, except the non-UTF-8 cell: an event key must be text (see test_non_utf8_event_key_rejected).
    keys = [f"{i}:{cell}" if _is_utf8(cell) else f"{i}:bytes" for i, cell in enumerate(ODD_CELLS)]
    rows = [[keys[i], times[i], str(i % 2), cell] for i, cell in enumerate(ODD_CELLS)]
    # Fully quoted, LF line endings: the output's quoting and line endings may differ, its cells may not.
    write_csv(tmp_path / "raw" / "events.csv", [header, *rows], quoting=csv.QUOTE_ALL, lineterminator="\n")
    r = run_split(tmp_path, train_fraction=0.5)  # cutoff 7, cut_time 10.5
    assert (r.train_events, r.holdout_events, r.early_events) == (7, 6, 3)

    out = tmp_path / "out"
    no_label = [[c for j, c in enumerate(row) if j != 2] for row in [header, *rows]]
    assert as_bytes(read_rows(out / "train" / "events.csv")) == as_bytes([header, *rows[:7]])
    assert as_bytes(read_rows(out / "holdout" / "events.csv")) == as_bytes([no_label[0], *no_label[8:]])
    assert as_bytes(read_rows(out / "early" / "events.csv")) == as_bytes([no_label[0], *no_label[8:11]])


def test_joined_rows_filtered_by_key_and_unmatched_dropped(tmp_path):
    # k1..k3 train (cutoff 3.5); k4, k5 early (cut 5.0); k6 late
    write_csv(tmp_path / "raw" / "events.csv", event_rows([1, 2, 3, 4, 5, 6]))
    extra = [["k", "z"], ["k1", "a"], ["k1", "b"], ["k4", "c"], ["k9", "d"], ["", "e"]]
    write_csv(tmp_path / "raw" / "extra.csv", extra)
    r = run_split(tmp_path, joined=[EXTRA])
    assert r.joined == (JoinedCounts("extra.csv", train_rows=2, holdout_rows=1, dropped_rows=2),)
    out = tmp_path / "out"
    assert read_rows(out / "train" / "extra.csv") == [["k", "z"], ["k1", "a"], ["k1", "b"]]
    assert read_rows(out / "holdout" / "extra.csv") == [["k", "z"], ["k4", "c"]]
    assert read_rows(out / "early" / "extra.csv") == [["k", "z"], ["k4", "c"]]


def test_joined_table_in_a_subdirectory(tmp_path):
    write_csv(tmp_path / "raw" / "events.csv", event_rows([1, 2, 3, 4]))
    write_csv(tmp_path / "raw" / "sub" / "x.csv", [["k", "z"], ["k4", "a"]])
    run_split(tmp_path, joined=[TableRef(file="sub/x.csv", key="k")])
    assert read_rows(tmp_path / "out" / "holdout" / "sub" / "x.csv") == [["k", "z"], ["k4", "a"]]


def test_events_index(tmp_path):
    # cutoff 3.0: k1..k3 train; holdout 4, 5 cuts at 4.5: k4 early, k5 late
    split(tmp_path, times=[1, 2, 3, 4, 5], train_fraction=0.5, labels=["0", "1", "1.0", "true", "False"])
    ev = pd.read_parquet(tmp_path / "out" / "events.parquet")
    assert list(ev.columns) == ["key", "time", "label", "part"]
    assert list(ev["key"]) == ["k1", "k2", "k3", "k4", "k5"]
    assert list(ev["time"]) == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert list(ev["label"]) == [0, 1, 1, 1, 0]
    assert list(ev["part"]) == ["train", "train", "train", "early", "late"]
    assert (str(ev["time"].dtype), str(ev["label"].dtype)) == ("float64", "int64")


@pytest.mark.parametrize(
    ("header", "holdout_header"),
    [("k,t,y", b"\xef\xbb\xbfk,t"), ("y,k,t", b"\xef\xbb\xbfk,t")],
    ids=["key-first", "label-first"],
)
def test_bom_header_is_found_and_kept(tmp_path, header, holdout_header):
    cols = header.split(",")
    values = {"k": ["k1", "k2", "k3", "k4"], "t": ["1", "2", "3", "4"], "y": ["0", "1", "0", "1"]}
    lines = [header] + [",".join(values[c][i] for c in cols) for i in range(4)]
    raw = tmp_path / "raw" / "events.csv"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"\xef\xbb\xbf" + "\r\n".join(lines).encode() + b"\r\n")
    run_split(tmp_path)
    out = tmp_path / "out"
    assert (out / "train" / "events.csv").read_bytes().startswith(b"\xef\xbb\xbf" + header.encode() + b"\r\n")
    assert (out / "holdout" / "events.csv").read_bytes().startswith(holdout_header + b"\r\n")


def test_report_dict(tmp_path):
    write_csv(tmp_path / "raw" / "events.csv", event_rows([1, 2, 3, 4, 5, 6]))
    write_csv(tmp_path / "raw" / "extra.csv", [["k", "z"], ["k1", "a"], ["k6", "b"], ["k7", "c"]])
    r = run_split(tmp_path, joined=[EXTRA])
    assert r.report_dict() == {
        "event_table": "events.csv",
        "cutoff": 3.5,
        "skipped_blank_lines": {"events.csv": 0, "extra.csv": 0},
        "train_events": 3,
        "holdout_events": 3,
        "joined_tables": [{"file": "extra.csv", "train_rows": 1, "holdout_rows": 1, "dropped_rows": 1}],
    }


def test_blank_lines_are_skipped(tmp_path):
    # pandas skips blank lines too, so the owner sees the same rows either way.
    raw = tmp_path / "raw" / "events.csv"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"k,t,y\r\nk1,1,0\r\n\r\nk2,2,1\r\nk3,3,0\r\nk4,4,1\r\n")
    write_csv(raw.parent / "extra.csv", [["k", "data"], [], ["k1", "a\nb"], [], ["k4", "c"]])
    r = run_split(tmp_path, joined=[EXTRA])
    assert r.report_dict()["skipped_blank_lines"] == {"events.csv": 1, "extra.csv": 2}
    assert (r.train_events, r.holdout_events) == (2, 2)


def test_non_csv_files_are_ignored_and_not_copied(tmp_path):
    write_csv(tmp_path / "raw" / "events.csv", event_rows([1, 2, 3, 4]))
    (tmp_path / "raw" / "data.zip").write_bytes(b"PK")
    run_split(tmp_path)
    assert sorted(p.name for p in (tmp_path / "out" / "train").iterdir()) == ["events.csv"]


# --- invalid raw data ----------------------------------------------------------

GOOD_EVENTS = event_rows([1, 2, 3, 4, 5, 6])


def _with_cell(row: int, col: int, value: str):
    rows = [list(r) for r in GOOD_EVENTS]
    rows[row][col] = value
    return rows


def _without_column(name: str):
    j = GOOD_EVENTS[0].index(name)
    return [[c for i, c in enumerate(r) if i != j] for r in GOOD_EVENTS]


INVALID = [
    ("event-file-missing", {}, [], ["missing", "events.csv"]),
    ("joined-file-missing", {"events.csv": GOOD_EVENTS}, [EXTRA], ["missing", "extra.csv"]),
    ("no-key-column", {"events.csv": _without_column("k")}, [], ["'k'"]),
    ("no-time-column", {"events.csv": _without_column("t")}, [], ["'t'"]),
    ("no-label-column", {"events.csv": _without_column("y")}, [], ["'y'"]),
    ("joined-no-key-column", {"events.csv": GOOD_EVENTS, "extra.csv": [["id", "z"], ["k1", "a"]]}, [EXTRA],
     ["'k'", "extra.csv"]),
    ("label-in-joined", {"events.csv": GOOD_EVENTS, "extra.csv": [["k", "y"], ["k1", "1"]]}, [EXTRA],
     ["label column", "extra.csv"]),
    ("duplicate-key", {"events.csv": _with_cell(3, 0, "k1")}, [], ["duplicate"]),
    ("empty-key", {"events.csv": _with_cell(3, 0, "")}, [], ["empty key"]),
    ("time-abc", {"events.csv": _with_cell(2, 1, "abc")}, [], ["finite number"]),
    ("time-nan", {"events.csv": _with_cell(2, 1, "nan")}, [], ["finite number"]),
    ("time-inf", {"events.csv": _with_cell(2, 1, "inf")}, [], ["finite number"]),
    ("time-empty", {"events.csv": _with_cell(2, 1, "")}, [], ["finite number"]),
    ("key-not-utf8", {"events.csv": _with_cell(2, 0, b"k\xe9".decode("utf-8", "surrogateescape"))}, [],
     ["line 3", "UTF-8"]),
    ("label-2", {"events.csv": _with_cell(2, 2, "2")}, [], ["0 or 1"]),
    ("label-empty", {"events.csv": _with_cell(2, 2, "")}, [], ["0 or 1"]),
    ("unlisted-csv", {"events.csv": GOOD_EVENTS, "other.csv": [["a"], ["1"]]}, [], ["other.csv", "not listed"]),
    ("unlisted-nested-csv", {"events.csv": GOOD_EVENTS, "sub/other.csv": [["a"], ["1"]]}, [],
     ["sub/other.csv", "not listed"]),
    ("holdout-empty", {"events.csv": event_rows([5, 5, 5, 5])}, [], ["holdout", "empty"]),
    ("event-row-too-long", {"events.csv": [*GOOD_EVENTS[:3], ["k9", "9", "0", "x", "extra"], *GOOD_EVENTS[3:]]}, [],
     ["events.csv", "line 4"]),
    ("event-row-too-short", {"events.csv": [*GOOD_EVENTS[:3], ["k9", "9"], *GOOD_EVENTS[3:]]}, [],
     ["events.csv", "line 4"]),
    ("joined-row-too-long", {"events.csv": GOOD_EVENTS, "extra.csv": [["k", "z"], ["k1", "a", "b"]]}, [EXTRA],
     ["extra.csv", "line 2"]),
    ("joined-row-too-short", {"events.csv": GOOD_EVENTS, "extra.csv": [["k", "z"], ["k1", "a"], ["k2"]]}, [EXTRA],
     ["extra.csv", "line 3"]),
    ("empty-event-file", {"events.csv": []}, [], ["events.csv", "header"]),
]


@pytest.mark.parametrize(("case", "files", "joined", "message"), INVALID, ids=[c[0] for c in INVALID])
def test_invalid_raw_data_is_pipeline_error(tmp_path, case, files, joined, message):
    (tmp_path / "raw").mkdir()
    for name, rows in files.items():
        write_csv(tmp_path / "raw" / name, rows)
    with pytest.raises(PipelineError) as err:
        run_split(tmp_path, joined=joined)
    for part in message:
        assert part in str(err.value)


def test_errors_never_print_cell_values(tmp_path):
    # Raw cells are the owner's data (Kaggle's, for SentryNet): errors name lines and columns only.
    write_csv(tmp_path / "raw" / "events.csv", _with_cell(2, 1, "SECRET-VALUE"))
    with pytest.raises(PipelineError) as err:
        run_split(tmp_path)
    assert "SECRET-VALUE" not in str(err.value)
