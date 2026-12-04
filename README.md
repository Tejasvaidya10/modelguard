# ModelGuard

[![ci](https://github.com/Tejasvaidya10/modelguard/actions/workflows/ci.yml/badge.svg)](https://github.com/Tejasvaidya10/modelguard/actions/workflows/ci.yml)

A policy-as-code release gate that decides whether a machine learning model may be
promoted to production. It's modeled on how banks control model risk (**SR 11-7-style**:
inspired by the guidance, not certified compliant).

Every model declares what it is in a `model.yaml` manifest. ModelGuard then fetches the
training data, runs the owner's feature and training commands, and **computes every metric
itself on a holdout the owner's training code never sees**. [OPA](https://www.openpolicyagent.org/)
policies decide, rule by rule, whether that model may ship. The minimum thresholds for each
risk tier are owned by the risk function, not by the model owner. A manifest can set a
stricter bar than its tier, never a looser one.

> **Status:** Phase 2 of 5 (reusable pipeline with independent validation). Audit log,
> deployment, and drift rollback come in later phases. See [`ModelGuard.md`](ModelGuard.md).

## Onboard a model repo: one file

```yaml
# .github/workflows/release.yml in the model repo
name: release
on:
  push:
    branches: [main]
  pull_request:
permissions:
  contents: read
jobs:
  modelguard:
    uses: Tejasvaidya10/modelguard/.github/workflows/release.yml@v0.2
    with:
      manifest: model.yaml
    secrets:
      KAGGLE_USERNAME: ${{ secrets.KAGGLE_USERNAME }}
      KAGGLE_KEY: ${{ secrets.KAGGLE_KEY }}
```

On a pull request the workflow fetches, trains, evaluates, and gates; a deny fails the check.
On a push to `main` it does the same and, if the gate allows, registers the model in MLflow
with the alias `production` and prints `registered <name> v<N>, alias production` to the log
and the job summary. Each run writes the decision to the job summary and uploads
`report.json` and `decision.json` (nothing else) as artifacts.
[SentryNet](https://github.com/Tejasvaidya10/SentryNet) is the reference model repo.

## Quickstart: gate a report by hand

```bash
brew install opa          # OPA >= 1.0
uv sync
uv run modelguard check \
  --manifest examples/sentrynet/model.yaml \
  --report   examples/sentrynet/report.json
```

```
ALLOW  sentrynet-fraud 1.4.0  (tier 1)

  ✓ tier_config  ✓ tier_floor  ✓ performance  ✓ drift  ✓ separation_of_duties  ✓ documentation  ✓ data_integrity  ✓ fairness  ✓ evaluation

threshold: 0.34 (method=min_expected_cost, cost_fn=100.0, cost_fp=5.0, selected_on=last 20% of the training data by TransactionDT)
columns: label isFraud, segments card6
policy digest: sha256:8be8…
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
| `uv run modelguard check --manifest examples/sentrynet/model.yaml --report examples/sentrynet/variants/flag-rate-too-high.report.json` | `performance` |
| `uv run modelguard check --manifest examples/sentrynet/model.yaml --report examples/sentrynet/variants/missing-threshold.report.json` | `evaluation` (recall, flag rate, and parity shown as skipped) |
| `uv run modelguard check --manifest examples/sentrynet/model.yaml --report examples/sentrynet/variants/past-only-failed.report.json` | `evaluation` (holdout features changed when later rows were added) |

## On real data: SentryNet

[SentryNet](https://github.com/Tejasvaidya10/SentryNet) gates its fraud model through the
reusable workflow on the IEEE-CIS data. Each row below is a real ModelGuard decision. Actions
artifacts expire, so each run's `decision.json` and `report.json` are kept in
[`docs/evidence/`](docs/evidence/).

| Run | Change | Decision | AUC | Recall | Parity | PSI | Violations |
|---|---|---|---|---|---|---|---|
| [`main` run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335817709), merge of [SentryNet PR #3](https://github.com/Tejasvaidya10/SentryNet/pull/3) | sentrynet-fraud 1.1.0 | **ALLOW** | 0.885 | 0.739 | 0.855 | 0.005 | none |
| [SentryNet PR #4](https://github.com/Tejasvaidya10/SentryNet/pull/4) [demo] ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335870403)) | Train without the raw `V`/`C`/`D`/`card`/`addr` columns | **DENY** | 0.788 | 0.637 | 0.794 | 0.021 | performance (AUC < 0.85), fairness (parity < 0.80) |
| [SentryNet PR #5](https://github.com/Tejasvaidya10/SentryNet/pull/5) [demo] ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335872792/attempts/1)) | Validator set to the owner | **DENY** | 0.885 | 0.739 | 0.855 | 0.005 | separation_of_duties |
| [SentryNet PR #2](https://github.com/Tejasvaidya10/SentryNet/pull/2) ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46331228098)) | Make training reproducible | **DENY** | 0.882 | 0.743 | 0.848 | 0.159 | drift (PSI > 0.10) |

Recall is measured at the model's own decision threshold, and PSI is score drift between the
training split and the holdout.

On the `main` run, ModelGuard registered the model and printed
`registered sentrynet-fraud v1, alias production`. In Phase 2, MLflow runs inside each CI job,
so the version is always v1; a persistent registry comes in Phase 3. Merges to `main` are
human-approved by design: the gate can block a release, but only a person merges one.

The two demos are draft PRs that fail on purpose and are never merged. SentryNet PR #2 was a
real catch: making SentryNet's training reproducible pushed score drift over the limit. The
fix went into the model, not the gate: SentryNet PR #3 stopped feeding the arbitrary Louvain
community ids to the model as numbers, and score PSI fell to 0.005, which suggests they were
driving it.

**Known limitations.**

- The features command sees the full raw dataset, holdout rows and labels included, before
  ModelGuard splits it, so SentryNet's graph features are built with future transactions. The
  production fix is to split the raw data first, then build features
  ([modelguard#17](https://github.com/Tejasvaidya10/modelguard/issues/17)).
- Score PSI compares the model's scores on its own training rows with its holdout scores,
  which can overstate drift ([modelguard#4](https://github.com/Tejasvaidya10/modelguard/issues/4)).
- Runs repeat exactly on one platform but differ slightly between macOS and the Linux runners
  ([modelguard#5](https://github.com/Tejasvaidya10/modelguard/issues/5)).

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
| `performance` | AUC is below the effective minimum, p95 latency is over the limit, recall at the model's threshold is below the minimum, the flag rate is over the tier cap, or any of these is missing |
| `drift` | PSI is over the effective maximum, or missing |
| `separation_of_duties` | The tier requires a validator and none is named, or the validator is the owner (at every tier) |
| `documentation` | A field the tier requires (`intended_use`, `out_of_scope`) is missing or blank |
| `data_integrity` | The report's dataset hash or model name/version doesn't match the manifest |
| `fairness` | A tier-required or owner-declared fairness check is missing or below its floor, or segments too small to count hold more than 5% of the holdout |
| `evaluation` | The holdout is too small (declared or realized share, rows, or positive cases), or the model carries no valid decision threshold or no record of how it was chosen |

**Tier floors** live in [`policies/modelguard/config/data.json`](policies/modelguard/config/data.json)
and only change through a reviewed policy change:

| Tier | min AUC | max PSI | min recall | max flag rate | Required docs | Validator | Required fairness checks |
|---|---|---|---|---|---|---|---|
| 1 (high impact) | 0.85 | 0.10 | 0.60 | 0.30 | intended_use, out_of_scope | required | approval_rate_parity |
| 2 | 0.80 | 0.20 | 0.50 | 0.40 | intended_use | required | none |
| 3 (low impact) | 0.70 | 0.25 | 0.30 | 0.50 | intended_use | optional | none |

Evaluation floors apply at every tier: a holdout of at least 20% of the rows (both as declared
in the manifest and as actually split, since rows tied at the cutoff go to training), 10,000
rows, and 1,000 positive cases; fairness segments of at least 1,000 holdout rows; and at most
5% of holdout rows in segments below that size.

The effective threshold is always the stricter of the manifest's value and the tier floor.
**Tightening a floor is meant to fail existing manifests**: owners must re-attest against
the new standard.

**Fail closed.** Missing metrics, an undefined policy result, a broken or missing risk
config, and any OPA error all deny or error out. None of them can allow. When the risk
config is broken, rules that depend on it are shown as `– skipped`, never as passed.

Every decision carries a `policy digest`: a sha256 over the paths and contents of exactly
the policy files OPA evaluated, plus the OPA version, so the decision can be reproduced.
Two more fields come with every decision:

- `evaluation_context`: the label and segment columns, the decision threshold, and how the
  threshold was chosen (for example `min_expected_cost` with `cost_fp` 5 and `cost_fn` 100).
  This is what a validator needs to judge whether the evaluation itself was sound.
- `checks_skipped`: checks that couldn't run. Without a valid threshold, recall, flag rate,
  and parity are skipped rather than reported as extra violations. The missing threshold is
  the one violation, so a skip can never lead to an allow.

## Independent validation (`modelguard run`)

The manifest tells ModelGuard how to get the data and train, and how to evaluate:

```yaml
training:            # run with `sh -c` from the manifest's directory, in order
  fetch: uv run sentrynet-fetch        # writes raw CSVs into $MODELGUARD_RAW_DIR
  features: uv run sentrynet-features  # writes $MODELGUARD_FEATURES_PATH (parquet)
  train: uv run sentrynet-train        # reads $MODELGUARD_TRAIN_PATH, logs a pyfunc model,
                                       # writes its URI to $MODELGUARD_MODEL_URI_FILE
evaluation:
  label_column: isFraud
  split: {method: temporal, time_column: TransactionDT, train_fraction: 0.7}
  fairness_segment_column: card6
```

`modelguard run` then:

1. Runs `fetch`, and hashes the extracted CSVs itself (archives are ignored). The
   `data_integrity` rule compares that hash with the manifest's.
2. Runs `features`, then splits the result by time. The holdout goes into a private
   directory that is never passed to the owner's commands.
3. Runs `train` on the training split only. The model must carry its decision threshold,
   and how it was chosen, as MLflow model metadata
   (`decision_threshold`, `threshold_selection`), because the threshold has to be picked
   without the holdout.
4. Loads the model and computes everything gated: ROC-AUC, recall and flag rate at the
   threshold, approval-rate parity across segments, score PSI between train and holdout, and
   single-row p95 latency.
5. Runs the gate, records the report and decision on the owner's MLflow run, and on `main`
   with an allow, registers the model and prints the `registered ...` line.

ModelGuard keeps the output of the owner's commands in log files in the workdir instead of
printing it. When a command fails, only the last 20 lines of its stderr are shown, in the log
and in the job summary. The model's own `predict` runs inside ModelGuard, so anything it
prints does reach the console. The model environment needs Python 3.12 or newer.

### Running it locally

```bash
docker compose up -d --build --wait        # SeaweedFS (S3) + MLflow, as in CI
export MLFLOW_TRACKING_URI=http://127.0.0.1:5000
cd path/to/model-repo
uv run --with "modelguard[pipeline] @ file:///path/to/modelguard" \
  modelguard run --manifest model.yaml --workdir /tmp/modelguard-run
docker compose down -v
```

`tests/fixtures/toy-model/` is a complete example model repo with synthetic data; the
`selftest` workflow runs it through the real reusable workflow on every ModelGuard PR.

## Limitations

- **Separation of duties is string matching.** It catches `tejas.vaidya` vs
  `Tejas.Vaidya`, but not `tejas.vaidya` vs `tvaidya@bank.com`. A real system would resolve
  both names against an identity directory (LDAP/AD, or GitHub org membership) and compare
  identities.
- **Fairness on SentryNet is a demonstration.** IEEE-CIS has no protected attributes, so
  `approval_rate_parity` (lowest group approval rate ÷ highest) is computed over a proxy
  segment: `card6` (debit vs. credit). For a fraud model, "approval" means the transaction
  was *not flagged*. This shows the control working. It is not a fair-lending analysis.
- **Independence protects against honest mistakes, not a malicious owner.** The owner's
  commands run in the same job as ModelGuard, so determined code could read the holdout from
  disk or patch ModelGuard. Real isolation (separate jobs or runners, the holdout never on the
  owner's filesystem, signed artifacts) is the production answer and isn't built.
- **Feature code sees every row.** The owner's `features` command runs over all of the raw
  data, including the holdout period, before ModelGuard splits it. A feature that uses the
  label or looks forward in time (target encoding, a scaler fit on all rows, a future-looking
  window) would leak into the holdout, and the gate wouldn't notice. Label-based encodings
  belong in `train`, which only gets the training split. The production answer is to split
  the raw rows by time before features are built, with a fit/transform contract for feature
  code ([modelguard#17](https://github.com/Tejasvaidya10/modelguard/issues/17)).
- **The segment column is still the owner's choice.** An owner could pick an attribute whose
  segments happen to look balanced. The risk floors only stop rows from being hidden in tiny
  segments. The column is shown on every decision for the validator to judge; the production
  answer is a risk-owned list of required attributes per use case.
- **Pull request checks are advisory against a malicious contributor.** A PR can edit its own
  workflow file. The run on `main` is the authoritative one, and only it registers models.
  Fork PRs fail closed: they get no secrets, so they can't fetch data.
- **The trained model never leaves the run.** It can embed statistics from the training data
  (SentryNet's merchant-risk encoder stores per-merchant fraud rates), so it's treated like
  the data: never uploaded or cached.
- **MLflow and SeaweedFS are created fresh for each run** and discarded at the end. Durable
  storage arrives in Phase 3.

## Development

```bash
uv run pytest            # Python: schemas, gate, CLI, consistency checks
opa test policies/ -v    # Rego: every rule, config validation, skip semantics
opa check policies/ && opa fmt --list --fail policies/
```
