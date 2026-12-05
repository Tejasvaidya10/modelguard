from __future__ import annotations

import json
import subprocess
import sys

import pytest

from conftest import EXAMPLES, REPO_ROOT, copy_policies, write_yaml
from modelguard.cli import main

M = str(EXAMPLES / "model.yaml")
R = str(EXAMPLES / "report.json")
VAR = EXAMPLES / "variants"

DEPENDENT = ["tier_floor", "performance", "drift", "separation_of_duties", "documentation", "fairness", "evaluation"]

VARIANTS = [
    (str(VAR / "owner-is-validator.model.yaml"), R, "separation_of_duties"),
    (str(VAR / "looser-than-floor.model.yaml"), R, "tier_floor"),
    (M, str(VAR / "auc-below-floor.report.json"), "performance"),
    (M, str(VAR / "missing-psi.report.json"), "drift"),
    (M, str(VAR / "hash-mismatch.report.json"), "data_integrity"),
    (M, str(VAR / "missing-fairness.report.json"), "fairness"),
    (M, str(VAR / "missing-threshold.report.json"), "evaluation"),
    (M, str(VAR / "flag-rate-too-high.report.json"), "performance"),
    (M, str(VAR / "past-only-failed.report.json"), "evaluation"),
]


def test_golden_allows(capsys):
    assert main(["check", "--manifest", M, "--report", R]) == 0
    out = capsys.readouterr().out
    assert out.startswith("ALLOW  sentrynet-fraud 1.4.0  (tier 1)")
    assert "✗" not in out


@pytest.mark.parametrize(("manifest", "report", "rule"), VARIANTS, ids=[v[2] for v in VARIANTS])
def test_variant_denies(manifest, report, rule, capsys):
    assert main(["check", "--manifest", manifest, "--report", report]) == 1
    out = capsys.readouterr().out
    assert out.startswith("DENY")
    assert f"✗ {rule}" in out
    assert out.count("✗") == 1  # each variant changes exactly one thing
    assert "policy digest: sha256:" in out


def test_json_format(capsys):
    assert main(["check", "--manifest", M, "--report", R, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {
        "allow", "model", "violations", "rules_evaluated", "rules_skipped",
        "checks_skipped", "evaluation_context", "effective_thresholds", "policy_digest", "opa_version",
    }
    assert payload["evaluation_context"]["decision_threshold"] == 0.34
    assert payload["allow"] is True
    assert payload["model"] == {"name": "sentrynet-fraud", "version": "1.4.0", "risk_tier": 1}
    assert payload["violations"] == []
    assert payload["effective_thresholds"] == {
        "min_auc": 0.85, "max_psi": 0.1, "min_recall": 0.6, "max_flag_rate": 0.3, "max_latency_ms_p95": 150,
        "min_approval_rate_parity": 0.8, "min_holdout_fraction": 0.2, "min_holdout_rows": 10000,
        "min_holdout_positives": 1000, "min_segment_size": 1000, "max_excluded_segment_share": 0.05,
    }


def test_golden_text_shows_threshold_and_columns(capsys):
    main(["check", "--manifest", M, "--report", R])
    out = capsys.readouterr().out
    assert ("threshold: 0.34 (method=min_expected_cost, cost_fn=100.0, cost_fp=5.0, "
            "selected_on=last 20% of the training data by TransactionDT)") in out
    assert "columns: label isFraud, segments card6" in out


def test_missing_threshold_text(capsys):
    assert main(["check", "--manifest", M, "--report", str(VAR / "missing-threshold.report.json")]) == 1
    out = capsys.readouterr().out
    assert ("– skipped (no valid decision threshold): performance.recall_at_threshold, "
            "performance.flag_rate, fairness.approval_rate_parity") in out
    assert "threshold: missing" in out


def test_json_format_deny_lists_violations(capsys):
    variant = str(VAR / "owner-is-validator.model.yaml")
    assert main(["check", "--manifest", variant, "--report", R, "--format", "json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["allow"] is False
    assert [v["rule"] for v in payload["violations"]] == ["separation_of_duties"]


def test_invalid_manifest_exit2(tmp_path, golden_manifest_dict, capsys):
    golden_manifest_dict["requirements"]["min_acu"] = 0.9
    bad = write_yaml(tmp_path / "model.yaml", golden_manifest_dict)
    assert main(["check", "--manifest", str(bad), "--report", R]) == 2
    captured = capsys.readouterr()
    assert "requirements.min_acu" in captured.err
    assert captured.out == ""


def test_missing_file_exit2(tmp_path, capsys):
    assert main(["check", "--manifest", str(tmp_path / "nope.yaml"), "--report", R]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error:")
    assert captured.out == ""


def test_opa_missing_exit2(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert main(["check", "--manifest", M, "--report", R]) == 2
    assert "brew install opa" in capsys.readouterr().err


def test_broken_config_shows_skipped(tmp_path, capsys):
    policies = copy_policies(tmp_path)
    cfg_path = policies / "modelguard" / "config" / "data.json"
    cfg = json.loads(cfg_path.read_text())
    del cfg["tiers"]["1"]["max_psi"]
    cfg_path.write_text(json.dumps(cfg))

    assert main(["check", "--manifest", M, "--report", R, "--policies", str(policies)]) == 1
    out = capsys.readouterr().out
    assert "✗ tier_config" in out
    skipped_line = next(line for line in out.splitlines() if "– skipped:" in line)
    for rule in DEPENDENT:
        assert rule in skipped_line
        assert f"✓ {rule}" not in out
    assert "✓ data_integrity" in out


def test_runs_from_other_cwd(tmp_path):
    # Default --policies must resolve relative to the package, not the CWD.
    result = subprocess.run(
        [sys.executable, "-m", "modelguard", "check", "--manifest", M, "--report", R],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ALLOW")


def test_console_script_installed():
    result = subprocess.run(
        [str(REPO_ROOT / ".venv" / "bin" / "modelguard"), "check", "--manifest", M, "--report", R],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


# --- final-review fixes (I1, I4) -----------------------------------------------


def test_unexpected_error_exits_2(monkeypatch, capsys):
    # Exit 1 means "denied by policy"; a crash must never look like a deny.
    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr("modelguard.cli.evaluate", boom)
    assert main(["check", "--manifest", M, "--report", R]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and "kaboom" in err


def test_null_fairness_is_policy_deny(tmp_path, golden_report_dict, capsys):
    golden_report_dict["fairness"]["approval_rate_parity"] = None
    report = tmp_path / "r.json"
    report.write_text(json.dumps(golden_report_dict))
    assert main(["check", "--manifest", M, "--report", str(report)]) == 1
    assert "✗ fairness" in capsys.readouterr().out


# --- modelguard report ----------------------------------------------------------

EVIDENCE = REPO_ROOT / "docs" / "evidence" / "sentrynet-main-47396129468"


def test_report_command(tmp_path, capsys):
    import hashlib

    report, decision = EVIDENCE / "report.json", EVIDENCE / "decision.json"
    args = ["report", "--report", str(report), "--decision", str(decision)]
    assert main(args + ["--run-url", "https://github.com/o/r/actions/runs/9", "--owner-commit", "abc"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("## ModelGuard: ALLOW sentrynet-fraud 1.2.0 (tier 1)\n")
    for f in (report, decision):
        assert f"sha256:{hashlib.sha256(f.read_bytes()).hexdigest()}" in out
    assert "- Run: https://github.com/o/r/actions/runs/9" in out
    assert "- Audit log tip: not recorded" in out

    assert main(["report", "--report", str(tmp_path / "missing.json"), "--decision", str(decision)]) == 2
    assert capsys.readouterr().err.startswith("error:")
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]")
    assert main(["report", "--report", str(report), "--decision", str(bad)]) == 2


def test_report_command_reads_outcome(tmp_path, capsys):
    outcome = tmp_path / "outcome.json"
    outcome.write_text(json.dumps({
        "exit_code": 0, "error_kind": None, "registered": "4", "run_attempt": 2,
        "decided_at": "2026-12-04T10:00:00Z", "model": {"name": "sentrynet-fraud", "version": "1.2.0", "risk_tier": 1},
    }))
    args = ["report", "--report", str(EVIDENCE / "report.json"), "--decision", str(EVIDENCE / "decision.json"),
            "--outcome", str(outcome), "--run-url", "u"]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "\nregistered sentrynet-fraud v4, alias production\n" in out
    assert "- Decided at: 2026-12-04T10:00:00Z" in out
    assert "- Run: u (attempt 2)" in out
