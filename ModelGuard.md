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
| Lifecycle automation | Train, validate, register, deploy, monitor, roll back |
| Auditability and governance | Hash-chained audit log of every promotion decision |
| Containers and Kubernetes | Deployed to k3s via Helm, provisioned with Terraform |
| Observability | Prometheus metrics, Grafana dashboards, drift alerts |

## 3. Architecture

```mermaid
flowchart LR
    A[Model repo<br/>model.yaml + code] -->|push / PR| B[Reusable CI workflow]
    B --> C[Train + evaluate]
    C --> D[Validation report<br/>metrics, drift, fairness]
    D --> E{OPA policy gate}
    E -->|deny| F[Fail build<br/>reasons in PR comment]
    E -->|allow| G[MLflow Registry<br/>stage: Staging to Production]
    E --> H[(Audit log<br/>Postgres, hash-chained)]
    G --> I[Model service<br/>FastAPI on k3s]
    I --> J[Prometheus + Grafana]
    J -->|drift alert| K[Auto rollback<br/>to last approved version]
    K --> H
    C <--> L[(SeaweedFS<br/>S3-compatible artifacts)]
```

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
on: [push, pull_request]
jobs:
  modelguard:
    uses: tejasvaidya/modelguard/.github/workflows/release.yml@v1
    with:
      manifest: model.yaml
```

The shared workflow handles: environment setup, training, evaluation, report generation, policy check (`conftest` / `opa eval`), MLflow registration, Helm deploy, and audit logging. Teams never copy pipeline code.

### 4.4 Validation report

Auto-generated per run (Markdown + PDF), written for a model risk reviewer:
- Model summary from the manifest
- Performance metrics with thresholds and pass/fail
- Drift analysis (PSI/KS per feature)
- Fairness check results
- Policy decision with every rule evaluated
- Links to MLflow run and dataset version

### 4.5 Audit log

Postgres append-only table. Each row stores the hash of the previous row, so any edit breaks the chain and is detectable.

```sql
CREATE TABLE audit_log (
    id            BIGSERIAL PRIMARY KEY,
    ts            TIMESTAMPTZ NOT NULL DEFAULT now(),
    model_name    TEXT NOT NULL,
    model_version TEXT NOT NULL,
    action        TEXT NOT NULL,      -- promote, deny, rollback
    actor         TEXT NOT NULL,      -- CI run or human
    policy_commit TEXT NOT NULL,      -- exact policy version used
    decision      JSONB NOT NULL,     -- full OPA output
    prev_hash     TEXT NOT NULL,
    row_hash      TEXT NOT NULL
);
```

Include a `verify_chain.py` script that walks the table and proves integrity.

### 4.6 Serving, monitoring, rollback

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

Optional: one deployment to Azure (Azure for Students credit) to show it runs on a managed cloud.

## 6. Repository structure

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

| Phase | Scope | Done when |
|---|---|---|
| 1. Manifest + gate | Pydantic manifest schema, 4 to 6 Rego policies with tests, CLI that evaluates a manifest + metrics JSON | `modelguard check` prints allow/deny with reasons |
| 2. Reusable pipeline | Shared GitHub Actions workflow, MLflow registration, SeaweedFS artifacts | SentryNet repo onboards with one file; bad model fails the PR |
| 3. Audit + report | Hash-chained audit log, verify script, Markdown/PDF report | Every run produces a report and a verifiable audit row |
| 4. Deploy + monitor | k3s + Helm + Terraform, FastAPI service, Prometheus/Grafana | Model served on home server with live dashboard |
| 5. Drift rollback | Alert rule, rollback job, audit entry | Injected drift triggers automatic rollback end to end |

Phases 1 to 3 are the MVP and the most distinctive part. Phases 4 and 5 make it a full platform.

## 8. Stretch goals

- PR bot comment summarizing the gate decision and failed rules
- Policy change impact check: re-run new policies against all registered models before merging
- Champion/challenger deployment with traffic splitting
- Model inventory page listing every model, tier, owner, status, last validation
- Signed artifacts (cosign) so only gated images can deploy (Kyverno or Gatekeeper admission policy)

## 9. Demo script (for interviews / README GIF)

1. Push a model that meets thresholds: pipeline passes, model promoted, audit row written
2. Push a model where owner equals validator: gate denies with a clear reason
3. Inject drifted traffic: Grafana shows PSI climbing, alert fires, service rolls back automatically
4. Tamper with an audit row in Postgres: `verify_chain.py` flags the break

## 10. Resume bullets (draft)

- Built a policy-as-code ML release platform enforcing SR 11-7-style model risk controls (performance thresholds, drift limits, separation of duties) with OPA, blocking non-compliant promotions in CI
- Designed manifest-driven onboarding and a reusable GitHub Actions workflow, letting any model repo adopt the full train, validate, register, deploy pipeline with one config file
- Implemented a hash-chained audit trail and automated drift-triggered rollback on a self-hosted k3s cluster with Prometheus/Grafana monitoring, provisioned via Terraform

## 11. Interview talking points

- Why policy-as-code instead of manual review: consistency, versioned rules, every decision explainable and reproducible
- How risk tiering changes the controls (tier 1 vs tier 3)
- Separation of duties and why regulators care about it
- Tradeoffs of hash-chained Postgres vs a managed ledger or WORM storage
- How the design maps to AWS (S3, ECS/EKS, DynamoDB, CloudWatch) or Azure if deployed in a bank

## 12. Honesty notes

- "SR 11-7-style" means inspired by the guidance, not certified compliant
- Describe infrastructure as self-hosted Kubernetes with S3-compatible storage; do not claim hands-on AWS from this project
