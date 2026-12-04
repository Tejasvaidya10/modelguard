"""`modelguard run`: fetch, split the raw data, build features, train, evaluate independently, gate, record.

The owner's code only fetches, builds features, and trains. ModelGuard hashes
the fetched data and splits it by time before any feature code runs:

    fetch -> hash -> split -> features fit -> features transform (early)
    -> features transform (full) -> past-only check -> train -> evaluate -> gate

`features fit` sees only the training period (labels included) and writes
fitted state. `features transform` sees holdout rows without labels plus the
frozen state, twice: first the rows before the past-only cut, then all of
them. Every feature run gets fresh TMPDIR, HOME and XDG_CACHE_HOME, and each
owner step finds only its own raw directory under `owner/`. Labels, the full
raw data and the holdout features stay in `private/`, which is never passed to
owner commands. ModelGuard computes every gated number itself and only then
runs the gate.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from modelguard.commands import Timeouts, run_owner_command
from modelguard.errors import PipelineError
from modelguard.evaluator import evaluate_model, read_threshold_meta
from modelguard.feature_outputs import check_transform_output, read_owner_output, with_training_labels
from modelguard.gate import Decision, evaluate
from modelguard.hashing import dataset_hash
from modelguard.isolation import freeze, fresh_env_dirs, state_digest, thaw
from modelguard.manifest import Manifest, load_manifest
from modelguard.pastonly import PastOnlyResult, compare_outputs, not_compared
from modelguard.rawsplit import CUT_FRACTION, RawSplit, split_raw
from modelguard.registry import (
    load_owner_model,
    prepare_experiment,
    record_decision,
    register_production,
    require_tracking_uri,
)
from modelguard.render import decision_dict
from modelguard.risk_config import read_min_segment_size
from modelguard.run_report import RunReport, load_report

FIT, EARLY, FULL = "features-fit", "features-transform-early", "features-transform-full"


@dataclass(frozen=True)
class RunResult:
    decision: Decision
    manifest: Manifest
    report: RunReport
    report_path: Path
    decision_path: Path
    registered_version: str | None = None  # set only when the model was registered


@dataclass(frozen=True)
class _Layout:
    root: Path

    @property
    def owner(self) -> Path:
        return self.root / "owner"

    @property
    def private(self) -> Path:
        return self.root / "private"

    @property
    def raw(self) -> Path:  # fetch writes here; moved to private/ once hashed
        return self.owner / "raw"

    @property
    def private_raw(self) -> Path:
        return self.private / "raw"

    @property
    def raw_train(self) -> Path:
        return self.owner / "raw-train"

    def staged(self, name: str) -> Path:  # holdout raw dirs wait in private/ until their run
        return self.private / name

    def raw_holdout(self, name: str) -> Path:
        return self.owner / name

    @property
    def events(self) -> Path:
        return self.private / "events.parquet"

    @property
    def feature_state(self) -> Path:
        return self.owner / "feature-state"

    def owner_output(self, name: str) -> Path:
        return self.owner / name

    def private_output(self, name: str) -> Path:
        return self.private / name

    @property
    def owner_train(self) -> Path:
        return self.owner / "train.parquet"

    @property
    def model_uri_file(self) -> Path:
        return self.owner / "model_uri.txt"

    @property
    def train(self) -> Path:
        return self.private / "train.parquet"

    @property
    def holdout(self) -> Path:
        return self.private / "holdout.parquet"

    @property
    def scratch(self) -> Path:
        return self.root / "scratch"

    @property
    def logs(self) -> Path:
        return self.root / "logs"


# Each transform run: the raw directory name it gets and the output file it writes.
_TRANSFORM_RUNS = {
    EARLY: ("raw-holdout-early", "features-holdout-early.parquet"),
    FULL: ("raw-holdout", "features-holdout.parquet"),
}


def run_pipeline(
    manifest_path: Path,
    workdir: Path,
    *,
    policies_dir: Path,
    register: bool,
    commit: str,
    timeouts: Timeouts = Timeouts(),
    opa_bin: str = "opa",
) -> RunResult:
    manifest = load_manifest(manifest_path)
    model_dir = Path(manifest_path).resolve().parent
    require_tracking_uri()
    layout = _prepare_workdir(Path(workdir).resolve())

    base_env = dict(os.environ)

    def owner_step(step: str, command: str, timeout_s: float, **extra_env: str | Path) -> None:
        env = {**base_env, **{k: str(v) for k, v in extra_env.items()}}
        run_owner_command(step, command, cwd=model_dir, env=env, timeout_s=timeout_s, log_dir=layout.logs)

    def feature_step(step: str, command: str, timeout_s: float, **extra_env: str | Path) -> None:
        # Fresh TMPDIR/HOME/XDG_CACHE_HOME, so no run can reuse another's results.
        with fresh_env_dirs(layout.scratch, step) as isolated:
            owner_step(step, command, timeout_s, **extra_env, **isolated)

    data, training, evaluation = manifest.data, manifest.training, manifest.evaluation
    label = evaluation.label_column
    key = data.event_table.key

    owner_step("fetch", training.fetch, timeouts.fetch_s, MODELGUARD_RAW_DIR=layout.raw)
    data_hash = dataset_hash(layout.raw)
    # The full raw data holds the holdout labels; no later owner command is pointed at it.
    shutil.move(layout.raw, layout.private_raw)
    split = split_raw(
        layout.private_raw,
        event_table=data.event_table,
        joined_tables=data.joined_tables,
        time_column=evaluation.split.time_column,
        label_column=label,
        train_fraction=evaluation.split.train_fraction,
        cut_fraction=CUT_FRACTION,
        train_dir=layout.raw_train,
        holdout_dir=layout.staged(_TRANSFORM_RUNS[FULL][0]),
        early_dir=layout.staged(_TRANSFORM_RUNS[EARLY][0]),
        events_path=layout.events,
    )
    events = pd.read_parquet(layout.events)
    keys_of = {part: pd.Index(events.loc[events["part"] == part, "key"]) for part in ("train", "early", "late")}
    labels = pd.Series(events["label"].to_numpy(), index=pd.Index(events["key"]))

    # features fit: training rows only, labels included; writes the fitted state.
    layout.feature_state.mkdir()
    fit_output = layout.owner_output("features-train.parquet")
    feature_step(
        FIT, training.features.fit, timeouts.fit_s,
        MODELGUARD_RAW_DIR=layout.raw_train, MODELGUARD_FEATURE_STATE_DIR=layout.feature_state,
        MODELGUARD_FEATURES_PATH=fit_output,
    )
    shutil.rmtree(layout.raw_train)
    fitted = read_owner_output(fit_output, key_column=key, expected_keys=keys_of["train"], step=FIT)
    fit_output.unlink()
    with_training_labels(fitted, labels, label_column=label, step=FIT).to_parquet(layout.train, index=False)
    del fitted

    # features transform: holdout rows without labels, frozen state, early run first.
    rows_after_cut = split.holdout_events - split.early_events
    outputs: dict[str, pd.DataFrame] = {}
    with _frozen(layout.feature_state) as digest:
        holdout_keys = keys_of["early"].append(keys_of["late"])
        runs = [(EARLY, keys_of["early"]), (FULL, holdout_keys)] if rows_after_cut else [(FULL, holdout_keys)]
        if not rows_after_cut:
            shutil.rmtree(layout.staged(_TRANSFORM_RUNS[EARLY][0]))
        for step, expected in runs:
            raw_name, output_name = _TRANSFORM_RUNS[step]
            raw_dir = layout.raw_holdout(raw_name)
            shutil.move(layout.staged(raw_name), raw_dir)
            output = layout.owner_output(output_name)
            feature_step(
                step, training.features.transform, timeouts.transform_s,
                MODELGUARD_RAW_DIR=raw_dir, MODELGUARD_FEATURE_STATE_DIR=layout.feature_state,
                MODELGUARD_FEATURES_PATH=output,
            )
            if state_digest(layout.feature_state) != digest:
                raise PipelineError(f"transform modified the fitted state ({step})")
            shutil.rmtree(raw_dir)
            if not output.is_file():
                raise PipelineError(f"{step} command did not write $MODELGUARD_FEATURES_PATH")
            # Out of the owner's directory before the next run, so it can't be reused.
            moved = shutil.move(output, layout.private_output(output_name))
            outputs[step] = read_owner_output(moved, key_column=key, expected_keys=expected, step=step)
            check_transform_output(
                outputs[step], label_column=label, segment_column=evaluation.fairness_segment_column, step=step
            )

    past_only = _past_only(outputs, events, split, rows_after_cut)
    holdout = outputs.pop(FULL)
    outputs.clear()
    holdout[label] = labels.reindex(holdout.index).astype("int64").to_numpy()
    holdout.to_parquet(layout.holdout, index=False)
    del holdout
    shutil.copyfile(layout.train, layout.owner_train)

    prepare_experiment(manifest.model.name, layout.root / "mlartifacts")
    owner_step(
        "train", training.train, timeouts.train_s,
        MODELGUARD_TRAIN_PATH=layout.owner_train, MODELGUARD_MODEL_URI_FILE=layout.model_uri_file,
        MLFLOW_EXPERIMENT_NAME=manifest.model.name,
    )
    uri = _read_model_uri(layout.model_uri_file)
    model = load_owner_model(uri)

    sections = evaluate_model(
        model.predict,
        pd.read_parquet(layout.train),
        pd.read_parquet(layout.holdout),
        label_column=label,
        time_column=evaluation.split.time_column,
        segment_column=evaluation.fairness_segment_column,
        threshold=read_threshold_meta(model.metadata),
        min_segment_size=read_min_segment_size(policies_dir),
    )
    sections["evaluation"]["raw_split"] = split.report_dict()
    sections["evaluation"]["past_only_check"] = past_only.report_dict()
    report_path = layout.root / "report.json"
    report_doc = {
        "model": {"name": manifest.model.name, "version": manifest.model.version},
        "data": {"dataset_hash": data_hash},
        **sections,
    }
    try:
        report_path.write_text(json.dumps(report_doc, indent=2, allow_nan=False) + "\n")
    except ValueError as e:
        raise PipelineError(f"evaluator produced a non-finite value ({e})") from e
    report = load_report(report_path)  # the same validation as a hand-written report

    decision = evaluate(manifest, report, policies_dir, opa_bin=opa_bin)
    decision_path = layout.root / "decision.json"
    decision_path.write_text(json.dumps({**decision_dict(decision, manifest), "modelguard_commit": commit}, indent=2) + "\n")

    tags = {
        "modelguard.allow": "true" if decision.allow else "false",
        "modelguard.policy_digest": decision.policy_digest,
        "modelguard.opa_version": decision.opa_version,
        "modelguard.commit": commit,
    }
    record_decision(model.run_id, report_path=report_path, decision_path=decision_path, tags=tags)
    registered_version = None
    if register and decision.allow:
        registered_version = register_production(uri, name=manifest.model.name, tags=tags)
    return RunResult(decision, manifest, report, report_path, decision_path, registered_version)


@contextmanager
def _frozen(state_dir: Path) -> Iterator[str]:
    """Make the fitted state read-only for the transform runs; always give write access back."""
    try:
        yield freeze(state_dir)
    finally:
        thaw(state_dir)  # so the workdir stays deletable, whatever happened


def _past_only(
    outputs: dict[str, pd.DataFrame], events: pd.DataFrame, split: RawSplit, rows_after_cut: int
) -> PastOnlyResult:
    if EARLY not in outputs:
        # No rows after the cut: both runs would get the same input, so there's nothing to compare.
        return not_compared(
            cut_fraction=CUT_FRACTION, cut_time=split.cut_time,
            rows_before_cut=split.early_events, rows_after_cut=rows_after_cut,
        )
    early = events[events["part"] == "early"]
    return compare_outputs(
        outputs[EARLY], outputs[FULL],
        times=pd.Series(early["time"].to_numpy(), index=pd.Index(early["key"])),
        cut_fraction=CUT_FRACTION, cut_time=split.cut_time, rows_after_cut=rows_after_cut,
    )


def _prepare_workdir(workdir: Path) -> _Layout:
    if workdir.exists() and (not workdir.is_dir() or any(workdir.iterdir())):
        raise PipelineError(f"workdir {workdir} must be empty or not exist")
    layout = _Layout(workdir)
    for path in (layout.raw, layout.private, layout.logs):
        path.mkdir(parents=True, exist_ok=True)
    return layout


def _read_model_uri(path: Path) -> str:
    try:
        uri = path.read_text(encoding="utf-8").strip()
    except OSError:
        uri = ""
    if not uri:
        raise PipelineError("train command did not write a model URI to $MODELGUARD_MODEL_URI_FILE")
    return uri
