"""The raw split: ModelGuard splits the owner's raw CSVs by time before any feature code runs.

Rows of the event table at or before the `train_fraction` quantile of its time
column go to training, later rows to the holdout (ties to training, as the old
split of the features file did). The holdout is written without the label
column, and cut again at its own `cut_fraction` time quantile (ties early) for
the past-only check. Joined tables follow their event by key.

The files are streamed with the `csv` module (SentryNet's event table is about
650 MB), and every cell is written back byte for byte: files are read and
written as UTF-8 with `surrogateescape`, so any byte sequence survives. Only
quoting and line endings may differ, which a CSV reader doesn't see.

Error messages name files, lines and columns, never cell values: raw cells are
the owner's data and may not be redistributed.
"""

from __future__ import annotations

import csv
import math
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from modelguard.errors import PipelineError
from modelguard.manifest import TableRef

CUT_FRACTION = 0.5
"""Where the holdout is cut for the past-only check: its median time. A ModelGuard constant."""

_BOM = "﻿"
_OPEN: dict[str, Any] = {"newline": "", "encoding": "utf-8", "errors": "surrogateescape"}

# Raw cells can be long (free text, JSON); the default 128 KiB limit would reject them.
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


@dataclass(frozen=True)
class JoinedCounts:
    file: str
    train_rows: int
    holdout_rows: int
    dropped_rows: int  # keyed to no event at all


@dataclass(frozen=True)
class RawSplit:
    event_table: str
    cutoff: float
    cut_time: float
    train_events: int
    holdout_events: int
    early_events: int
    joined: tuple[JoinedCounts, ...]
    skipped_blank_lines: dict[str, int]

    def report_dict(self) -> dict[str, Any]:
        return {
            "event_table": self.event_table,
            "skipped_blank_lines": dict(self.skipped_blank_lines),
            "cutoff": self.cutoff,
            "train_events": self.train_events,
            "holdout_events": self.holdout_events,
            "joined_tables": [asdict(j) for j in self.joined],
        }


def split_raw(
    raw_dir: Path,
    *,
    event_table: TableRef,
    joined_tables: Sequence[TableRef],
    time_column: str,
    label_column: str,
    train_fraction: float,
    cut_fraction: float,
    train_dir: Path,
    holdout_dir: Path,
    early_dir: Path,
    events_path: Path,
) -> RawSplit:
    """Split `raw_dir` into the three directories and write the private event index.

    `events_path` (parquet) gets one row per event in file order: `key` (text),
    `time`, `label` (0/1) and `part` ("train", "early" or "late").
    """
    raw_dir = Path(raw_dir)
    tables = [event_table, *joined_tables]
    _check_listed_files(raw_dir, tables)
    for table in joined_tables:
        _check_joined_header(raw_dir, table, label_column)

    keys, times, labels = _read_events(raw_dir, event_table, time_column, label_column)
    time_s = pd.Series(times, dtype="float64")
    cutoff = float(time_s.quantile(train_fraction))
    is_train = time_s <= cutoff
    train_events = int(is_train.sum())
    holdout_events = len(time_s) - train_events
    for side, count in (("training", train_events), ("holdout", holdout_events)):
        if count == 0:
            raise PipelineError(
                f"the {side} side of the split is empty "
                f"(time column {time_column!r}, train_fraction {train_fraction})"
            )
    cut_time = float(time_s[~is_train].quantile(cut_fraction))
    is_early = ~is_train & (time_s <= cut_time)
    parts = ["train" if t else "early" if e else "late" for t, e in zip(is_train, is_early)]

    events_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "key": pd.Series(keys, dtype=object),
            "time": time_s,
            "label": pd.Series(labels, dtype="int64"),
            "part": pd.Series(parts, dtype=object),
        }
    ).to_parquet(events_path, index=False)

    dirs = (train_dir, holdout_dir, early_dir)
    # Count only the write pass so reading the event table twice cannot double-count.
    skipped = {table.file: 0 for table in tables}
    _write_events(raw_dir, event_table, label_column, parts, dirs, skipped)
    part_of = dict(zip(keys, parts))
    del keys, times, labels, parts
    joined = tuple(_write_joined(raw_dir, table, part_of, dirs, skipped) for table in joined_tables)

    return RawSplit(
        event_table=event_table.file,
        cutoff=cutoff,
        cut_time=cut_time,
        train_events=train_events,
        holdout_events=holdout_events,
        early_events=int(is_early.sum()),
        joined=joined,
        skipped_blank_lines=skipped,
    )


def _check_listed_files(raw_dir: Path, tables: Sequence[TableRef]) -> None:
    listed = {t.file for t in tables}
    # The same file test as dataset_hash, so every hashed CSV is either split or refused.
    for walk_root, _, names in os.walk(raw_dir):
        for name in sorted(names):
            if name.endswith(".csv"):
                rel = Path(walk_root, name).relative_to(raw_dir).as_posix()
                if rel not in listed:
                    raise PipelineError(
                        f"raw file {rel} is not listed in the manifest "
                        "(data.event_table or data.joined_tables); every CSV fetch writes must be"
                    )
    for table in tables:
        if not (raw_dir / table.file).is_file():
            raise PipelineError(f"raw file {table.file} is missing (listed in the manifest, not written by fetch)")


@contextmanager
def _open_table(
    raw_dir: Path, rel: str, skipped: dict[str, int] | None = None,
) -> Iterator[tuple[str, list[str], Iterator[tuple[int, list[str]]]]]:
    """Yield (BOM or "", header without the BOM, rows as (line number, cells))."""
    try:
        f = (raw_dir / rel).open("r", **_OPEN)
    except OSError as e:
        raise PipelineError(f"cannot read raw file {rel} ({e.strerror or e})") from e
    with f:
        reader = csv.reader(f)
        try:
            header = next(reader, None)
        except csv.Error as e:
            raise PipelineError(f"raw file {rel}, line {reader.line_num}: unreadable CSV ({e})") from e
        if not header:
            raise PipelineError(f"raw file {rel} has no header row")
        bom = ""
        if header[0].startswith(_BOM):
            bom, header = _BOM, [header[0][len(_BOM):], *header[1:]]
        yield bom, header, _checked_rows(reader, rel, len(header), skipped)


def _checked_rows(
    reader: Any, rel: str, width: int, skipped: dict[str, int] | None,
) -> Iterator[tuple[int, list[str]]]:
    while True:
        try:
            row = next(reader)
        except StopIteration:
            return
        except csv.Error as e:
            raise PipelineError(f"raw file {rel}, line {reader.line_num}: unreadable CSV ({e})") from e
        if not row:  # a blank line; pandas skips these too
            if skipped is not None:
                skipped[rel] += 1
            continue
        if len(row) != width:
            raise PipelineError(
                f"raw file {rel}, line {reader.line_num}: {len(row)} fields, but the header has {width}"
            )
        yield reader.line_num, row


def _column(header: list[str], name: str, rel: str) -> int:
    count = header.count(name)
    if count == 0:
        raise PipelineError(f"raw file {rel} has no column {name!r}")
    if count > 1:
        raise PipelineError(f"raw file {rel} has more than one column named {name!r}")
    return header.index(name)


def _with_bom(bom: str, header: list[str]) -> list[str]:
    return [bom + header[0], *header[1:]] if header else header


def _check_joined_header(raw_dir: Path, table: TableRef, label_column: str) -> None:
    with _open_table(raw_dir, table.file) as (_, header, _rows):
        _column(header, table.key, table.file)
        if label_column in header:
            raise PipelineError(
                f"label column {label_column!r} is in joined table {table.file}; only the event table may hold labels"
            )


def _label(cell: str) -> int | None:
    text = cell.strip().lower()
    if text in ("true", "false"):
        return int(text == "true")
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if value in (0.0, 1.0) else None


def _read_events(
    raw_dir: Path, table: TableRef, time_column: str, label_column: str
) -> tuple[list[str], list[float], list[int]]:
    rel = table.file
    keys: list[str] = []
    times: list[float] = []
    labels: list[int] = []
    seen: set[str] = set()
    with _open_table(raw_dir, rel) as (_, header, rows):
        ki = _column(header, table.key, rel)
        ti = _column(header, time_column, rel)
        li = _column(header, label_column, rel)
        for line, row in rows:
            key = row[ki]
            if key == "":
                raise PipelineError(f"raw file {rel}, line {line}: empty key in column {table.key!r}")
            if key in seen:
                raise PipelineError(f"raw file {rel}, line {line}: duplicate event key in column {table.key!r}")
            try:
                key.encode("utf-8")
            except UnicodeEncodeError:
                # Keys are matched as text against the owner's outputs, so they must be text.
                raise PipelineError(
                    f"raw file {rel}, line {line}: event key in column {table.key!r} is not valid UTF-8"
                ) from None
            seen.add(key)
            try:
                t = float(row[ti])
            except ValueError:
                t = math.nan
            if not math.isfinite(t):
                raise PipelineError(f"raw file {rel}, line {line}: time column {time_column!r} must hold a finite number")
            label = _label(row[li])
            if label is None:
                raise PipelineError(
                    f"raw file {rel}, line {line}: label column {label_column!r} must hold 0 or 1 (or true/false)"
                )
            keys.append(key)
            times.append(t)
            labels.append(label)
    return keys, times, labels


def _writers(stack: ExitStack, rel: str, dirs: Sequence[Path]) -> list[Any]:
    out = []
    for d in dirs:
        path = Path(d) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        out.append(csv.writer(stack.enter_context(path.open("w", **_OPEN))))
    return out


def _write_events(
    raw_dir: Path, table: TableRef, label_column: str, parts: list[str], dirs: Sequence[Path],
    skipped: dict[str, int],
) -> None:
    rel = table.file
    with ExitStack() as stack, _open_table(raw_dir, rel, skipped) as (bom, header, rows):
        li = _column(header, label_column, rel)
        train, holdout, early = _writers(stack, rel, dirs)
        train.writerow(_with_bom(bom, header))
        holdout_header = _with_bom(bom, header[:li] + header[li + 1:])
        holdout.writerow(holdout_header)
        early.writerow(holdout_header)
        n = 0
        for n, (_, row) in enumerate(rows, start=1):
            if n > len(parts):
                break
            part = parts[n - 1]
            if part == "train":
                train.writerow(row)
                continue
            unlabelled = row[:li] + row[li + 1:]
            holdout.writerow(unlabelled)
            if part == "early":
                early.writerow(unlabelled)
        if n != len(parts):
            raise PipelineError(f"raw file {rel} changed while it was being split")


def _write_joined(
    raw_dir: Path, table: TableRef, part_of: dict[str, str], dirs: Sequence[Path], skipped: dict[str, int],
) -> JoinedCounts:
    rel = table.file
    counts = {"train": 0, "holdout": 0, "dropped": 0}
    with ExitStack() as stack, _open_table(raw_dir, rel, skipped) as (bom, header, rows):
        ki = _column(header, table.key, rel)
        train, holdout, early = _writers(stack, rel, dirs)
        for writer in (train, holdout, early):
            writer.writerow(_with_bom(bom, header))
        for _, row in rows:
            part = part_of.get(row[ki])
            if part is None:
                counts["dropped"] += 1
            elif part == "train":
                counts["train"] += 1
                train.writerow(row)
            else:
                counts["holdout"] += 1
                holdout.writerow(row)
                if part == "early":
                    early.writerow(row)
    return JoinedCounts(rel, counts["train"], counts["holdout"], counts["dropped"])
