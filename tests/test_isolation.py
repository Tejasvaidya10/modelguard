"""Fresh environment directories per feature run, and the frozen fitted state."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from modelguard.errors import PipelineError
from modelguard.isolation import ISOLATED_VARS, freeze, fresh_env_dirs, state_digest, thaw

not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")


def test_fresh_dirs_are_new_empty_distinct_and_removed(tmp_path):
    with fresh_env_dirs(tmp_path, "fit") as a, fresh_env_dirs(tmp_path, "early") as b:
        assert set(a) == set(ISOLATED_VARS) == {"TMPDIR", "HOME", "XDG_CACHE_HOME"}
        assert all(Path(v).is_absolute() and Path(v).is_dir() for v in [*a.values(), *b.values()])
        assert all(not any(Path(v).iterdir()) for v in [*a.values(), *b.values()])
        assert len({*a.values(), *b.values()}) == 6
        (Path(a["HOME"]) / "ro").write_text("x")
        os.chmod(Path(a["HOME"]) / "ro", 0o444)
        os.chmod(a["HOME"], 0o555)
        os.makedirs(Path(a["TMPDIR"]) / "locked" / "inner")
        os.chmod(Path(a["TMPDIR"]) / "locked", 0o000)
    assert not (tmp_path / "fit").exists() and not (tmp_path / "early").exists()


def test_fresh_dirs_removed_when_the_run_fails(tmp_path):
    with pytest.raises(RuntimeError), fresh_env_dirs(tmp_path, "fit"):
        raise RuntimeError("owner command failed")
    assert not (tmp_path / "fit").exists()


def test_fresh_dirs_refuse_an_existing_step_dir(tmp_path):
    (tmp_path / "fit").mkdir()
    with pytest.raises(PipelineError, match="fit"), fresh_env_dirs(tmp_path, "fit"):
        pass


@not_root
def test_freeze_blocks_writes_and_thaw_restores(tmp_path):
    state = tmp_path / "state"
    (state / "sub").mkdir(parents=True)
    (state / "a.json").write_text("{}")
    (state / "sub" / "b.bin").write_bytes(b"\0")
    before = freeze(state)
    with pytest.raises(PermissionError):
        (state / "new").write_text("x")
    with pytest.raises(PermissionError):
        (state / "a.json").write_text("changed")
    with pytest.raises(PermissionError):
        (state / "sub" / "c").write_text("x")
    assert state_digest(state) == before
    thaw(state)
    (state / "a.json").write_text("writable again")
    shutil.rmtree(state)


def test_digest_changes_with_contents(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "a.json").write_text("{}")
    first = state_digest(state)
    assert first.startswith("sha256:") and state_digest(state) == first
    (state / "a.json").write_text('{"x": 1}')
    second = state_digest(state)
    (state / "b.json").write_text("{}")
    third = state_digest(state)
    (state / "b.json").rename(state / "c.json")
    assert len({first, second, third, state_digest(state)}) == 4


def test_digest_of_empty_state(tmp_path):
    (tmp_path / "state").mkdir()
    assert state_digest(tmp_path / "state").startswith("sha256:")


def test_symlink_in_state_is_pipeline_error(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "link").symlink_to(tmp_path)
    with pytest.raises(PipelineError, match="symlink"):
        state_digest(state)
