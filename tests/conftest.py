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
