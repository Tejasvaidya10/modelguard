"""Runs the release policy through the real `opa` binary and returns a Decision.

Fail closed at every step: a missing or old binary, a non-zero exit, an
undefined result, or a malformed decision raises GateError (CLI exit 2), and
nothing but a literal `allow: true` with zero violations counts as allow.
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from modelguard.errors import GateError
from modelguard.hashing import digest_tree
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
class SkippedCheck:
    """A check the policy could not run, e.g. recall without a decision threshold."""

    rule: str
    check: str
    reason: str


EVALUATION_CONTEXT_KEYS = frozenset({"label_column", "segment_column", "decision_threshold", "threshold_selection"})


@dataclass(frozen=True)
class Decision:
    allow: bool
    violations: tuple[Violation, ...]
    rules_evaluated: tuple[str, ...]
    rules_skipped: tuple[str, ...]
    checks_skipped: tuple[SkippedCheck, ...] = ()
    evaluation_context: dict[str, Any] = field(default_factory=dict)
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
    # OPA follows symlinks, but digest_tree rejects them so the digest always
    # describes what ran.
    digest, _ = digest_tree(policies_dir, _is_policy_file, label="policies", error=GateError)
    return digest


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
    checks_skipped = _checks_skipped(value)
    context = _evaluation_context(value)
    return Decision(
        # Literal True only, and never with violations or skipped checks present:
        # a skipped check was never verified.
        allow=value.get("allow") is True and not violations and not checks_skipped,
        violations=violations,
        rules_evaluated=rules_evaluated,
        rules_skipped=rules_skipped,
        checks_skipped=checks_skipped,
        evaluation_context=context,
        effective_thresholds=thresholds,
        policy_digest=digest,
        opa_version=version,
    )


def _checks_skipped(value: dict[str, Any]) -> tuple[SkippedCheck, ...]:
    items = value.get("checks_skipped")
    fields = ("rule", "check", "reason")
    if not isinstance(items, list) or not all(
        isinstance(i, dict) and all(isinstance(i.get(f), str) for f in fields) for i in items
    ):
        raise GateError("policy decision has malformed `checks_skipped`")
    return tuple(SkippedCheck(i["rule"], i["check"], i["reason"]) for i in items)


def _evaluation_context(value: dict[str, Any]) -> dict[str, Any]:
    ctx = value.get("evaluation_context")
    threshold = ctx.get("decision_threshold") if isinstance(ctx, dict) else None
    if (
        not isinstance(ctx, dict)
        or set(ctx) != EVALUATION_CONTEXT_KEYS
        or not all(isinstance(ctx[k], str | None) for k in ("label_column", "segment_column"))
        or not (threshold is None or (isinstance(threshold, int | float) and not isinstance(threshold, bool)))
        or not isinstance(ctx["threshold_selection"], dict | None)
    ):
        raise GateError("policy decision has malformed `evaluation_context`")
    return ctx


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
