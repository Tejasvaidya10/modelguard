## ModelGuard: ALLOW sentrynet-fraud 1.2.0 (tier 1)

registered sentrynet-fraud v1, alias production

### Rules

| Rule | Result |
|---|---|
| tier_config | pass |
| tier_floor | pass |
| performance | pass |
| drift | pass |
| separation_of_duties | pass |
| documentation | pass |
| data_integrity | pass |
| fairness | pass |
| evaluation | pass |

### Metrics against effective thresholds

Result is the policy's result for the rule that checks the metric.

| Metric | Value | Threshold | Result |
|---|---|---|---|
| ROC-AUC | 0.8869 | ≥ 0.85 | performance: pass |
| Recall at threshold | 0.7669 | ≥ 0.6 | performance: pass |
| Flag rate | 0.1619 | ≤ 0.3 | performance: pass |
| p95 latency (ms) | 15.43 | ≤ 150 | performance: pass |
| Score PSI | 0.02045 | ≤ 0.1 | drift: pass |
| Approval-rate parity | 0.8256 | ≥ 0.8 | fairness: pass |
| Excluded segment share | 0.004211 | ≤ 0.05 | fairness: pass |
| Holdout rows | 177162 | ≥ 10000 | evaluation: pass |
| Holdout positives | 6125 | ≥ 1000 | evaluation: pass |
| Holdout share | 0.3 | ≥ 0.2 | evaluation: pass |
| PR-AUC | 0.5002 | none | informational |
| Precision at threshold | 0.1637 | none | informational |

### Threshold selection

**Threshold:** 0.32 (method=min_expected_cost, cost_fn=100.0, cost_fp=5.0, selected_on=last 20% of the training data by TransactionDT)
**Columns:** label isFraud, segments card6

### Segments

**Minimum segment size:** 1000 (policy floor: ≥ 1000)

| Segment | Rows | Approval rate |
|---|---|---|
| debit | 136791 | 0.8724 |
| credit | 39625 | 0.7202 |

**Excluded (below the minimum size):** 2 segments, 746 rows, share 0.004211

| Excluded segment | Rows |
|---|---|
| \<missing\> | 745 |
| debit or credit | 1 |

### Drift

Score PSI 0.02045 is the gated drift number (see the metrics table). The feature PSIs below are informational and not gated.

| Feature | PSI |
|---|---|
| TransactionID | 12.43 |
| card_entity_id_component_size | 9.253 |
| card_entity_id_degree | 9.195 |
| id_13 | 2.907 |
| device_fingerprint_degree | 1.641 |
| V152 | 1.376 |
| V151 | 1.246 |
| V160 | 1.246 |
| V145 | 1.242 |
| V150 | 1.163 |

### Split and past-only check

**Raw split:** event table train_transaction.csv, cutoff 10437998.1, 413378 train events, 177162 holdout events.

| Joined table | Train rows | Holdout rows | Dropped rows |
|---|---|---|---|
| train_identity.csv | 109911 | 34322 | 0 |

**Past-only check:** passed: cut 0.5 (time 13151860.0), rows before/after the cut 88581/88581.

### Provenance

- Model: sentrynet-fraud 1.2.0 (tier 1)
- ModelGuard `b7d51a557db3e52cf24187521009d413afbd5d13` (Tejasvaidya10/modelguard)
- Owner: Tejasvaidya10/SentryNet `0314b6c3bf3ad245029a82ecc0c58dcc83ada763`
- Policy digest `sha256:48a8d7f9dc25ae27e3187a0958970b932c545b95ac1c19da8a802a340b614251` · OPA 1.23.0
- Dataset hash `sha256:25dde66cbdc57ed080f32e16bfac73200d6edeb92e0b92bc002defb03dd85ce5`
- report.json sha256: `sha256:e1d6148f58e33ca197533314896e380b4a05393c2615f3f2eebc76a9d5a174b6`
- decision.json sha256: `sha256:850166ca32aaa425b3389e13851225bc07b28d3b0986b18c478aef7d7ca675b6`
- Run: https://github.com/Tejasvaidya10/SentryNet/actions/runs/47591197599 (attempt 1)
- Decided at: 2026-12-06T01:13:13Z
- Audit log tip: not recorded
