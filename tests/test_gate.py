from __future__ import annotations

import re
import shutil

import pytest

from conftest import EXAMPLES, POLICIES, copy_policies, make_fake_opa
from modelguard.errors import GateError
from modelguard.gate import evaluate, parse_decision, policy_digest
from modelguard.manifest import load_manifest
from modelguard.run_report import load_report


@pytest.fixture
def golden():
    return load_manifest(EXAMPLES / "model.yaml"), load_report(EXAMPLES / "report.json")


VALID_VALUE = {
    "allow": True,
    "violations": [],
    "rules_evaluated": ["tier_config"],
    "rules_skipped": [],
    "effective_thresholds": {},
}


# --- real OPA -----------------------------------------------------------------


def test_golden_allows(golden):
    d = evaluate(*golden, POLICIES)
    assert d.allow is True
    assert d.violations == ()
    assert d.rules_skipped == ()
    assert d.effective_thresholds == {
        "min_auc": 0.85, "max_psi": 0.1, "max_latency_ms_p95": 150, "min_recall": 0.6, "max_flag_rate": 0.3,
    }
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", d.policy_digest)
    assert re.fullmatch(r"\d+\.\d+\.\d+.*", d.opa_version)


def test_owner_equals_validator_denies(golden):
    manifest, report = golden
    manifest = manifest.model_copy(
        update={"model": manifest.model.model_copy(update={"validator": "tejas.vaidya"})}
    )
    d = evaluate(manifest, report, POLICIES)
    assert d.allow is False
    assert {v.rule for v in d.violations} == {"separation_of_duties"}


def test_undefined_decision_raises(tmp_path, golden):
    # A typo'd package makes the query undefined: OPA exits 0 with {} unless --fail.
    policies = copy_policies(tmp_path)
    rego = policies / "release.rego"
    rego.write_text(rego.read_text().replace("package modelguard.release", "package modelguard.renamed"))
    with pytest.raises(GateError, match="undefined"):
        evaluate(*golden, policies)


def test_missing_config_file_denies(tmp_path, golden):
    # End-to-end through the gate: no config loaded must never allow.
    policies = copy_policies(tmp_path)
    shutil.rmtree(policies / "modelguard")
    d = evaluate(*golden, policies)
    assert d.allow is False
    assert "tier_config" in {v.rule for v in d.violations}


# --- fake OPA -----------------------------------------------------------------


def test_opa_missing_raises(golden):
    with pytest.raises(GateError, match="brew install opa"):
        evaluate(*golden, POLICIES, opa_bin="/nonexistent/opa")


def test_old_opa_raises(tmp_path, golden):
    fake = make_fake_opa(tmp_path, version="0.70.0")
    with pytest.raises(GateError, match=r"1\.0"):
        evaluate(*golden, POLICIES, opa_bin=fake)


def test_opa_nonzero_exit_raises(tmp_path, golden):
    fake = make_fake_opa(tmp_path, eval_exit=1, eval_stderr="boom")
    with pytest.raises(GateError, match="boom"):
        evaluate(*golden, POLICIES, opa_bin=fake)


def test_empty_result_raises(tmp_path, golden):
    # Exit 0 with {}: the gate must not rely on --fail alone.
    fake = make_fake_opa(tmp_path, eval_stdout="{}", eval_exit=0)
    with pytest.raises(GateError, match="undefined"):
        evaluate(*golden, POLICIES, opa_bin=fake)


def test_non_json_output_raises(tmp_path, golden):
    fake = make_fake_opa(tmp_path, eval_stdout="not json", eval_exit=0)
    with pytest.raises(GateError):
        evaluate(*golden, POLICIES, opa_bin=fake)


# --- parse_decision -----------------------------------------------------------


@pytest.mark.parametrize("allow", ["true", 1, None, "MISSING"])
def test_non_boolean_allow_is_deny(allow):
    value = dict(VALID_VALUE)
    if allow == "MISSING":
        del value["allow"]
    else:
        value["allow"] = allow
    assert parse_decision(value, digest="sha256:x", version="1.23.0").allow is False


def test_allow_true_with_violations_is_deny():
    value = dict(VALID_VALUE, violations=[{"rule": "drift", "msg": "PSI too high"}])
    d = parse_decision(value, digest="sha256:x", version="1.23.0")
    assert d.allow is False
    assert d.violations[0].rule == "drift"


@pytest.mark.parametrize(
    "value",
    [
        "not a dict",
        dict(VALID_VALUE, violations="nope"),
        dict(VALID_VALUE, violations=[{"rule": "drift"}]),
        dict(VALID_VALUE, rules_skipped=None),
    ],
    ids=["not-dict", "violations-str", "violation-no-msg", "skipped-null"],
)
def test_malformed_decision_raises(value):
    with pytest.raises(GateError):
        parse_decision(value, digest="sha256:x", version="1.23.0")


def test_parse_carries_digest_and_version():
    d = parse_decision(VALID_VALUE, digest="sha256:abc", version="1.23.0")
    assert (d.allow, d.policy_digest, d.opa_version) == (True, "sha256:abc", "1.23.0")


# --- policy_digest ------------------------------------------------------------


def test_digest_stable(tmp_path):
    policies = copy_policies(tmp_path)
    assert policy_digest(policies) == policy_digest(policies)


def test_digest_changes_on_content_edit(tmp_path):
    policies = copy_policies(tmp_path)
    before = policy_digest(policies)
    cfg = policies / "modelguard" / "config" / "data.json"
    cfg.write_text(cfg.read_text().replace('"min_auc": 0.85', '"min_auc": 0.86'))
    assert policy_digest(policies) != before


def test_digest_changes_when_file_moved(tmp_path):
    policies = copy_policies(tmp_path)
    before = policy_digest(policies)
    (policies / "modelguard" / "other").mkdir()
    (policies / "modelguard" / "config" / "data.json").rename(policies / "modelguard" / "other" / "data.json")
    assert policy_digest(policies) != before


def test_digest_ignores_test_files(tmp_path):
    policies = copy_policies(tmp_path)
    before = policy_digest(policies)
    (policies / "extra_test.rego").write_text("package modelguard.release_test\n")
    assert policy_digest(policies) == before


def test_digest_ignores_non_policy_files(tmp_path):
    policies = copy_policies(tmp_path)
    before = policy_digest(policies)
    (policies / ".DS_Store").write_bytes(b"\x00\x01junk")
    (policies / "README.md").write_text("notes\n")
    assert policy_digest(policies) == before


# --- final-review fixes (I1, I2) -----------------------------------------------


def test_unreadable_policy_file_raises(tmp_path, golden):
    policies = copy_policies(tmp_path)
    target = policies / "release.rego"
    target.chmod(0o000)
    try:
        with pytest.raises(GateError):
            evaluate(*golden, policies)
    finally:
        target.chmod(0o644)


def test_non_dict_result_raises(tmp_path, golden):
    fake = make_fake_opa(tmp_path, eval_stdout='{"result": [1]}', eval_exit=0)
    with pytest.raises(GateError):
        evaluate(*golden, POLICIES, opa_bin=fake)


@pytest.mark.parametrize("rel", [".rego", "modelguard/config/.json"])
def test_digest_includes_extensionless_dotfiles(tmp_path, rel):
    # OPA loads a file named exactly ".rego" / ".json" (Go's filepath.Ext), so
    # the digest must cover it; Path.suffix would call its suffix "".
    policies = copy_policies(tmp_path)
    before = policy_digest(policies)
    (policies / rel).write_text("{}\n" if rel.endswith(".json") else "package modelguard.release\n")
    assert policy_digest(policies) != before


def test_symlink_in_policies_rejected(tmp_path):
    policies = copy_policies(tmp_path)
    real = tmp_path / "real-config"
    (policies / "modelguard" / "config").rename(real)
    (policies / "modelguard" / "config").symlink_to(real, target_is_directory=True)
    with pytest.raises(GateError, match="symlink"):
        policy_digest(policies)


def test_policies_path_must_be_directory(golden):
    with pytest.raises(GateError, match="directory"):
        evaluate(*golden, POLICIES / "release.rego")
