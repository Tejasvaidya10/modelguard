"""Read the risk-owned values the evaluator itself needs from the policy bundle.

The same data.json the gate loads (and policy_digest covers), so the evaluator
and the policy can never disagree about where a floor came from.
"""

from __future__ import annotations

import json
from pathlib import Path

CONFIG_PATH = Path("modelguard") / "config" / "data.json"


def read_min_segment_size(policies_dir: Path) -> int | None:
    """evaluation_floors.min_segment_size as a positive int, else None.

    None makes the evaluator leave parity and the excluded share out of the
    report; the policy's tier_config check denies a broken config anyway.
    """
    try:
        cfg = json.loads((Path(policies_dir) / CONFIG_PATH).read_text(encoding="utf-8"))
        value = cfg["evaluation_floors"]["min_segment_size"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value != int(value) or value < 1:
        return None
    return int(value)
