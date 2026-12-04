"""The installed package must carry its own policies (Phase 2 runs it from other repos)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from conftest import EXAMPLES, REPO_ROOT
from modelguard.cli import default_policies_dir


def test_default_policies_prefers_packaged_copy(tmp_path):
    pkg = tmp_path / "site-packages" / "modelguard"
    (pkg / "policies").mkdir(parents=True)
    (tmp_path / "site-packages" / "policies").mkdir()  # must not win
    assert default_policies_dir(pkg) == pkg / "policies"


def test_default_policies_falls_back_to_checkout(tmp_path):
    pkg = tmp_path / "repo" / "modelguard"
    pkg.mkdir(parents=True)
    (tmp_path / "repo" / "policies").mkdir()
    assert default_policies_dir(pkg) == tmp_path / "repo" / "policies"


def _build_wheel(out_dir: Path) -> Path:
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out_dir), str(REPO_ROOT)],
        check=True, capture_output=True, text=True,
    )
    return next(out_dir.glob("modelguard-*.whl"))


def test_wheel_ships_policies(tmp_path):
    names = set(zipfile.ZipFile(_build_wheel(tmp_path)).namelist())
    assert "modelguard/policies/release.rego" in names
    assert "modelguard/policies/modelguard/config/data.json" in names


def test_installed_wheel_checks_with_default_policies(tmp_path):
    # The final reviewer's finding: installed from a wheel, the default
    # --policies pointed at a directory that doesn't exist (exit 2).
    wheel = _build_wheel(tmp_path / "dist")
    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "--python", sys.executable, str(venv)], check=True, capture_output=True)
    subprocess.run(
        ["uv", "pip", "install", "--python", str(venv / "bin" / "python"), str(wheel)],
        check=True, capture_output=True,
    )
    workdir = tmp_path / "elsewhere"
    workdir.mkdir()
    result = subprocess.run(
        [str(venv / "bin" / "modelguard"), "check",
         "--manifest", str(EXAMPLES / "model.yaml"), "--report", str(EXAMPLES / "report.json")],
        cwd=workdir, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ALLOW")
    assert shutil.which("opa")  # the installed CLI still shells out to the real binary


def test_version_is_0_4_0():
    # Phase 2 broke Phase 1 manifests, so it shipped as 0.2.0 (callers use @v0.2).
    # 0.2.1 added the registration line; 0.2.2 keeps the decision artifact 90 days;
    # 0.2.3 checks the realized holdout share and never drops a violation.
    # 0.3.0 splits raw data before features (fit/transform), which breaks 0.2 manifests (@v0.3).
    # 0.4.0 adds the audit log and the validation report; callers must grant
    # contents: write on the calling job (@v0.4).
    from importlib.metadata import version

    assert version("modelguard") == "0.4.0"
