"""`modelguard check`, `run` and `report`: render the decision and map it to an exit code.

The CLI never decides anything. Pass, fail, and skipped all come from the
policy's decision. Exit codes for `check` and `run`: 0 allow, 1 deny, 2 invalid
input or gate error. `report` exits 0, or 2 when it can't read its inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
from pathlib import Path

from modelguard.errors import ModelGuardError
from modelguard.gate import evaluate
from modelguard.manifest import load_manifest
from modelguard.render import render_json, render_markdown, render_text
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
    if args.command == "run":
        return _run(args)
    if args.command == "report":
        return _report(args)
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


def _terminated(signum: int, frame: object) -> None:
    # Turn SIGTERM (CI cancellation, `kill`) into an exception, so the owner
    # command runner kills its process group on the way out instead of
    # leaving it running. The exit code is 128 + signal: never allow or deny.
    raise SystemExit(128 + signum)


def _run(args: argparse.Namespace) -> int:
    commit = os.environ.get("MODELGUARD_COMMIT") or "unknown"
    signal.signal(signal.SIGTERM, _terminated)
    try:
        # Imported here so `modelguard check` never loads the pipeline dependencies.
        from modelguard.pipeline import run_pipeline
        from modelguard.registry import registration_line

        result = run_pipeline(
            args.manifest, args.workdir, policies_dir=args.policies, register=args.register, commit=commit
        )
        registered = (
            registration_line(result.manifest.model.name, result.registered_version)
            if result.registered_version is not None
            else None
        )
        render = render_json if args.format == "json" else render_text
        output = render(result.decision, result.manifest)
        summary = render_markdown(result.decision, result.manifest, result.report, commit, registration=registered)
    except ModelGuardError as e:
        print(f"error: {e}", file=sys.stderr)
        _append_summary(f"## ModelGuard: ERROR\n\n```\n{e}\n```\n")
        return EXIT_ERROR
    except Exception as e:  # noqa: BLE001 - a crash must never exit 1 ("denied")
        print(f"error: unexpected {type(e).__name__}: {e}", file=sys.stderr)
        _append_summary(f"## ModelGuard: ERROR\n\n```\nunexpected {type(e).__name__}: {e}\n```\n")
        return EXIT_ERROR
    print(output)
    if registered:
        # stderr, with the progress lines: stdout stays the decision alone.
        print(registered, file=sys.stderr)
    _append_summary(summary)
    return EXIT_ALLOW if result.decision.allow else EXIT_DENY


def _read_json_object(path: Path) -> tuple[dict, str]:
    """The parsed object and the sha256 of the file's bytes."""
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ModelGuardError(f"cannot read {path}: {e.strerror or e}") from e
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ModelGuardError(f"{path} is not valid JSON: {e}") from e
    if not isinstance(parsed, dict):
        raise ModelGuardError(f"{path} must hold a JSON object")
    return parsed, f"sha256:{hashlib.sha256(data).hexdigest()}"


def _report(args: argparse.Namespace) -> int:
    from modelguard.registry import registration_line
    from modelguard.validation_report import RunContext, render_validation_report

    try:
        report, report_sha = _read_json_object(args.report)
        decision, decision_sha = _read_json_object(args.decision)
        outcome = _read_json_object(args.outcome)[0] if args.outcome else {}
    except ModelGuardError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    model = decision.get("model") if isinstance(decision.get("model"), dict) else {}
    registered = outcome.get("registered")
    attempt = args.run_attempt if args.run_attempt is not None else outcome.get("run_attempt")
    decided_at = outcome.get("decided_at")
    ctx = RunContext(
        run_url=args.run_url,
        run_attempt=attempt if isinstance(attempt, int) and not isinstance(attempt, bool) else None,
        owner_repository=args.owner_repository,
        owner_commit=args.owner_commit,
        modelguard_repository=args.modelguard_repository,
        registration=(
            registration_line(str(model.get("name")), str(registered)) if isinstance(registered, str) else None
        ),
        decided_at=decided_at if isinstance(decided_at, str) else None,
        report_sha256=report_sha,
        decision_sha256=decision_sha,
        audit_tip=args.audit_tip,
    )
    print(render_validation_report(report, decision, ctx))
    return EXIT_ALLOW


def _append_summary(markdown: str) -> None:
    """Best effort: the job summary is a convenience and must never change the exit code."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(markdown)
    except OSError as e:
        print(f"warning: cannot write the job summary to {path} ({e.strerror or e})", file=sys.stderr)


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

    run = sub.add_parser("run", help="Fetch, train, evaluate independently, gate, and record in MLflow.")
    run.add_argument("--manifest", required=True, type=Path, help="path to model.yaml (commands run from its directory)")
    run.add_argument("--workdir", required=True, type=Path, help="empty or new directory for data, logs, and reports")
    run.add_argument("--register", action="store_true", help="register and promote the model if the gate allows")
    run.add_argument(
        "--policies", type=Path, default=DEFAULT_POLICIES,
        help="policy directory (default: the policies/ shipped with ModelGuard)",
    )
    run.add_argument("--format", choices=["text", "json"], default="text")

    report = sub.add_parser("report", help="Write the Markdown validation report for a decision.")
    report.add_argument("--report", required=True, type=Path, help="path to report.json")
    report.add_argument("--decision", required=True, type=Path, help="path to decision.json")
    report.add_argument("--outcome", type=Path, help="path to outcome.json (attempt, decision time, registration)")
    report.add_argument("--run-url", help="link to the CI run")
    report.add_argument("--run-attempt", type=int, help="the run attempt (default: from --outcome)")
    report.add_argument("--owner-repository", help="the model repository, owner/name")
    report.add_argument("--owner-commit", help="the model repository commit")
    report.add_argument("--modelguard-repository", help="the ModelGuard repository, owner/name")
    report.add_argument("--audit-tip", help="the audit log tip, SEQ:sha256:HEX")
    return parser
