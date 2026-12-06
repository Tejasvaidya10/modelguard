# ModelGuard

[![ci](https://github.com/Tejasvaidya10/modelguard/actions/workflows/ci.yml/badge.svg)](https://github.com/Tejasvaidya10/modelguard/actions/workflows/ci.yml)

A policy-as-code release gate that decides whether a machine learning model may be
promoted to production. It's modeled on how banks control model risk (**SR 11-7-style**:
inspired by the guidance, not certified compliant).

Every model declares what it is in a `model.yaml` manifest. ModelGuard then fetches the
training data, splits it by time before any of the owner's code builds features, runs the
owner's feature and training commands, and **computes every metric itself on a holdout the
owner's training code never sees**. Feature code sees holdout rows only without labels, and
ModelGuard checks that their features use only the past. [OPA](https://www.openpolicyagent.org/)
policies decide, rule by rule, whether that model may ship. The minimum thresholds for each
risk tier are owned by the risk function, not by the model owner. A manifest can set a
stricter bar than its tier, never a looser one.

> **Status:** Phases 1–3 built; 4–5 designed, not built. Built: the gate, the reusable
> pipeline with independent validation, and Phase 3 "lite": a hash-chained [audit log](#audit-log)
> in git and a Markdown [validation report](#validation-report). Deployment, monitoring and drift
> rollback (Phases 4–5) and a persistent model registry are designed, not built. They need an
> always-on host (a registry and a serving cluster that stay up between runs), and this project
> runs only on ephemeral CI runners. See [`ModelGuard.md`](ModelGuard.md).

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
    permissions:
      contents: write
    concurrency:
      group: modelguard-${{ github.ref }}
      cancel-in-progress: false
    uses: Tejasvaidya10/modelguard/.github/workflows/release.yml@v0.4
    with:
      manifest: model.yaml
    secrets:
      KAGGLE_USERNAME: ${{ secrets.KAGGLE_USERNAME }}
      KAGGLE_KEY: ${{ secrets.KAGGLE_KEY }}
```

The calling job grants `contents: write` because, on a push to the default branch,
ModelGuard's `audit` job appends the decision to the repo's `modelguard-audit` branch. That job
is the only one that uses write: the gate job, which runs your code, is read-only, and the
audit job runs no owner code. The concurrency group makes runs for one branch decide and log
one at a time. Create the audit branch once, before the first 0.4 run on `main`
([Audit log](#audit-log)).

Fork pull requests are expected to run read-only: GitHub documents a read-only token for them
whatever the caller asks for, and the audit job is skipped on every PR. **This is unverified**:
no fork PR has been run against a 0.4 caller.

On a pull request the workflow fetches, trains, evaluates, and gates; a deny fails the check.
On a push to the default branch (`main`) it does the same and, if the gate allows, registers the model in MLflow
with the alias `production` and prints `registered <name> v<N>, alias production` to the log
and the job summary. Each run writes the [validation report](#validation-report) to the job
summary and uploads `report.json`, `decision.json`, `validation-report.md` and `outcome.json`
(nothing else) as the `modelguard-decision` artifact. On `main`, the audit job then appends the
decision to the [audit log](#audit-log).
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
artifacts expire, so each run's `decision.json` and `report.json` (and from 0.4 its
`validation-report.md` and `outcome.json`) are kept in [`docs/evidence/`](docs/evidence/).

| Run | Change | Decision | AUC | Recall | Parity | PSI | Violations |
|---|---|---|---|---|---|---|---|
| [`main` run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47591197599), merge of [SentryNet PR #9](https://github.com/Tejasvaidya10/SentryNet/pull/9) | sentrynet-fraud 1.2.0 on ModelGuard 0.4.0: audit log `seq 0`, validation report | **ALLOW** | 0.887 | 0.767 | 0.826 | 0.020 | none |
| [SentryNet PR #9](https://github.com/Tejasvaidya10/SentryNet/pull/9) ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47561397550)) | sentrynet-fraud 1.2.0 on ModelGuard 0.4.0 | **ALLOW** | 0.887 | 0.767 | 0.826 | 0.020 | none |
| [`main` run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47396129468), merge of [SentryNet PR #6](https://github.com/Tejasvaidya10/SentryNet/pull/6) | sentrynet-fraud 1.2.0 on ModelGuard 0.3.0: raw data split before features (fit/transform) | **ALLOW** | 0.887 | 0.767 | 0.826 | 0.020 | none |
| [SentryNet PR #6](https://github.com/Tejasvaidya10/SentryNet/pull/6) ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47387978573)) | sentrynet-fraud 1.2.0 on ModelGuard 0.3.0 | **ALLOW** | 0.887 | 0.767 | 0.826 | 0.020 | none |
| [`main` run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335817709), merge of [SentryNet PR #3](https://github.com/Tejasvaidya10/SentryNet/pull/3) | sentrynet-fraud 1.1.0 | **ALLOW** | 0.885 | 0.739 | 0.855 | 0.005 | none |
| [SentryNet PR #4](https://github.com/Tejasvaidya10/SentryNet/pull/4) [demo] ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335870403)) | Train without the raw `V`/`C`/`D`/`card`/`addr` columns | **DENY** | 0.788 | 0.637 | 0.794 | 0.021 | performance (AUC < 0.85), fairness (parity < 0.80) |
| [SentryNet PR #5](https://github.com/Tejasvaidya10/SentryNet/pull/5) [demo] ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335872792/attempts/1)) | Validator set to the owner | **DENY** | 0.885 | 0.739 | 0.855 | 0.005 | separation_of_duties |
| [SentryNet PR #2](https://github.com/Tejasvaidya10/SentryNet/pull/2) ([run](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46331228098)) | Make training reproducible | **DENY** | 0.882 | 0.743 | 0.848 | 0.159 | drift (PSI > 0.10) |

Recall is measured at the model's own decision threshold, and PSI is score drift between the
training split and the holdout.

On each `main` run, ModelGuard registered the model and printed
`registered sentrynet-fraud v1, alias production`. MLflow runs inside each CI job, so the
version is always v1. A persistent registry is designed, not built. They need an always-on host (a registry and a serving cluster that stay up between runs), and this project runs only on ephemeral CI runners. Merges to
`main` are human-approved by design: the gate can block a release, but only a person merges
one.

The two demos are draft PRs that fail on purpose and are never merged. SentryNet PR #2 was a
real catch: making SentryNet's training reproducible pushed score drift over the limit. The
fix went into the model, not the gate: SentryNet PR #3 stopped feeding the arbitrary Louvain
community ids to the model as numbers, and score PSI fell to 0.005, which suggests they were
driving it.

From ModelGuard 0.3.0, the holdout features come from training-only state. ModelGuard splits
the raw data by time before SentryNet's feature code runs, and on both 1.2.0 runs every one of
the 88,581 holdout rows before the past-only cut came out unchanged when later rows were
added. AUC and recall held. Parity's margin over the 0.80 floor narrowed to 0.026 (from 0.055
on 1.1.0), and score PSI rose from 0.005 to 0.020, still under its 0.10 limit.

From ModelGuard 0.3.0 to 0.4.0 the model reproduced exactly: `report.json` differs only in
latency (PR #6 against PR #9, and between the two `main` runs), and `decision.json` is
byte-identical between the PR #9 and `main` runs. Against 0.3.0's, `decision.json` only gained
0.4's extra thresholds and a new policy digest and ModelGuard commit. The 0.4.0 `main` run's
audit job wrote SentryNet's first audit log entry, `seq 0`; its tip is recorded in
[`docs/evidence/`](docs/evidence/README.md#audit-log-tips).

**Known limitations.**

- The 1.1.0 and earlier runs used ModelGuard 0.2, where the features command saw the full raw
  dataset, holdout rows and labels included, before ModelGuard split it, so SentryNet's graph
  features were built with future transactions. Fixed in 0.3.0, which the 1.2.0 runs used:
  ModelGuard splits the raw data by time first, and holdout features come from training-only
  state ([modelguard#17](https://github.com/Tejasvaidya10/modelguard/issues/17)).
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

`modelguard audit verify` and `audit record` use the same shape: `0` the chain is intact (and
the entry was pushed), `1` it's broken, naming the first bad line, `2` the log can't be read or
written. `modelguard report` exits `0`, or `2` when it can't read its inputs.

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

The manifest tells ModelGuard where the data comes from, how to build features and train,
and how to evaluate:

```yaml
data:                # training_dataset, dataset_hash, contains_pii, and:
  event_table: {file: train_transaction.csv, key: TransactionID}  # the one time-stamped table
  joined_tables:                                                  # optional; follow their event by key
    - {file: train_identity.csv, key: TransactionID}
training:            # run with `sh -c` from the manifest's directory, in order
  fetch: uv run sentrynet-fetch        # writes raw CSVs into $MODELGUARD_RAW_DIR
  features:
    fit: uv run sentrynet-features fit              # training rows -> features + fitted state
    transform: uv run sentrynet-features transform  # holdout rows, no labels -> features
  train: uv run sentrynet-train        # reads $MODELGUARD_TRAIN_PATH, logs a pyfunc model,
                                       # writes its URI to $MODELGUARD_MODEL_URI_FILE
evaluation:
  label_column: isFraud
  split: {method: temporal, time_column: TransactionDT, train_fraction: 0.7}
  fairness_segment_column: card6
```

The event table must hold the key column (unique and non-empty on every row), the time column
and the label column. Each joined table's key column holds event keys, and a joined table must
not hold the label. Paths are relative to the raw directory and end in `.csv`, and every CSV
that `fetch` writes must be listed. Only the listed CSVs reach the feature commands: other
files `fetch` leaves, such as archives, are neither hashed nor passed on. ModelGuard 0.3
rejects the 0.2 manifest's single `features` command.

`modelguard run` then:

1. Runs `fetch`, and hashes the extracted CSVs itself (archives are ignored). The
   `data_integrity` rule compares that hash with the manifest's. The full raw data then moves
   to a private directory that is never passed to the owner's commands.
2. Splits the raw CSVs by time. Event rows at or before the `train_fraction` quantile of the
   time column go to training (ties too), later rows to the holdout. Joined rows follow their
   event by key; rows whose key matches no event are dropped and counted in the report (no rule
   limits the count yet:
   [modelguard#25](https://github.com/Tejasvaidya10/modelguard/issues/25)). Every cell is
   copied byte for byte. The holdout files lose the label column, and ModelGuard keeps the
   labels.
3. Runs `features.fit` on the training rows. It writes the training features, and anything it
   learned (encoders, lookup tables, history), into the fitted state directory.
4. Runs `features.transform` twice on holdout rows without labels: first on the rows before
   the holdout's median time, then on all of them. The fitted state is read-only, and its
   contents must be unchanged afterwards. The second run's output is what the model is
   evaluated on; the [past-only check](#the-past-only-check) compares the two.
5. Runs `train` on the training features, with ModelGuard's labels attached. The model must
   carry its decision threshold, and how it was chosen, as MLflow model metadata
   (`decision_threshold`, `threshold_selection`), because the threshold has to be picked
   without the holdout.
6. Loads the model and computes everything gated: ROC-AUC, recall and flag rate at the
   threshold, approval-rate parity across segments, score PSI between train and holdout, and
   single-row p95 latency.
7. Runs the gate, records the report and decision on the owner's MLflow run, and on a push to
   the default branch with an allow, registers the model and prints the `registered ...` line.
8. Writes `validation-report.md` beside `decision.json` and makes it the job summary. With
   `--outcome PATH` (CI passes it), it also writes `outcome.json` on every way out, errors and
   cancellation included: the exit code, the kind of error (never its message), the registered
   version, the run attempt, when the gate finished, and the model. The audit job builds its
   entry from these files.

What each owner command gets:

| Step | `$MODELGUARD_RAW_DIR` | Also gets | Writes |
|---|---|---|---|
| `fetch` | an empty directory | the caller's environment | the raw CSVs |
| `features.fit` | training rows, labels included | `$MODELGUARD_FEATURE_STATE_DIR`, empty and writable | `$MODELGUARD_FEATURES_PATH` and the fitted state |
| `features.transform`, twice | holdout rows, no label column | `$MODELGUARD_FEATURE_STATE_DIR`, read-only | `$MODELGUARD_FEATURES_PATH` |
| `train` | not set | `$MODELGUARD_TRAIN_PATH`, `$MODELGUARD_MODEL_URI_FILE` | the model, and its URI |

Feature outputs are parquet files with one row per event key of the raw data the command was
given, in any order, and must include the event key column. Keys are matched as text: an
integer key `7` matches `7`, not `007`. If the fit output has a label column, it must equal
ModelGuard's labels. Transform output must not have one, and must have the fairness segment
column.

**Transform must not keep state between runs.** The only state a transform run may read is
the fitted state directory, and the only file it may write is its output. ModelGuard gives
each feature run new, empty `TMPDIR`, `HOME` and `XDG_CACHE_HOME` directories (deleted after
the run), a new output path, and only its own raw directory. The early run's output is moved
away before the full run starts. Package caches named by their own variables, such as
`UV_CACHE_DIR`, are left as the caller set them: they hold packages, not owner state. Writes
to a hard-coded absolute path (such as `/tmp/x`) or into the owner's checkout aren't
isolated. The contract forbids them, and the threat model doesn't cover an owner working
around it on purpose. `fetch` and `train` keep the normal environment.

### The past-only check

A holdout feature may use the fitted state and the row's own past, never later rows.
ModelGuard checks this itself. It cuts the holdout at its median time (`cut_fraction` 0.5, a
ModelGuard constant), and every row before the cut must come out of the early transform run
exactly as it comes out of the full run. The comparison is exact: two missing values are
equal, numbers compare by value (3 equals 3.0), and anything else must be equal as a Python
value. A transform that isn't deterministic fails the check, because an unstable feature
can't be verified.

**Exact comparison stays.** If a legitimate feature differs in the last bit between the two
runs, that's a design question to raise with the column named, never a quietly added
tolerance. The code has no tolerance to turn up.

The result goes in the report as `evaluation.past_only_check`. It names the first changed row
by key and lists the changed columns, never a value. The `evaluation` rule denies a failed
check, a missing or malformed one, and one with no rows on a side of the cut. The deny message
names the column and the counts, not the key, because it goes into `decision.json` and the
audit log; the key stays in `report.json` and the validation report.

One cut proves that no row before it depends on rows after it. It doesn't catch a row that
depends on later rows within the same half.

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

## Validation report

Every run that reaches a decision writes `validation-report.md`, for a model risk reviewer:

- the rules: passed, failed with their messages, or skipped with the reason;
- each gated metric next to the threshold the policy applied and the policy's result for the
  rule that checks it (the report never compares numbers itself);
- how the decision threshold was chosen;
- the segments, with excluded ones listed by name;
- feature drift (informational, not gated);
- the raw split and the past-only check;
- provenance: the ModelGuard and owner commits, policy digest, OPA version, dataset hash, the
  sha256 of `report.json` and `decision.json`, and the run link.

It's the run's job summary, and it's uploaded with the decision. It's a pure function of the
two JSON files and a few run facts, so it can be regenerated from evidence copies:

```bash
uv run modelguard report \
  --report docs/evidence/sentrynet-main-47396129468/report.json \
  --decision docs/evidence/sentrynet-main-47396129468/decision.json
```

Facts that aren't in the files (the run link, the owner commit, the audit tip) print as "not
recorded" unless passed as flags, and so do thresholds missing from a pre-0.4 `decision.json`.
It's Markdown, not PDF: it renders in the job summary and diffs in git.

## Audit log

Every gate decision on a model repo's default branch is appended to `audit.jsonl` on that
repo's `modelguard-audit` branch: allow, deny or error, one entry per run attempt.

**Who writes it.** Only the reusable workflow's `audit` job, with the run's `GITHUB_TOKEN`. It
runs after the gate job, only on a push to the default branch, and it's the only job with
`contents: write`. It runs no owner code, installs ModelGuard from its lock file with no
cache, and never force-pushes. If two runs append at once, git rejects the stale push, and the
job fetches the new tip, verifies it and appends on top (up to 5 attempts). Re-running the
audit job never duplicates an entry.

**What's in an entry.**
- when the gate decided, and when the entry was written;
- the model;
- allow, deny or error. An error carries only its kind (`input`, `gate`, `pipeline`,
  `unexpected` or `cancelled`), never the message;
- the violations, and the skipped rules and checks;
- the policy digest and OPA version;
- the ModelGuard and owner commits;
- the run id, attempt and link, and the registered version;
- the sha256 of `report.json` and `decision.json`;
- the previous entry's hash, and its own.

Never data, feature values, row keys or owner output. Every attempt is its own entry, so
re-running until green shows in the log.

**What isn't logged: PR runs.** A same-repo PR can edit its own workflow and forge its
artifact, and a fork PR has no write token, so the chain claims only "every decision made on
`main`". A PR deny is still recorded:
- as the failed check on the PR;
- in the run's job summary (the validation report);
- in the 90-day `modelguard-decision` artifact;
- for runs worth keeping, in [`docs/evidence/`](docs/evidence/).

**Where it starts.** Each repo's chain starts at `seq 0` with the 0.4 rollout. Earlier
decisions are kept in [`docs/evidence/`](docs/evidence/), not in a chain. ModelGuard's own
`modelguard-audit` branch holds toy entries from the selftest, not decisions about any real
model.

**Setting it up**, once per model repo, before the first 0.4 run on `main`. From a ModelGuard
checkout:

```bash
uv run modelguard audit init --dir /tmp/audit-branch \
  --modelguard-repository Tejasvaidya10/modelguard --modelguard-ref <ModelGuard commit SHA>
```

This writes an empty `audit.jsonl`, a `README.md` and `.github/workflows/audit-verify.yml`,
which re-verifies the chain on every push to the branch, with ModelGuard pinned to that commit.
Review them, commit them on an orphan branch named `modelguard-audit`, and push it. Then add a
ruleset on that branch with **only** "Restrict deletions" and "Block force pushes". Don't add
other rules: "Require signed commits", "Require a pull request before merging", "Restrict
updates" or required status checks would block the audit job's own pushes (they're unsigned,
direct pushes by `github-actions[bot]`), and decisions would stop being logged. If that
happens, the audit job's error quotes the refusal.

**Checking it.**

```bash
git fetch origin modelguard-audit
git show origin/modelguard-audit:audit.jsonl > audit.jsonl
uv run modelguard audit verify --log audit.jsonl
uv run modelguard audit verify --log audit.jsonl --expect-tip 41:sha256:<hex>
```

`verify` prints `ok: N entries, tip seq S sha256:…` and exits 0, or names the first bad line
and exits 1. The audit job runs it before and after every append.

**What the chain proves, and what it doesn't.** It proves the log is internally consistent: no
entry was edited, inserted, removed or reordered without every later hash being recomputed.
It doesn't prove more:
- Anyone with write access to the model repo can rewrite the branch, recompute every hash from
  the edit onward and force-push, and the result verifies. The ruleset helps, but repo admins
  can bypass or remove it.
- Cutting off the newest entries leaves a valid, shorter chain.
- An entry shows the hashes of the files the gate job produced. It can't show the gate ran
  honestly, or that an entry was true when written.

**The anchor.** After each append, the audit job writes
`Audit log tip: seq S, sha256:… (modelguard-audit@<commit>)` to the run's job summary, and
evidenced `main` runs record the tip in [`docs/evidence/`](docs/evidence/). `verify
--expect-tip` with a recorded tip fails if the chain up to it was rewritten or cut off. It
doesn't help:
- against someone with admin on both repositories who also deletes the old runs;
- in the window before a tip is recorded;
- once job summaries expire with the run logs (90 days by default).

The production answer is an independent audit store that model owners can't push to: a separate
audit repository written by a GitHub App, or an external timestamping service. That's out of
scope for this "lite" version.

**Merges close together.** The caller's concurrency group runs one run per branch at a time,
and GitHub keeps only one pending run per group. When three merges land close together, the
middle one's run is cancelled before it starts, so it gets no entry. The newest commit, which
contains it, is gated and logged.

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
- **Training features may use later training rows.** `features.fit` runs over the whole
  training period at once, so a training row's features can depend on rows later in that
  period (SentryNet's graph features come from a graph of every training transaction). The
  holdout stays honest, because holdout features come only from the fitted state and each
  row's own past. It does create train/holdout skew: the model learns from features built
  with more information than it is scored with.
- **The past-only check has one cut.** It catches a holdout feature that uses rows after the
  holdout's median time, not one that looks ahead within the same half
  ([modelguard#24](https://github.com/Tejasvaidya10/modelguard/issues/24)).
- **Run isolation covers the usual places.** Each feature run gets fresh `TMPDIR`, `HOME` and
  `XDG_CACHE_HOME`, but a transform that writes to a hard-coded absolute path or into the
  owner's checkout could still pass results from the early run to the full run.
- **The segment column is still the owner's choice.** An owner could pick an attribute whose
  segments happen to look balanced. The risk floors only stop rows from being hidden in tiny
  segments. The column is shown on every decision for the validator to judge; the production
  answer is a risk-owned list of required attributes per use case.
- **Pull request checks are advisory against a malicious contributor.** A PR can edit its own
  workflow file. The run on `main` is the authoritative one: only it registers models, and
  only it is logged. Fork PRs fail closed: they get no secrets, so they can't fetch data.
- **The trained model never leaves the run.** It can embed statistics from the training data
  (SentryNet's merchant-risk encoder stores per-merchant fraud rates), so it's treated like
  the data: never uploaded or cached.
- **MLflow and SeaweedFS are created fresh for each run** and discarded at the end. Durable
  storage is designed, not built: it needs an always-on host, and this project runs only on
  ephemeral CI runners. The audit log is the durable record, kept in git.

## Development

```bash
uv run pytest            # Python: schemas, gate, CLI, consistency checks
opa test policies/ -v    # Rego: every rule, config validation, skip semantics
opa check policies/ && opa fmt --list --fail policies/
```
