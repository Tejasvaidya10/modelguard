# ModelGuard

[![ci](https://github.com/Tejasvaidya10/modelguard/actions/workflows/ci.yml/badge.svg)](https://github.com/Tejasvaidya10/modelguard/actions/workflows/ci.yml)

A policy-as-code release gate that decides whether a machine learning model may be
promoted to production. It's modeled on how banks control model risk (**SR 11-7-style**:
inspired by the guidance, not certified compliant).

Every model declares what it is in a `model.yaml` manifest. A training run produces a
metrics report. [OPA](https://www.openpolicyagent.org/) policies then decide, rule by rule,
whether that model may ship. The minimum thresholds for each risk tier are owned by the risk
function, not by the model owner. A manifest can set a stricter bar than its tier, never a
looser one.

> **Status:** Phase 1 of 5 (manifest + policy gate). CI pipeline, audit log, deployment,
> and drift rollback come in later phases. See [`ModelGuard.md`](ModelGuard.md).

## Quickstart

```bash
brew install opa          # OPA >= 1.0
uv sync
uv run modelguard check \
  --manifest examples/sentrynet/model.yaml \
  --report   examples/sentrynet/report.json
```

```
ALLOW  sentrynet-fraud 1.4.0  (tier 1)

  ✓ tier_config  ✓ tier_floor  ✓ performance  ✓ drift  ✓ separation_of_duties  ✓ documentation  ✓ data_integrity  ✓ fairness

policy digest: sha256:de01…
opa: 1.23.0
```

Add `--format json` for machine-readable output, or `--policies <dir>` to use a different
policy directory. An installed ModelGuard ships its own copy of `policies/`, so the policy
version always matches the package version.

## Demo: models the gate refuses

Each variant changes exactly one thing from the passing example.

| Command | Denied by |
|---|---|
| `uv run modelguard check --manifest examples/sentrynet/variants/owner-is-validator.model.yaml --report examples/sentrynet/report.json` | `separation_of_duties` |
| `uv run modelguard check --manifest examples/sentrynet/variants/looser-than-floor.model.yaml --report examples/sentrynet/report.json` | `tier_floor` |
| `uv run modelguard check --manifest examples/sentrynet/model.yaml --report examples/sentrynet/variants/auc-below-floor.report.json` | `performance` |
| `uv run modelguard check --manifest examples/sentrynet/model.yaml --report examples/sentrynet/variants/missing-psi.report.json` | `drift` |
| `uv run modelguard check --manifest examples/sentrynet/model.yaml --report examples/sentrynet/variants/hash-mismatch.report.json` | `data_integrity` |
| `uv run modelguard check --manifest examples/sentrynet/model.yaml --report examples/sentrynet/variants/missing-fairness.report.json` | `fairness` |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Allowed |
| `1` | Denied by policy (reasons printed) |
| `2` | Invalid input or gate error: malformed manifest/report, OPA missing or failed, policy returned no decision. Never treated as allow. |

## How the rules work

| Rule | Denies when |
|---|---|
| `tier_config` | The risk config can't support a decision (missing tier, missing or wrong-typed key, no floor for a fairness check) |
| `tier_floor` | The manifest declares a threshold looser than its tier floor |
| `performance` | AUC is below the effective minimum, p95 latency is over the limit, or either is missing |
| `drift` | PSI is over the effective maximum, or missing |
| `separation_of_duties` | The tier requires a validator and none is named, or the validator is the owner (at every tier) |
| `documentation` | A field the tier requires (`intended_use`, `out_of_scope`) is missing or blank |
| `data_integrity` | The report's dataset hash or model name/version doesn't match the manifest |
| `fairness` | A tier-required or owner-declared fairness check is missing or below its floor |

**Tier floors** live in [`policies/modelguard/config/data.json`](policies/modelguard/config/data.json)
and only change through a reviewed policy change:

| Tier | min AUC | max PSI | Required docs | Validator | Required fairness checks |
|---|---|---|---|---|---|
| 1 (high impact) | 0.85 | 0.10 | intended_use, out_of_scope | required | approval_rate_parity |
| 2 | 0.80 | 0.20 | intended_use | required | none |
| 3 (low impact) | 0.70 | 0.25 | intended_use | optional | none |

The effective threshold is always the stricter of the manifest's value and the tier floor.
**Tightening a floor is meant to fail existing manifests**: owners must re-attest against
the new standard.

**Fail closed.** Missing metrics, an undefined policy result, a broken or missing risk
config, and any OPA error all deny or error out. None of them can allow. When the risk
config is broken, rules that depend on it are shown as `– skipped`, never as passed.

Every decision carries a `policy digest`: a sha256 over the paths and contents of exactly
the policy files OPA evaluated, plus the OPA version, so the decision can be reproduced.

## Phase 1 limitations

- **Separation of duties is string matching.** It catches `tejas.vaidya` vs
  `Tejas.Vaidya`, but not `tejas.vaidya` vs `tvaidya@bank.com`. A real system would resolve
  both names against an identity directory (LDAP/AD, or GitHub org membership) and compare
  identities.
- **Fairness on SentryNet is a demonstration.** IEEE-CIS has no protected attributes, so
  `approval_rate_parity` (lowest group approval rate ÷ highest) is computed over a proxy
  segment: `card6` (debit vs. credit). For a fraud model, "approval" means the transaction
  was *not flagged*. This shows the control working. It is not a fair-lending analysis.
- Reports are hand-written fixtures in Phase 1. Phase 2 generates them from real training
  runs.

## Development

```bash
uv run pytest            # Python: schemas, gate, CLI, consistency checks
opa test policies/ -v    # Rego: every rule, config validation, skip semantics
opa check policies/ && opa fmt --list --fail policies/
```
