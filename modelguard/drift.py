"""Population stability index, ported line for line from SentryNet's drift monitor."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def population_stability_index(reference: Any, comparison: Any, bins: int = 10) -> float:
    reference = np.asarray(reference, dtype=float)
    comparison = np.asarray(comparison, dtype=float)

    edges = np.quantile(reference, np.linspace(0, 1, bins + 1))
    edges[0] = -np.inf
    edges[-1] = np.inf
    edges = np.unique(edges)

    ref_counts, _ = np.histogram(reference, bins=edges)
    comp_counts, _ = np.histogram(comparison, bins=edges)

    ref_pct = ref_counts / ref_counts.sum()
    comp_pct = comp_counts / comp_counts.sum()

    epsilon = 1e-6
    ref_pct = np.clip(ref_pct, epsilon, None)
    comp_pct = np.clip(comp_pct, epsilon, None)

    return float(np.sum((comp_pct - ref_pct) * np.log(comp_pct / ref_pct)))


def feature_psi_top(
    train: pd.DataFrame, holdout: pd.DataFrame, *, exclude: set[str], top: int = 10
) -> list[dict[str, Any]]:
    """The highest per-feature PSIs over numeric columns. Informational only, never gated."""
    results = []
    for column in train.columns:
        if column in exclude or column not in holdout.columns:
            continue
        series = train[column]
        if pd.api.types.is_bool_dtype(series) or not pd.api.types.is_numeric_dtype(series):
            continue
        ref, comp = series.dropna(), holdout[column].dropna()
        if ref.empty or comp.empty:
            continue
        results.append({"feature": str(column), "psi": population_stability_index(ref, comp)})
    results.sort(key=lambda r: r["psi"], reverse=True)
    return results[:top]
