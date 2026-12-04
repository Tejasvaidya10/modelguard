from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from conftest import EXAMPLES, write_yaml
from modelguard.errors import InputError
from modelguard.manifest import FairnessCheck, TableRef, load_manifest

GOLDEN_TEXT = (EXAMPLES / "model.yaml").read_text()


def test_golden_manifest_loads():
    m = load_manifest(EXAMPLES / "model.yaml")
    assert (m.model.name, m.model.version, m.model.risk_tier) == ("sentrynet-fraud", "1.4.0", 1)
    assert m.requirements.fairness_checks == [FairnessCheck.APPROVAL_RATE_PARITY]
    assert m.to_opa_input()["requirements"]["fairness_checks"] == ["approval_rate_parity"]


REJECT_CASES = [
    ("extra key", ("requirements", "min_acu"), 0.9, "requirements.min_acu"),
    ("bad semver", ("model", "version"), "1.4", "model.version"),
    ("bad hash", ("data", "dataset_hash"), "sha256:abc", "data.dataset_hash"),
    ("tier 4", ("model", "risk_tier"), 4, "model.risk_tier"),
    ("min_auc > 1", ("requirements", "min_auc"), 1.5, "requirements.min_auc"),
    ("negative psi", ("requirements", "max_psi"), -0.1, "requirements.max_psi"),
    ("zero latency", ("requirements", "max_latency_ms_p95"), 0, "requirements.max_latency_ms_p95"),
    ("blank owner", ("model", "owner"), "   ", "model.owner"),
    ("unknown check", ("requirements", "fairness_checks"), ["demographic_parity"], "requirements.fairness_checks"),
    ("bad drift metric", ("monitoring", "drift_metric"), "kl", "monitoring.drift_metric"),
    ("non-slug name", ("model", "name"), "SentryNet Fraud", "model.name"),
    ("infinite threshold", ("requirements", "min_auc"), float("inf"), "requirements.min_auc"),
]


@pytest.mark.parametrize(("case", "key", "value", "loc"), REJECT_CASES, ids=[c[0] for c in REJECT_CASES])
def test_reject_cases(tmp_path, golden_manifest_dict, case, key, value, loc):
    section, field = key
    golden_manifest_dict[section][field] = value
    path = write_yaml(tmp_path / "model.yaml", golden_manifest_dict)
    with pytest.raises(InputError, match=loc.replace(".", r"\.")):
        load_manifest(path)


def test_missing_required_threshold_rejected(tmp_path, golden_manifest_dict):
    del golden_manifest_dict["requirements"]["max_psi"]
    path = write_yaml(tmp_path / "model.yaml", golden_manifest_dict)
    with pytest.raises(InputError, match=r"requirements\.max_psi"):
        load_manifest(path)


def test_blank_optional_docs_normalized_to_none(tmp_path, golden_manifest_dict):
    golden_manifest_dict["model"]["validator"] = "  "
    golden_manifest_dict["model"]["out_of_scope"] = ""
    m = load_manifest(write_yaml(tmp_path / "model.yaml", golden_manifest_dict))
    assert m.model.validator is None
    assert m.model.out_of_scope is None
    model_input = m.to_opa_input()["model"]
    assert "validator" not in model_input
    assert "out_of_scope" not in model_input


def test_missing_file_raises_input_error(tmp_path):
    with pytest.raises(InputError):
        load_manifest(tmp_path / "nope.yaml")


def test_invalid_yaml_raises_input_error(tmp_path):
    path = tmp_path / "model.yaml"
    path.write_text("model: [unclosed\n")
    with pytest.raises(InputError):
        load_manifest(path)


@pytest.mark.parametrize("text", ["", "- a\n- b\n"], ids=["empty", "list-root"])
def test_empty_or_non_mapping_root_rejected(tmp_path, text):
    path = tmp_path / "model.yaml"
    path.write_text(text)
    with pytest.raises(InputError):
        load_manifest(path)


YAML_COERCIONS = [
    ("version: 1.4.0", "version: 1.10", "model.version"),
    ("owner: tejas.vaidya", "owner: no", "model.owner"),
    ("risk_tier: 1 ", 'risk_tier: "1" ', "model.risk_tier"),
]


@pytest.mark.parametrize(("old", "new", "loc"), YAML_COERCIONS, ids=["float-version", "bool-owner", "string-tier"])
def test_yaml_coercions_rejected(tmp_path, old, new, loc):
    # Raw YAML text, so PyYAML's implicit typing actually happens.
    assert old in GOLDEN_TEXT
    path = tmp_path / "model.yaml"
    path.write_text(GOLDEN_TEXT.replace(old, new, 1))
    with pytest.raises(InputError, match=loc.replace(".", r"\.")):
        load_manifest(path)


def test_duplicate_keys_rejected(tmp_path):
    marker = "  validator: independent-reviewer"
    assert marker in GOLDEN_TEXT
    path = tmp_path / "model.yaml"
    path.write_text(GOLDEN_TEXT.replace(marker, marker + "\n  validator: someone-else", 1))
    with pytest.raises(InputError, match="validator"):
        load_manifest(path)


# --- final-review fixes (I1) ---------------------------------------------------


def test_non_utf8_manifest_rejected(tmp_path):
    path = tmp_path / "model.yaml"
    path.write_bytes(GOLDEN_TEXT.replace("tejas.vaidya", "caf\xe9").encode("latin-1"))
    with pytest.raises(InputError, match="UTF-8"):
        load_manifest(path)


def test_deeply_nested_manifest_rejected(tmp_path):
    path = tmp_path / "model.yaml"
    path.write_text("[" * 100_000 + "]" * 100_000)
    with pytest.raises(InputError):
        load_manifest(path)


# --- Phase 2: training and evaluation sections ------------------------------


def _load(tmp_path, data):
    return load_manifest(write_yaml(tmp_path / "m.yaml", data))


def test_example_manifest_has_phase2_sections():
    m = load_manifest(EXAMPLES / "model.yaml")
    assert m.requirements.min_recall == 0.60
    assert m.training.train == "uv run sentrynet-train"
    assert m.evaluation.split.train_fraction == 0.7
    assert m.evaluation.fairness_segment_column == "card6"


@pytest.mark.parametrize("section", ["training", "evaluation"])
def test_phase2_section_required(golden_manifest_dict, tmp_path, section):
    del golden_manifest_dict[section]
    with pytest.raises(InputError, match=section):
        _load(tmp_path, golden_manifest_dict)


def test_min_recall_required(golden_manifest_dict, tmp_path):
    del golden_manifest_dict["requirements"]["min_recall"]
    with pytest.raises(InputError, match="requirements.min_recall"):
        _load(tmp_path, golden_manifest_dict)


def test_min_recall_out_of_range(golden_manifest_dict, tmp_path):
    golden_manifest_dict["requirements"]["min_recall"] = 1.2
    with pytest.raises(InputError, match="requirements.min_recall"):
        _load(tmp_path, golden_manifest_dict)


def test_manifest_segment_size_rejected(golden_manifest_dict, tmp_path):
    # Risk owns the segment size; a manifest may not declare one.
    golden_manifest_dict["evaluation"]["min_segment_size"] = 1000
    with pytest.raises(InputError, match="min_segment_size"):
        _load(tmp_path, golden_manifest_dict)


def test_manifest_decision_threshold_rejected(golden_manifest_dict, tmp_path):
    # The threshold is a training output, never a manifest setting.
    golden_manifest_dict["requirements"]["decision_threshold"] = 0.34
    with pytest.raises(InputError, match="decision_threshold"):
        _load(tmp_path, golden_manifest_dict)


@pytest.mark.parametrize("fraction", [0, 1, 1.5, -0.1])
def test_train_fraction_bounds(golden_manifest_dict, tmp_path, fraction):
    golden_manifest_dict["evaluation"]["split"]["train_fraction"] = fraction
    with pytest.raises(InputError, match="evaluation.split.train_fraction"):
        _load(tmp_path, golden_manifest_dict)


def test_split_method_must_be_temporal(golden_manifest_dict, tmp_path):
    golden_manifest_dict["evaluation"]["split"]["method"] = "random"
    with pytest.raises(InputError, match="evaluation.split.method"):
        _load(tmp_path, golden_manifest_dict)


@pytest.mark.parametrize("step", ["fetch", "train"])
def test_blank_training_command_rejected(golden_manifest_dict, tmp_path, step):
    golden_manifest_dict["training"][step] = "  "
    with pytest.raises(InputError, match=f"training.{step}"):
        _load(tmp_path, golden_manifest_dict)


@pytest.mark.parametrize("command", ["fit", "transform"])
def test_blank_feature_command_rejected(golden_manifest_dict, tmp_path, command):
    golden_manifest_dict["training"]["features"][command] = "  "
    with pytest.raises(InputError, match=f"training.features.{command}"):
        _load(tmp_path, golden_manifest_dict)


@pytest.mark.parametrize("command", ["fit", "transform"])
def test_missing_feature_command_rejected(golden_manifest_dict, tmp_path, command):
    del golden_manifest_dict["training"]["features"][command]
    with pytest.raises(InputError, match=f"training.features.{command}"):
        _load(tmp_path, golden_manifest_dict)


def test_flat_features_command_rejected_with_the_new_shape(golden_manifest_dict, tmp_path):
    golden_manifest_dict["training"]["features"] = "uv run sentrynet-features"
    with pytest.raises(InputError, match="training.features") as err:
        _load(tmp_path, golden_manifest_dict)
    assert all(word in str(err.value) for word in ("fit", "transform", "0.3"))


def test_feature_commands_loaded(golden_manifest_dict, tmp_path):
    m = _load(tmp_path, golden_manifest_dict)
    assert (m.training.features.fit, m.training.features.transform) == (
        "uv run sentrynet-features fit", "uv run sentrynet-features transform")


def test_event_table_required(golden_manifest_dict, tmp_path):
    del golden_manifest_dict["data"]["event_table"]
    with pytest.raises(InputError, match="data.event_table"):
        _load(tmp_path, golden_manifest_dict)


def test_joined_tables_default_to_empty(golden_manifest_dict, tmp_path):
    del golden_manifest_dict["data"]["joined_tables"]
    m = _load(tmp_path, golden_manifest_dict)
    assert m.data.joined_tables == []
    assert m.to_opa_input()["data"]["joined_tables"] == []


def test_example_tables():
    data = load_manifest(EXAMPLES / "model.yaml").data
    assert (data.event_table.file, data.event_table.key) == ("train_transaction.csv", "TransactionID")
    assert [(t.file, t.key) for t in data.joined_tables] == [("train_identity.csv", "TransactionID")]


@pytest.mark.parametrize(
    "joined",
    [
        [{"file": "train_transaction.csv", "key": "TransactionID"}],
        [{"file": "a.csv", "key": "k"}, {"file": "a.csv", "key": "j"}],
    ],
    ids=["event-table-also-joined", "joined-twice"],
)
def test_table_listed_twice_rejected(golden_manifest_dict, tmp_path, joined):
    golden_manifest_dict["data"]["joined_tables"] = joined
    with pytest.raises(InputError, match="listed more than once"):
        _load(tmp_path, golden_manifest_dict)


def test_bad_table_path_rejected_in_manifest(golden_manifest_dict, tmp_path):
    golden_manifest_dict["data"]["joined_tables"] = [{"file": "../x.csv", "key": "k"}]
    with pytest.raises(InputError, match=r"data\.joined_tables\.0\.file"):
        _load(tmp_path, golden_manifest_dict)


def test_blank_label_column_rejected(golden_manifest_dict, tmp_path):
    golden_manifest_dict["evaluation"]["label_column"] = ""
    with pytest.raises(InputError, match="evaluation.label_column"):
        _load(tmp_path, golden_manifest_dict)


def test_opa_input_includes_evaluation():
    opa = load_manifest(EXAMPLES / "model.yaml").to_opa_input()
    assert opa["evaluation"]["split"] == {"method": "temporal", "time_column": "TransactionDT", "train_fraction": 0.7}
    assert opa["requirements"]["min_recall"] == 0.60


# --- 0.3: raw tables -----------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"file": "../x.csv", "key": "k"},
        {"file": "sub/../x.csv", "key": "k"},
        {"file": "/abs.csv", "key": "k"},
        {"file": "x.txt", "key": "k"},
        {"file": "a\\b.csv", "key": "k"},
        {"file": "./x.csv", "key": "k"},
        {"file": "a//b.csv", "key": "k"},
        {"file": "  ", "key": "k"},
        {"file": "x.csv", "key": "  "},
        {"file": "x.csv", "key": "k", "extra": 1},
        {"file": 3, "key": "k"},
    ],
    ids=["dotdot", "inner-dotdot", "absolute", "not-csv", "backslash", "dot-part", "empty-part", "blank-file",
         "blank-key", "extra-field", "not-a-string"],
)
def test_table_ref_rejects_bad_paths(fields):
    with pytest.raises(ValidationError):
        TableRef(**fields)


def test_table_ref_accepts_a_subdirectory():
    assert TableRef(file="sub/x.csv", key="TransactionID").file == "sub/x.csv"
