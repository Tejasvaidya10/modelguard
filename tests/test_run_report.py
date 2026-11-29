from __future__ import annotations

import pytest

from conftest import EXAMPLES, write_json
from modelguard.errors import InputError
from modelguard.run_report import load_report

GOLDEN_OPA_INPUT = {
    "model": {"name": "sentrynet-fraud", "version": "1.4.0"},
    "metrics": {"auc": 0.91, "latency_ms_p95": 120.0, "recall_at_threshold": 0.76, "flag_rate": 0.17},
    "drift": {"psi": 0.07},
    "data": {"dataset_hash": "sha256:" + "4e7d" * 16},
    "fairness": {"approval_rate_parity": 0.93},
    "evaluation": {
        "decision_threshold": 0.34,
        "threshold_selection": {
            "method": "min_expected_cost", "cost_fp": 5.0, "cost_fn": 100.0,
            "selected_on": "last 20% of the training data by TransactionDT",
        },
        "holdout_rows": 177162, "holdout_positives": 6125, "train_rows": 413378,
        "label_column": "isFraud", "segment_column": "card6",
        "min_segment_size": 1000, "excluded_segment_share": 0.0042,
    },
}


def test_golden_report_round_trips():
    assert load_report(EXAMPLES / "report.json").to_opa_input() == GOLDEN_OPA_INPUT


def test_null_metric_becomes_missing(tmp_path, golden_report_dict):
    golden_report_dict["metrics"]["auc"] = None
    out = load_report(write_json(tmp_path / "r.json", golden_report_dict)).to_opa_input()
    assert "auc" not in out["metrics"]
    assert out["metrics"]["latency_ms_p95"] == 120.0


def test_empty_report_loads(tmp_path):
    assert load_report(write_json(tmp_path / "r.json", {})).to_opa_input() == {}


def test_missing_section_loads(tmp_path, golden_report_dict):
    del golden_report_dict["metrics"]
    out = load_report(write_json(tmp_path / "r.json", golden_report_dict)).to_opa_input()
    assert "metrics" not in out
    assert out["drift"] == {"psi": 0.07}


def test_extra_keys_kept(tmp_path, golden_report_dict):
    golden_report_dict["metrics"]["f1"] = 0.7
    golden_report_dict["run_id"] = "abc"
    out = load_report(write_json(tmp_path / "r.json", golden_report_dict)).to_opa_input()
    assert out["metrics"]["f1"] == 0.7
    assert out["run_id"] == "abc"


def test_latency_int_accepted(tmp_path, golden_report_dict):
    golden_report_dict["metrics"]["latency_ms_p95"] = 120
    report = load_report(write_json(tmp_path / "r.json", golden_report_dict))
    assert report.metrics is not None and report.metrics.latency_ms_p95 == 120.0


REJECT = [
    ("metrics", "auc", "0.91"),
    ("metrics", "auc", True),
    ("metrics", "auc", 1.7),
    ("drift", "psi", -0.1),
    ("fairness", "approval_rate_parity", 1.2),
    ("data", "dataset_hash", "abc"),
]


@pytest.mark.parametrize(("section", "field", "value"), REJECT, ids=[f"{s}.{f}={v!r}" for s, f, v in REJECT])
def test_malformed_values_rejected(tmp_path, golden_report_dict, section, field, value):
    golden_report_dict[section][field] = value
    with pytest.raises(InputError, match=rf"{section}\.{field}"):
        load_report(write_json(tmp_path / "r.json", golden_report_dict))


@pytest.mark.parametrize(
    "text",
    ['{"drift": {"psi": NaN}}', '{"metrics": {"auc": Infinity}}', '{"metrics": {"f1": -Infinity}}'],
    ids=["nan-psi", "inf-auc", "neg-inf-extra-key"],
)
def test_non_finite_anywhere_rejected(tmp_path, text):
    path = tmp_path / "r.json"
    path.write_text(text)
    with pytest.raises(InputError, match="non-finite"):
        load_report(path)


def test_non_object_root_rejected(tmp_path):
    path = tmp_path / "r.json"
    path.write_text("[1, 2]")
    with pytest.raises(InputError):
        load_report(path)


def test_invalid_json_rejected(tmp_path):
    path = tmp_path / "r.json"
    path.write_text("{")
    with pytest.raises(InputError):
        load_report(path)


def test_missing_file_rejected(tmp_path):
    with pytest.raises(InputError):
        load_report(tmp_path / "nope.json")


# --- final-review fixes (I1, I3, I4) -------------------------------------------


def test_non_utf8_report_rejected(tmp_path):
    path = tmp_path / "r.json"
    path.write_bytes(b'{"run_id": "\xff"}')
    with pytest.raises(InputError, match="UTF-8"):
        load_report(path)


def test_deeply_nested_report_rejected(tmp_path):
    path = tmp_path / "r.json"
    path.write_text('{"x": ' + "[" * 100_000 + "]" * 100_000 + "}")
    with pytest.raises(InputError):
        load_report(path)


def test_duplicate_keys_rejected(tmp_path):
    # A reader sees the failing 0.40 first; json.loads would silently keep 0.91.
    path = tmp_path / "r.json"
    path.write_text('{"metrics": {"auc": 0.40, "auc": 0.91}}')
    with pytest.raises(InputError, match="duplicate key 'auc'"):
        load_report(path)


def test_null_fairness_value_becomes_missing(tmp_path, golden_report_dict):
    # e.g. the trainer can't compute parity (division by zero) and writes null:
    # that is "missing" -> policy deny (exit 1), not a schema error (exit 2).
    golden_report_dict["fairness"]["approval_rate_parity"] = None
    out = load_report(write_json(tmp_path / "r.json", golden_report_dict)).to_opa_input()
    assert "approval_rate_parity" not in out.get("fairness", {})


# --- Phase 2: evaluation section and threshold metrics ----------------------


def _load(tmp_path, data):
    return load_report(write_json(tmp_path / "r.json", data))


def test_example_report_evaluation_section():
    r = load_report(EXAMPLES / "report.json")
    assert r.evaluation.decision_threshold == 0.34
    assert r.evaluation.holdout_rows == 177162
    assert r.evaluation.threshold_selection["cost_fn"] == 100.0
    assert r.metrics.recall_at_threshold == 0.76


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("holdout_rows", 1.5),
        ("holdout_rows", "10"),
        ("holdout_rows", True),
        ("decision_threshold", 1.5),
        ("decision_threshold", "0.34"),
        ("excluded_segment_share", 1.2),
        ("min_segment_size", 0),
    ],
)
def test_evaluation_field_types(tmp_path, golden_report_dict, field, value):
    golden_report_dict["evaluation"][field] = value
    with pytest.raises(InputError, match=f"evaluation.{field}"):
        _load(tmp_path, golden_report_dict)


def test_threshold_selection_rejects_nested(tmp_path, golden_report_dict):
    golden_report_dict["evaluation"]["threshold_selection"] = {"method": "x", "weights": {"fp": 1}}
    with pytest.raises(InputError, match="threshold_selection"):
        _load(tmp_path, golden_report_dict)


def test_threshold_selection_accepts_scalars(tmp_path, golden_report_dict):
    selection = {"method": "fixed", "value": 0.5, "rounds": 3, "tuned": False, "note": "n"}
    golden_report_dict["evaluation"]["threshold_selection"] = selection
    assert _load(tmp_path, golden_report_dict).to_opa_input()["evaluation"]["threshold_selection"] == selection


def test_missing_evaluation_passes_through(tmp_path, golden_report_dict):
    del golden_report_dict["evaluation"]
    assert "evaluation" not in _load(tmp_path, golden_report_dict).to_opa_input()


def test_evaluation_extras_allowed(tmp_path, golden_report_dict):
    golden_report_dict["evaluation"]["segments"] = [{"value": "a", "rows": 3}]
    out = _load(tmp_path, golden_report_dict).to_opa_input()
    assert out["evaluation"]["segments"] == [{"value": "a", "rows": 3}]


def test_recall_out_of_range_rejected(tmp_path, golden_report_dict):
    golden_report_dict["metrics"]["recall_at_threshold"] = 1.1
    with pytest.raises(InputError, match="metrics.recall_at_threshold"):
        _load(tmp_path, golden_report_dict)
