from __future__ import annotations

import re
import shutil

import pytest

from conftest import EXAMPLES, POLICIES, copy_policies, make_fake_opa
from modelguard.errors import GateError
from modelguard.gate import SkippedCheck, evaluate, parse_decision, policy_digest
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
    "checks_skipped": [],
    "evaluation_context": {
        "label_column": "isFraud",
        "segment_column": "card6",
        "decision_threshold": 0.34,
        "threshold_selection": {"method": "min_expected_cost"},
    },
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
        "min_approval_rate_parity": 0.8, "min_holdout_fraction": 0.2, "min_holdout_rows": 10000,
        "min_holdout_positives": 1000, "min_segment_size": 1000, "max_excluded_segment_share": 0.05,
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


SKIP = {"rule": "performance", "check": "flag_rate", "reason": "no valid decision threshold"}


def test_parse_checks_skipped():
    d = parse_decision(dict(VALID_VALUE, checks_skipped=[SKIP]), digest="sha256:x", version="1.23.0")
    assert d.checks_skipped == (SkippedCheck("performance", "flag_rate", "no valid decision threshold"),)


def test_parse_evaluation_context():
    d = parse_decision(VALID_VALUE, digest="sha256:x", version="1.23.0")
    assert d.evaluation_context["decision_threshold"] == 0.34
    assert d.evaluation_context["threshold_selection"] == {"method": "min_expected_cost"}


def _without(key):
    return {k: v for k, v in VALID_VALUE.items() if k != key}


@pytest.mark.parametrize(
    "value",
    [
        _without("checks_skipped"),
        dict(VALID_VALUE, checks_skipped="x"),
        dict(VALID_VALUE, checks_skipped=[{"rule": 1, "check": "c", "reason": "r"}]),
        dict(VALID_VALUE, checks_skipped=[{"rule": "r"}]),
    ],
    ids=["missing", "str", "non-str-rule", "missing-keys"],
)
def test_malformed_checks_skipped(value):
    with pytest.raises(GateError, match="checks_skipped"):
        parse_decision(value, digest="sha256:x", version="1.23.0")


def _context(**changes):
    ctx = dict(VALID_VALUE["evaluation_context"], **changes)
    return dict(VALID_VALUE, evaluation_context=ctx)


@pytest.mark.parametrize(
    "value",
    [
        _without("evaluation_context"),
        dict(VALID_VALUE, evaluation_context=[]),
        dict(VALID_VALUE, evaluation_context={k: v for k, v in VALID_VALUE["evaluation_context"].items()
                                              if k != "segment_column"}),
        _context(extra=1),
        _context(decision_threshold="0.3"),
        _context(decision_threshold=True),
        _context(label_column=5),
        _context(threshold_selection=[]),
    ],
    ids=["missing", "list", "dropped-key", "extra-key", "threshold-str", "threshold-bool",
         "label-int", "selection-list"],
)
def test_malformed_evaluation_context(value):
    with pytest.raises(GateError, match="evaluation_context"):
        parse_decision(value, digest="sha256:x", version="1.23.0")


def test_null_context_values_accepted():
    value = _context(label_column=None, segment_column=None, decision_threshold=None, threshold_selection=None)
    assert parse_decision(value, digest="sha256:x", version="1.23.0").evaluation_context["label_column"] is None


def test_allow_false_when_checks_skipped():
    # Belt on top of the policy: a skipped check means something wasn't verified.
    d = parse_decision(dict(VALID_VALUE, checks_skipped=[SKIP]), digest="sha256:x", version="1.23.0")
    assert d.allow is False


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
