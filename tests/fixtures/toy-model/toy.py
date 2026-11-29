"""A toy model repo for ModelGuard's self-test: `python toy.py fetch|features|train`.

The data generator uses only Python's `random` and + - * min/max <, so the CSV
bytes (and the pinned dataset hash) are identical on every platform.

TOY_MODE switches on failure modes for the tests: zip (also leave an archive
next to the CSV), no-threshold, bad-shape, no-uri. TOY_DUMP_ENV appends each
step's cwd, argv, and environment to a JSON-lines file.
"""

from __future__ import annotations

import csv
import json
import os
import random
import sys
import zipfile
from pathlib import Path

ROWS = 60_000
FEATURES = ["x1", "x2"]
COST_FP, COST_FN = 1.0, 5.0


def fetch() -> None:
    raw = Path(os.environ["MODELGUARD_RAW_DIR"])
    rng = random.Random(7)
    with open(raw / "toy.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "x1", "x2", "seg", "y"])
        for t in range(ROWS):
            x1 = 4 * rng.random() - 2
            x2 = 4 * rng.random() - 2
            seg = "abc"[int(3 * rng.random())]
            p = min(max(0.10 + 0.15 * x1 - 0.08 * x2, 0.0), 1.0)
            w.writerow([t, f"{x1:.6f}", f"{x2:.6f}", seg, 1 if rng.random() < p else 0])
    if os.environ.get("TOY_MODE") == "zip":
        with zipfile.ZipFile(raw / "toy.csv.zip", "w") as z:
            z.write(raw / "toy.csv", "toy.csv")


def features() -> None:
    import pandas as pd

    df = pd.read_csv(Path(os.environ["MODELGUARD_RAW_DIR"]) / "toy.csv")
    df.to_parquet(os.environ["MODELGUARD_FEATURES_PATH"], index=False)


def _cost_threshold(y, scores) -> float:
    import numpy as np

    best_t, best_cost = 0.5, float("inf")
    for t in np.linspace(0.01, 0.99, 99):
        flagged = scores >= t
        cost = COST_FP * (flagged & (y == 0)).sum() + COST_FN * (~flagged & (y == 1)).sum()
        if cost < best_cost:
            best_t, best_cost = float(t), cost
    return best_t


def train() -> None:
    import mlflow
    import numpy as np
    import pandas as pd
    from sklearn.linear_model import LogisticRegression

    mode = os.environ.get("TOY_MODE", "")
    df = pd.read_parquet(os.environ["MODELGUARD_TRAIN_PATH"])
    cutoff = df["t"].quantile(0.8)
    fit, val = df[df["t"] <= cutoff], df[df["t"] > cutoff]
    first = LogisticRegression().fit(fit[FEATURES], fit["y"])
    threshold = _cost_threshold(val["y"].to_numpy(), first.predict_proba(val[FEATURES])[:, 1])
    clf = LogisticRegression().fit(df[FEATURES], df["y"])

    metadata = {
        "decision_threshold": round(threshold, 4),
        "threshold_selection": {
            "method": "min_expected_cost", "cost_fp": COST_FP, "cost_fn": COST_FN,
            "selected_on": "last 20% of the training data by t",
        },
    }
    if mode == "no-threshold":
        del metadata["decision_threshold"]

    class ToyModel(mlflow.pyfunc.PythonModel):
        def __init__(self, model, bad_shape):
            self.model, self.bad_shape = model, bad_shape

        def predict(self, context, model_input, params=None):
            if self.bad_shape:
                return np.zeros((len(model_input), 3))
            return self.model.predict_proba(model_input[FEATURES])[:, 1]

    mlflow.set_experiment(os.environ["MLFLOW_EXPERIMENT_NAME"])
    with mlflow.start_run():
        info = mlflow.pyfunc.log_model(
            name="model",
            python_model=ToyModel(clf, mode == "bad-shape"),
            metadata=metadata,
            pip_requirements=["mlflow", "scikit-learn", "pandas", "numpy"],
        )
    if mode != "no-uri":
        Path(os.environ["MODELGUARD_MODEL_URI_FILE"]).write_text(info.model_uri)


def main() -> None:
    step = sys.argv[1]
    dump = os.environ.get("TOY_DUMP_ENV")
    if dump:
        with open(dump, "a") as f:
            f.write(json.dumps({"step": step, "cwd": os.getcwd(), "argv": sys.argv, "env": dict(os.environ)}) + "\n")
    {"fetch": fetch, "features": features, "train": train}[step]()


if __name__ == "__main__":
    main()
