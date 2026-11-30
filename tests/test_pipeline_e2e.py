"""`modelguard run` end to end: the toy model repo through every pipeline step.

The toy's commands run with this interpreter (which has the pipeline extra)
instead of `uv run`, against a temporary SQLite MLflow store. The real
`uv run` path is exercised by the self-test workflow.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from mlflow import MlflowClient

from conftest import POLICIES, REPO_ROOT
from modelguard.cli import main
from modelguard.commands import Timeouts
from modelguard.errors import PipelineError
from modelguard.pipeline import run_pipeline

TOY = REPO_ROOT / "tests" / "fixtures" / "toy-model"


def _copy_toy(dest: Path, **manifest_changes) -> Path:
    """Copy the toy repo, run its commands with this Python, apply manifest changes."""
    shutil.copytree(TOY, dest, ignore=shutil.ignore_patterns(".venv"))
    manifest = yaml.safe_load((dest / "model.yaml").read_text())
    for step, command in manifest["training"].items():
        manifest["training"][step] = command.replace("uv run python", shlex.quote(sys.executable))
    for path, value in manifest_changes.items():
        section, key = path.split(".")
        manifest[section][key] = value
    (dest / "model.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    return dest / "model.yaml"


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


def test_report_hash_is_modelguards(allowed_run):
    manifest_hash = allowed_run.manifest.data.dataset_hash
    assert allowed_run.report.data.dataset_hash == manifest_hash


def test_owner_commands_never_see_private_dir(toy, tmp_path, monkeypatch):
    dump = tmp_path / "env.jsonl"
    monkeypatch.setenv("TOY_DUMP_ENV", str(dump))
    workdir = tmp_path / "work"
    _run(toy, workdir)
    private = str(workdir / "private")
    records = [json.loads(line) for line in dump.read_text().splitlines()]
    assert [r["step"] for r in records] == ["fetch", "features", "train"]
    for rec in records:
        assert private not in rec["cwd"]
        assert all(private not in a for a in rec["argv"])
        assert all(private not in v for v in rec["env"].values()), rec["step"]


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
    proc = subprocess.Popen(
        [sys.executable, "-m", "modelguard", "run", "--manifest", str(manifest), "--workdir", str(tmp_path / "work")],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    pid = int(wait_for_text(tmp_path / "toy" / "child.pid", seconds=30))
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) not in (0, 1)  # an interrupted run is never allow or deny
    assert process_gone(pid), "owner command survived SIGTERM"


def test_report_lists_segments(allowed_run):
    evaluation = json.loads(allowed_run.report_path.read_text())["evaluation"]
    assert {s["value"] for s in evaluation["segments"]} == {"a", "b", "c"}
    assert evaluation["excluded_segments"] == {"count": 0, "rows": 0, "values": [], "unlisted": 0}
