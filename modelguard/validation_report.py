"""The Markdown validation report: what was decided, against which thresholds, from which run.

A pure function of report.json, decision.json and a few run facts, so the same
inputs always give the same bytes. It never decides anything: every pass, fail
and skip comes from decision.json, and it never compares a metric with a
threshold itself. Every value that can come from a model repo goes through
`_md` before it reaches the page.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

from modelguard.render import _fmt, _md, describe_columns, describe_threshold

NOT_RECORDED = "not recorded"
CONFIG_BROKEN = "skipped (risk config broken)"

# (label, section, key, threshold key or None, rule, check name in checks_skipped)
_PERFORMANCE = [
    ("ROC-AUC", "metrics", "auc", "min_auc", "performance", None),
    ("Recall at threshold", "metrics", "recall_at_threshold", "min_recall", "performance", "recall_at_threshold"),
    ("Flag rate", "metrics", "flag_rate", "max_flag_rate", "performance", "flag_rate"),
    ("p95 latency (ms)", "metrics", "latency_ms_p95", "max_latency_ms_p95", "performance", None),
    ("Score PSI", "drift", "psi", "max_psi", "drift", None),
]
_INFORMATIONAL = [
    ("PR-AUC", "metrics", "pr_auc"),
    ("Precision at threshold", "metrics", "precision_at_threshold"),
]
# min_* thresholds that are not fairness floors; any other min_<check> is one.
_NON_FAIRNESS_MINIMUMS = {
    "min_auc", "min_recall", "min_holdout_fraction", "min_holdout_rows", "min_holdout_positives", "min_segment_size",
}
_FAIRNESS_LABELS = {"approval_rate_parity": "Approval-rate parity"}


@dataclass(frozen=True)
class RunContext:
    """Run facts that are not in report.json or decision.json. None prints as "not recorded"."""

    run_url: str | None = None
    run_attempt: int | None = None
    owner_repository: str | None = None
    owner_commit: str | None = None
    modelguard_repository: str | None = None
    registration: str | None = None
    decided_at: str | None = None
    report_sha256: str | None = None
    decision_sha256: str | None = None
    audit_tip: str | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str], **overrides: Any) -> RunContext:
        def get(name: str) -> str | None:
            return environ.get(name) or None

        server, repo, run_id = get("GITHUB_SERVER_URL"), get("GITHUB_REPOSITORY"), get("GITHUB_RUN_ID")
        attempt = get("GITHUB_RUN_ATTEMPT")
        ctx = cls(
            run_url=f"{server}/{repo}/actions/runs/{run_id}" if server and repo and run_id else None,
            run_attempt=int(attempt) if attempt and attempt.isdigit() else None,
            owner_repository=repo,
            owner_commit=get("GITHUB_SHA"),
            modelguard_repository=get("MODELGUARD_REPOSITORY"),
        )
        known = {f.name for f in fields(cls)}
        unknown = set(overrides) - known
        if unknown:
            raise TypeError(f"unknown RunContext fields: {sorted(unknown)}")
        return replace(ctx, **overrides)


def render_validation_report(report: Mapping[str, Any], decision: Mapping[str, Any], ctx: RunContext) -> str:
    report = report if isinstance(report, Mapping) else {}
    lines: list[str] = []
    lines += _decision_section(decision, ctx)
    lines += _rules_section(decision)
    lines += _metrics_section(report, decision)
    lines += _threshold_section(decision)
    lines += _segments_section(report, decision)
    lines += _drift_section(report)
    lines += _split_section(report)
    lines += _provenance_section(report, decision, ctx)
    return "\n".join(lines)


# --- helpers ----------------------------------------------------------------------


def _get(mapping: Any, *path: str) -> Any:
    """A nested value, or None when any level is missing or not a mapping."""
    for key in path:
        if not isinstance(mapping, Mapping):
            return None
        mapping = mapping.get(key)
    return mapping


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _plain(value: Any) -> str:
    """A number as written (no rounding), for cutoffs and times."""
    return "missing" if value is None else _md(value)


def _code(value: Any) -> str:
    return f"`{_md(value)}`" if value is not None else NOT_RECORDED


def _or_not_recorded(value: Any) -> str:
    return NOT_RECORDED if value is None else _md(value)


def _violations_by_rule(decision: Mapping[str, Any]) -> dict[str, list[str]]:
    messages: dict[str, list[str]] = {}
    for v in _list(decision.get("violations")):
        if isinstance(v, Mapping):
            messages.setdefault(str(v.get("rule")), []).append(str(v.get("msg")))
    return messages


def _rule_result(decision: Mapping[str, Any], rule: str, check: str | None = None) -> str:
    if rule in _violations_by_rule(decision):
        return "fail"
    if rule in _list(decision.get("rules_skipped")):
        return "skipped"
    if check is not None:
        for c in _list(decision.get("checks_skipped")):
            if isinstance(c, Mapping) and c.get("rule") == rule and c.get("check") == check:
                return f"skipped ({c.get('reason')})"
    if rule in _list(decision.get("rules_evaluated")):
        return "pass"
    return NOT_RECORDED


def _threshold(decision: Mapping[str, Any], key: str) -> str:
    thresholds = decision.get("effective_thresholds")
    value = thresholds.get(key) if isinstance(thresholds, Mapping) else None
    if value is None:
        return NOT_RECORDED
    return f"{'≥' if key.startswith('min_') else '≤'} {_fmt(value)}"


# --- sections ---------------------------------------------------------------------


def _decision_section(decision: Mapping[str, Any], ctx: RunContext) -> list[str]:
    model = decision.get("model") if isinstance(decision.get("model"), Mapping) else {}
    verdict = "ALLOW" if decision.get("allow") is True else "DENY"
    lines = [
        f"## ModelGuard: {verdict} {_fmt(model.get('name'))} {_fmt(model.get('version'))}"
        f" (tier {_fmt(model.get('risk_tier'))})",
        "",
    ]
    if ctx.registration:
        lines += [_md(ctx.registration), ""]
    return lines


def _rules_section(decision: Mapping[str, Any]) -> list[str]:
    messages = _violations_by_rule(decision)
    evaluated = [str(r) for r in _list(decision.get("rules_evaluated"))]
    skipped = _list(decision.get("rules_skipped"))
    lines = ["### Rules", "", "| Rule | Result |", "|---|---|"]
    for rule in evaluated:
        if rule in messages:
            result = "fail: " + "; ".join(messages[rule])
        elif rule in skipped:
            result = CONFIG_BROKEN
        else:
            result = "pass"
        lines.append(f"| {_md(rule)} | {_md(result)} |")
    # Never drop a violation: a rule the decision didn't list still gets a row.
    for rule, msgs in messages.items():
        if rule not in evaluated:
            lines.append(f"| {_md(rule)} | {_md('fail: ' + '; '.join(msgs))} |")
    lines.append("")

    grouped: dict[str, list[str]] = {}
    for c in _list(decision.get("checks_skipped")):
        if isinstance(c, Mapping):
            grouped.setdefault(str(c.get("reason")), []).append(f"{c.get('rule')}.{c.get('check')}")
    for reason, checks in grouped.items():
        lines += [f"**Skipped ({_md(reason)}):** {_md(', '.join(checks))}", ""]
    return lines


def _fairness_checks(report: Mapping[str, Any], decision: Mapping[str, Any]) -> list[str]:
    checks = [str(k) for k in report["fairness"]] if isinstance(report.get("fairness"), Mapping) else []
    thresholds = decision.get("effective_thresholds")
    if isinstance(thresholds, Mapping):
        for key in sorted(str(k) for k in thresholds):
            if key.startswith("min_") and key not in _NON_FAIRNESS_MINIMUMS and key[4:] not in checks:
                checks.append(key[4:])
    return checks


def _holdout_share(evaluation: Any) -> float | None:
    holdout, train = _count(_get(evaluation, "holdout_rows")), _count(_get(evaluation, "train_rows"))
    if holdout is None or train is None or holdout + train == 0:
        return None
    return holdout / (holdout + train)  # displayed only: the policy decides


def _metrics_section(report: Mapping[str, Any], decision: Mapping[str, Any]) -> list[str]:
    evaluation = report.get("evaluation")
    rows: list[tuple[str, Any, str, str]] = []
    for label, section, key, threshold_key, rule, check in _PERFORMANCE:
        result = f"{rule}: {_rule_result(decision, rule, check)}"
        rows.append((label, _get(report, section, key), _threshold(decision, threshold_key), result))
    for check in _fairness_checks(report, decision):
        label = _FAIRNESS_LABELS.get(check, check)
        result = f"fairness: {_rule_result(decision, 'fairness', check)}"
        rows.append((label, _get(report, "fairness", check), _threshold(decision, f"min_{check}"), result))
    rows += [
        ("Excluded segment share", _get(evaluation, "excluded_segment_share"),
         _threshold(decision, "max_excluded_segment_share"), f"fairness: {_rule_result(decision, 'fairness')}"),
        ("Holdout rows", _get(evaluation, "holdout_rows"),
         _threshold(decision, "min_holdout_rows"), f"evaluation: {_rule_result(decision, 'evaluation')}"),
        ("Holdout positives", _get(evaluation, "holdout_positives"),
         _threshold(decision, "min_holdout_positives"), f"evaluation: {_rule_result(decision, 'evaluation')}"),
        ("Holdout share", _holdout_share(evaluation),
         _threshold(decision, "min_holdout_fraction"), f"evaluation: {_rule_result(decision, 'evaluation')}"),
    ]
    rows += [(label, _get(report, section, key), "none", "informational") for label, section, key in _INFORMATIONAL]

    lines = [
        "### Metrics against effective thresholds",
        "",
        "Result is the policy's result for the rule that checks the metric.",
        "",
        "| Metric | Value | Threshold | Result |",
        "|---|---|---|---|",
    ]
    lines += [f"| {_md(label)} | {_fmt(value)} | {threshold} | {_md(result)} |" for label, value, threshold, result in rows]
    lines.append("")
    return lines


def _threshold_section(decision: Mapping[str, Any]) -> list[str]:
    ctx = decision.get("evaluation_context")
    ctx = ctx if isinstance(ctx, Mapping) else {}
    selection = ctx.get("threshold_selection")
    if selection is not None and not isinstance(selection, Mapping):
        ctx = {**ctx, "threshold_selection": {"value": selection}}
    return [
        "### Threshold selection",
        "",
        f"**Threshold:** {_md(describe_threshold(ctx))}",
        f"**Columns:** {_md(describe_columns(ctx))}",
        "",
    ]


def _segments_section(report: Mapping[str, Any], decision: Mapping[str, Any]) -> list[str]:
    evaluation = report.get("evaluation")
    lines = ["### Segments", ""]
    floor = _threshold(decision, "min_segment_size")
    lines += [f"**Minimum segment size:** {_fmt(_get(evaluation, 'min_segment_size'))} (policy floor: {floor})", ""]

    segments = [s for s in _list(_get(evaluation, "segments")) if isinstance(s, Mapping)]
    if segments:
        lines += ["| Segment | Rows | Approval rate |", "|---|---|---|"]
        lines += [f"| {_md(s.get('value'))} | {_fmt(s.get('rows'))} | {_fmt(s.get('approval_rate'))} |" for s in segments]
        lines.append("")
    else:
        lines += ["No included segments recorded.", ""]

    excluded = _get(evaluation, "excluded_segments")
    if isinstance(excluded, Mapping):
        lines += [
            f"**Excluded (below the minimum size):** {_fmt(excluded.get('count'))} segments, "
            f"{_fmt(excluded.get('rows'))} rows, share {_fmt(_get(evaluation, 'excluded_segment_share'))}",
            "",
        ]
        named = [s for s in _list(excluded.get("values")) if isinstance(s, Mapping)]
        if named:
            lines += ["| Excluded segment | Rows |", "|---|---|"]
            lines += [f"| {_md(s.get('value'))} | {_fmt(s.get('rows'))} |" for s in named]
            lines.append("")
        unlisted = _count(excluded.get("unlisted"))
        if unlisted:
            lines += [f"{unlisted} more excluded segments are not named in the report.", ""]
    else:
        lines += ["**Excluded (below the minimum size):** not recorded", ""]
    return lines


def _drift_section(report: Mapping[str, Any]) -> list[str]:
    lines = [
        "### Drift",
        "",
        f"Score PSI {_fmt(_get(report, 'drift', 'psi'))} is the gated drift number (see the metrics table). "
        "The feature PSIs below are informational and not gated.",
        "",
    ]
    top = [f for f in _list(_get(report, "drift", "feature_psi_top")) if isinstance(f, Mapping)]
    if top:
        lines += ["| Feature | PSI |", "|---|---|"]
        lines += [f"| {_md(f.get('feature'))} | {_fmt(f.get('psi'))} |" for f in top]
        lines.append("")
    return lines


def _split_section(report: Mapping[str, Any]) -> list[str]:
    split = _get(report, "evaluation", "raw_split")
    lines = ["### Split and past-only check", ""]
    if isinstance(split, Mapping):
        lines += [
            f"**Raw split:** event table {_plain(split.get('event_table'))}, cutoff {_plain(split.get('cutoff'))}, "
            f"{_fmt(split.get('train_events'))} train events, {_fmt(split.get('holdout_events'))} holdout events.",
            "",
        ]
        joined = [t for t in _list(split.get("joined_tables")) if isinstance(t, Mapping)]
        if joined:
            lines += ["| Joined table | Train rows | Holdout rows | Dropped rows |", "|---|---|---|---|"]
            lines += [
                f"| {_md(t.get('file'))} | {_fmt(t.get('train_rows'))} | {_fmt(t.get('holdout_rows'))} "
                f"| {_fmt(t.get('dropped_rows'))} |"
                for t in joined
            ]
            lines.append("")
    else:
        lines += ["**Raw split:** not recorded", ""]

    check = _get(report, "evaluation", "past_only_check")
    if isinstance(check, Mapping):
        passed = check.get("passed")
        verdict = "passed" if passed is True else "failed" if passed is False else "result missing"
        lines.append(
            f"**Past-only check:** {verdict}: cut {_plain(check.get('cut_fraction'))} "
            f"(time {_plain(check.get('cut_time'))}), rows before/after the cut "
            f"{_fmt(check.get('rows_before_cut'))}/{_fmt(check.get('rows_after_cut'))}."
        )
        if passed is not True:
            columns = ", ".join(str(c) for c in _list(check.get("changed_columns"))) or "none"
            lines.append(f"Changed: {_fmt(check.get('changed_rows'))} rows, columns {_md(columns)}.")
            first = check.get("first_change")
            if isinstance(first, Mapping):
                lines.append(f"First change: key {_code(first.get('key'))}, column {_code(first.get('column'))}.")
        lines.append("")
    else:
        lines += ["**Past-only check:** not recorded", ""]
    return lines


def _provenance_section(report: Mapping[str, Any], decision: Mapping[str, Any], ctx: RunContext) -> list[str]:
    model = decision.get("model") if isinstance(decision.get("model"), Mapping) else {}
    run = NOT_RECORDED if ctx.run_url is None else _md(ctx.run_url)
    if ctx.run_url is not None and ctx.run_attempt is not None:
        run += f" (attempt {ctx.run_attempt})"
    owner = NOT_RECORDED
    if ctx.owner_repository is not None or ctx.owner_commit is not None:
        owner = f"{_or_not_recorded(ctx.owner_repository)} {_code(ctx.owner_commit)}"
    modelguard = f"ModelGuard {_code(decision.get('modelguard_commit'))}"
    if ctx.modelguard_repository is not None:
        modelguard += f" ({_md(ctx.modelguard_repository)})"
    return [
        "### Provenance",
        "",
        f"- Model: {_fmt(model.get('name'))} {_fmt(model.get('version'))} (tier {_fmt(model.get('risk_tier'))})",
        f"- {modelguard}",
        f"- Owner: {owner}",
        f"- Policy digest {_code(decision.get('policy_digest'))} · OPA {_fmt(decision.get('opa_version'))}",
        f"- Dataset hash {_code(_get(report, 'data', 'dataset_hash'))}",
        f"- report.json sha256: {_code(ctx.report_sha256)}",
        f"- decision.json sha256: {_code(ctx.decision_sha256)}",
        f"- Run: {run}",
        f"- Decided at: {_or_not_recorded(ctx.decided_at)}",
        f"- Audit log tip: {_code(ctx.audit_tip)}",
        "",
    ]
