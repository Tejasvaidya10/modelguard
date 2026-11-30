"""MLflow: load the owner's model, record the decision, and register on allow.

ModelGuard never calls mlflow.set_tracking_uri: MLflow reads
MLFLOW_TRACKING_URI from the environment, which `modelguard run` requires,
so the owner's train command and ModelGuard always use the same store.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from modelguard.errors import PipelineError

DECISION_TAGS = ("modelguard.allow", "modelguard.policy_digest", "modelguard.opa_version", "modelguard.commit")
PRODUCTION_ALIAS = "production"
LOCAL_SCHEMES = ("sqlite:", "file:")


@dataclass(frozen=True)
class OwnerModel:
    uri: str
    run_id: str
    predict: Callable[[Any], Any]
    metadata: dict[str, Any] | None


def require_tracking_uri() -> str:
    uri = os.environ.get("MLFLOW_TRACKING_URI", "").strip()
    if not uri:
        raise PipelineError("MLFLOW_TRACKING_URI must be set for modelguard run")
    return uri


def prepare_experiment(name: str, artifact_dir: Path) -> None:
    """Create the experiment the owner logs into, if missing.

    With a local tracking store, artifacts go under the workdir rather than
    wherever the owner's command happens to run.
    """
    from mlflow import MlflowClient

    client = MlflowClient()
    if client.get_experiment_by_name(name) is not None:
        return
    local = require_tracking_uri().startswith(LOCAL_SCHEMES)
    client.create_experiment(name, artifact_location=Path(artifact_dir).as_uri() if local else None)


def load_owner_model(uri: str) -> OwnerModel:
    import mlflow

    try:
        model = mlflow.pyfunc.load_model(uri)
    except Exception as e:  # noqa: BLE001 - MLflow raises many types; all mean "cannot load"
        raise PipelineError(f"cannot load model {uri} ({type(e).__name__}: {e})") from e
    run_id = model.metadata.run_id
    if not run_id:
        raise PipelineError(f"model {uri} was not logged inside an MLflow run")
    return OwnerModel(uri=uri, run_id=run_id, predict=model.predict, metadata=model.metadata.metadata)


def record_decision(run_id: str, *, report_path: Path, decision_path: Path, tags: Mapping[str, str]) -> None:
    from mlflow import MlflowClient

    client = MlflowClient()
    try:
        client.log_artifact(run_id, str(report_path), "modelguard")
        client.log_artifact(run_id, str(decision_path), "modelguard")
        for key, value in tags.items():
            client.set_tag(run_id, key, value)
    except Exception as e:  # noqa: BLE001
        raise PipelineError(f"cannot record the decision on MLflow run {run_id} ({type(e).__name__}: {e})") from e


def registration_line(name: str, version: str) -> str:
    """The line `modelguard run` prints and adds to the job summary after registering."""
    return f"registered {name} v{version}, alias {PRODUCTION_ALIAS}"


def register_production(model_uri: str, *, name: str, tags: Mapping[str, str]) -> str:
    import mlflow
    from mlflow import MlflowClient

    try:
        version = mlflow.register_model(model_uri, name, tags=dict(tags))
        MlflowClient().set_registered_model_alias(name, PRODUCTION_ALIAS, version.version)
    except Exception as e:  # noqa: BLE001
        raise PipelineError(f"cannot register {model_uri} as {name}@{PRODUCTION_ALIAS} ({type(e).__name__}: {e})") from e
    return str(version.version)
