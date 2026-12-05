"""The reusable workflow: what each job may do, and what ModelGuard records about the run.

The gate job runs owner code and stays read-only. The audit job alone holds
`contents: write`, runs no owner code, and installs ModelGuard only from its
lock file, because a dependency resolved at run time would be a path to that
token.
"""

from __future__ import annotations

import re

import yaml

from conftest import REPO_ROOT

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"
SELFTEST = WORKFLOWS / "selftest.yml"
UPLOAD = "Upload the decision (report, decision, validation report, outcome)"


def _workflow(path=RELEASE) -> dict:
    return yaml.safe_load(path.read_text())


def _steps(job: str) -> list[dict]:
    return _workflow()["jobs"][job]["steps"]


def _step(name: str, job: str = "gate") -> dict:
    return next(s for s in _steps(job) if s.get("name") == name)


def _all_steps() -> list[dict]:
    return [s for job in _workflow()["jobs"].values() for s in job["steps"]]


def test_recorded_commit_is_the_checked_out_commit():
    # A caller pinned to an annotated tag (@v0.2) gets the tag object's SHA in
    # job.workflow_sha, not a commit. Record the commit the checkout resolved to.
    step = _step("Run ModelGuard")
    assert "MODELGUARD_COMMIT" not in step["env"]
    assert 'MODELGUARD_COMMIT="$(git -C "$MODELGUARD_SRC" rev-parse HEAD)"' in step["run"]
    assert "export MODELGUARD_COMMIT" in step["run"]


def test_artifact_contents_and_retention():
    # The decision is the release evidence; keep it as long as GitHub allows
    # (90 days, capped by the caller repository's own retention limit).
    step = _step(UPLOAD)
    assert step["if"] == "always()"
    assert step["with"]["retention-days"] == 90
    paths = [p.strip() for p in step["with"]["path"].strip().splitlines()]
    assert paths == [f"${{{{ runner.temp }}}}/modelguard/{f}"
                     for f in ("report.json", "decision.json", "validation-report.md", "outcome.json")]


def test_run_step_passes_outcome_and_repository():
    step = _step("Run ModelGuard")
    assert '--outcome "$WORKDIR/outcome.json"' in step["run"]
    assert step["env"]["MODELGUARD_REPOSITORY"] == "${{ job.workflow_repository }}"


DEFAULT_BRANCH_PUSH = "github.event_name == 'push' && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"


def test_register_and_audit_use_the_default_branch():
    # The gate registers, and the audit job logs, on the same runs: pushes to the default branch.
    assert _step("Run ModelGuard")["env"]["REGISTER"] == f"${{{{ {DEFAULT_BRANCH_PUSH} }}}}"
    assert _workflow()["jobs"]["audit"]["if"] == f"always() && {DEFAULT_BRANCH_PUSH}"


def test_gate_is_read_only():
    workflow = _workflow()
    assert workflow["jobs"]["gate"]["permissions"] == {"contents": "read"}
    assert workflow.get("permissions") in (None, {"contents": "read"})


def test_audit_job_shape():
    audit = _workflow()["jobs"]["audit"]
    assert audit["needs"] == "gate"
    assert audit["permissions"] == {"contents": "write"}
    condition = audit["if"]
    assert "always()" in condition
    assert "github.event_name == 'push'" in condition
    assert "github.event.repository.default_branch" in condition
    for step in audit["steps"]:
        w = step.get("with", {})
        if step.get("uses", "").startswith("actions/checkout"):
            # ModelGuard at the workflow's own commit, or this repo's audit branch: never owner code.
            if w.get("repository") == "${{ job.workflow_repository }}":
                assert w["ref"] == "${{ job.workflow_sha }}"
                assert w["persist-credentials"] is False
            else:
                assert "repository" not in w and w["ref"] == "modelguard-audit"
        assert step.get("working-directory") != "${{ inputs.working_directory }}"


def test_audit_checks_the_branch_exists_before_checking_it_out():
    steps = _steps("audit")
    names = [s.get("name") for s in steps]
    check = names.index("Check the audit branch exists")
    checkout = next(i for i, s in enumerate(steps) if s.get("with", {}).get("ref") == "modelguard-audit")
    assert check < checkout
    run = steps[check]["run"]
    assert "git ls-remote --exit-code" in run and "refs/heads/modelguard-audit" in run
    assert "modelguard audit init" in run
    # Exit code 2 means "no such ref"; anything else (e.g. no access) falls through to the checkout.
    assert '"$code" = 2' in run
    assert steps[check]["env"]["REPO_URL"] == "${{ github.server_url }}/${{ github.repository }}"


def test_audit_job_timeout():
    assert _workflow()["jobs"]["audit"]["timeout-minutes"] == 10


def test_audit_install_is_locked():
    steps = _steps("audit")
    runs = [s["run"] for s in steps if "run" in s]
    uv_lines = [line.strip() for run in runs for line in run.splitlines() if re.search(r"\buv\b", line)]
    assert uv_lines, "the audit job must install and run ModelGuard with uv"
    for line in uv_lines:
        assert line.startswith(("uv sync --locked --no-dev", "uv run --locked --no-sync")), line
    for run in runs:
        for banned in ("--with", "uvx", "pip ", "pip3"):
            assert banned not in run, (banned, run)
    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
        if step.get("uses", "").startswith("astral-sh/setup-uv"):
            # No cache the gate job (which runs owner code) could have written.
            assert step["with"]["enable-cache"] is False


def test_audit_download_failure_becomes_an_entry():
    download = next(s for s in _steps("audit") if s.get("uses", "").startswith("actions/download-artifact"))
    assert download["uses"] == "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"
    assert download["continue-on-error"] is True
    assert download["with"]["name"] == "modelguard-decision"


def test_audit_record_gets_every_fact_through_env():
    step = _step("Record the decision in the audit log", job="audit")
    assert "modelguard audit record" in step["run"]
    for flag in ("--run-id", "--run-attempt", "--run-url", "--owner-repository", "--owner-commit",
                 "--modelguard-repository", "--modelguard-commit", "--artifact-dir", "--repo-dir"):
        assert flag in step["run"], flag
    assert 'MODELGUARD_COMMIT="$(git -C .modelguard-src rev-parse HEAD)"' in step["run"]


def test_expressions_reach_the_shell_only_through_env():
    for step in _all_steps():
        assert "${{" not in step.get("run", ""), step.get("name")


def test_every_action_is_pinned():
    for step in _all_steps():
        if "uses" in step:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_no_force_push_anywhere():
    text = RELEASE.read_text()
    assert "--force" not in text
    assert "push -f" not in text


def test_selftest_caller():
    toy = _workflow(SELFTEST)["jobs"]["toy"]
    assert toy["permissions"] == {"contents": "write"}
    assert toy["concurrency"] == {"group": "modelguard-${{ github.ref }}", "cancel-in-progress": False}


def test_header_snippet_matches_the_caller_contract():
    header = RELEASE.read_text().split("\nname:", 1)[0]
    assert "release.yml@v0.4" in header
    assert "contents: write" in header
    assert "group: modelguard-${{ github.ref }}" in header
    assert "cancel-in-progress: false" in header
