"""`modelguard run`: fetch, build features, split, train, evaluate independently, gate, record.

The owner's code only fetches, builds features, and trains. ModelGuard hashes
the fetched data, does the split, keeps the holdout in a private directory
that is never passed to owner commands, computes every gated number itself,
and only then runs the Phase 1 gate.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from modelguard.commands import Timeouts, run_owner_command
from modelguard.errors import PipelineError
from modelguard.evaluator import evaluate_model, read_threshold_meta
from modelguard.gate import Decision, evaluate
from modelguard.hashing import dataset_hash
from modelguard.manifest import Manifest, load_manifest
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
from modelguard.splitting import split_features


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
    def raw(self) -> Path:
        return self.owner / "raw"

    @property
    def features(self) -> Path:
        return self.owner / "features.parquet"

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
    def logs(self) -> Path:
        return self.root / "logs"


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

    training, evaluation = manifest.training, manifest.evaluation
    owner_step("fetch", training.fetch, timeouts.fetch_s, MODELGUARD_RAW_DIR=layout.raw)
    data_hash = dataset_hash(layout.raw)
    owner_step(
        "features", training.features, timeouts.features_s,
        MODELGUARD_RAW_DIR=layout.raw, MODELGUARD_FEATURES_PATH=layout.features,
    )
    if not layout.features.is_file():
        raise PipelineError("features command did not write $MODELGUARD_FEATURES_PATH")
    split_features(
        layout.features,
        label_column=evaluation.label_column,
        time_column=evaluation.split.time_column,
        train_fraction=evaluation.split.train_fraction,
        train_path=layout.train,
        holdout_path=layout.holdout,
    )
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
        label_column=evaluation.label_column,
        time_column=evaluation.split.time_column,
        segment_column=evaluation.fairness_segment_column,
        threshold=read_threshold_meta(model.metadata),
        min_segment_size=read_min_segment_size(policies_dir),
    )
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
