"""Write audit entries: build one from the gate's artifact, append it, push without force.

Only the `audit` job runs this, on push to the default branch, with
`contents: write`. It reads the files the gate job uploaded (outcome.json,
decision.json, report.json) and the run facts passed as flags, and never runs
owner code.

Two runs can append at once. Git refuses a push that isn't a fast-forward, and
every entry holds the previous entry's hash, so a stale append can never land:
on rejection the writer fetches the new tip, re-verifies, re-appends on top and
pushes again, up to `max_attempts` times. It never forces a push and never
creates a chain: a missing branch or log is an error that names
`modelguard audit init`.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from modelguard.audit import (
    ERROR_KINDS,
    GENESIS,
    SCHEMA,
    ChainBreak,
    canonical,
    entry_hash,
    schema_problem,
    verify_log,
)
from modelguard.errors import ModelGuardError, PipelineError
from modelguard.outcome import utc_timestamp

LOG_FILE = "audit.jsonl"
BRANCH = "modelguard-audit"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
GIT_TIMEOUT_S = 120

# The same pins as release.yml (a test keeps them in step).
CHECKOUT = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"
SETUP_UV = "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d # v10.4.0"

_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
_CREDENTIAL_IN_URL = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@")
_GITHUB_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,})")


class ChainBrokenError(ModelGuardError):
    """The existing log doesn't verify, so nothing is appended to it."""

    def __init__(self, broken: ChainBreak):
        seq = "?" if broken.seq is None else broken.seq
        super().__init__(f"line {broken.line} (seq {seq}): {broken.reason}")
        self.broken = broken


@dataclass(frozen=True)
class RunFacts:
    """Facts about the run, from the audit job's context (never from the artifact)."""

    run_id: int
    run_attempt: int  # the audit job's attempt: used only when outcome.json gives none
    run_url: str
    owner_repository: str
    owner_commit: str
    modelguard_repository: str
    modelguard_commit: str


@dataclass(frozen=True)
class AppendResult:
    entry: dict | None  # None when the run attempt was already logged
    already_logged: bool
    tip: tuple[int, str] | None


# --- building an entry ----------------------------------------------------------------


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _read_object(path: Path) -> dict | None:
    """The file's JSON object; None if missing, unreadable or not an object."""
    try:
        parsed = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _sha256_of(path: Path) -> str | None:
    try:
        return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _model(value: Any) -> dict | None:
    if (isinstance(value, Mapping) and set(value) == {"name", "version", "risk_tier"}
            and isinstance(value["name"], str) and isinstance(value["version"], str) and _is_int(value["risk_tier"])):
        return {"name": value["name"], "version": value["version"], "risk_tier": value["risk_tier"]}
    return None


def _strings(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def _records(value: Any, keys: tuple[str, ...]) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    return [{k: str(item.get(k)) for k in keys} for item in value if isinstance(item, Mapping)]


def _decide(outcome: dict | None, decision: dict | None) -> tuple[str, str | None]:
    """(decision, error_kind) from the gate's exit code, checked against decision.json."""
    if outcome is None:
        return "error", "cancelled"  # the gate job never wrote it (cancelled, or the artifact is gone)
    code = outcome.get("exit_code")
    if not _is_int(code):
        return "error", "unexpected"
    if code in (0, 1):
        allow = decision.get("allow") if decision is not None else None
        if allow is not (code == 0):  # missing decision.json, or it disagrees: never guess allow
            return "error", "unexpected"
        return ("allow" if code == 0 else "deny"), None
    kind = outcome.get("error_kind")
    return "error", kind if kind in ERROR_KINDS else "unexpected"


def build_entry(artifact_dir: Path, facts: RunFacts, *, seq: int, prev_hash: str, logged_at: str) -> dict:
    artifact_dir = Path(artifact_dir)
    outcome_path = artifact_dir / "outcome.json"
    outcome = _read_object(outcome_path)
    decision = _read_object(artifact_dir / "decision.json")
    verdict, error_kind = _decide(outcome, decision)
    if outcome is None and outcome_path.exists():
        verdict, error_kind = "error", "unexpected"  # present but unreadable is not a cancellation

    facts_out = outcome or {}
    attempt = facts_out.get("run_attempt")
    decided_at = facts_out.get("decided_at")
    registered = facts_out.get("registered")
    gate = decision  # rules_skipped, digest and OPA version, whenever the gate got that far
    model = _model(decision.get("model")) if decision is not None and verdict != "error" else None
    if model is None:
        model = _model(facts_out.get("model"))
    digest = gate.get("policy_digest") if gate is not None else None
    opa = gate.get("opa_version") if gate is not None else None

    entry: dict[str, Any] = {
        "schema": SCHEMA,
        "seq": seq,
        "decided_at": decided_at if isinstance(decided_at, str) and _TIMESTAMP.fullmatch(decided_at) else None,
        "logged_at": logged_at,
        "model": model,
        "decision": verdict,
        "error_kind": error_kind,
        "violations": _records(decision.get("violations"), ("rule", "msg")) if verdict == "deny" else [],
        "rules_skipped": _strings(gate.get("rules_skipped")) if gate is not None else [],
        "checks_skipped": _records(gate.get("checks_skipped"), ("rule", "check", "reason")) if gate is not None else [],
        "policy_digest": digest if isinstance(digest, str) and _SHA256.fullmatch(digest) else None,
        "opa_version": opa if isinstance(opa, str) else None,
        "modelguard": {"repository": facts.modelguard_repository, "commit": facts.modelguard_commit},
        "owner": {"repository": facts.owner_repository, "commit": facts.owner_commit},
        "run": {"id": facts.run_id, "attempt": attempt if _is_int(attempt) else facts.run_attempt,
                "url": facts.run_url},
        "registered": registered if isinstance(registered, str) else None,
        "artifacts": {
            "report_sha256": _sha256_of(artifact_dir / "report.json"),
            "decision_sha256": _sha256_of(artifact_dir / "decision.json"),
        },
        "prev_hash": prev_hash,
    }
    if entry["decided_at"] is None and verdict != "error":
        entry["decision"], entry["error_kind"], entry["violations"] = "error", "unexpected", []
    entry["entry_hash"] = entry_hash(entry)
    problem = schema_problem(entry)
    if problem is not None:  # a bug here, not in the artifact: everything above is sanitized
        raise PipelineError(f"built an invalid audit entry: {problem}")
    return entry


# --- appending ------------------------------------------------------------------------


def _logged(log: Path) -> set[tuple[int, int]]:
    keys = set()
    for line in log.read_bytes().splitlines():
        run = json.loads(line)["run"]
        keys.add((run["id"], run["attempt"]))
    return keys


def append_entry(log: Path, artifact_dir: Path, facts: RunFacts, *, now: Callable[[], datetime]) -> AppendResult:
    """Verify, skip if this run attempt is already logged, append one line, verify again."""
    log = Path(log)
    if not log.is_file():
        raise PipelineError(f"no {LOG_FILE} at {log}: create the branch first with `modelguard audit init`")
    before = verify_log(log)
    if before.broken is not None:
        raise ChainBrokenError(before.broken)

    seq = before.entries
    prev = before.tip[1] if before.tip is not None else GENESIS
    entry = build_entry(artifact_dir, facts, seq=seq, prev_hash=prev, logged_at=utc_timestamp(now()))
    if (entry["run"]["id"], entry["run"]["attempt"]) in _logged(log):
        return AppendResult(None, True, before.tip)

    original = log.read_bytes()
    with log.open("ab") as f:
        f.write(canonical(entry) + b"\n")
    after = verify_log(log)
    if after.broken is not None:
        log.write_bytes(original)
        raise ChainBrokenError(after.broken)
    return AppendResult(entry, False, after.tip)


# --- git ------------------------------------------------------------------------------

GitRunner = Callable[[Sequence[str], Path], "subprocess.CompletedProcess[str]"]


def run_git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """git as github-actions[bot], never prompting, so the result doesn't depend on local config."""
    argv = ["git", "-c", f"user.name={BOT_NAME}", "-c", f"user.email={BOT_EMAIL}", "-c", "commit.gpgsign=false",
            *args]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired as e:
        raise PipelineError(f"git {' '.join(args[:1])} timed out after {GIT_TIMEOUT_S}s") from e


def _redact(text: str) -> str:
    """Strip credentials from git output: user:token@ in URLs, and anything shaped like a GitHub token."""
    return _GITHUB_TOKEN.sub("***", _CREDENTIAL_IN_URL.sub(r"\1***@", text))


def _push_detail(result: subprocess.CompletedProcess[str]) -> str:
    """Why the remote refused a push, in git's own words (redacted): a ruleset, a permission, a race."""
    lines = [line.strip() for line in (result.stderr or "").splitlines() if line.strip()]
    useful = [line for line in lines if line.startswith(("remote:", "!", "fatal:", "error:"))] or lines[-1:]
    return _redact(" / ".join(useful[:6])) if useful else f"exit {result.returncode}, no output"


def _must(result: subprocess.CompletedProcess[str], what: str) -> None:
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise PipelineError(f"{what} failed: {detail[-1] if detail else f'exit {result.returncode}'}")


def record(
    repo_dir: Path,
    artifact_dir: Path,
    facts: RunFacts,
    *,
    branch: str = BRANCH,
    max_attempts: int = 5,
    git: GitRunner = run_git,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
) -> AppendResult:
    """Append this run's entry on top of the remote tip and push it, retrying on rejection."""
    repo_dir = Path(repo_dir)
    rng = rng or random.Random()
    log = repo_dir / LOG_FILE
    pushed: subprocess.CompletedProcess[str] | None = None
    for attempt in range(1, max_attempts + 1):
        fetched = git(["fetch", "--quiet", "origin", branch], repo_dir)
        if fetched.returncode != 0:
            detail = (fetched.stderr or "").strip().splitlines()
            raise PipelineError(
                f"cannot fetch branch {branch} from origin ({detail[-1] if detail else 'no detail'}). "
                f"If it doesn't exist yet, create it with `modelguard audit init` and push it."
            )
        _must(git(["reset", "--quiet", "--hard", "FETCH_HEAD"], repo_dir), f"resetting to the tip of {branch}")
        result = append_entry(log, artifact_dir, facts, now=now)
        if result.already_logged:
            return result
        entry = result.entry
        model = entry["model"] or {}
        message = (f"audit: {model.get('name', 'unknown')} {model.get('version', 'unknown')} {entry['decision']} "
                   f"run {entry['run']['id']}/{entry['run']['attempt']}")
        _must(git(["add", LOG_FILE], repo_dir), "git add")
        _must(git(["commit", "--quiet", "-m", message], repo_dir), "git commit")
        pushed = git(["push", "origin", f"HEAD:refs/heads/{branch}"], repo_dir)
        if pushed.returncode == 0:
            return result
        if attempt < max_attempts:
            sleep(rng.uniform(2, 15))
    raise PipelineError(
        f"the push to {branch} was rejected {max_attempts} times; the last time git said: "
        f"{_push_detail(pushed)}. The decision stands, but its audit entry is missing; fix the cause (a "
        f"ruleset or permission, if it isn't a race) and re-run the audit job to add it (it won't be duplicated)."
    )


def head_commit(repo_dir: Path, git: GitRunner = run_git) -> str | None:
    result = git(["rev-parse", "HEAD"], Path(repo_dir))
    return result.stdout.strip() if result.returncode == 0 else None


# --- init -----------------------------------------------------------------------------

_README = """\
# ModelGuard audit log

This branch holds `audit.jsonl`, the hash-chained log of every release decision
ModelGuard made on this repository's default branch: allow, deny and error, one
line per gate run attempt. Only ModelGuard's `audit` job writes to it, with the
workflow's `GITHUB_TOKEN`, and never with a force push.

The chain starts at `seq 0` with the ModelGuard 0.4 rollout. Decisions made
before that are kept as evidence in ModelGuard's `docs/evidence/`, not here.
{toy}
## Checking it

```
modelguard audit verify --log audit.jsonl
modelguard audit verify --log audit.jsonl --expect-tip SEQ:sha256:HEX
```

`verify` exits 0 for an intact chain, or 1 naming the first bad line. Every
push to this branch runs it (`.github/workflows/audit-verify.yml`), and every
release run verifies the whole chain before appending.

## The ruleset on this branch

Protect `modelguard-audit` with a ruleset that has only two rules:
"Restrict deletions" and "Block force pushes". Don't add others:
"Require signed commits", "Require a pull request before merging",
"Restrict updates" or required status checks would block the audit job's own
pushes (unsigned, direct pushes by `github-actions[bot]`), and decisions would
stop being logged.

## What the chain proves, and what it doesn't

It proves the log is internally consistent: no entry was edited, inserted,
removed or reordered without every later hash being recomputed.

It doesn't prove more than that:

- Anyone with write access to this repository can rewrite the branch, recompute
  every hash from the edit onward and force-push. The result verifies. A
  ruleset on this branch helps, but repo admins can bypass or remove it.
- Cutting off the newest entries leaves a valid, shorter chain.
- An entry shows the hashes of the files the gate job produced. It can't show
  the gate was run honestly.

The anchor: each release run writes the new tip (seq and hash) to its job
summary, and evidenced runs record it in ModelGuard's `docs/evidence/` index.
`--expect-tip` with a recorded tip fails if the chain up to it was rewritten or
cut off. It can't help against someone who can also change those records, or
for a tip that was never recorded. Job summaries expire with the run logs (90
days by default).
"""

_TOY = """
This is ModelGuard's own repository, so the entries here are toy entries from
ModelGuard's selftest (the toy model in `tests/fixtures/toy-model`), not real
release decisions.
"""

_VERIFY_WORKFLOW = """\
# Verifies the audit chain on every push to this branch, so a hand-made push
# is checked too. ModelGuard is pinned by commit, and installed from its lock
# file. Written by `modelguard audit init`.
name: audit-verify

on:
  push:
    branches: [modelguard-audit]

permissions:
  contents: read

jobs:
  verify:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: {checkout}
        with:
          persist-credentials: false

      - uses: {checkout}
        with:
          repository: {repository}
          ref: {ref}
          path: .modelguard-src
          persist-credentials: false

      - uses: {setup_uv}
        with:
          python-version: "3.12"
          enable-cache: false

      - name: Install ModelGuard (locked)
        run: uv sync --locked --no-dev --project .modelguard-src

      - name: Verify the chain
        run: uv run --locked --no-sync --project .modelguard-src modelguard audit verify --log audit.jsonl
"""


def init_branch_dir(dest: Path, *, modelguard_repository: str, modelguard_ref: str, toy: bool = False) -> None:
    """Write a new audit branch's files into an empty or new directory, for a person to commit and push."""
    dest = Path(dest)
    if not _COMMIT_SHA.fullmatch(modelguard_ref):
        raise PipelineError(f"--modelguard-ref must be a 40-character lowercase commit SHA, got {modelguard_ref!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", modelguard_repository):
        raise PipelineError(f"--modelguard-repository must be owner/name, got {modelguard_repository!r}")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise PipelineError(f"{dest} must be an empty or new directory")
    workflows = dest / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (dest / LOG_FILE).write_bytes(b"")
    (dest / "README.md").write_text(_README.format(toy=_TOY if toy else ""), encoding="utf-8")
    (workflows / "audit-verify.yml").write_text(
        _VERIFY_WORKFLOW.format(checkout=CHECKOUT, setup_uv=SETUP_UV, repository=modelguard_repository,
                                ref=modelguard_ref),
        encoding="utf-8",
    )
