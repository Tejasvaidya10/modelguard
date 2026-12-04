"""Render a policy decision as text or JSON, plus the Markdown escaping helpers.

Rendering never decides anything: pass, fail, and skipped all come from the
policy's decision. The Markdown job summary is the validation report
(`validation_report.py`), which escapes every value that can come from a model
repo with `_md` before it reaches a table.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from modelguard.gate import Decision, SkippedCheck
from modelguard.manifest import Manifest


def decision_dict(decision: Decision, manifest: Manifest) -> dict[str, Any]:
    m = manifest.model
    return {
        "allow": decision.allow,
        "model": {"name": m.name, "version": m.version, "risk_tier": m.risk_tier},
        "violations": [{"rule": v.rule, "msg": v.msg} for v in decision.violations],
        "rules_evaluated": list(decision.rules_evaluated),
        "rules_skipped": list(decision.rules_skipped),
        "checks_skipped": [{"rule": c.rule, "check": c.check, "reason": c.reason} for c in decision.checks_skipped],
        "evaluation_context": decision.evaluation_context,
        "effective_thresholds": decision.effective_thresholds,
        "policy_digest": decision.policy_digest,
        "opa_version": decision.opa_version,
    }


def render_json(decision: Decision, manifest: Manifest) -> str:
    return json.dumps(decision_dict(decision, manifest), indent=2)


def describe_threshold(ctx: Mapping[str, Any]) -> str:
    value = ctx.get("decision_threshold")
    if value is None:
        return "missing"
    selection = ctx.get("threshold_selection")
    if selection is None:
        return f"{value} (selection criterion missing)"
    keys = (["method"] if "method" in selection else []) + sorted(k for k in selection if k != "method")
    return f"{value} ({', '.join(f'{k}={selection[k]}' for k in keys)})"


def describe_columns(ctx: Mapping[str, Any]) -> str:
    label = ctx.get("label_column") or "missing"
    segment = ctx.get("segment_column") or "missing"
    return f"label {label}, segments {segment}"


def _skipped_by_reason(checks: Iterable[SkippedCheck]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for c in checks:
        grouped.setdefault(c.reason, []).append(f"{c.rule}.{c.check}")
    return grouped


def render_text(decision: Decision, manifest: Manifest) -> str:
    m = manifest.model
    lines = [f"{'ALLOW' if decision.allow else 'DENY'}  {m.name} {m.version}  (tier {m.risk_tier})", ""]

    order = {rule: i for i, rule in enumerate(decision.rules_evaluated)}
    violations = sorted(decision.violations, key=lambda v: order.get(v.rule, len(order)))
    width = max((len(v.rule) for v in violations), default=0)
    lines += [f"  ✗ {v.rule.ljust(width)}  {v.msg}" for v in violations]

    if decision.rules_skipped:
        lines.append(f"  – skipped: {', '.join(decision.rules_skipped)}")

    failed = {v.rule for v in decision.violations}
    skipped = set(decision.rules_skipped)
    passed = [r for r in decision.rules_evaluated if r not in failed and r not in skipped]
    if passed:
        lines.append("  " + "  ".join(f"✓ {r}" for r in passed))

    for reason, checks in _skipped_by_reason(decision.checks_skipped).items():
        lines.append(f"  – skipped ({reason}): {', '.join(checks)}")

    ctx = decision.evaluation_context
    lines += [
        "",
        f"threshold: {describe_threshold(ctx)}",
        f"columns: {describe_columns(ctx)}",
        f"policy digest: {decision.policy_digest}",
        f"opa: {decision.opa_version}",
    ]
    return "\n".join(lines)


def _md(value: Any) -> str:
    """One table cell or inline value: no pipes or line breaks from model-repo text.

    `<` and `>` are escaped too, so a value like `<missing>` isn't swallowed as an HTML tag.
    """
    return (
        str(value).replace("|", "\\|").replace("<", "\\<").replace(">", "\\>")
        .replace("\r", " ").replace("\n", " ")
    )


def _fmt(value: Any) -> str:
    if value is None:
        return "missing"
    if isinstance(value, bool) or not isinstance(value, int | float):
        return _md(value)
    if isinstance(value, int):
        return str(value)
    return f"{value:.4g}"
