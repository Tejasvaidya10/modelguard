"""A toy model repo for ModelGuard's self-test: `python toy.py fetch|features fit|features transform|train`.

The data generator uses only Python's `random` and + - * % min/max <, so the CSV
bytes (and the pinned dataset hash) are identical on every platform.

TOY_MODE switches on failure modes for the tests: zip (also leave an archive
next to the CSVs), no-threshold, bad-shape, no-uri, and for transform:
leaky-transform (a holdout-wide mean, so early rows change when later rows are
added), cached-transform (the same leak, plus a cache under XDG_CACHE_HOME,
HOME/.cache and TMPDIR that a later run reuses), and state-write (writes into
the fitted state). TOY_DUMP_ENV appends each step's cwd, argv, environment, raw
CSV headers and the files next to its features output to a JSON-lines file.
"""

from __future__ import annotations

import csv
import json
import os
import random
import sys
import tempfile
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
    # A joined table keyed by t: every third event, plus 5 rows matching no event.
    with open(raw / "toy_extra.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "x3"])
        for t in range(0, ROWS, 3):
            w.writerow([t, (t * 7) % 11])
        for t in range(ROWS, ROWS + 5):
            w.writerow([t, 0])
    if os.environ.get("TOY_MODE") == "zip":
        with zipfile.ZipFile(raw / "toy.csv.zip", "w") as z:
            z.write(raw / "toy.csv", "toy.csv")


CACHE_NAME = "toy-transform-cache.parquet"


def _read_raw():
    import pandas as pd

    raw = Path(os.environ["MODELGUARD_RAW_DIR"])
    return pd.read_csv(raw / "toy.csv").merge(pd.read_csv(raw / "toy_extra.csv"), on="t", how="left")


def _apply_cache(df):
    """Reuse any cached row by t, then cache this run's rows: the state a transform must not keep."""
    import pandas as pd

    dirs = [os.environ.get("XDG_CACHE_HOME"), str(Path.home() / ".cache"), tempfile.gettempdir()]
    paths = [Path(d) / CACHE_NAME for d in dirs if d]
    df = df.set_index("t")
    for path in paths:
        if path.is_file():
            cached = pd.read_parquet(path).set_index("t")
            common = df.index.intersection(cached.index)
            df.loc[common] = cached.loc[common, df.columns]
    df = df.reset_index()
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
    return df


def features() -> None:
    action = sys.argv[2]
    df = _read_raw()
    state = Path(os.environ["MODELGUARD_FEATURE_STATE_DIR"])
    if action == "fit":
        (state / "state.json").write_text(json.dumps({"rows": len(df)}))
    elif action == "transform":
        json.loads((state / "state.json").read_text())  # the fitted state is readable
        mode = os.environ.get("TOY_MODE", "")
        if mode in ("leaky-transform", "cached-transform"):
            df["leak"] = df["x1"].mean()
        if mode == "cached-transform":
            df = _apply_cache(df)
        if mode == "state-write":
            state.chmod(0o755)
            (state / "extra.json").write_text("{}")
    else:
        sys.exit(f"usage: toy.py features fit|transform (got {action!r})")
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
        record = {"step": step, "cwd": os.getcwd(), "argv": sys.argv, "env": dict(os.environ)}
        raw = os.environ.get("MODELGUARD_RAW_DIR")
        if raw and step != "fetch":
            record["raw_headers"] = {
                p.name: p.read_text().splitlines()[0] for p in sorted(Path(raw).glob("*.csv"))
            }
        out = os.environ.get("MODELGUARD_FEATURES_PATH")
        if out:
            record["owner_files"] = sorted(p.name for p in Path(out).parent.iterdir())
        with open(dump, "a") as f:
            f.write(json.dumps(record) + "\n")
    {"fetch": fetch, "features": features, "train": train}[step]()


if __name__ == "__main__":
    main()
