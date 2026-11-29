"""Content digests over a directory tree.

One framing for everything ModelGuard hashes: sha256 over (relative posix
path, length, contents) of the included files, sorted by path. Length
prefixes keep file boundaries unambiguous; relative paths make the digest
independent of where the tree lives.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from pathlib import Path

from modelguard.errors import ModelGuardError, PipelineError


def digest_tree(
    root: Path,
    include: Callable[[str], bool],
    *,
    label: str,
    error: type[ModelGuardError],
) -> tuple[str, int]:
    """Return ("sha256:<hex>", number of files hashed) for files whose name passes `include`."""
    root = Path(root)
    if not root.is_dir():
        raise error(f"{label} path must be a directory: {root}")
    files: list[Path] = []
    for walk_root, dirs, names in os.walk(root):
        for name in dirs + names:
            entry = Path(walk_root, name)
            # A digest of link targets could silently change; reject links so
            # the digest always describes exactly what was read.
            if entry.is_symlink():
                raise error(f"symlinks are not allowed in the {label} directory: {entry}")
        files += [Path(walk_root, n) for n in names if include(n)]
    h = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        try:
            data = path.read_bytes()
        except OSError as e:
            raise error(f"cannot read {label} file {path} ({e.strerror or e})") from e
        h.update(f"{rel}\0{len(data)}\0".encode() + data)
    return f"sha256:{h.hexdigest()}", len(files)


def dataset_hash(raw_dir: Path) -> str:
    """Digest of the extracted CSVs only; archives and other files never affect it."""
    digest, count = digest_tree(
        raw_dir, lambda name: name.endswith(".csv"), label="raw data", error=PipelineError
    )
    if count == 0:
        raise PipelineError(
            f"no CSV files in {raw_dir}; the fetch command must leave the extracted CSVs there"
        )
    return digest
