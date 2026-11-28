"""Shared paths, golden fixtures, and file-writing helpers for the test suite."""

from __future__ import annotations

import copy
import json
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
