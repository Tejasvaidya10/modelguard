"""The Markdown validation report: a pure function of report.json, decision.json and run facts.

Every result comes from decision.json. The renderer never compares a metric with
a threshold itself, so what it prints is what the policy decided.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from modelguard.validation_report import RunContext, render_validation_report

EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence" / "sentrynet-main-47396129468"
REPORT = json.loads((EVIDENCE / "report.json").read_text())
# The evidence decision predates 0.4's extra thresholds; add them as 0.4 writes them.
DECISION = json.loads((EVIDENCE / "decision.json").read_text())
DECISION["effective_thresholds"].update({
    "min_approval_rate_parity": 0.8, "min_holdout_fraction": 0.2, "min_holdout_rows": 10000,
    "min_holdout_positives": 1000, "min_segment_size": 1000, "max_excluded_segment_share": 0.05,
})


def _decision(**changes):
    d = copy.deepcopy(DECISION)
    d.update(changes)
    return d


def _report(**evaluation_changes):
    r = copy.deepcopy(REPORT)
    r["evaluation"].update(evaluation_changes)
    return r


def _render(report=None, decision=None, ctx=None):
    return render_validation_report(
        REPORT if report is None else report, DECISION if decision is None else decision, ctx or RunContext()
    )


def _row(md: str, first_cell: str) -> str:
    (row,) = [line for line in md.splitlines() if line.startswith(f"| {first_cell} |")]
    return row


def test_starts_with_todays_header():
    assert _render().splitlines()[0] == "## ModelGuard: ALLOW sentrynet-fraud 1.2.0 (tier 1)"
    deny = _decision(allow=False, violations=[{"rule": "drift", "msg": "PSI 0.5 exceeds limit 0.1"}])
    assert _render(decision=deny).splitlines()[0] == "## ModelGuard: DENY sentrynet-fraud 1.2.0 (tier 1)"


def test_registration_line_on_its_own_line_only_when_given():
    line = "registered sentrynet-fraud v3, alias production"
    assert f"\n{line}\n" in _render(ctx=RunContext(registration=line))
    assert "registered" not in _render()


def test_every_rule_has_a_row():
    d = _decision(
        allow=False,
        violations=[
            {"rule": "drift", "msg": "PSI 0.5 exceeds limit 0.1"},
            {"rule": "evaluation", "msg": "first"},
            {"rule": "evaluation", "msg": "second"},
            {"rule": "new_rule", "msg": "not listed | anywhere"},
        ],
        rules_skipped=["fairness"],
        checks_skipped=[
            {"rule": "performance", "check": "recall_at_threshold", "reason": "no valid decision threshold"},
            {"rule": "performance", "check": "flag_rate", "reason": "no valid decision threshold"},
        ],
    )
    md = _render(decision=d)
    for rule in DECISION["rules_evaluated"]:
        assert f"| {rule} |" in md
    assert "| performance | pass |" in md
    assert "| drift | fail: PSI 0.5 exceeds limit 0.1 |" in md
    assert "| evaluation | fail: first; second |" in md
    assert "| fairness | skipped (risk config broken) |" in md
    # Never drop a violation: a rule the decision didn't list still gets a row.
    assert "| new_rule | fail: not listed \\| anywhere |" in md
    assert ("**Skipped (no valid decision threshold):** performance.recall_at_threshold, "
            "performance.flag_rate") in md


def test_metrics_rows_show_value_threshold_and_rule():
    md = _render()
    assert _row(md, "ROC-AUC") == "| ROC-AUC | 0.8869 | ≥ 0.85 | performance: pass |"
    assert _row(md, "Recall at threshold") == "| Recall at threshold | 0.7669 | ≥ 0.6 | performance: pass |"
    assert _row(md, "Flag rate") == "| Flag rate | 0.1619 | ≤ 0.3 | performance: pass |"
    assert _row(md, "p95 latency (ms)") == "| p95 latency (ms) | 21.05 | ≤ 150 | performance: pass |"
    assert _row(md, "Score PSI") == "| Score PSI | 0.02045 | ≤ 0.1 | drift: pass |"
    assert _row(md, "Approval-rate parity") == "| Approval-rate parity | 0.8256 | ≥ 0.8 | fairness: pass |"
    assert _row(md, "Excluded segment share") == "| Excluded segment share | 0.004211 | ≤ 0.05 | fairness: pass |"
    assert _row(md, "Holdout rows") == "| Holdout rows | 177162 | ≥ 10000 | evaluation: pass |"
    assert _row(md, "Holdout positives") == "| Holdout positives | 6125 | ≥ 1000 | evaluation: pass |"
    assert _row(md, "Holdout share") == "| Holdout share | 0.3 | ≥ 0.2 | evaluation: pass |"
    assert _row(md, "PR-AUC") == "| PR-AUC | 0.5002 | none | informational |"
    assert _row(md, "Precision at threshold") == "| Precision at threshold | 0.1637 | none | informational |"


def test_metric_result_comes_from_the_decision_not_the_numbers():
    # AUC 0.887 is above 0.85, but the policy said performance failed: the row says so.
    d = _decision(allow=False, violations=[{"rule": "performance", "msg": "something"}])
    assert _row(_render(decision=d), "ROC-AUC").endswith("| performance: fail |")
    # And a metric under its threshold still reads pass when the policy passed the rule.
    low = copy.deepcopy(REPORT)
    low["metrics"]["auc"] = 0.5
    assert _row(_render(report=low), "ROC-AUC") == "| ROC-AUC | 0.5 | ≥ 0.85 | performance: pass |"


def test_metric_skipped_check_and_skipped_rule():
    d = _decision(
        allow=False,
        violations=[{"rule": "evaluation", "msg": "no threshold"}],
        checks_skipped=[{"rule": "fairness", "check": "approval_rate_parity", "reason": "no valid decision threshold"}],
        rules_skipped=["drift"],
    )
    md = _render(decision=d)
    assert _row(md, "Approval-rate parity").endswith("| fairness: skipped (no valid decision threshold) |")
    assert _row(md, "Score PSI").endswith("| drift: skipped |")


def test_threshold_not_in_an_older_decision_prints_not_recorded():
    md = _render(decision=json.loads((EVIDENCE / "decision.json").read_text()))
    assert _row(md, "Holdout rows") == "| Holdout rows | 177162 | not recorded | evaluation: pass |"
    assert _row(md, "ROC-AUC") == "| ROC-AUC | 0.8869 | ≥ 0.85 | performance: pass |"


def test_missing_metric_prints_missing():
    r = copy.deepcopy(REPORT)
    del r["metrics"]["flag_rate"]
    r["evaluation"].pop("train_rows")
    md = _render(report=r)
    assert _row(md, "Flag rate") == "| Flag rate | missing | ≤ 0.3 | performance: pass |"
    assert _row(md, "Holdout share").startswith("| Holdout share | missing |")


def test_threshold_selection():
    md = _render()
    assert ("**Threshold:** 0.32 (method=min_expected_cost, cost_fn=100.0, cost_fp=5.0, "
            "selected_on=last 20% of the training data by TransactionDT)") in md
    assert "**Columns:** label isFraud, segments card6" in md


def test_segments_and_excluded_by_name():
    md = _render()
    assert "| debit | 136791 | 0.8724 |" in md
    assert "| credit | 39625 | 0.7202 |" in md
    # Named, with "<" escaped so GitHub doesn't swallow it as an HTML tag.
    assert "| \\<missing\\> | 745 |" in md
    assert "| debit or credit | 1 |" in md
    assert "**Minimum segment size:** 1000" in md
    assert "2 segments, 746 rows" in md


def test_unlisted_excluded_segments_are_counted():
    r = copy.deepcopy(REPORT)
    r["evaluation"]["excluded_segments"]["unlisted"] = 7
    assert "7 more excluded segments are not named in the report" in _render(report=r)


def test_drift_lists_top_feature_psi_as_informational():
    md = _render()
    assert "| TransactionID | 12.43 |" in md
    assert "informational" in md.split("### Drift", 1)[1].split("###", 1)[0]


def test_past_only_section():
    md = _render()
    section = md.split("### Split and past-only check", 1)[1].split("###", 1)[0]
    assert "cut 0.5" in section
    assert "88581/88581" in section
    assert "passed" in section
    assert "| train_identity.csv | 109911 | 34322 | 0 |" in section
    assert "train_transaction.csv" in section and "10437998.1" in section


def test_failed_past_only_names_the_first_change():
    r = _report(past_only_check={
        "cut_fraction": 0.5, "cut_time": 50.0, "rows_before_cut": 18000, "rows_after_cut": 18000,
        "passed": False, "changed_rows": 9000, "changed_columns": ["leak"],
        "first_change": {"key": "42000", "column": "leak"},
    })
    section = _render(report=r).split("### Split and past-only check", 1)[1].split("###", 1)[0]
    assert "failed" in section
    assert "9000 rows" in section and "leak" in section
    # The report may show the key; the decision message and the audit log never do.
    assert "42000" in section


def test_provenance_not_recorded():
    md = _render()
    section = md.split("### Provenance", 1)[1]
    assert "- Run: not recorded" in section
    assert "- Owner: not recorded" in section
    assert "- Audit log tip: not recorded" in section
    assert "- report.json sha256: not recorded" in section


def test_provenance_with_values_escaped():
    ctx = RunContext(
        run_url="https://github.com/o/r/actions/runs/1", run_attempt=2, owner_repository="o/r|x",
        owner_commit="abc123", modelguard_repository="Tejasvaidya10/modelguard", decided_at="2026-12-04T10:00:00Z",
        report_sha256="sha256:" + "a" * 64, decision_sha256="sha256:" + "b" * 64, audit_tip="3:sha256:" + "c" * 64,
    )
    section = _render(ctx=ctx).split("### Provenance", 1)[1]
    assert "- Run: https://github.com/o/r/actions/runs/1 (attempt 2)" in section
    assert "- Owner: o/r\\|x `abc123`" in section
    assert f"- report.json sha256: `sha256:{'a' * 64}`" in section
    assert f"- decision.json sha256: `sha256:{'b' * 64}`" in section
    assert f"- Audit log tip: `3:sha256:{'c' * 64}`" in section
    assert "- Decided at: 2026-12-04T10:00:00Z" in section
    assert "Tejasvaidya10/modelguard" in section


def test_keeps_todays_summary_strings():
    md = _render()
    assert "| ROC-AUC |" in md
    assert "ModelGuard `f87799dd570ac634079931b3aa736a1a9c0223df`" in md
    assert "Policy digest `sha256:09accdd85437a877b49009d8a3fccef7feba7b1b0b0817f3840af670afd96f04` · OPA 1.23.0" in md
    assert f"Dataset hash `{REPORT['data']['dataset_hash']}`" in md


def test_escapes_owner_strings():
    r = copy.deepcopy(REPORT)
    r["evaluation"]["segments"][0]["value"] = "de|bit\nx"
    r["evaluation"]["excluded_segments"]["values"][1]["value"] = "a|b"
    d = _decision(
        allow=False,
        violations=[{"rule": "drift", "msg": "a|b\nc"}],
        evaluation_context=dict(DECISION["evaluation_context"], segment_column="x|y"),
    )
    md = _render(report=r, decision=d)
    assert "fail: a\\|b c" in md
    assert "segments x\\|y" in md
    assert "| de\\|bit x |" in md
    assert "| a\\|b | 1 |" in md
    for line in md.splitlines():
        if line.startswith("|") and not line.startswith("|---"):
            assert line.startswith("| ") and line.endswith(" |"), line


@pytest.mark.parametrize("broken", [
    {}, {"metrics": None, "evaluation": "x", "drift": [], "fairness": 3},
])
def test_malformed_report_never_crashes(broken):
    md = _render(report=broken)
    assert md.startswith("## ModelGuard: ALLOW")
    assert _row(md, "ROC-AUC").startswith("| ROC-AUC | missing |")


def test_deterministic():
    ctx = RunContext(run_url="u", owner_commit="c")
    assert _render(ctx=ctx) == _render(ctx=ctx)


def test_from_env_reads_github_facts():
    env = {
        "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "42",
        "GITHUB_RUN_ATTEMPT": "3", "GITHUB_SHA": "f" * 40, "MODELGUARD_REPOSITORY": "Tejasvaidya10/modelguard",
    }
    ctx = RunContext.from_env(env, registration="registered x v1, alias production")
    assert ctx.run_url == "https://github.com/o/r/actions/runs/42"
    assert ctx.run_attempt == 3
    assert ctx.owner_repository == "o/r" and ctx.owner_commit == "f" * 40
    assert ctx.modelguard_repository == "Tejasvaidya10/modelguard"
    assert ctx.registration == "registered x v1, alias production"
    assert RunContext.from_env({}) == RunContext()
    assert RunContext.from_env({"GITHUB_RUN_ATTEMPT": "x", "GITHUB_SHA": ""}) == RunContext()
