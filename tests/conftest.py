"""Shared paths, golden fixtures, and file-writing helpers for the test suite."""

from __future__ import annotations

import copy
import json
import shlex
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
POLICIES = REPO_ROOT / "policies"
EXAMPLES = REPO_ROOT / "examples" / "sentrynet"
GOLDEN_HASH = "sha256:" + "4e7d" * 16


def write_yaml(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


@pytest.fixture
def golden_manifest_dict() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load((EXAMPLES / "model.yaml").read_text()))


def write_json(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def golden_report_dict() -> dict[str, Any]:
    return json.loads((EXAMPLES / "report.json").read_text())


def copy_policies(tmp_path: Path) -> Path:
    dest = tmp_path / "policies"
    shutil.copytree(POLICIES, dest)
    return dest


def make_fake_opa(
    tmp_path: Path,
    *,
    version: str = "1.23.0",
    eval_stdout: str = "",
    eval_stderr: str = "",
    eval_exit: int = 0,
) -> str:
    """Write a stand-in `opa` executable with canned `version` / `eval` behavior."""
    script = tmp_path / "fake-opa"
    script.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f"  version) echo {shlex.quote('Version: ' + version)}; echo 'Build Commit: fake' ;;\n"
        "  eval) cat > /dev/null\n"
        f"        printf '%s' {shlex.quote(eval_stdout)}\n"
        f"        printf '%s' {shlex.quote(eval_stderr)} >&2\n"
        f"        exit {int(eval_exit)} ;;\n"
        "  *) exit 64 ;;\n"
        "esac\n"
    )
    script.chmod(0o755)
    return str(script)


def wait_for_text(path: Path, seconds: float = 15) -> str:
    """Poll for a file a child process writes; return its stripped text."""
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.05)
    raise AssertionError(f"{path} never appeared")


def process_gone(pid: int, seconds: float = 3) -> bool:
    """True once `pid` no longer exists; kills it if it outlives the wait."""
    import os
    import signal
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)  # don't leave it behind for the next test
    return False
