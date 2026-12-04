"""`modelguard run` end to end: the toy model repo through every pipeline step.

The toy's commands run with this interpreter (which has the pipeline extra)
instead of `uv run`, against a temporary SQLite MLflow store. The real
`uv run` path is exercised by the self-test workflow.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml
from mlflow import MlflowClient

from conftest import POLICIES, REPO_ROOT
from modelguard.cli import main
from modelguard.commands import Timeouts
from modelguard.errors import PipelineError
from modelguard.pipeline import run_pipeline

TOY = REPO_ROOT / "tests" / "fixtures" / "toy-model"


def _this_python(command: str) -> str:
    return command.replace("uv run python", shlex.quote(sys.executable))


def _copy_toy(dest: Path, **manifest_changes) -> Path:
    """Copy the toy repo, run its commands with this Python, apply manifest changes ("a.b.c": value)."""
    shutil.copytree(TOY, dest, ignore=shutil.ignore_patterns(".venv"))
    manifest = yaml.safe_load((dest / "model.yaml").read_text())
    training = manifest["training"]
    for step, command in training.items():
        if isinstance(command, dict):
            training[step] = {k: _this_python(c) for k, c in command.items()}
        else:
            training[step] = _this_python(command)
    for path, value in manifest_changes.items():
        *parents, key = path.split(".")
        node = manifest
        for part in parents:
            node = node[part]
        node[key] = value
    (dest / "model.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    return dest / "model.yaml"


def _records(dump: Path) -> list[dict]:
    return [json.loads(line) for line in dump.read_text().splitlines()]


@pytest.fixture
def toy(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    monkeypatch.delenv("TOY_MODE", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return _copy_toy(tmp_path / "toy")


@pytest.fixture(scope="module")
def allowed_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("allowed")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{root}/mlflow.db")
        mp.delenv("TOY_MODE", raising=False)
        manifest = _copy_toy(root / "toy")
        yield run_pipeline(manifest, root / "work", policies_dir=POLICIES, register=True, commit="abc123")


def _run(manifest: Path, workdir: Path, **kw):
    return run_pipeline(manifest, workdir, policies_dir=POLICIES, register=kw.pop("register", False), commit="x", **kw)


# --- allow, deny, register ------------------------------------------------------


def test_toy_allows_and_registers(allowed_run):
    r = allowed_run
    assert r.decision.allow is True, r.decision.violations
    assert r.decision.checks_skipped == ()
    assert r.report.metrics.auc > 0.75
    assert r.report.evaluation.holdout_rows == 18000
    assert r.report.evaluation.holdout_positives == 2504
    version = MlflowClient().get_model_version_by_alias("toy-model", "production")
    assert version.tags["modelguard.commit"] == "abc123"
    assert version.tags["modelguard.allow"] == "true"
    assert json.loads(r.decision_path.read_text())["modelguard_commit"] == "abc123"
    assert r.registered_version == str(version.version) == "1"


def test_report_records_the_raw_split_and_past_only_check(allowed_run):
    ev = allowed_run.report.model_dump()["evaluation"]
    assert ev["raw_split"]["event_table"] == "toy.csv"
    assert ev["raw_split"]["train_events"] == 42000 and ev["raw_split"]["holdout_events"] == 18000
    assert ev["raw_split"]["cutoff"] == pytest.approx(41999.3)
    assert ev["raw_split"]["joined_tables"] == [
        {"file": "toy_extra.csv", "train_rows": 14000, "holdout_rows": 6000, "dropped_rows": 5}]
    assert ev["past_only_check"] == {
        "cut_fraction": 0.5, "cut_time": 50999.5, "rows_before_cut": 9000, "rows_after_cut": 9000,
        "passed": True, "changed_rows": 0, "changed_columns": [], "first_change": None}
    assert (ev["train_rows"], ev["holdout_rows"]) == (42000, 18000)


def test_report_hash_is_modelguards(allowed_run):
    manifest_hash = allowed_run.manifest.data.dataset_hash
    assert allowed_run.report.data.dataset_hash == manifest_hash


@pytest.fixture
def dumped_run(toy, tmp_path, monkeypatch):
    """A toy run with TOY_DUMP_ENV on: (workdir, records of every owner command)."""
    dump = tmp_path / "env.jsonl"
    monkeypatch.setenv("TOY_DUMP_ENV", str(dump))
    workdir = (tmp_path / "work").resolve()
    _run(toy, workdir)
    return workdir, _records(dump)


def test_owner_commands_never_see_private_dir_or_holdout_labels(dumped_run):
    workdir, records = dumped_run
    private = str(workdir / "private")
    assert [r["step"] for r in records] == ["fetch", "features", "features", "features", "train"]
    assert [r["argv"][2] for r in records[1:4]] == ["fit", "transform", "transform"]
    for rec in records:
        assert private not in rec["cwd"]
        assert all(private not in a for a in rec["argv"])
        assert all(private not in v for v in rec["env"].values()), rec["step"]
    fit, early, full = records[1:4]
    assert "y" in fit["raw_headers"]["toy.csv"].split(",")
    for rec in (early, full):
        assert rec["raw_headers"] == {"toy.csv": "t,x1,x2,seg", "toy_extra.csv": "t,x3"}


def test_each_owner_step_sees_only_its_own_raw_dir(dumped_run):
    workdir, records = dumped_run
    fit, early, full, train = records[1:5]
    assert fit["env"]["MODELGUARD_RAW_DIR"] == str(workdir / "owner" / "raw-train")
    assert early["env"]["MODELGUARD_RAW_DIR"] == str(workdir / "owner" / "raw-holdout-early")
    assert full["env"]["MODELGUARD_RAW_DIR"] == str(workdir / "owner" / "raw-holdout")
    for rec in (fit, early, full):
        others = {"raw", "raw-train", "raw-holdout", "raw-holdout-early"} - {Path(rec["env"]["MODELGUARD_RAW_DIR"]).name}
        assert not others & set(rec["owner_files"]), rec["argv"]
    assert "MODELGUARD_RAW_DIR" not in train["env"]
    assert not {"raw", "raw-train", "raw-holdout", "raw-holdout-early"} & set(os.listdir(workdir / "owner"))


def test_feature_runs_get_fresh_isolated_dirs(dumped_run):
    workdir, records = dumped_run
    scratch = workdir / "scratch"
    dirs = []
    for rec in records[1:4]:
        for var in ("TMPDIR", "HOME", "XDG_CACHE_HOME"):
            assert Path(rec["env"][var]).parent.parent == scratch, (rec["argv"], var)
            dirs.append(rec["env"][var])
    assert len(set(dirs)) == 9
    for rec in (records[0], records[4]):
        assert rec["env"]["HOME"] == os.environ["HOME"]
        assert rec["env"].get("TMPDIR") == os.environ.get("TMPDIR")
    assert not scratch.exists() or not any(scratch.iterdir())  # removed after each run


def test_state_dir_given_to_feature_runs_only(dumped_run):
    workdir, records = dumped_run
    state = str(workdir / "owner" / "feature-state")
    assert [r["env"].get("MODELGUARD_FEATURE_STATE_DIR") for r in records] == [None, state, state, state, None]


def test_early_output_is_gone_before_the_full_run(dumped_run):
    _, records = dumped_run
    early, full = records[2], records[3]
    early_name = Path(early["env"]["MODELGUARD_FEATURES_PATH"]).name
    assert early_name != Path(full["env"]["MODELGUARD_FEATURES_PATH"]).name
    assert early_name not in full["owner_files"]


def test_train_step_sees_no_holdout_features(dumped_run):
    workdir, records = dumped_run
    owner_files = set(os.listdir(workdir / "owner"))
    assert not {"features-holdout.parquet", "features-holdout-early.parquet", "features-train.parquet"} & owner_files


def _assert_past_only_deny(decision):
    assert decision.allow is False
    assert {v.rule for v in decision.violations} == {"evaluation"}
    (violation,) = decision.violations
    assert "column leak" in violation.msg and "(9000 rows, 1 columns)" in violation.msg
    # The row key stays in report.json and the validation report, never in the message.
    assert "42000" not in violation.msg


def test_leaky_transform_is_recorded_as_failed_and_denied(toy, tmp_path, monkeypatch):
    monkeypatch.setenv("TOY_MODE", "leaky-transform")
    result = _run(toy, tmp_path / "work")
    pc = result.report.model_dump()["evaluation"]["past_only_check"]
    assert (pc["passed"], pc["changed_rows"], pc["changed_columns"]) == (False, 9000, ["leak"])
    assert pc["first_change"] == {"key": "42000", "column": "leak"}
    _assert_past_only_deny(result.decision)


def test_cached_transform_would_hide_the_leak_without_isolation(tmp_path):
    # Run the cached transform by hand, twice, sharing HOME/TMPDIR/XDG_CACHE_HOME:
    # the full run reuses the early run's rows, so the leak would go unseen.
    from modelguard.rawsplit import CUT_FRACTION, split_raw
    from modelguard.manifest import TableRef

    raw = tmp_path / "raw"
    raw.mkdir()
    subprocess.run([sys.executable, str(TOY / "toy.py"), "fetch"], check=True,
                   env={**os.environ, "MODELGUARD_RAW_DIR": str(raw)})
    split_raw(raw, event_table=TableRef(file="toy.csv", key="t"),
              joined_tables=[TableRef(file="toy_extra.csv", key="t")], time_column="t", label_column="y",
              train_fraction=0.7, cut_fraction=CUT_FRACTION, train_dir=tmp_path / "train",
              holdout_dir=tmp_path / "holdout", early_dir=tmp_path / "early", events_path=tmp_path / "ev.parquet")
    state = tmp_path / "state"
    state.mkdir()
    (state / "state.json").write_text("{}")
    shared = {v: str(tmp_path / v.lower()) for v in ("HOME", "TMPDIR", "XDG_CACHE_HOME")}
    for d in shared.values():
        Path(d).mkdir()
    outputs = {}
    for name in ("early", "holdout"):
        out = tmp_path / f"{name}.parquet"
        env = {**os.environ, **shared, "TOY_MODE": "cached-transform", "MODELGUARD_RAW_DIR": str(tmp_path / name),
               "MODELGUARD_FEATURE_STATE_DIR": str(state), "MODELGUARD_FEATURES_PATH": str(out)}
        env.pop("TOY_DUMP_ENV", None)
        subprocess.run([sys.executable, str(TOY / "toy.py"), "features", "transform"], check=True, env=env)
        outputs[name] = pd.read_parquet(out).set_index("t")
    early, full = outputs["early"], outputs["holdout"]
    assert len(early) == 9000 and len(full) == 18000
    assert (full.loc[early.index, "leak"] == early["leak"]).all()  # the cache hid the leak
    assert full["leak"].nunique() == 2  # later rows got the full-holdout mean


def test_cached_transform_is_caught_through_modelguard(toy, tmp_path, monkeypatch):
    monkeypatch.setenv("TOY_MODE", "cached-transform")
    result = _run(toy, tmp_path / "work")
    pc = result.report.model_dump()["evaluation"]["past_only_check"]
    assert (pc["passed"], pc["changed_columns"]) == (False, ["leak"])
    assert pc["first_change"] == {"key": "42000", "column": "leak"}
    _assert_past_only_deny(result.decision)


@pytest.mark.parametrize(
    ("change", "mode", "message"),
    [
        ({}, "state-write", "transform modified the fitted state (features-transform-early)"),
        ({"training.features.transform": "exit 3"}, None, "features-transform-early command failed (exit 3)"),
    ],
    ids=["state-write", "transform-fails"],
)
def test_transform_errors_leave_the_workdir_deletable(tmp_path, monkeypatch, capsys, change, mode, message):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    if mode:
        monkeypatch.setenv("TOY_MODE", mode)
    manifest = _copy_toy(tmp_path / "toy", **change)
    workdir = tmp_path / "work"
    assert _cli(manifest, workdir) == 2
    assert message in capsys.readouterr().err
    shutil.rmtree(workdir)  # Review Focus 4: the frozen state was thawed


def test_label_in_transform_output_is_pipeline_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    # A careless transform makes up a label column (the holdout it gets has none).
    manifest = _copy_toy(tmp_path / "toy")
    toy = manifest.parent / "toy.py"
    toy.write_text(toy.read_text().replace(
        '    df.to_parquet(os.environ["MODELGUARD_FEATURES_PATH"], index=False)\n',
        '    if action == "transform":\n        df["y"] = 0\n'
        '    df.to_parquet(os.environ["MODELGUARD_FEATURES_PATH"], index=False)\n', 1))
    assert _cli(manifest, tmp_path / "work") == 2
    assert "must not contain the label column 'y'" in capsys.readouterr().err


def test_deny_records_but_does_not_register(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    manifest = _copy_toy(tmp_path / "toy", **{"requirements.min_auc": 0.99})
    r = _run(manifest, tmp_path / "work", register=True)
    assert r.decision.allow is False
    assert "performance" in {v.rule for v in r.decision.violations}
    client = MlflowClient()
    run_id = client.search_runs([client.get_experiment_by_name("toy-model").experiment_id])[0].info.run_id
    assert "modelguard/decision.json" in {a.path for a in client.list_artifacts(run_id, "modelguard")}
    assert client.get_run(run_id).data.tags["modelguard.allow"] == "false"
    assert client.search_registered_models() == []


def test_allow_without_register_flag_does_not_register(toy, tmp_path):
    assert _run(toy, tmp_path / "work").decision.allow is True
    assert MlflowClient().search_registered_models() == []


def test_missing_threshold_denies_on_evaluation_only(toy, tmp_path, monkeypatch):
    monkeypatch.setenv("TOY_MODE", "no-threshold")
    d = _run(toy, tmp_path / "work").decision
    assert {v.rule for v in d.violations} == {"evaluation"}
    assert len(d.violations) == 1
    assert len(d.checks_skipped) == 3


def test_zip_next_to_csv_keeps_hash(toy, tmp_path, monkeypatch):
    monkeypatch.setenv("TOY_MODE", "zip")
    assert _run(toy, tmp_path / "work").decision.allow is True


# --- exit 2 ---------------------------------------------------------------------


def _cli(manifest: Path, workdir: Path, *extra: str) -> int:
    return main(["run", "--manifest", str(manifest), "--workdir", str(workdir), *extra])


@pytest.mark.parametrize(
    ("change", "mode", "message"),
    [
        ({"training.fetch": "exit 3"}, None, "fetch command failed (exit 3)"),
        ({"training.fetch": "true"}, None, "no CSV"),
        ({}, "no-uri", "did not write a model URI"),
        ({}, "bad-shape", "N×2"),
    ],
    ids=["failing-command", "no-csv", "no-uri", "bad-shape"],
)
def test_pipeline_failures_exit_2(tmp_path, monkeypatch, capsys, change, mode, message):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    if mode:
        monkeypatch.setenv("TOY_MODE", mode)
    manifest = _copy_toy(tmp_path / "toy", **change)
    assert _cli(manifest, tmp_path / "work") == 2
    captured = capsys.readouterr()
    assert message in captured.err
    assert captured.out == ""


def test_non_empty_workdir_exit_2(toy, tmp_path, capsys):
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "stale.parquet").write_text("x")
    assert _cli(toy, workdir) == 2
    assert "must be empty" in capsys.readouterr().err


def test_tracking_uri_required(toy, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MLFLOW_TRACKING_URI")
    assert _cli(toy, tmp_path / "work") == 2
    assert "MLFLOW_TRACKING_URI" in capsys.readouterr().err


def test_timeout_is_pipeline_error(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    manifest = _copy_toy(tmp_path / "toy", **{"training.fetch": "sleep 5"})
    with pytest.raises(PipelineError, match="timed out"):
        _run(manifest, tmp_path / "work", timeouts=Timeouts(fetch_s=0.5))


# --- CLI ------------------------------------------------------------------------


def test_cli_run_writes_step_summary(toy, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("MODELGUARD_COMMIT", "deadbeef")
    assert _cli(toy, tmp_path / "work") == 0
    assert capsys.readouterr().out.startswith("ALLOW  toy-model 0.1.0  (tier 3)")
    text = summary.read_text()
    assert "## ModelGuard: ALLOW toy-model 0.1.0 (tier 3)" in text
    assert "| ROC-AUC |" in text
    assert "ModelGuard `deadbeef`" in text
    assert "registered" not in text
    assert "registered" not in capsys.readouterr().err


def test_cli_run_register_prints_and_summarises_registration(toy, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert _cli(toy, tmp_path / "work", "--register") == 0
    line = "registered toy-model v1, alias production"
    out = capsys.readouterr()
    assert line in out.err.splitlines()
    assert line not in out.out  # stdout stays the decision (valid JSON with --format json)
    assert f"\n{line}\n" in summary.read_text()


def test_cli_run_deny_with_register_prints_no_registration(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    manifest = _copy_toy(tmp_path / "toy", **{"model.validator": "toy-owner"})
    assert _cli(manifest, tmp_path / "work", "--register") == 1
    assert "registered" not in capsys.readouterr().err
    assert "registered" not in summary.read_text()


def test_cli_run_error_writes_step_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    manifest = _copy_toy(tmp_path / "toy", **{"training.fetch": "exit 3"})
    assert _cli(manifest, tmp_path / "work") == 2
    assert summary.read_text().startswith("## ModelGuard: ERROR")


# --- outcome.json and the validation report (0.4) ----------------------------------


def test_cli_run_allow_writes_outcome_and_validation_report(toy, tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    outcome = tmp_path / "out" / "outcome.json"
    assert _cli(toy, tmp_path / "work", "--outcome", str(outcome)) == 0
    data = json.loads(outcome.read_text())
    assert (data["exit_code"], data["error_kind"], data["registered"], data["run_attempt"]) == (0, None, None, 2)
    assert data["model"] == {"name": "toy-model", "version": "0.1.0", "risk_tier": 3}
    report = (tmp_path / "work" / "validation-report.md").read_text()
    assert report.startswith("## ModelGuard: ALLOW toy-model 0.1.0 (tier 3)\n")
    assert "### Provenance" in report
    assert f"- Decided at: {data['decided_at']}" in report
    text = summary.read_text()
    assert text.startswith("## ModelGuard: ALLOW toy-model 0.1.0 (tier 3)\n")
    assert "## Provenance" in text
    assert text == report


def test_cli_run_register_records_the_version_in_outcome(toy, tmp_path):
    outcome = tmp_path / "outcome.json"
    assert _cli(toy, tmp_path / "work", "--register", "--outcome", str(outcome)) == 0
    assert json.loads(outcome.read_text())["registered"] == "1"
    assert "\nregistered toy-model v1, alias production\n" in (tmp_path / "work" / "validation-report.md").read_text()


def test_cli_run_deny_outcome(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    manifest = _copy_toy(tmp_path / "toy", **{"model.validator": "toy-owner"})
    outcome = tmp_path / "outcome.json"
    assert _cli(manifest, tmp_path / "work", "--outcome", str(outcome)) == 1
    data = json.loads(outcome.read_text())
    assert (data["exit_code"], data["error_kind"]) == (1, None)
    assert (tmp_path / "work" / "validation-report.md").read_text().startswith("## ModelGuard: DENY")


def test_cli_run_error_outcome_has_kind_and_no_message(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    manifest = _copy_toy(tmp_path / "toy", **{"training.fetch": "exit 3"})
    outcome = tmp_path / "outcome.json"
    assert _cli(manifest, tmp_path / "work", "--outcome", str(outcome)) == 2
    text = outcome.read_text()
    data = json.loads(text)
    assert (data["exit_code"], data["error_kind"], data["registered"]) == (2, "pipeline", None)
    assert data["model"] == {"name": "toy-model", "version": "0.1.0", "risk_tier": 3}
    assert "exit 3" not in text and "fetch" not in text
    assert summary.read_text().startswith("## ModelGuard: ERROR")
    assert not (tmp_path / "work" / "validation-report.md").exists()


def test_cli_run_bad_manifest_outcome_has_no_model(tmp_path):
    bad = tmp_path / "model.yaml"
    bad.write_text("model: [")
    outcome = tmp_path / "outcome.json"
    assert _cli(bad, tmp_path / "work", "--outcome", str(outcome)) == 2
    data = json.loads(outcome.read_text())
    assert (data["exit_code"], data["error_kind"], data["model"]) == (2, "input", None)


def test_cli_run_unexpected_error_outcome(toy, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr("modelguard.pipeline.run_pipeline", boom)
    outcome = tmp_path / "outcome.json"
    assert _cli(toy, tmp_path / "work", "--outcome", str(outcome)) == 2
    text = outcome.read_text()
    assert json.loads(text)["error_kind"] == "unexpected"
    assert "kaboom" not in text


def test_check_does_not_import_pipeline_deps():
    code = (
        "import modelguard.cli, sys; "
        "bad = {'pandas', 'numpy', 'mlflow', 'sklearn', 'pyarrow', 'boto3'} & set(sys.modules); "
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# --- final review fixes (I1, I2, I4) ---------------------------------------------


def test_unwritable_summary_never_turns_an_error_into_deny(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "missing-dir" / "summary.md"))
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    assert _cli(_copy_toy(tmp_path / "toy"), tmp_path / "work") == 2


def test_unwritable_summary_keeps_allow(toy, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "missing-dir" / "summary.md"))
    assert _cli(toy, tmp_path / "work") == 0
    assert "cannot write the job summary" in capsys.readouterr().err


def test_sigterm_stops_owner_commands(tmp_path):
    import os
    import signal

    from conftest import process_gone, wait_for_text

    manifest = _copy_toy(tmp_path / "toy", **{"training.fetch": "sleep 60 & echo $! > child.pid; wait"})
    env = {**os.environ, "MLFLOW_TRACKING_URI": f"sqlite:///{tmp_path}/mlflow.db"}
    outcome = tmp_path / "outcome.json"
    proc = subprocess.Popen(
        [sys.executable, "-m", "modelguard", "run", "--manifest", str(manifest), "--workdir", str(tmp_path / "work"),
         "--outcome", str(outcome)],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    pid = int(wait_for_text(tmp_path / "toy" / "child.pid", seconds=30))
    proc.send_signal(signal.SIGTERM)
    code = proc.wait(timeout=10)
    assert code not in (0, 1)  # an interrupted run is never allow or deny
    assert process_gone(pid), "owner command survived SIGTERM"
    data = json.loads(outcome.read_text())
    assert (data["exit_code"], data["error_kind"]) == (code, "cancelled")


def test_report_lists_segments(allowed_run):
    evaluation = json.loads(allowed_run.report_path.read_text())["evaluation"]
    assert {s["value"] for s in evaluation["segments"]} == {"a", "b", "c"}
    assert evaluation["excluded_segments"] == {"count": 0, "rows": 0, "values": [], "unlisted": 0}
