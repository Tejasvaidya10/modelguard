"""Keep feature runs apart: fresh environment directories per run, and a frozen fitted state.

Transform must not keep state between runs, or the past-only check could pass
because the full run reused the early run's results. Each feature run gets
new, empty `TMPDIR`, `HOME` and `XDG_CACHE_HOME` directories, deleted after
it. Writes to a hard-coded absolute path or into the owner's checkout are not
isolated; the owner contract forbids them.

The fitted state is made read-only (best effort) while transform runs, and
its digest is compared before and after each run.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from modelguard.errors import PipelineError
from modelguard.hashing import digest_tree

ISOLATED_VARS = ("TMPDIR", "HOME", "XDG_CACHE_HOME")
_SUBDIRS = {"TMPDIR": "tmp", "HOME": "home", "XDG_CACHE_HOME": "cache"}
_WRITE = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH


@contextmanager
def fresh_env_dirs(scratch_root: Path, step: str) -> Iterator[dict[str, str]]:
    """Yield new, empty directories for the isolated variables; remove them afterwards."""
    base = Path(scratch_root).resolve() / step
    if base.exists():
        raise PipelineError(f"scratch directory for {step} already exists: {base}")
    env = {var: str(base / sub) for var, sub in _SUBDIRS.items()}
    try:
        for path in env.values():
            Path(path).mkdir(parents=True)
        yield env
    finally:
        _remove(base)


def state_digest(path: Path) -> str:
    digest, _ = digest_tree(path, lambda _: True, label="feature state", error=PipelineError)
    return digest


def freeze(path: Path) -> str:
    """Remove write permission from the state tree; return its digest."""
    for entry in _tree(path):
        mode = entry.stat().st_mode
        entry.chmod(mode & ~_WRITE)
    return state_digest(path)


def thaw(path: Path) -> None:
    """Give the owner back write permission (and access to directories) across the tree."""
    path = Path(path)
    if not path.exists() or path.is_symlink():
        return
    _add_mode(path, stat.S_IRWXU if path.is_dir() else stat.S_IWUSR)
    for root, dirs, files in os.walk(path):
        # Fix each directory before os.walk descends into it.
        for name in dirs:
            child = Path(root, name)
            if not child.is_symlink():
                _add_mode(child, stat.S_IRWXU)
        for name in files:
            child = Path(root, name)
            if not child.is_symlink():
                _add_mode(child, stat.S_IWUSR)


def _add_mode(path: Path, bits: int) -> None:
    try:
        path.chmod(path.stat().st_mode | bits)
    except OSError:
        pass  # best effort; rmtree reports whatever is left


def _tree(path: Path) -> Iterator[Path]:
    path = Path(path)
    for root, dirs, files in os.walk(path):
        for name in [*dirs, *files]:
            child = Path(root, name)
            if not child.is_symlink():
                yield child
    yield path


def _remove(path: Path) -> None:
    if path.exists():
        thaw(path)  # the run may have left read-only files or directories
        shutil.rmtree(path)
