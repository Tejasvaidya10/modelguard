"""`modelguard check`: render the policy decision and map it to an exit code.

The CLI never decides anything. Pass, fail, and skipped all come from the
policy's decision. Exit codes: 0 allow, 1 deny, 2 invalid input or gate error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from modelguard.errors import ModelGuardError
from modelguard.gate import Decision, evaluate
from modelguard.manifest import Manifest, load_manifest
from modelguard.run_report import load_report



def default_policies_dir(package_dir: Path) -> Path:
    """The policies shipped inside the installed package, else the checkout's.

    A built wheel carries modelguard/policies/ (copied at build time), so the
    policy version always matches the package version. Running from a source
    checkout or editable install, the top-level policies/ is used instead.
    """
    packaged = package_dir / "policies"
    checkout = package_dir.parent / "policies"
    if packaged.is_dir() or not checkout.is_dir():
        return packaged  # if neither exists, the gate reports the missing directory
    return checkout


DEFAULT_POLICIES = default_policies_dir(Path(__file__).resolve().parent)

EXIT_ALLOW, EXIT_DENY, EXIT_ERROR = 0, 1, 2


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        manifest = load_manifest(args.manifest)
        report = load_report(args.report)
        decision = evaluate(manifest, report, args.policies)
    except ModelGuardError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as e:  # noqa: BLE001 - a crash must never exit 1 ("denied")
        print(f"error: unexpected {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_ERROR
    render = render_json if args.format == "json" else render_text
    print(render(decision, manifest))
    return EXIT_ALLOW if decision.allow else EXIT_DENY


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

    lines += ["", f"policy digest: {decision.policy_digest}", f"opa: {decision.opa_version}"]
    return "\n".join(lines)


def render_json(decision: Decision, manifest: Manifest) -> str:
    m = manifest.model
    return json.dumps(
        {
            "allow": decision.allow,
            "model": {"name": m.name, "version": m.version, "risk_tier": m.risk_tier},
            "violations": [{"rule": v.rule, "msg": v.msg} for v in decision.violations],
            "rules_evaluated": list(decision.rules_evaluated),
            "rules_skipped": list(decision.rules_skipped),
            "effective_thresholds": decision.effective_thresholds,
            "policy_digest": decision.policy_digest,
            "opa_version": decision.opa_version,
        },
        indent=2,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="modelguard", description="Policy-as-code ML model release gate.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="Decide whether a model may be promoted.")
    check.add_argument("--manifest", required=True, type=Path, help="path to model.yaml")
    check.add_argument("--report", required=True, type=Path, help="path to the training-run report.json")
    check.add_argument(
        "--policies", type=Path, default=DEFAULT_POLICIES,
        help="policy directory (default: the policies/ shipped with ModelGuard)",
    )
    check.add_argument("--format", choices=["text", "json"], default="text")
    return parser
