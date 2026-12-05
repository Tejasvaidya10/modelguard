"""`modelguard check`, `run` and `report`: render the decision and map it to an exit code.

The CLI never decides anything. Pass, fail, and skipped all come from the
policy's decision. Exit codes for `check` and `run`: 0 allow, 1 deny, 2 invalid
input or gate error. `report` exits 0, or 2 when it can't read its inputs.
`audit verify` and `audit record` exit 0 when the chain is intact (and, for
record, the entry is pushed), 1 when it's broken, 2 when the log can't be read
or written.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

from modelguard.errors import ModelGuardError
from modelguard.gate import evaluate
from modelguard.manifest import load_manifest
from modelguard.outcome import error_kind_of, utc_timestamp, write_outcome
from modelguard.render import render_json, render_text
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
    if args.command == "audit":
        return _audit(args)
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
    model: dict | None = None
    decided_at: str | None = None
    try:
        # Imported here so `modelguard check` never loads the pipeline dependencies.
        from modelguard import pipeline
        from modelguard.registry import registration_line

        m = load_manifest(args.manifest).model
        model = {"name": m.name, "version": m.version, "risk_tier": m.risk_tier}
        result = pipeline.run_pipeline(
            args.manifest, args.workdir, policies_dir=args.policies, register=args.register, commit=commit
        )
        decided_at = utc_timestamp()
        registered = (
            registration_line(result.manifest.model.name, result.registered_version)
            if result.registered_version is not None
            else None
        )
        render = render_json if args.format == "json" else render_text
        output = render(result.decision, result.manifest)
        summary = _validation_report(result, registered, decided_at)
    except BaseException as e:
        # Every way out writes outcome.json first, a cancellation (SIGTERM) included.
        code = _exit_code_of(e)
        _write_outcome(args, exit_code=code, error_kind=error_kind_of(e), registered=None,
                       decided_at=decided_at or utc_timestamp(), model=model)
        if isinstance(e, ModelGuardError):
            print(f"error: {e}", file=sys.stderr)
            _append_summary(f"## ModelGuard: ERROR\n\n```\n{e}\n```\n")
            return EXIT_ERROR
        if isinstance(e, Exception):  # a crash must never exit 1 ("denied")
            print(f"error: unexpected {type(e).__name__}: {e}", file=sys.stderr)
            _append_summary(f"## ModelGuard: ERROR\n\n```\nunexpected {type(e).__name__}: {e}\n```\n")
            return EXIT_ERROR
        raise
    code = EXIT_ALLOW if result.decision.allow else EXIT_DENY
    _write_outcome(args, exit_code=code, error_kind=None, registered=result.registered_version,
                   decided_at=decided_at, model=model)
    print(output)
    if registered:
        # stderr, with the progress lines: stdout stays the decision alone.
        print(registered, file=sys.stderr)
    _append_summary(summary)
    return code


def _validation_report(result: Any, registered: str | None, decided_at: str) -> str:
    """Render from the bytes written to report.json and decision.json, and save it beside them."""
    from modelguard.validation_report import RunContext, render_validation_report

    report_bytes, decision_bytes = result.report_path.read_bytes(), result.decision_path.read_bytes()
    ctx = RunContext.from_env(
        os.environ,
        registration=registered,
        decided_at=decided_at,
        report_sha256=f"sha256:{hashlib.sha256(report_bytes).hexdigest()}",
        decision_sha256=f"sha256:{hashlib.sha256(decision_bytes).hexdigest()}",
    )
    markdown = render_validation_report(json.loads(report_bytes), json.loads(decision_bytes), ctx)
    (result.decision_path.parent / "validation-report.md").write_text(markdown, encoding="utf-8")
    return markdown


def _exit_code_of(exc: BaseException) -> int:
    if isinstance(exc, SystemExit) and isinstance(exc.code, int) and exc.code not in (EXIT_ALLOW, EXIT_DENY):
        return exc.code
    if isinstance(exc, KeyboardInterrupt):
        return 128 + signal.SIGINT
    return EXIT_ERROR


def _write_outcome(args: argparse.Namespace, **facts: Any) -> None:
    """Best effort, like the summary: it must never change the exit code. A missing
    outcome.json is recorded by the audit job as a cancelled run, never as allow."""
    if args.outcome is None:
        return
    run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    try:
        write_outcome(args.outcome, run_attempt=int(run_attempt) if run_attempt.isdigit() else None, **facts)
    except OSError as e:
        print(f"warning: cannot write {args.outcome} ({e.strerror or e})", file=sys.stderr)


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


def _audit(args: argparse.Namespace) -> int:
    from modelguard.audit import verify_log

    if args.audit_command == "verify":
        try:
            result = verify_log(args.log, args.expect_tip)
        except ModelGuardError as e:
            print(f"error: {e}", file=sys.stderr)
            return EXIT_ERROR
        if result.broken is not None:
            b = result.broken
            print(f"line {b.line} (seq {'?' if b.seq is None else b.seq}): {b.reason}")
            return EXIT_DENY
        print(f"ok: {result.entries} entries" + ("" if result.tip is None else f", tip seq {result.tip[0]} {result.tip[1]}"))
        return EXIT_ALLOW
    if args.audit_command == "record":
        return _audit_record(args)
    if args.audit_command == "init":
        return _audit_init(args)
    raise AssertionError(args.audit_command)  # argparse allows only the commands above


def _audit_record(args: argparse.Namespace) -> int:
    from modelguard.audit_writer import ChainBrokenError, RunFacts, head_commit, record

    facts = RunFacts(
        run_id=args.run_id, run_attempt=args.run_attempt, run_url=args.run_url,
        owner_repository=args.owner_repository, owner_commit=args.owner_commit,
        modelguard_repository=args.modelguard_repository, modelguard_commit=args.modelguard_commit,
    )
    try:
        result = record(args.repo_dir, args.artifact_dir, facts, branch=args.branch, max_attempts=args.max_attempts)
    except ChainBrokenError as e:
        print(f"{e}")
        print("error: the audit log does not verify; nothing was appended", file=sys.stderr)
        return EXIT_DENY
    except ModelGuardError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    seq, digest = result.tip
    where = f"{args.branch}@{head_commit(args.repo_dir) or 'unknown'}"
    note = " (this run attempt was already logged)" if result.already_logged else ""
    print(f"audit log tip: seq {seq}, {digest}{note}")
    _append_summary(f"\nAudit log tip: seq {seq}, {digest} ({where}){note}\n")
    return EXIT_ALLOW


def _audit_init(args: argparse.Namespace) -> int:
    from modelguard.audit_writer import BRANCH, init_branch_dir

    try:
        init_branch_dir(args.dir, modelguard_repository=args.modelguard_repository,
                        modelguard_ref=args.modelguard_ref, toy=args.toy)
    except ModelGuardError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    print(f"Wrote the {BRANCH} branch files to {args.dir}. Review them, commit them on an orphan branch "
          f"named {BRANCH}, and push it. Then add a ruleset on it that blocks only force pushes and deletion: "
          f"signed-commit, pull-request, restrict-updates or status-check rules would block the audit job's pushes.")
    return EXIT_ALLOW


def _tip_argument(text: str) -> tuple[int, str]:
    from modelguard.audit import parse_tip

    try:
        return parse_tip(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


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
    run.add_argument(
        "--outcome", type=Path,
        help="also write outcome.json here: exit code, error kind, registered version, attempt, time, model",
    )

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

    audit = sub.add_parser("audit", help="The hash-chained audit log of main-branch decisions.")
    audit_sub = audit.add_subparsers(dest="audit_command", required=True)
    verify = audit_sub.add_parser(
        "verify", help="Check the chain: exit 0 if intact, 1 naming the first bad entry, 2 if unreadable."
    )
    verify.add_argument("--log", required=True, type=Path, help="path to audit.jsonl")
    verify.add_argument(
        "--expect-tip", action="append", default=[], type=_tip_argument, metavar="SEQ:sha256:HEX",
        help="a recorded tip the log must still contain (repeatable)",
    )

    rec = audit_sub.add_parser(
        "record", help="Append this run's entry to the audit branch and push it (the audit job; never forces)."
    )
    rec.add_argument("--repo-dir", required=True, type=Path, help="a checkout of the audit branch, with push rights")
    rec.add_argument("--artifact-dir", required=True, type=Path, help="the downloaded modelguard-decision artifact")
    rec.add_argument("--run-id", required=True, type=int)
    rec.add_argument("--run-attempt", required=True, type=int, help="used only when outcome.json has no attempt")
    rec.add_argument("--run-url", required=True)
    rec.add_argument("--owner-repository", required=True)
    rec.add_argument("--owner-commit", required=True)
    rec.add_argument("--modelguard-repository", required=True)
    rec.add_argument("--modelguard-commit", required=True)
    rec.add_argument("--branch", default="modelguard-audit")
    rec.add_argument("--max-attempts", type=int, default=5)

    init = audit_sub.add_parser("init", help="Write a new audit branch's files for a person to review and push.")
    init.add_argument("--dir", required=True, type=Path, help="an empty or new directory")
    init.add_argument("--modelguard-repository", required=True, help="owner/name of ModelGuard")
    init.add_argument("--modelguard-ref", required=True, help="the ModelGuard commit SHA audit-verify.yml runs")
    init.add_argument("--toy", action="store_true", help="say the branch holds toy selftest entries")
    return parser
