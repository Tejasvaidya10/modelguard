# ModelGuard: Automated ML Model Governance Platform

> A self-hosted CI/CD platform that decides whether a machine learning model is allowed to reach production, based on a declarative manifest, policy-as-code gates, and an auditable decision trail. Modeled on how banks control model risk (SR 11-7 style), built entirely on free tooling.

---

## 1. Problem

Banks cannot ship a model just because it scores well in a notebook. Every production model needs a documented owner, intended use, validated performance, drift monitoring, and a record of who approved it and why. In most organizations this is enforced by spreadsheets, email threads, and manual review, which is slow and hard to audit.

ModelGuard turns those controls into code: every model declares what it is in a manifest, policies decide automatically whether it can be promoted, and every decision is logged in a tamper-evident audit trail.

## 2. Why this project (target role alignment)

Built to match what large bank platform and ML teams (e.g., Truist) post for:

| What job postings ask for | Where ModelGuard shows it |
|---|---|
| Manifest-driven integration and onboarding | `model.yaml` manifest is the single onboarding contract |
| Policy-as-code enforcement | OPA/Rego gates block non-compliant promotions |
| CI/CD abstraction layers | One reusable GitHub Actions workflow any model repo can call |
| Lifecycle automation | Train, validate, register (built); deploy, monitor, roll back (designed, not built) |
| Auditability and governance | Hash-chained audit log of every `main` release decision, in git |
| Containers and Kubernetes | k3s via Helm, provisioned with Terraform (designed, not built) |
| Observability | Prometheus metrics, Grafana dashboards, drift alerts (designed, not built) |

## 3. Architecture

```mermaid
flowchart LR
    A[Model repo<br/>model.yaml + code] -->|push / PR| B[Reusable CI workflow]
    B --> C[Train + evaluate]
    C --> D[Validation report<br/>metrics, drift, fairness]
    D --> E{OPA policy gate}
    E -->|deny| F[Fail build<br/>reasons in PR comment]
    E -->|allow| G[MLflow Registry<br/>stage: Staging to Production]
    E --> H[(Audit log<br/>git JSONL, hash-chained)]
    G --> I[Model service<br/>FastAPI on k3s]
    I --> J[Prometheus + Grafana]
    J -->|drift alert| K[Auto rollback<br/>to last approved version]
    K --> H
    C <--> L[(SeaweedFS<br/>S3-compatible artifacts)]
```

Built: everything up to the registry, the validation report and the audit log. The model
service, monitoring and rollback (I, J, K), and a registry that persists between runs, are
designed, not built. They need an always-on host (a registry and a serving cluster that stay up between runs), and this project runs only on ephemeral CI runners.

## 4. Components

### 4.1 Model manifest (`model.yaml`)

The onboarding contract. A model cannot enter the pipeline without one.

```yaml
model:
  name: sentrynet-fraud
  version: 1.4.0
  owner: tejas.vaidya
  validator: independent-reviewer   # must differ from owner
  intended_use: "Real-time card transaction fraud scoring"
  out_of_scope: "Credit decisioning, AML case prioritization"
  risk_tier: 1                       # 1 = high impact, 3 = low

data:
  training_dataset: s3://datasets/ieee-cis/v3
  dataset_hash: "sha256:..."
  contains_pii: false

requirements:
  min_auc: 0.85
  max_psi: 0.20
  max_latency_ms_p95: 150
  fairness_checks: [approval_rate_parity]

monitoring:
  drift_metric: psi
  alert_threshold: 0.25
  rollback_on_alert: true
```

### 4.2 Policy gates (OPA / Rego)

Policies live in their own repo, versioned and reviewed like code. Example:

```rego
package modelguard.release

import rego.v1

default allow := false

allow if count(deny) == 0

deny contains msg if {
    input.manifest.model.risk_tier == 1
    input.report.metrics.auc < input.manifest.requirements.min_auc
    msg := sprintf("AUC %.3f below required %.3f", [input.report.metrics.auc, input.manifest.requirements.min_auc])
}

deny contains msg if {
    input.report.drift.psi > input.manifest.requirements.max_psi
    msg := sprintf("PSI %.3f exceeds limit %.3f", [input.report.drift.psi, input.manifest.requirements.max_psi])
}

deny contains msg if {
    input.manifest.model.owner == input.manifest.model.validator
    msg := "Owner and validator must be different people (separation of duties)"
}

deny contains msg if {
    input.manifest.model.risk_tier == 1
    not input.manifest.model.out_of_scope
    msg := "Tier 1 models must document out-of-scope uses"
}
```

Policy ideas to implement:
- Performance thresholds scaled by risk tier
- Drift (PSI/KS) between training and recent data
- Separation of duties (owner is not validator)
- Required documentation fields present
- Dataset hash matches what was registered (no silent data swaps)
- No promotion if the previous version has an open drift incident

### 4.3 Reusable CI/CD workflow (the abstraction layer)

Any model repo onboards with a single file:

```yaml
# .github/workflows/release.yml in a model repo
name: release
on:
  push:
    branches: [main]
  pull_request:
jobs:
  modelguard:
    permissions:
      contents: write   # the audit job appends main decisions to the audit branch
    concurrency:
      group: modelguard-${{ github.ref }}
      cancel-in-progress: false
    uses: Tejasvaidya10/modelguard/.github/workflows/release.yml@v0.4
    with:
      manifest: model.yaml
```

The shared workflow handles: environment setup, training, independent evaluation, the validation report, the policy check (`opa eval`), MLflow registration, and audit logging. Teams never copy pipeline code. (Helm deploy belongs to Phase 4, which is designed, not built.)

### 4.4 Validation report

Built in Phase 3 lite. Generated per run as Markdown only, written for a model risk reviewer, and used as the run's job summary:
- The decision, and every rule passed, failed (with its messages) or skipped (with the reason)
- Each gated metric next to the threshold the policy applied, and the policy's result for its rule
- How the decision threshold was chosen
- Segments, with excluded ones by name, and fairness results
- Feature drift (PSI per feature, informational)
- The raw split and the past-only check
- Provenance: commits, policy digest, dataset hash, the sha256 of `report.json` and `decision.json`, the run link

Why Markdown and no PDF: it renders directly in the GitHub job summary, diffs in git, and needs no PDF toolchain in CI. A PDF adds a rendering dependency and nothing a reviewer needs.

### 4.5 Audit log

Built in Phase 3 lite as an append-only JSONL file, `audit.jsonl`, on an orphan branch (`modelguard-audit`) in each model repo. Each line is one canonical JSON entry for one gate run attempt on `main` (allow, deny or error). It holds the previous entry's hash and its own, so any edit breaks the chain and is detectable. An entry records:
- when the gate decided and when the entry was written;
- the model and the decision, with an error kind (never an error message);
- the violations and skipped rules;
- the policy digest and OPA version, and the ModelGuard and owner commits;
- the run id, attempt and link, and the registered version;
- the sha256 of `report.json` and `decision.json`.

It never holds data, feature values or row keys. A separate `audit` job, the only one with `contents: write`, appends entries and never force-pushes. `modelguard audit verify` walks the chain and names the first bad line, and `--expect-tip` checks it against a tip recorded in a job summary or the evidence index. PR runs aren't logged.

Why git and not Postgres: an always-on database needs an always-on host, and this project runs only on ephemeral CI runners. A branch in the model repo is durable, free and versioned, and is written with the token the workflow already has. The trade-off is honest: anyone with write access can rewrite the branch and recompute every hash, so the chain shows consistency, and the recorded tips are the anchor against a later rewrite. The production answer is an independent audit store that model owners can't write to (a separate repository written by a GitHub App, or a managed ledger or WORM storage). The README's "Audit log" section states the limits in full.

### 4.6 Serving, monitoring, rollback

Designed, not built. They need an always-on host (a registry and a serving cluster that stay up between runs), and this project runs only on ephemeral CI runners.

- FastAPI scoring service, containerized, deployed to k3s with Helm
- Prometheus scrapes latency, request volume, and a rolling PSI on incoming features
- Grafana dashboard per model
- Alertmanager fires when drift crosses the manifest threshold, triggering a job that rolls back to the last approved version and writes a `rollback` audit entry

## 5. Tech stack ($0)

| Layer | Tool |
|---|---|
| Language | Python (uv for tooling) |
| Experiment tracking + registry | MLflow |
| Policy engine | OPA / Rego, Conftest |
| CI/CD | GitHub Actions on GitHub-hosted runners |
| Object storage | SeaweedFS (S3-compatible API) |
| Database | Postgres |
| Orchestration | k3s on home server (kind on Mac for local dev) |
| Infra as code | Terraform (Kubernetes + Helm providers) |
| Serving | FastAPI + Docker |
| Monitoring | Prometheus, Grafana, Alertmanager |
| Drift | Custom PSI/KS (reused from SentryNet) or Evidently |
| Payload model | SentryNet fraud model (IEEE-CIS) |

Built with: Python, MLflow, OPA/Rego, GitHub Actions, SeaweedFS, and git for the audit log (instead of Postgres). The orchestration, infrastructure-as-code, serving and monitoring rows belong to Phases 4–5, which are designed, not built.

Optional: one deployment to Azure (Azure for Students credit) to show it runs on a managed cloud.

## 6. Repository structure

The planned layout. `serving/`, `deploy/` and `monitoring/` belong to Phases 4–5, which are designed, not built; the README describes the code as built.

```
modelguard/
├── .github/workflows/
│   └── release.yml            # reusable workflow
├── policies/
│   ├── release.rego
│   └── release_test.rego      # policy unit tests
├── modelguard/
│   ├── manifest.py            # schema validation (pydantic)
│   ├── report.py              # validation report generator
│   ├── drift.py               # PSI / KS
│   ├── gate.py                # calls OPA, formats decision
│   ├── audit.py               # hash-chained writes + verify
│   └── rollback.py
├── serving/
│   ├── app.py                 # FastAPI scoring service
│   └── Dockerfile
├── deploy/
│   ├── helm/modelguard-model/
│   └── terraform/
├── monitoring/
│   ├── prometheus.yml
│   ├── alert_rules.yml
│   └── grafana/dashboards/
├── examples/
│   └── sentrynet/model.yaml
├── docs/
│   └── architecture.md
└── README.md
```

## 7. Build plan

| Phase | Scope | Done when | Status |
|---|---|---|---|
| 1. Manifest + gate | Pydantic manifest schema, 4 to 6 Rego policies with tests, CLI that evaluates a manifest + metrics JSON | `modelguard check` prints allow/deny with reasons | Built |
| 2. Reusable pipeline | Shared GitHub Actions workflow, MLflow registration, SeaweedFS artifacts | SentryNet repo onboards with one file; bad model fails the PR | Built |
| 3 lite. Audit + report | Hash-chained audit log in git (JSONL on an orphan branch), `modelguard audit verify`, Markdown validation report | Every run produces a report; every `main` run adds a verifiable audit entry | Built |
| 4. Deploy + monitor | k3s + Helm + Terraform, FastAPI service, Prometheus/Grafana | Model served on home server with live dashboard | Designed, not built |
| 5. Drift rollback | Alert rule, rollback job, audit entry | Injected drift triggers automatic rollback end to end | Designed, not built |
| Persistent registry | MLflow registry and artifact store that persist between runs | Registered versions count up across runs | Designed, not built |

Phases 1 to 3 are the MVP and the most distinctive part. Phases 4 and 5 and the persistent registry are designed, not built. They need an always-on host (a registry and a serving cluster that stay up between runs), and this project runs only on ephemeral CI runners.

## 8. Stretch goals

- PR bot comment summarizing the gate decision and failed rules
- Policy change impact check: re-run new policies against all registered models before merging
- Champion/challenger deployment with traffic splitting
- Model inventory page listing every model, tier, owner, status, last validation
- Signed artifacts (cosign) so only gated images can deploy (Kyverno or Gatekeeper admission policy)

## 9. Demo script (for interviews / README GIF)

1. Push a model that meets thresholds: pipeline passes, model registered, audit entry written
2. Push a model where owner equals validator: gate denies with a clear reason
3. (Phases 4–5, designed, not built) Inject drifted traffic: Grafana shows PSI climbing, alert fires, service rolls back automatically
4. Edit an entry in `audit.jsonl`: `modelguard audit verify` names the broken line

## 10. Resume bullets (draft)

- Built a policy-as-code ML release platform enforcing SR 11-7-style model risk controls (performance thresholds, drift limits, separation of duties) with OPA, blocking non-compliant promotions in CI
- Designed manifest-driven onboarding and a reusable GitHub Actions workflow, letting any model repo adopt the train, independently validate, gate and register pipeline with one config file
- Implemented a hash-chained, verifiable audit log of every main-branch release decision, kept in git and written only by a least-privilege CI job, plus a Markdown validation report per run

## 11. Interview talking points

- Why policy-as-code instead of manual review: consistency, versioned rules, every decision explainable and reproducible
- How risk tiering changes the controls (tier 1 vs tier 3)
- Separation of duties and why regulators care about it
- Tradeoffs of a hash-chained log in git vs Postgres, a managed ledger or WORM storage, and what a recorded tip does and doesn't protect against
- How the design maps to AWS (S3, ECS/EKS, DynamoDB, CloudWatch) or Azure if deployed in a bank

## 12. Honesty notes

- "SR 11-7-style" means inspired by the guidance, not certified compliant
- Describe infrastructure as self-hosted Kubernetes with S3-compatible storage; do not claim hands-on AWS from this project
- Phases 4–5 (k3s, Helm, Terraform, the serving service, Prometheus/Grafana monitoring, drift rollback) and a persistent registry are designed, not built: do not claim them. They need an always-on host (a registry and a serving cluster that stay up between runs), and this project runs only on ephemeral CI runners.
- The audit log proves internal consistency, not that history wasn't rewritten by someone with write access; say so
