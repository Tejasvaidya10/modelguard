"""MLflow helpers against a real, temporary SQLite tracking store."""

from __future__ import annotations

import mlflow
import numpy as np
import pandas as pd
import pytest
from mlflow import MlflowClient

from modelguard.errors import PipelineError
from modelguard.registry import (
    load_owner_model,
    prepare_experiment,
    record_decision,
    register_production,
    registration_line,
    require_tracking_uri,
)

TAGS = {
    "modelguard.allow": "true",
    "modelguard.policy_digest": "sha256:abc",
    "modelguard.opa_version": "1.23.0",
    "modelguard.commit": "abc123",
}


class Half(mlflow.pyfunc.PythonModel):
    def predict(self, context, model_input, params=None):
        return np.full(len(model_input), 0.5)


@pytest.fixture
def tracking(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path}/mlflow.db")
    prepare_experiment("toy", tmp_path / "mlartifacts")
    mlflow.set_experiment("toy")
    return tmp_path


def _log(metadata=None):
    with mlflow.start_run() as run:
        info = mlflow.pyfunc.log_model(name="model", python_model=Half(), metadata=metadata)
    return run.info.run_id, info.model_uri


def test_require_tracking_uri_unset(monkeypatch):
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    with pytest.raises(PipelineError, match="MLFLOW_TRACKING_URI"):
        require_tracking_uri()


def test_require_tracking_uri_blank(monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "  ")
    with pytest.raises(PipelineError, match="MLFLOW_TRACKING_URI"):
        require_tracking_uri()


def test_prepare_experiment_local_artifact_location(tracking):
    prepare_experiment("toy", tracking / "mlartifacts")  # second call is a no-op
    exp = MlflowClient().get_experiment_by_name("toy")
    assert exp.artifact_location == (tracking / "mlartifacts").as_uri()


def test_load_owner_model_reads_metadata_and_run(tracking):
    run_id, uri = _log(metadata={"decision_threshold": 0.3})
    model = load_owner_model(uri)
    assert model.uri == uri
    assert model.run_id == run_id
    assert model.metadata == {"decision_threshold": 0.3}
    assert len(model.predict(pd.DataFrame({"a": [1, 2]}))) == 2


def test_load_missing_model_raises(tracking):
    with pytest.raises(PipelineError, match="cannot load model"):
        load_owner_model("models:/m-doesnotexist")


def test_record_decision_logs_artifacts_and_tags(tracking):
    run_id, _ = _log()
    report, decision = tracking / "report.json", tracking / "decision.json"
    report.write_text("{}")
    decision.write_text('{"allow": true}')
    record_decision(run_id, report_path=report, decision_path=decision, tags=TAGS)
    client = MlflowClient()
    assert {a.path for a in client.list_artifacts(run_id, "modelguard")} == {
        "modelguard/report.json", "modelguard/decision.json",
    }
    assert client.get_run(run_id).data.tags["modelguard.allow"] == "true"


def test_register_production_sets_alias_and_tags(tracking):
    _, uri = _log()
    assert register_production(uri, name="toy", tags=TAGS) == "1"
    version = MlflowClient().get_model_version_by_alias("toy", "production")
    assert str(version.version) == "1"  # MLflow 3.18 returns an int here
    assert version.tags["modelguard.policy_digest"] == "sha256:abc"


def test_registration_line_text():
    assert registration_line("sentrynet-fraud", "3") == "registered sentrynet-fraud v3, alias production"
