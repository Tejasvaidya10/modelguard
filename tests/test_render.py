"""The Markdown job summary: built from a Decision, so no OPA is needed here."""

from __future__ import annotations

from conftest import EXAMPLES
from modelguard.gate import Decision, SkippedCheck, Violation
from modelguard.manifest import load_manifest
from modelguard.render import render_markdown, render_text
from modelguard.run_report import load_report

MANIFEST = load_manifest(EXAMPLES / "model.yaml")
REPORT = load_report(EXAMPLES / "report.json")
RULES = ("tier_config", "performance", "drift", "fairness", "evaluation")
CONTEXT = {
    "label_column": "isFraud",
    "segment_column": "card6",
    "decision_threshold": 0.34,
    "threshold_selection": {"method": "min_expected_cost", "cost_fp": 5.0},
}


def _decision(**changes) -> Decision:
    base = dict(
        allow=True, violations=(), rules_evaluated=RULES, rules_skipped=(), checks_skipped=(),
        evaluation_context=CONTEXT, effective_thresholds={}, policy_digest="sha256:abc", opa_version="1.23.0",
    )
    base.update(changes)
    if base["violations"] or base["checks_skipped"]:
        base["allow"] = False
    return Decision(**base)


def test_markdown_header():
    assert render_markdown(_decision(), MANIFEST).startswith("## ModelGuard: ALLOW sentrynet-fraud 1.4.0 (tier 1)\n")
    deny = _decision(violations=(Violation("drift", "PSI 0.5 exceeds limit 0.1"),))
    assert render_markdown(deny, MANIFEST).startswith("## ModelGuard: DENY sentrynet-fraud 1.4.0 (tier 1)\n")


def test_markdown_rule_rows():
    d = _decision(violations=(Violation("drift", "PSI 0.5 exceeds limit 0.1"),), rules_skipped=("fairness",))
    md = render_markdown(d, MANIFEST)
    assert "| performance | pass |" in md
    assert "| drift | fail: PSI 0.5 exceeds limit 0.1 |" in md
    assert "| fairness | skipped (risk config broken) |" in md


def test_markdown_joins_multiple_violations():
    d = _decision(violations=(Violation("evaluation", "first"), Violation("evaluation", "second")))
    assert "| evaluation | fail: first; second |" in render_markdown(d, MANIFEST)


def test_markdown_skipped_line():
    skipped = (
        SkippedCheck("performance", "recall_at_threshold", "no valid decision threshold"),
        SkippedCheck("fairness", "approval_rate_parity", "no valid decision threshold"),
    )
    md = render_markdown(_decision(checks_skipped=skipped), MANIFEST)
    assert ("**Skipped (no valid decision threshold):** performance.recall_at_threshold, "
            "fairness.approval_rate_parity") in md


def test_markdown_metrics_table():
    md = render_markdown(_decision(), MANIFEST, REPORT)
    assert "| ROC-AUC | 0.91 |" in md
    assert "| Flag rate | 0.17 |" in md
    assert "| Holdout rows | 177162 |" in md
    assert "| Metric |" not in render_markdown(_decision(), MANIFEST)


def test_markdown_missing_metric():
    report = REPORT.model_copy(update={"metrics": REPORT.metrics.model_copy(update={"flag_rate": None})})
    assert "| Flag rate | missing |" in render_markdown(_decision(), MANIFEST, report)


def test_markdown_threshold_and_columns():
    md = render_markdown(_decision(), MANIFEST)
    assert "**Threshold:** 0.34 (method=min_expected_cost, cost_fp=5.0)" in md
    assert "**Columns:** label isFraud, segments card6" in md


def test_markdown_escapes_pipes_and_newlines():
    d = _decision(
        violations=(Violation("drift", "a|b\nc"),),
        evaluation_context=dict(CONTEXT, segment_column="x|y"),
    )
    md = render_markdown(d, MANIFEST, REPORT)
    assert "fail: a\\|b c" in md
    assert "segments x\\|y" in md
    for line in md.splitlines():
        if line.startswith("|") and not line.startswith("|---"):
            assert line.startswith("| ") and line.endswith(" |"), line


def test_markdown_footer_commit():
    assert "ModelGuard `abc123`" in render_markdown(_decision(), MANIFEST, commit="abc123")
    assert "ModelGuard `unknown`" in render_markdown(_decision(), MANIFEST)
    assert "Policy digest `sha256:abc` · OPA 1.23.0" in render_markdown(_decision(), MANIFEST)


def test_markdown_registration_line():
    line = "registered sentrynet-fraud v3, alias production"
    md = render_markdown(_decision(), MANIFEST, registration=line)
    assert f"\n{line}\n" in md
    assert md.index(line) < md.index("Policy digest")
    assert "registered" not in render_markdown(_decision(), MANIFEST)


def test_markdown_never_drops_a_violation():
    # A violation whose rule isn't in rules_evaluated still gets a row.
    d = _decision(violations=(
        Violation("drift", "PSI 0.5 exceeds limit 0.1"),
        Violation("new_rule", "first | problem"),
        Violation("new_rule", "second"),
    ))
    md = render_markdown(d, MANIFEST)
    assert "| drift | fail: PSI 0.5 exceeds limit 0.1 |" in md
    assert "| new_rule | fail: first \\| problem; second |" in md


def test_text_never_drops_a_violation():
    d = _decision(violations=(Violation("new_rule", "something failed"), Violation("drift", "PSI high")))
    lines = render_text(d, MANIFEST).splitlines()
    assert any("✗ drift" in line and "PSI high" in line for line in lines)
    assert any("✗ new_rule" in line and "something failed" in line for line in lines)
