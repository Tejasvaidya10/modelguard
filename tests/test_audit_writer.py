"""Writing audit entries: build from the gate's artifact, append, push with a non-force retry, init."""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from modelguard.audit import ENTRY_KEYS, GENESIS, canonical, verify_log
from modelguard.audit_writer import (
    ChainBrokenError,
    RunFacts,
    append_entry,
    build_entry,
    init_branch_dir,
    record,
    run_git,
)
from modelguard.cli import main
from modelguard.errors import PipelineError

REPO_ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = REPO_ROOT / "docs" / "evidence" / "sentrynet-main-47396129468"
DECIDED = "2026-12-04T10:00:00Z"
NOW = datetime(2026, 12, 4, 10, 5, 0, tzinfo=UTC)
FACTS = RunFacts(
    run_id=4242, run_attempt=9, run_url="https://github.com/o/r/actions/runs/4242",
    owner_repository="o/r", owner_commit="e" * 40,
    modelguard_repository="Tejasvaidya10/modelguard", modelguard_commit="f" * 40,
)
PAST_ONLY_DENY = ("Holdout features changed when later rows were added: "
                  "column leak first changed (9000 rows, 1 columns)")


def _outcome(**changes) -> dict:
    o = {"exit_code": 0, "error_kind": None, "registered": "3", "run_attempt": 2, "decided_at": DECIDED,
         "model": {"name": "sentrynet-fraud", "version": "1.2.0", "risk_tier": 1}}
    o.update(changes)
    return o


def _artifact(root: Path, *, outcome: dict | None = None, decision: dict | None | str = "evidence",
              report: dict | None | str = "evidence") -> Path:
    """An artifact directory like the gate uploads. "evidence" copies the real SentryNet files."""
    root.mkdir(parents=True)
    if report == "evidence":
        shutil.copy(EVIDENCE / "report.json", root / "report.json")
    elif report is not None:
        (root / "report.json").write_text(json.dumps(report, indent=2))
    if decision == "evidence":
        shutil.copy(EVIDENCE / "decision.json", root / "decision.json")
    elif decision is not None:
        (root / "decision.json").write_text(json.dumps(decision, indent=2))
    if outcome is not None:
        (root / "outcome.json").write_text(json.dumps(outcome, indent=2))
    (root / "validation-report.md").write_text("## ModelGuard\n")
    return root


def _evidence_decision(**changes) -> dict:
    d = json.loads((EVIDENCE / "decision.json").read_text())
    d.update(changes)
    return d


def _build(artifact: Path, facts: RunFacts = FACTS) -> dict:
    return build_entry(artifact, facts, seq=0, prev_hash=GENESIS, logged_at="2026-12-04T10:05:00Z")


# --- build_entry -------------------------------------------------------------------


def test_entry_fields_and_types(tmp_path):
    import hashlib

    art = _artifact(tmp_path / "a", outcome=_outcome())
    e = _build(art)
    assert tuple(e) == ENTRY_KEYS
    assert e["decision"] == "allow" and e["error_kind"] is None
    assert (e["decided_at"], e["logged_at"]) == (DECIDED, "2026-12-04T10:05:00Z")
    assert e["run"] == {"id": 4242, "attempt": 2, "url": FACTS.run_url}  # the gate's attempt, from outcome.json
    assert e["model"] == {"name": "sentrynet-fraud", "version": "1.2.0", "risk_tier": 1}
    assert e["registered"] == "3"
    assert e["policy_digest"] == _evidence_decision()["policy_digest"]
    assert e["opa_version"] == "1.23.0"
    assert e["modelguard"] == {"repository": "Tejasvaidya10/modelguard", "commit": "f" * 40}
    assert e["owner"] == {"repository": "o/r", "commit": "e" * 40}
    assert e["artifacts"] == {
        "report_sha256": "sha256:" + hashlib.sha256((art / "report.json").read_bytes()).hexdigest(),
        "decision_sha256": "sha256:" + hashlib.sha256((art / "decision.json").read_bytes()).hexdigest(),
    }
    assert (e["violations"], e["rules_skipped"], e["checks_skipped"]) == ([], [], [])
    canonical(e)  # raises on any float


def test_entry_has_no_row_key(tmp_path):
    report = json.loads((EVIDENCE / "report.json").read_text())
    report["evaluation"]["past_only_check"].update(
        passed=False, changed_rows=9000, changed_columns=["leak"], first_change={"key": "42000", "column": "leak"})
    decision = _evidence_decision(allow=False, violations=[{"rule": "evaluation", "msg": PAST_ONLY_DENY}])
    art = _artifact(tmp_path / "a", outcome=_outcome(exit_code=1, registered=None), decision=decision, report=report)
    e = _build(art)
    assert e["decision"] == "deny"
    assert e["violations"] == [{"rule": "evaluation", "msg": PAST_ONLY_DENY}]
    assert b"42000" not in canonical(e)


def test_error_entry_has_kind_and_no_message(tmp_path):
    art = _artifact(tmp_path / "a", outcome=_outcome(exit_code=2, error_kind="pipeline", registered=None),
                    decision=None, report=None)
    e = _build(art)
    assert (e["decision"], e["error_kind"]) == ("error", "pipeline")
    assert e["artifacts"] == {"report_sha256": None, "decision_sha256": None}
    assert (e["violations"], e["policy_digest"], e["opa_version"]) == ([], None, None)
    assert e["model"] == {"name": "sentrynet-fraud", "version": "1.2.0", "risk_tier": 1}  # from outcome.json


def test_error_after_the_gate_ran_keeps_policy_facts_but_no_violations(tmp_path):
    # The gate denied, then recording in MLflow failed: exit 2. The spec keeps violations for deny only.
    decision = _evidence_decision(allow=False, violations=[{"rule": "drift", "msg": "PSI 0.5 exceeds limit 0.1"}],
                                  rules_skipped=["fairness"])
    art = _artifact(tmp_path / "a", outcome=_outcome(exit_code=2, error_kind="pipeline", registered=None),
                    decision=decision)
    e = _build(art)
    assert (e["decision"], e["error_kind"], e["violations"]) == ("error", "pipeline", [])
    assert e["rules_skipped"] == ["fairness"]
    assert e["policy_digest"] == decision["policy_digest"]
    assert e["artifacts"]["decision_sha256"] is not None


def test_cancelled_gate_keeps_its_exit_code_out_and_kind_in(tmp_path):
    art = _artifact(tmp_path / "a", outcome=_outcome(exit_code=143, error_kind="cancelled", registered=None),
                    decision=None, report=None)
    assert (_build(art)["decision"], _build(art)["error_kind"]) == ("error", "cancelled")


@pytest.mark.parametrize("make", [
    lambda tmp: tmp / "never-downloaded",
    lambda tmp: _artifact(tmp / "a", outcome=None),
])
def test_missing_outcome_is_cancelled(tmp_path, make):
    e = _build(make(tmp_path))
    assert (e["decision"], e["error_kind"]) == ("error", "cancelled")
    assert e["run"]["attempt"] == 9  # no gate attempt recorded: the audit job's own
    assert e["decided_at"] is None  # never invented
    assert e["registered"] is None


@pytest.mark.parametrize(("outcome", "decision"), [
    (_outcome(), None),  # exit 0, no decision.json
    (_outcome(), _evidence_decision(allow=False)),  # exit 0, decision says deny
    (_outcome(exit_code=1, registered=None), _evidence_decision(allow=True)),  # exit 1, decision says allow
    (_outcome(), "not json"),
    (_outcome(exit_code="0"), "evidence"),
])
def test_inconsistent_artifact_is_unexpected_error(tmp_path, outcome, decision):
    art = _artifact(tmp_path / "a", outcome=outcome, decision=None if decision == "not json" else decision)
    if decision == "not json":
        (art / "decision.json").write_text("{nope")
    e = _build(art)
    assert (e["decision"], e["error_kind"]) == ("error", "unexpected")


def test_malformed_outcome_is_unexpected_error(tmp_path):
    art = _artifact(tmp_path / "a", outcome=None)
    (art / "outcome.json").write_text("[1]")
    e = _build(art)
    assert (e["decision"], e["error_kind"], e["decided_at"]) == ("error", "unexpected", None)


def test_unknown_error_kind_becomes_unexpected(tmp_path):
    art = _artifact(tmp_path / "a", outcome=_outcome(exit_code=2, error_kind="weird", registered=None))
    assert _build(art)["error_kind"] == "unexpected"


# --- append_entry --------------------------------------------------------------------


def _clock():
    return NOW


def test_append_to_empty_log(tmp_path):
    log = tmp_path / "audit.jsonl"
    log.write_bytes(b"")
    result = append_entry(log, _artifact(tmp_path / "a", outcome=_outcome()), FACTS, now=_clock)
    assert not result.already_logged
    assert result.entry["seq"] == 0 and result.entry["prev_hash"] == GENESIS
    assert result.entry["logged_at"] == "2026-12-04T10:05:00Z"
    assert result.tip == (0, result.entry["entry_hash"])
    assert verify_log(log).tip == result.tip


def test_append_refuses_broken_chain(tmp_path):
    log = tmp_path / "audit.jsonl"
    log.write_bytes(b"")
    append_entry(log, _artifact(tmp_path / "a", outcome=_outcome()), FACTS, now=_clock)
    tampered = log.read_bytes().replace(b'"decision":"allow"', b'"decision":"deny"')
    log.write_bytes(tampered)
    other = RunFacts(**{**FACTS.__dict__, "run_id": 5})
    with pytest.raises(ChainBrokenError) as exc:
        append_entry(log, _artifact(tmp_path / "b", outcome=_outcome()), other, now=_clock)
    assert exc.value.broken.line == 1
    assert log.read_bytes() == tampered


def test_append_is_idempotent(tmp_path):
    log = tmp_path / "audit.jsonl"
    log.write_bytes(b"")
    art = _artifact(tmp_path / "a", outcome=_outcome())
    first = append_entry(log, art, FACTS, now=_clock)
    before = log.read_bytes()
    second = append_entry(log, art, FACTS, now=lambda: datetime(2027, 1, 1, tzinfo=UTC))
    assert second.already_logged and second.entry is None
    assert second.tip == first.tip
    assert log.read_bytes() == before
    # A re-run of the gate (attempt 3) is a new entry.
    retry = _artifact(tmp_path / "b", outcome=_outcome(run_attempt=3))
    third = append_entry(log, retry, FACTS, now=_clock)
    assert not third.already_logged and third.entry["seq"] == 1


def test_append_missing_log_is_an_error(tmp_path):
    with pytest.raises(PipelineError, match="modelguard audit init"):
        append_entry(tmp_path / "audit.jsonl", _artifact(tmp_path / "a", outcome=_outcome()), FACTS, now=_clock)


# --- record: git ----------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    result = run_git(list(args), cwd)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def remote(tmp_path) -> Path:
    """A bare repo whose modelguard-audit branch holds an empty audit.jsonl."""
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", cwd=seed)
    _git("checkout", "-q", "--orphan", "modelguard-audit", cwd=seed)
    (seed / "audit.jsonl").write_bytes(b"")
    _git("add", "audit.jsonl", cwd=seed)
    _git("commit", "-q", "-m", "init", cwd=seed)
    _git("push", "-q", str(bare), "modelguard-audit", cwd=seed)
    return bare


def _clone(remote: Path, dest: Path) -> Path:
    subprocess.run(["git", "clone", "-q", "--branch", "modelguard-audit", str(remote), str(dest)], check=True)
    return dest


def _remote_log(remote: Path, tmp_path: Path) -> Path:
    out = tmp_path / "remote-audit.jsonl"
    out.write_bytes(subprocess.run(["git", "--git-dir", str(remote), "show", "modelguard-audit:audit.jsonl"],
                                   capture_output=True, check=True).stdout)
    return out


class Recorder:
    """A git runner that records every argv and can intercept the push."""

    def __init__(self, on_push=None):
        self.calls: list[list[str]] = []
        self.on_push = on_push

    def __call__(self, args, cwd):
        self.calls.append(list(args))
        if args and args[0] == "push" and self.on_push is not None:
            result = self.on_push(args, cwd)
            if result is not None:
                return result
        return run_git(args, cwd)

    def pushes(self) -> int:
        return sum(1 for c in self.calls if c and c[0] == "push")

    def assert_never_forced(self):
        for argv in self.calls:
            assert not any(a.startswith("--force") or a == "-f" for a in argv), argv
            if argv and argv[0] == "push":
                assert not any(a.startswith("+") for a in argv), argv


def test_record_appends_commits_and_pushes(remote, tmp_path):
    clone = _clone(remote, tmp_path / "a")
    git = Recorder()
    result = record(clone, _artifact(tmp_path / "art", outcome=_outcome()), FACTS, git=git, sleep=lambda s: None,
                    now=_clock)
    assert result.tip[0] == 0
    remote_log = _remote_log(remote, tmp_path)
    assert verify_log(remote_log).tip == result.tip
    message = _git("--git-dir", str(remote), "log", "-1", "--format=%s%n%an", "modelguard-audit", cwd=tmp_path)
    assert message.splitlines() == ["audit: sentrynet-fraud 1.2.0 allow run 4242/2", "github-actions[bot]"]
    git.assert_never_forced()


def test_record_race_on_bare_repo(remote, tmp_path):
    a, b = _clone(remote, tmp_path / "a"), _clone(remote, tmp_path / "b")
    facts_a = RunFacts(**{**FACTS.__dict__, "run_id": 1})
    facts_b = RunFacts(**{**FACTS.__dict__, "run_id": 2})
    art_a = _artifact(tmp_path / "art-a", outcome=_outcome())
    art_b = _artifact(tmp_path / "art-b", outcome=_outcome(exit_code=1, registered=None),
                      decision=_evidence_decision(allow=False, violations=[{"rule": "drift", "msg": "PSI high"}]))
    sleeps: list[float] = []
    git_a = Recorder()
    state = {"raced": False}

    def a_lands_first(args, cwd):
        if not state["raced"]:
            state["raced"] = True
            record(a, art_a, facts_a, git=git_a, sleep=sleeps.append, now=_clock)
        return None  # then B's own push goes ahead, and is rejected the first time

    git_b = Recorder(on_push=a_lands_first)
    result = record(b, art_b, facts_b, git=git_b, sleep=sleeps.append, rng=random.Random(0), now=_clock)

    assert git_b.pushes() == 2  # rejected once, then landed on top
    assert len(sleeps) == 1 and 2 <= sleeps[0] <= 15
    log = _remote_log(remote, tmp_path)
    check = verify_log(log)
    assert check.broken is None and check.entries == 2
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(e["seq"], e["run"]["id"], e["decision"]) for e in entries] == [(0, 1, "allow"), (1, 2, "deny")]
    assert result.tip == check.tip
    git_a.assert_never_forced()
    git_b.assert_never_forced()


def test_record_rerun_adds_nothing(remote, tmp_path):
    art = _artifact(tmp_path / "art", outcome=_outcome())
    record(_clone(remote, tmp_path / "a"), art, FACTS, sleep=lambda s: None, now=_clock)
    git = Recorder()
    again = record(_clone(remote, tmp_path / "b"), art, FACTS, git=git, sleep=lambda s: None, now=_clock)
    assert again.already_logged
    assert git.pushes() == 0
    assert verify_log(_remote_log(remote, tmp_path)).entries == 1


def test_record_gives_up_after_max_attempts(remote, tmp_path):
    clone = _clone(remote, tmp_path / "a")
    rejected = subprocess.CompletedProcess(["git", "push"], 1, "", "! [rejected] (fetch first)")
    git = Recorder(on_push=lambda args, cwd: rejected)
    sleeps: list[float] = []
    with pytest.raises(PipelineError, match="5 times"):
        record(clone, _artifact(tmp_path / "art", outcome=_outcome()), FACTS, git=git, sleep=sleeps.append,
               now=_clock)
    assert git.pushes() == 5
    assert len(sleeps) == 4 and all(2 <= s <= 15 for s in sleeps)
    assert verify_log(_remote_log(remote, tmp_path)).entries == 0
    git.assert_never_forced()


def test_record_failure_says_why_the_push_was_refused(remote, tmp_path):
    # A real refusal, like a ruleset or a missing permission: the remote's own words reach the error.
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'GH013: Repository rule violations found for refs/heads/modelguard-audit' >&2\nexit 1\n")
    hook.chmod(0o755)
    subprocess.run(["git", "--git-dir", str(remote), "config", "core.hooksPath", "hooks"], check=True)
    with pytest.raises(PipelineError) as exc:
        record(_clone(remote, tmp_path / "a"), _artifact(tmp_path / "art", outcome=_outcome()), FACTS,
               sleep=lambda s: None, now=_clock)
    message = str(exc.value)
    assert "5 times" in message
    assert "GH013: Repository rule violations found" in message
    assert "pre-receive hook declined" in message


def test_record_failure_never_shows_a_credential(remote, tmp_path):
    stderr = ("remote: Permission to o/r.git denied to github-actions[bot].\n"
              "fatal: unable to access 'https://x-access-token:ghs_SECRET123@github.com/o/r/': "
              "The requested URL returned error: 403\n")
    denied = subprocess.CompletedProcess(["git", "push"], 128, "", stderr)
    with pytest.raises(PipelineError) as exc:
        record(_clone(remote, tmp_path / "a"), _artifact(tmp_path / "art", outcome=_outcome()), FACTS,
               git=Recorder(on_push=lambda args, cwd: denied), sleep=lambda s: None, now=_clock)
    message = str(exc.value)
    assert "Permission to o/r.git denied to github-actions[bot]" in message
    assert "error: 403" in message
    assert "ghs_SECRET123" not in message and "x-access-token" not in message


def test_record_requires_initialized_branch(tmp_path):
    bare = tmp_path / "empty.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    clone = tmp_path / "a"
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True, capture_output=True)
    with pytest.raises(PipelineError, match="modelguard audit init"):
        record(clone, _artifact(tmp_path / "art", outcome=_outcome()), FACTS, sleep=lambda s: None, now=_clock)


def test_record_requires_the_log_file(remote, tmp_path):
    editor = _clone(remote, tmp_path / "editor")
    _git("rm", "-q", "audit.jsonl", cwd=editor)
    _git("commit", "-q", "-m", "drop the log", cwd=editor)
    _git("push", "-q", "origin", "modelguard-audit", cwd=editor)
    with pytest.raises(PipelineError, match="modelguard audit init"):
        record(_clone(remote, tmp_path / "a"), _artifact(tmp_path / "art", outcome=_outcome()), FACTS,
               sleep=lambda s: None, now=_clock)


# --- init ----------------------------------------------------------------------------

SHA = "a" * 40


def test_init_writes_three_files(tmp_path):
    dest = tmp_path / "branch"
    init_branch_dir(dest, modelguard_repository="Tejasvaidya10/modelguard", modelguard_ref=SHA)
    files = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
    assert files == [".github/workflows/audit-verify.yml", "README.md", "audit.jsonl"]
    assert (dest / "audit.jsonl").read_bytes() == b""
    workflow_text = (dest / ".github/workflows/audit-verify.yml").read_text()
    workflow = yaml.safe_load(workflow_text)
    assert workflow[True] == {"push": {"branches": ["modelguard-audit"]}}  # the `on:` key parses as True
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["verify"]["steps"]
    assert any(s.get("with", {}).get("ref") == SHA and s["with"].get("repository") == "Tejasvaidya10/modelguard"
               for s in steps)
    runs = [s["run"] for s in steps if "run" in s]
    assert any("uv sync --locked --no-dev" in r for r in runs)
    assert any("uv run --locked --no-sync" in r and "modelguard audit verify --log audit.jsonl" in r for r in runs)
    for s in steps:
        if "uses" in s:
            assert re.search(r"@[0-9a-f]{40}$", s["uses"].split(" #")[0]), s["uses"]
        if s.get("uses", "").startswith("astral-sh/setup-uv"):
            assert s["with"]["enable-cache"] is False
        if s.get("uses", "").startswith("actions/checkout"):
            assert s["with"]["persist-credentials"] is False
    readme = (dest / "README.md").read_text()
    assert "seq 0" in readme and "docs/evidence/" in readme and "0.4" in readme
    assert "--expect-tip" in readme
    assert "toy entries" not in readme
    # The ruleset may block only force pushes and deletion; anything more blocks the bot's pushes.
    for words in ("Restrict deletions", "Block force pushes", "signed commits", "pull request", "Restrict updates"):
        assert words in readme, words


def test_init_pins_the_same_actions_as_release_yml(tmp_path):
    init_branch_dir(tmp_path / "b", modelguard_repository="o/m", modelguard_ref=SHA)
    release = (REPO_ROOT / ".github/workflows/release.yml").read_text()
    for uses in re.findall(r"uses: (\S+@[0-9a-f]{40})", (tmp_path / "b/.github/workflows/audit-verify.yml").read_text()):
        assert uses in release, f"{uses} is not the version release.yml pins"


def test_init_toy_readme(tmp_path):
    init_branch_dir(tmp_path / "b", modelguard_repository="o/m", modelguard_ref=SHA, toy=True)
    assert "toy entries" in (tmp_path / "b/README.md").read_text()


def test_init_refuses_non_empty_dir_and_non_sha(tmp_path):
    full = tmp_path / "full"
    full.mkdir()
    (full / "x").write_text("x")
    with pytest.raises(PipelineError, match="empty"):
        init_branch_dir(full, modelguard_repository="o/m", modelguard_ref=SHA)
    for ref in ["v0.4", "A" * 40, "a" * 39]:
        with pytest.raises(PipelineError, match="40"):
            init_branch_dir(tmp_path / "new", modelguard_repository="o/m", modelguard_ref=ref)
    init_branch_dir(tmp_path / "empty-ok", modelguard_repository="o/m", modelguard_ref=SHA)


# --- CLI -----------------------------------------------------------------------------


def _record_args(clone: Path, art: Path) -> list[str]:
    return ["audit", "record", "--repo-dir", str(clone), "--artifact-dir", str(art), "--run-id", "4242",
            "--run-attempt", "1", "--run-url", FACTS.run_url, "--owner-repository", "o/r",
            "--owner-commit", "e" * 40, "--modelguard-repository", "Tejasvaidya10/modelguard",
            "--modelguard-commit", "f" * 40]


def test_cli_record_ok_writes_the_tip_to_the_summary(remote, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    clone = _clone(remote, tmp_path / "a")
    assert main(_record_args(clone, _artifact(tmp_path / "art", outcome=_outcome()))) == 0
    tip = verify_log(_remote_log(remote, tmp_path)).tip
    out = capsys.readouterr().out
    assert f"seq 0, {tip[1]}" in out
    head = _git("rev-parse", "HEAD", cwd=clone).strip()
    assert f"Audit log tip: seq 0, {tip[1]} (modelguard-audit@{head})" in summary.read_text()


def test_cli_record_broken_chain_exits_1(remote, tmp_path, capsys):
    editor = _clone(remote, tmp_path / "editor")
    (editor / "audit.jsonl").write_text("{}\n")
    _git("commit", "-q", "-am", "garbage", cwd=editor)
    _git("push", "-q", "origin", "modelguard-audit", cwd=editor)
    assert main(_record_args(_clone(remote, tmp_path / "a"), _artifact(tmp_path / "art", outcome=_outcome()))) == 1
    assert capsys.readouterr().out.startswith("line 1 (seq ?):")


def test_cli_record_uninitialized_exits_2(tmp_path, capsys):
    bare = tmp_path / "empty.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    clone = tmp_path / "a"
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True, capture_output=True)
    assert main(_record_args(clone, _artifact(tmp_path / "art", outcome=_outcome()))) == 2
    assert "modelguard audit init" in capsys.readouterr().err


def test_cli_init(tmp_path, capsys):
    dest = tmp_path / "branch"
    args = ["audit", "init", "--dir", str(dest), "--modelguard-repository", "o/m", "--modelguard-ref", SHA]
    assert main(args + ["--toy"]) == 0
    assert (dest / "audit.jsonl").exists()
    assert "only force pushes and deletion" in capsys.readouterr().out
    assert main(args) == 2  # no longer empty
