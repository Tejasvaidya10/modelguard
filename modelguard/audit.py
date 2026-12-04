"""The audit log: one canonical JSON entry per line, each holding the hash of the one before.

An entry records a decision made on `main` and pins report.json and
decision.json by sha256. It never holds a float, an error message, owner output
or anything from the data. Each line is the canonical encoding of the entry
(sorted keys, no whitespace, UTF-8) plus a newline, and `verify_log` requires
the bytes to match exactly, so no edit can hide in formatting.

What the chain proves, and what it doesn't, is in the README's "Audit log"
section: anyone who can rewrite the branch can recompute every hash, and
cutting off the newest entries leaves a valid shorter chain. `--expect-tip`
checks the log against a tip recorded somewhere else.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from modelguard.errors import InputError

SCHEMA = 1
GENESIS = "sha256:" + "0" * 64
ENTRY_KEYS = (
    "schema", "seq", "decided_at", "logged_at", "model", "decision", "error_kind", "violations",
    "rules_skipped", "checks_skipped", "policy_digest", "opa_version", "modelguard", "owner", "run",
    "registered", "artifacts", "prev_hash", "entry_hash",
)
DECISIONS = ("allow", "deny", "error")
ERROR_KINDS = ("input", "gate", "pipeline", "unexpected", "cancelled")

_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_TIP = re.compile(r"(\d+):(sha256:[0-9a-f]{64})")
_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class ChainBreak:
    line: int  # 1-based line number in the file
    seq: int | None  # the entry's seq, when it could be read
    reason: str


@dataclass(frozen=True)
class VerifyResult:
    entries: int
    tip: tuple[int, str] | None  # (seq, entry_hash) of the last entry
    broken: ChainBreak | None


# --- encoding -------------------------------------------------------------------


def _reject_floats(value: Any, where: str = "entry") -> None:
    if isinstance(value, float):
        raise ValueError(f"{where} holds a float ({value!r}); audit entries hold no floats")
    if isinstance(value, Mapping):
        for k, v in value.items():
            _reject_floats(v, f"{where}.{k}")
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            _reject_floats(v, f"{where}[{i}]")


def canonical(entry: Mapping[str, Any]) -> bytes:
    """Sorted keys, no whitespace, UTF-8 with non-ASCII as is. Raises ValueError on any float."""
    _reject_floats(entry)
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def entry_hash(entry: Mapping[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "entry_hash"}
    return "sha256:" + hashlib.sha256(canonical(body)).hexdigest()


def parse_tip(text: str) -> tuple[int, str]:
    """`SEQ:sha256:HEX`, as printed in a run summary or the evidence index."""
    match = _TIP.fullmatch(text)
    if not match:
        raise ValueError(f"expected SEQ:sha256:<64 hex>, got {text!r}")
    return int(match.group(1)), match.group(2)


# --- schema -----------------------------------------------------------------------


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _str_or_none(v: Any) -> bool:
    return v is None or isinstance(v, str)


def _sha_or_none(v: Any) -> bool:
    return v is None or (isinstance(v, str) and _SHA256.fullmatch(v) is not None)


def _exact(obj: Any, keys: set[str]) -> bool:
    return isinstance(obj, dict) and set(obj) == keys


def schema_problem(entry: Mapping[str, Any]) -> str | None:
    """What is wrong with this entry's fields, or None. The chain checks are separate."""
    keys = set(entry)
    if keys - set(ENTRY_KEYS):
        return f"unknown key(s): {', '.join(sorted(keys - set(ENTRY_KEYS)))}"
    if set(ENTRY_KEYS) - keys:
        return f"missing key(s): {', '.join(sorted(set(ENTRY_KEYS) - keys))}"
    if not (_is_int(entry["schema"]) and entry["schema"] == SCHEMA):
        return f"schema must be {SCHEMA}, got {entry['schema']!r}"
    if not (_is_int(entry["seq"]) and entry["seq"] >= 0):
        return f"seq must be a non-negative integer, got {entry['seq']!r}"
    for key in ("decided_at", "logged_at"):
        if key == "decided_at" and entry[key] is None and entry["decision"] == "error":
            continue  # no outcome.json, so no decision time: recorded as null, never invented
        if not (isinstance(entry[key], str) and _TIMESTAMP.fullmatch(entry[key])):
            return f"{key} must be a UTC timestamp like 2026-12-04T10:00:00Z, got {entry[key]!r}"
    model = entry["model"]
    if model is not None and not (
        _exact(model, {"name", "version", "risk_tier"}) and isinstance(model["name"], str)
        and isinstance(model["version"], str) and _is_int(model["risk_tier"])
    ):
        return "model must be null or {name, version, risk_tier}"
    if entry["decision"] not in DECISIONS:
        return f"decision must be one of {', '.join(DECISIONS)}, got {entry['decision']!r}"
    if entry["decision"] == "error":
        if entry["error_kind"] not in ERROR_KINDS:
            return f"error_kind must be one of {', '.join(ERROR_KINDS)} for an error, got {entry['error_kind']!r}"
    elif entry["error_kind"] is not None:
        return f"error_kind must be null for {entry['decision']}, got {entry['error_kind']!r}"
    violations = entry["violations"]
    if not (isinstance(violations, list) and all(
        _exact(v, {"rule", "msg"}) and isinstance(v["rule"], str) and isinstance(v["msg"], str) for v in violations
    )):
        return "violations must be a list of {rule, msg}"
    if not (isinstance(entry["rules_skipped"], list) and all(isinstance(r, str) for r in entry["rules_skipped"])):
        return "rules_skipped must be a list of strings"
    checks = entry["checks_skipped"]
    if not (isinstance(checks, list) and all(
        _exact(c, {"rule", "check", "reason"}) and all(isinstance(c[k], str) for k in c) for c in checks
    )):
        return "checks_skipped must be a list of {rule, check, reason}"
    if not _sha_or_none(entry["policy_digest"]):
        return "policy_digest must be null or sha256:<64 hex>"
    if not _str_or_none(entry["opa_version"]):
        return "opa_version must be null or a string"
    for key in ("modelguard", "owner"):
        ref = entry[key]
        if not (_exact(ref, {"repository", "commit"}) and _str_or_none(ref["repository"]) and _str_or_none(ref["commit"])):
            return f"{key} must be {{repository, commit}}"
    run = entry["run"]
    if not (_exact(run, {"id", "attempt", "url"}) and _is_int(run["id"]) and _is_int(run["attempt"])
            and _str_or_none(run["url"])):
        return "run must be {id, attempt, url} with integer id and attempt"
    if not _str_or_none(entry["registered"]):
        return "registered must be null or a string"
    artifacts = entry["artifacts"]
    if not (_exact(artifacts, {"report_sha256", "decision_sha256"}) and all(_sha_or_none(v) for v in artifacts.values())):
        return "artifacts must be {report_sha256, decision_sha256}, each null or sha256:<64 hex>"
    for key in ("prev_hash", "entry_hash"):
        if not (isinstance(entry[key], str) and _SHA256.fullmatch(entry[key])):
            return f"{key} must be sha256:<64 hex>"
    return None


# --- verify -----------------------------------------------------------------------


class _LineProblem(Exception):
    pass


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise _LineProblem(f"duplicate key {key!r}")
        obj[key] = value
    return obj


def _no_float(text: str) -> Any:
    raise _LineProblem(f"holds a float ({text}); audit entries hold no floats")


def _no_constant(text: str) -> Any:
    raise _LineProblem(f"holds {text}, which is not JSON")


def _parse_line(raw: bytes, *, first: bool) -> dict[str, Any]:
    if first and raw.startswith(_BOM):
        raise _LineProblem("starts with a UTF-8 byte order mark")
    if raw.endswith(b"\r"):
        raise _LineProblem("ends with \\r\\n (CRLF); lines must end with \\n alone")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise _LineProblem(f"is not valid UTF-8 ({e.reason} at byte {e.start})") from e
    try:
        parsed = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_float=_no_float,
                            parse_constant=_no_constant)
    except json.JSONDecodeError as e:
        raise _LineProblem(f"is not valid JSON on one line ({e.msg} at column {e.colno})") from e
    if not isinstance(parsed, dict):
        raise _LineProblem("is not a JSON object")
    if canonical(parsed) != raw:
        raise _LineProblem("is not in canonical form (sorted keys, no whitespace, non-ASCII unescaped)")
    return parsed


def verify_log(path: Path, expect_tips: Sequence[tuple[int, str]] = ()) -> VerifyResult:
    """Check every line in order and stop at the first break. Raises InputError if unreadable."""
    try:
        data = Path(path).read_bytes()
    except OSError as e:
        raise InputError(f"cannot read the audit log {path}: {e.strerror or e}") from e

    raws = data.split(b"\n")
    terminated = raws[-1] == b""
    if terminated:
        raws.pop()

    prev = GENESIS
    seen: dict[tuple[int, int], int] = {}
    hashes: list[str] = []
    for index, raw in enumerate(raws):
        line = index + 1
        if not terminated and index == len(raws) - 1:
            return VerifyResult(index, _tip(hashes), ChainBreak(line, None, "the last line does not end with a newline"))
        try:
            entry = _parse_line(raw, first=index == 0)
        except _LineProblem as e:
            return VerifyResult(index, _tip(hashes), ChainBreak(line, None, f"line {e}"))
        seq = entry.get("seq")
        seq = seq if _is_int(seq) else None
        problem = schema_problem(entry)
        if problem is not None:
            return VerifyResult(index, _tip(hashes), ChainBreak(line, seq, problem))
        if entry["seq"] != index:
            return VerifyResult(index, _tip(hashes), ChainBreak(
                line, seq, f"seq is {entry['seq']}, expected {index} (a line was removed, added or moved)"))
        if entry["prev_hash"] != prev:
            return VerifyResult(index, _tip(hashes), ChainBreak(
                line, seq, "prev_hash does not match the previous entry's entry_hash"))
        if entry_hash(entry) != entry["entry_hash"]:
            return VerifyResult(index, _tip(hashes), ChainBreak(line, seq, "entry_hash does not match its contents"))
        key = (entry["run"]["id"], entry["run"]["attempt"])
        if key in seen:
            return VerifyResult(index, _tip(hashes), ChainBreak(
                line, seq, f"duplicate run {key[0]} attempt {key[1]} (already at seq {seen[key]})"))
        seen[key] = index
        prev = entry["entry_hash"]
        hashes.append(prev)

    for seq, expected in expect_tips:
        if seq >= len(hashes):
            return VerifyResult(len(hashes), _tip(hashes), ChainBreak(
                seq + 1, seq, f"no entry at seq {seq}: the log has {len(hashes)} entries (cut off or rewritten?)"))
        if hashes[seq] != expected:
            return VerifyResult(len(hashes), _tip(hashes), ChainBreak(
                seq + 1, seq, f"entry_hash is {hashes[seq]}, expected the recorded tip {expected} (rewritten?)"))
    return VerifyResult(len(hashes), _tip(hashes), None)


def _tip(hashes: list[str]) -> tuple[int, str] | None:
    return (len(hashes) - 1, hashes[-1]) if hashes else None
