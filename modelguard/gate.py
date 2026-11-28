"""Runs the release policy through the real `opa` binary and returns a Decision.

Fail closed at every step: a missing or old binary, a non-zero exit, an
undefined result, or a malformed decision raises GateError (CLI exit 2), and
nothing but a literal `allow: true` with zero violations counts as allow.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from modelguard.errors import GateError
from modelguard.manifest import Manifest
from modelguard.run_report import RunReport

QUERY = "data.modelguard.release.decision"
TEST_FILE_GLOB = "*_test.rego"
POLICY_SUFFIXES = {".rego", ".json", ".yaml", ".yml"}  # what `opa --data` loads
OPA_TIMEOUT_S = 30


@dataclass(frozen=True)
class Violation:
    rule: str
    msg: str


@dataclass(frozen=True)
class Decision:
    allow: bool
    violations: tuple[Violation, ...]
    rules_evaluated: tuple[str, ...]
    rules_skipped: tuple[str, ...]
    effective_thresholds: dict[str, float] = field(default_factory=dict)
    policy_digest: str = ""
    opa_version: str = ""


def opa_version(opa_bin: str = "opa") -> str:
    out = _run([opa_bin, "version"])
    match = re.search(r"^Version:\s*(\S+)", out.stdout, re.MULTILINE)
    if out.returncode != 0 or not match:
        raise GateError(f"could not determine OPA version from `{opa_bin} version`")
    version = match.group(1)
    major = re.match(r"v?(\d+)", version)
    if not major or int(major.group(1)) < 1:
        raise GateError(f"OPA >= 1.0 required, found {version}")
    return version


def policy_digest(policies_dir: Path) -> str:
    """sha256 over (relative path, contents) of exactly the files the eval loads."""
    policies_dir = Path(policies_dir)
    if not policies_dir.is_dir():
        raise GateError(f"policies path must be a directory: {policies_dir}")
    files: list[Path] = []
    for root, dirs, names in os.walk(policies_dir):
        for name in dirs + names:
            entry = Path(root, name)
            # OPA follows symlinks but a digest of link targets could silently
            # change; reject them so the digest always describes what ran.
            if entry.is_symlink():
                raise GateError(f"symlinks are not allowed in the policies directory: {entry}")
        files += [Path(root, n) for n in names if _is_policy_file(n)]
    h = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(policies_dir).as_posix()):
        rel = path.relative_to(policies_dir).as_posix()
        try:
            data = path.read_bytes()
        except OSError as e:
            raise GateError(f"cannot read policy file {path} ({e.strerror or e})") from e
        h.update(f"{rel}\0{len(data)}\0".encode() + data)
    return f"sha256:{h.hexdigest()}"


def evaluate(manifest: Manifest, report: RunReport, policies_dir: Path, opa_bin: str = "opa") -> Decision:
    version = opa_version(opa_bin)
    digest = policy_digest(policies_dir)
    payload = json.dumps({"manifest": manifest.to_opa_input(), "report": report.to_opa_input()})
    out = _run(
        [
            opa_bin, "eval", "--fail", "--format", "json",
            "--ignore", TEST_FILE_GLOB,
            "--data", str(policies_dir),
            "--stdin-input", QUERY,
        ],
        stdin=payload,
    )
    if out.returncode != 0:
        detail = out.stderr.strip() or out.stdout.strip()
        if not detail or detail == "{}":
            detail = "policy returned no decision (undefined); check the package name and query"
        raise GateError(f"opa eval failed (exit {out.returncode}): {detail}")
    return parse_decision(_single_value(out.stdout), digest=digest, version=version)


def parse_decision(value: Any, *, digest: str, version: str) -> Decision:
    if not isinstance(value, dict):
        raise GateError("policy decision is not an object")
    violations_raw = value.get("violations")
    if not isinstance(violations_raw, list) or not all(
        isinstance(v, dict) and isinstance(v.get("rule"), str) and isinstance(v.get("msg"), str)
        for v in violations_raw
    ):
        raise GateError("policy decision has malformed `violations`")
    rules_evaluated = _str_list(value, "rules_evaluated")
    rules_skipped = _str_list(value, "rules_skipped")
    thresholds = value.get("effective_thresholds", {})
    if not isinstance(thresholds, dict):
        raise GateError("policy decision has malformed `effective_thresholds`")
    violations = tuple(Violation(rule=v["rule"], msg=v["msg"]) for v in violations_raw)
    return Decision(
        # Literal True only, and never with violations present.
        allow=value.get("allow") is True and not violations,
        violations=violations,
        rules_evaluated=rules_evaluated,
        rules_skipped=rules_skipped,
        effective_thresholds=thresholds,
        policy_digest=digest,
        opa_version=version,
    )


def _is_policy_file(name: str) -> bool:
    # Match Go's filepath.Ext (what OPA uses): ".rego" itself has extension
    # ".rego", whereas Path(".rego").suffix is "".
    ext = name[name.rfind("."):] if "." in name else ""
    return ext in POLICY_SUFFIXES and not fnmatch.fnmatch(name, TEST_FILE_GLOB)


def _str_list(value: dict[str, Any], key: str) -> tuple[str, ...]:
    items = value.get(key)
    if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
        raise GateError(f"policy decision has malformed `{key}`")
    return tuple(items)


def _single_value(stdout: str) -> Any:
    try:
        parsed = json.loads(stdout)
    except ValueError as e:
        raise GateError(f"opa eval returned non-JSON output: {stdout[:200]!r}") from e
    results = parsed.get("result") if isinstance(parsed, dict) else None
    if (
        not isinstance(results, list)
        or len(results) != 1
        or not isinstance(results[0], dict)
        or not isinstance(results[0].get("expressions"), list)
        or len(results[0]["expressions"]) != 1
    ):
        raise GateError("policy returned no decision (undefined); check the package name and query")
    return results[0]["expressions"][0].get("value")


def _run(cmd: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=OPA_TIMEOUT_S)
    except FileNotFoundError as e:
        raise GateError(f"opa not found ({cmd[0]}); install with `brew install opa`") from e
    except PermissionError as e:
        raise GateError(f"opa at {cmd[0]} is not executable") from e
    except subprocess.TimeoutExpired as e:
        raise GateError(f"opa did not finish within {OPA_TIMEOUT_S}s") from e
