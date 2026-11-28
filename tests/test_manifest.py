from __future__ import annotations

from pathlib import Path

import pytest

from conftest import EXAMPLES, write_yaml
from modelguard.errors import InputError
from modelguard.manifest import FairnessCheck, load_manifest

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
