"""Error types. Each maps to CLI exit code 2 (invalid input or gate failure)."""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError


class ModelGuardError(Exception):
    """Base class for every error ModelGuard raises on purpose."""


class InputError(ModelGuardError):
    """A manifest or report is unreadable or malformed."""


class GateError(ModelGuardError):
    """The policy engine could not produce a trustworthy decision."""


class PipelineError(ModelGuardError):
    """A pipeline step failed (owner command, data, model, or MLflow)."""


def describe_validation_error(path: Path, what: str, err: ValidationError) -> str:
    """Render pydantic errors as '<dotted.loc>: <msg>' lines under a header."""
    lines = [f"{path}: invalid {what}"]
    for e in err.errors():
        loc = ".".join(str(part) for part in e["loc"]) or "<root>"
        lines.append(f"  {loc}: {e['msg']}")
    return "\n".join(lines)
