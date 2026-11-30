"""The reusable workflow records which ModelGuard code ran."""

from __future__ import annotations

import yaml

from conftest import REPO_ROOT

RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"


def _step(name: str) -> dict:
    workflow = yaml.safe_load(RELEASE.read_text())
    steps = workflow["jobs"]["gate"]["steps"]
    return next(s for s in steps if s.get("name") == name)


def test_recorded_commit_is_the_checked_out_commit():
    # A caller pinned to an annotated tag (@v0.2) gets the tag object's SHA in
    # job.workflow_sha, not a commit. Record the commit the checkout resolved to.
    step = _step("Run ModelGuard")
    assert "MODELGUARD_COMMIT" not in step["env"]
    assert 'MODELGUARD_COMMIT="$(git -C "$MODELGUARD_SRC" rev-parse HEAD)"' in step["run"]
    assert "export MODELGUARD_COMMIT" in step["run"]
