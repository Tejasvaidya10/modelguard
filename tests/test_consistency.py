"""Cross-checks between the Python schemas, the risk config, and the Rego tests."""

from __future__ import annotations

import json
import shutil
import subprocess

from conftest import EXAMPLES, POLICIES
from modelguard.manifest import FairnessCheck, load_manifest
from modelguard.run_report import load_report

QUERY = "data.modelguard.release.decision"


def _golden_input() -> str:
    return json.dumps(
        {
            "manifest": load_manifest(EXAMPLES / "model.yaml").to_opa_input(),
            "report": load_report(EXAMPLES / "report.json").to_opa_input(),
        }
    )


def test_policy_denies_when_config_file_absent(tmp_path):
    # The real-world version of "wrong data path": the config never loads, so
    # data.modelguard.config is undefined (a `with ... as {}` mock can't model that).
    policies = tmp_path / "policies"
    shutil.copytree(POLICIES, policies)
    shutil.rmtree(policies / "modelguard")
    out = subprocess.run(
        ["opa", "eval", "--fail", "--format", "json", "--ignore", "*_test.rego",
         "--data", str(policies), "--stdin-input", QUERY],
        input=_golden_input(), capture_output=True, text=True, check=True,
    )
    decision = json.loads(out.stdout)["result"][0]["expressions"][0]["value"]
    assert decision["allow"] is False
    assert "tier_config" in {v["rule"] for v in decision["violations"]}


def test_fairness_names_match_config():
    # Schema-accepted but floor-less check -> nothing to compare against;
    # policy-required but schema-rejected check -> no manifest could declare it.
    cfg = json.loads((POLICIES / "modelguard" / "config" / "data.json").read_text())
    known = {c.value for c in FairnessCheck}
    assert set(cfg["fairness_floors"]) == known
    for tier in cfg["tiers"].values():
        assert set(tier["required_fairness_checks"]) <= known


def test_rego_golden_matches_examples():
    # Golden lives in a *_test.rego file, so no --ignore here.
    out = subprocess.run(
        ["opa", "eval", "--format", "json", "--data", str(POLICIES), "data.modelguard.release_test.golden"],
        capture_output=True, text=True, check=True,
    )
    value = json.loads(out.stdout)["result"][0]["expressions"][0]["value"]
    assert value["manifest"] == load_manifest(EXAMPLES / "model.yaml").to_opa_input()
    assert value["report"] == load_report(EXAMPLES / "report.json").to_opa_input()
