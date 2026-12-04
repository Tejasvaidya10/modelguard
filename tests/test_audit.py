"""The audit log format: canonical entries, the hash chain, and `modelguard audit verify`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from modelguard.audit import (
    ENTRY_KEYS,
    GENESIS,
    canonical,
    entry_hash,
    parse_tip,
    verify_log,
)
from modelguard.cli import main
from modelguard.errors import InputError


def _entry(seq: int, prev: str, /, **changes) -> dict:
    e = {
        "schema": 1,
        "seq": seq,
        "decided_at": "2026-12-04T10:00:00Z",
        "logged_at": "2026-12-04T10:01:00Z",
        "model": {"name": "sentrynet-fraud", "version": "1.2.0", "risk_tier": 1},
        "decision": "deny",
        "error_kind": None,
        "violations": [{"rule": "performance", "msg": "AUC 0.8 below floor 0.85"}],
        "rules_skipped": [],
        "checks_skipped": [],
        "policy_digest": "sha256:" + "a" * 64,
        "opa_version": "1.23.0",
        "modelguard": {"repository": "Tejasvaidya10/modelguard", "commit": "f" * 40},
        "owner": {"repository": "Tejasvaidya10/SentryNet", "commit": "e" * 40},
        "run": {"id": 1000 + seq, "attempt": 1, "url": f"https://github.com/o/r/actions/runs/{1000 + seq}"},
        "registered": None,
        "artifacts": {"report_sha256": "sha256:" + "b" * 64, "decision_sha256": "sha256:" + "c" * 64},
        "prev_hash": prev,
    }
    e.update(changes)
    e["entry_hash"] = entry_hash(e)
    return e


def _chain(n: int, **changes_at) -> list[dict]:
    """n valid entries; changes_at maps "seq_<i>" to field changes applied before hashing."""
    entries, prev = [], GENESIS
    for i in range(n):
        e = _entry(i, prev, **changes_at.get(f"seq_{i}", {}))
        entries.append(e)
        prev = e["entry_hash"]
    return entries


def _lines(entries: list[dict]) -> list[bytes]:
    return [canonical(e) + b"\n" for e in entries]


def _write(path: Path, lines: list[bytes]) -> Path:
    path.write_bytes(b"".join(lines))
    return path


@pytest.fixture
def log(tmp_path) -> Path:
    return tmp_path / "audit.jsonl"


# --- encoding -----------------------------------------------------------------


def test_entry_keys_are_exactly_the_schema():
    assert ENTRY_KEYS == (
        "schema", "seq", "decided_at", "logged_at", "model", "decision", "error_kind", "violations",
        "rules_skipped", "checks_skipped", "policy_digest", "opa_version", "modelguard", "owner", "run",
        "registered", "artifacts", "prev_hash", "entry_hash",
    )
    assert set(_entry(0, GENESIS)) == set(ENTRY_KEYS)


def test_canonical_is_sorted_compact_utf8():
    assert canonical({"b": 1, "a": ["é", None, True]}) == '{"a":["é",null,true],"b":1}'.encode()


@pytest.mark.parametrize("value", [1.5, {"x": [0.0]}, [{"y": {"z": 2.0}}]])
def test_canonical_rejects_floats_at_any_depth(value):
    with pytest.raises(ValueError, match="float"):
        canonical({"v": value})


def test_entry_hash_ignores_its_own_field():
    e = _entry(0, GENESIS)
    assert entry_hash(e) == entry_hash({**e, "entry_hash": "sha256:" + "9" * 64})
    assert e["entry_hash"].startswith("sha256:") and len(e["entry_hash"]) == 71


def test_parse_tip():
    h = "sha256:" + "d" * 64
    assert parse_tip(f"12:{h}") == (12, h)
    for bad in ["12", f"x:{h}", "1:sha256:abc", f"-1:{h}", f"1:{h.upper()}"]:
        with pytest.raises(ValueError):
            parse_tip(bad)


# --- verify: clean ---------------------------------------------------------------


def test_clean_chain_verifies(log):
    entries = _chain(5)
    result = verify_log(_write(log, _lines(entries)))
    assert result.broken is None
    assert result.entries == 5
    assert result.tip == (4, entries[4]["entry_hash"])


def test_empty_file_is_empty_chain(log):
    log.write_bytes(b"")
    result = verify_log(log)
    assert (result.entries, result.tip, result.broken) == (0, None, None)


def test_unreadable_log_is_input_error(tmp_path):
    with pytest.raises(InputError):
        verify_log(tmp_path / "missing.jsonl")


# --- verify: tampering -------------------------------------------------------------


def test_flipped_decision_caught_at_that_line(log):
    entries = _chain(5)
    entries[2] = {**entries[2], "decision": "allow"}  # re-encoded canonically, hash left as it was
    broken = verify_log(_write(log, _lines(entries))).broken
    assert (broken.line, broken.seq) == (3, 2)
    assert "entry_hash" in broken.reason


def test_rehashed_edit_caught_at_next_line(log):
    entries = _chain(5)
    edited = {**entries[2], "decision": "allow"}
    edited["entry_hash"] = entry_hash(edited)
    entries[2] = edited
    broken = verify_log(_write(log, _lines(entries))).broken
    assert (broken.line, broken.seq) == (4, 3)
    assert "prev_hash" in broken.reason


def test_deleted_middle_line(log):
    lines = _lines(_chain(5))
    del lines[2]
    broken = verify_log(_write(log, lines)).broken
    assert broken.line == 3
    assert "seq" in broken.reason


def test_swapped_lines(log):
    lines = _lines(_chain(5))
    lines[1], lines[2] = lines[2], lines[1]
    broken = verify_log(_write(log, lines)).broken
    assert broken.line == 2
    assert "seq" in broken.reason


def test_wrong_seq(log):
    entries = _chain(3)
    wrong = {**entries[1], "seq": 7}
    wrong["entry_hash"] = entry_hash(wrong)
    entries[1] = wrong
    broken = verify_log(_write(log, _lines(entries))).broken
    assert (broken.line, broken.seq) == (2, 7)
    assert "seq" in broken.reason


def _pretty(lines):
    lines[1] = (json.dumps(json.loads(lines[1]), indent=2) + "\n").encode()
    return lines


def _float(lines):
    lines[1] = lines[1].replace(b'"risk_tier":1', b'"risk_tier":1.0')
    return lines


def _duplicate_key(lines):
    lines[1] = lines[1].replace(b'{"artifacts"', b'{"artifacts":null,"artifacts"', 1)
    return lines


def _spaces(lines):
    lines[1] = (json.dumps(json.loads(lines[1]), sort_keys=True, ensure_ascii=False) + "\n").encode()
    return lines


@pytest.mark.parametrize(("mutate", "line", "reason"), [
    (lambda ls: ls[:1] + [ls[1].replace(b"\n", b"\r\n")] + ls[2:], 2, "CRLF"),
    (lambda ls: ls[:-1] + [ls[-1].rstrip(b"\n")], 3, "newline"),
    (_pretty, 2, "JSON"),
    (lambda ls: [b"\xef\xbb\xbf" + ls[0]] + ls[1:], 1, "byte order mark"),
    (_duplicate_key, 2, "duplicate key"),
    (_float, 2, "float"),
    (_spaces, 2, "canonical"),
    (lambda ls: ls[:1] + [b"\xff\xfe\n"] + ls[2:], 2, "UTF-8"),
    (lambda ls: ls[:1] + [b"[1,2]\n"] + ls[2:], 2, "object"),
])
def test_non_canonical_lines_rejected(log, mutate, line, reason):
    broken = verify_log(_write(log, mutate(_lines(_chain(3))))).broken
    assert broken is not None, "a hand-edited log must never verify"
    assert broken.line == line
    assert reason in broken.reason


@pytest.mark.parametrize(("changes", "reason"), [
    ({"extra": 1}, "unknown key"),
    ({"schema": 2}, "schema"),
    ({"decision": "maybe"}, "decision"),
    ({"decision": "allow", "error_kind": "gate"}, "error_kind"),
    ({"decision": "error", "error_kind": None}, "error_kind"),
    ({"decision": "error", "error_kind": "oops"}, "error_kind"),
    ({"decided_at": "2026-12-04 10:00:00"}, "decided_at"),
    ({"violations": [{"rule": "x"}]}, "violations"),
    ({"run": {"id": "1", "attempt": 1, "url": None}}, "run"),
    ({"artifacts": {"report_sha256": "abc", "decision_sha256": None}}, "artifacts"),
    ({"model": {"name": "m"}}, "model"),
    ({"seq": True}, "seq"),
])
def test_schema_violations_rejected(log, changes, reason):
    broken = verify_log(_write(log, _lines(_chain(3, seq_1=changes)))).broken
    assert broken.line == 2
    assert reason in broken.reason


def test_decided_at_may_be_null_only_for_an_error(log):
    # No outcome.json means no decision time; the writer records null rather than invent one.
    ok = _chain(2, seq_1={"decision": "error", "error_kind": "cancelled", "decided_at": None})
    assert verify_log(_write(log, _lines(ok))).broken is None
    bad = _chain(2, seq_1={"decided_at": None})
    broken = verify_log(_write(log, _lines(bad))).broken
    assert broken.line == 2 and "decided_at" in broken.reason


def test_missing_key_rejected(log):
    entries = _chain(2)
    short = {k: v for k, v in entries[1].items() if k != "registered"}
    short["entry_hash"] = entry_hash(short)
    broken = verify_log(_write(log, _lines([entries[0], short]))).broken
    assert broken.line == 2
    assert "missing key" in broken.reason and "registered" in broken.reason


def test_duplicate_run_attempt_rejected(log):
    entries = _chain(3, seq_2={"run": {"id": 1000, "attempt": 1, "url": None}})
    broken = verify_log(_write(log, _lines(entries))).broken
    assert broken.line == 3
    assert "duplicate" in broken.reason
    # A second attempt of the same run is its own entry.
    ok = _chain(3, seq_2={"run": {"id": 1000, "attempt": 2, "url": None}})
    assert verify_log(_write(log, _lines(ok))).broken is None


def test_non_ascii_round_trips(log):
    entries = _chain(2, seq_1={
        "model": {"name": "café", "version": "1.0", "risk_tier": 2},
        "violations": [{"rule": "performance", "msg": "AUC must be ≥ 0.85"}],
    })
    _write(log, _lines(entries))
    assert "café".encode() in log.read_bytes() and "≥".encode() in log.read_bytes()
    assert verify_log(log).broken is None


# --- the anchor ----------------------------------------------------------------------


def test_truncation_needs_an_anchor(log):
    entries = _chain(4)
    last = (3, entries[3]["entry_hash"])
    _write(log, _lines(entries[:3]))
    assert verify_log(log).broken is None  # the documented limit: truncation alone verifies
    broken = verify_log(log, expect_tips=[last]).broken
    assert broken.seq == 3
    assert "no entry at seq 3" in broken.reason


def test_expect_tip_mismatch(log):
    entries = _chain(4)
    _write(log, _lines(entries))
    assert verify_log(log, expect_tips=[(1, entries[1]["entry_hash"])]).broken is None
    broken = verify_log(log, expect_tips=[(1, entries[2]["entry_hash"])]).broken
    assert (broken.line, broken.seq) == (2, 1)
    assert "expected" in broken.reason


def test_expect_tip_on_empty_log(log):
    log.write_bytes(b"")
    assert verify_log(log, expect_tips=[(0, "sha256:" + "0" * 64)]).broken.seq == 0


# --- CLI ---------------------------------------------------------------------------


def test_cli_verify_ok(log, capsys):
    entries = _chain(3)
    _write(log, _lines(entries))
    assert main(["audit", "verify", "--log", str(log)]) == 0
    assert capsys.readouterr().out.strip() == f"ok: 3 entries, tip seq 2 {entries[2]['entry_hash']}"
    tip = f"2:{entries[2]['entry_hash']}"
    assert main(["audit", "verify", "--log", str(log), "--expect-tip", tip, "--expect-tip", tip]) == 0


def test_cli_verify_empty(log, capsys):
    log.write_bytes(b"")
    assert main(["audit", "verify", "--log", str(log)]) == 0
    assert capsys.readouterr().out.strip() == "ok: 0 entries"


def test_cli_verify_broken(log, capsys):
    entries = _chain(3)
    entries[2] = {**entries[2], "decision": "allow"}
    _write(log, _lines(entries))
    assert main(["audit", "verify", "--log", str(log)]) == 1
    assert capsys.readouterr().out.startswith("line 3 (seq 2): entry_hash")


def test_cli_verify_unreadable(tmp_path, capsys):
    assert main(["audit", "verify", "--log", str(tmp_path / "missing.jsonl")]) == 2
    assert capsys.readouterr().err.startswith("error:")


def test_cli_verify_bad_tip_argument(log):
    log.write_bytes(b"")
    with pytest.raises(SystemExit) as exc:
        main(["audit", "verify", "--log", str(log), "--expect-tip", "nope"])
    assert exc.value.code == 2
