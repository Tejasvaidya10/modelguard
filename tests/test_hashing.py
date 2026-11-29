"""The shared tree digest: policy_digest must not change, dataset_hash covers only CSVs."""

from __future__ import annotations

import hashlib
import os

import pytest

from modelguard.errors import PipelineError
from modelguard.gate import policy_digest
from modelguard.hashing import dataset_hash


def _expected(*entries: tuple[str, bytes]) -> str:
    """Hand-built framing: (relative path, length, contents), in the given (sorted) order."""
    h = hashlib.sha256()
    for rel, data in entries:
        h.update(f"{rel}\0{len(data)}\0".encode() + data)
    return "sha256:" + h.hexdigest()


def test_policy_digest_framing_unchanged(tmp_path):
    # Phase 1 decisions recorded this digest; the refactor must not change it.
    (tmp_path / "a.rego").write_text("x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.json").write_text("{}")
    (tmp_path / "a_test.rego").write_text("ignored")
    (tmp_path / "notes.md").write_text("ignored")
    assert policy_digest(tmp_path) == _expected(("a.rego", b"x"), ("sub/b.json", b"{}"))


def test_dataset_hash_covers_only_csvs(tmp_path):
    (tmp_path / "train.csv").write_bytes(b"a,b\n1,2\n")
    (tmp_path / "train.csv.zip").write_bytes(b"PK\x03\x04 archive bytes with a timestamp")
    (tmp_path / "notes.txt").write_text("downloaded today")
    assert dataset_hash(tmp_path) == _expected(("train.csv", b"a,b\n1,2\n"))


def test_dataset_hash_uses_relative_paths(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "x.csv").write_bytes(b"1\n")
    (tmp_path / "a.csv").write_bytes(b"2\n")
    assert dataset_hash(tmp_path) == _expected(("a.csv", b"2\n"), ("sub/x.csv", b"1\n"))


def test_dataset_hash_changes_with_contents(tmp_path):
    csv = tmp_path / "train.csv"
    csv.write_bytes(b"a\n1\n")
    before = dataset_hash(tmp_path)
    csv.write_bytes(b"a\n2\n")
    assert dataset_hash(tmp_path) != before


def test_dataset_hash_rejects_symlink(tmp_path):
    (tmp_path / "real.csv").write_bytes(b"a\n")
    os.symlink(tmp_path / "real.csv", tmp_path / "link.csv")
    with pytest.raises(PipelineError, match="symlink"):
        dataset_hash(tmp_path)


def test_dataset_hash_requires_a_csv(tmp_path):
    (tmp_path / "train_transaction.csv.zip").write_bytes(b"PK")
    with pytest.raises(PipelineError, match="no CSV"):
        dataset_hash(tmp_path)


def test_dataset_hash_requires_directory(tmp_path):
    path = tmp_path / "train.csv"
    path.write_bytes(b"a\n")
    with pytest.raises(PipelineError, match="directory"):
        dataset_hash(path)
