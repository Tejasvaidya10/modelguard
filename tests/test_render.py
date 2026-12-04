"""The text rendering: built from a Decision, so no OPA is needed here.

The Markdown job summary is the validation report; see test_validation_report.py.
"""

from __future__ import annotations

from conftest import EXAMPLES
from modelguard.gate import Decision, Violation
from modelguard.manifest import load_manifest
from modelguard.render import _md, render_text

MANIFEST = load_manifest(EXAMPLES / "model.yaml")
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


def test_text_never_drops_a_violation():
    d = _decision(violations=(Violation("new_rule", "something failed"), Violation("drift", "PSI high")))
    lines = render_text(d, MANIFEST).splitlines()
    assert any("✗ drift" in line and "PSI high" in line for line in lines)
    assert any("✗ new_rule" in line and "something failed" in line for line in lines)


def test_md_escapes_table_breakers_and_html():
    assert _md("a|b\r\nc") == "a\\|b  c"
    assert _md("<missing>") == "\\<missing\\>"
