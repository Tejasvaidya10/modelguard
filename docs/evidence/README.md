# Decision evidence

Actions logs and artifacts expire. These are byte-for-byte copies of the `modelguard-decision`
artifacts from SentryNet runs, kept here so the record outlives them: `report.json` and
`decision.json`, and from ModelGuard 0.4 also `validation-report.md` and `outcome.json`. Each
folder is named after its run. None of the files contains data rows or the model: only
metrics, counts, the decision and run facts.

| Folder | Run | Event | SentryNet commit | Model | Decision |
|---|---|---|---|---|---|
| [`sentrynet-main-46287268115`](sentrynet-main-46287268115/) | [46287268115](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46287268115) (attempt 2) | push to `main` (merge of [SentryNet PR #1](https://github.com/Tejasvaidya10/SentryNet/pull/1)) | `ca1c730` | sentrynet-fraud 1.0.0, tier 1 | ALLOW; registered v1, alias `production` |
| [`sentrynet-pr2-46331228098`](sentrynet-pr2-46331228098/) | [46331228098](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46331228098) | [SentryNet PR #2](https://github.com/Tejasvaidya10/SentryNet/pull/2) (closed, not merged) | `ce8ba25` | sentrynet-fraud 1.0.1, tier 1 | DENY: drift, score PSI 0.159 > 0.10 |
| [`sentrynet-pr3-46334538791`](sentrynet-pr3-46334538791/) | [46334538791](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46334538791) | [SentryNet PR #3](https://github.com/Tejasvaidya10/SentryNet/pull/3) | `7600233` | sentrynet-fraud 1.1.0, tier 1 | ALLOW |
| [`sentrynet-main-46335817709`](sentrynet-main-46335817709/) | [46335817709](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335817709) | push to `main` (merge of [SentryNet PR #3](https://github.com/Tejasvaidya10/SentryNet/pull/3)) | `4aaba03` | sentrynet-fraud 1.1.0, tier 1 | ALLOW; registered v1, alias `production` |
| [`sentrynet-pr4-demo-46335870403`](sentrynet-pr4-demo-46335870403/) | [46335870403](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335870403) | draft [SentryNet PR #4](https://github.com/Tejasvaidya10/SentryNet/pull/4) (demo, never merged) | `8f409ae` | sentrynet-fraud 1.1.0, tier 1 | DENY: performance (AUC 0.788 < 0.85), fairness (parity 0.794 < 0.80) |
| [`sentrynet-pr5-demo-46335872792`](sentrynet-pr5-demo-46335872792/) | [46335872792](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335872792/attempts/1) (attempt 1) | draft [SentryNet PR #5](https://github.com/Tejasvaidya10/SentryNet/pull/5) (demo, never merged) | `03c6006` | sentrynet-fraud 1.1.0, tier 1 | DENY: separation_of_duties |
| [`sentrynet-pr5-demo-46335872792-attempt2`](sentrynet-pr5-demo-46335872792-attempt2/) | [46335872792](https://github.com/Tejasvaidya10/SentryNet/actions/runs/46335872792/attempts/2) (attempt 2) | re-run of draft [SentryNet PR #5](https://github.com/Tejasvaidya10/SentryNet/pull/5) on ModelGuard 0.2.2 | `03c6006` | sentrynet-fraud 1.1.0, tier 1 | DENY: separation_of_duties |
| [`sentrynet-pr6-47387978573`](sentrynet-pr6-47387978573/) | [47387978573](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47387978573) | [SentryNet PR #6](https://github.com/Tejasvaidya10/SentryNet/pull/6) | `b213930` | sentrynet-fraud 1.2.0, tier 1, on ModelGuard 0.3.0 | ALLOW |
| [`sentrynet-main-47396129468`](sentrynet-main-47396129468/) | [47396129468](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47396129468) | push to `main` (merge of [SentryNet PR #6](https://github.com/Tejasvaidya10/SentryNet/pull/6)) | `5fa3880` | sentrynet-fraud 1.2.0, tier 1, on ModelGuard 0.3.0 | ALLOW; registered v1, alias `production` |
| [`sentrynet-pr9-47561397550`](sentrynet-pr9-47561397550/) | [47561397550](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47561397550) | [SentryNet PR #9](https://github.com/Tejasvaidya10/SentryNet/pull/9) | `d5b8532` | sentrynet-fraud 1.2.0, tier 1, on ModelGuard 0.4.0 | ALLOW |
| [`sentrynet-main-47591197599`](sentrynet-main-47591197599/) | [47591197599](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47591197599) | push to `main` (merge of [SentryNet PR #9](https://github.com/Tejasvaidya10/SentryNet/pull/9)) | `0314b6c` | sentrynet-fraud 1.2.0, tier 1, on ModelGuard 0.4.0 | ALLOW; registered v1, alias `production`; audit log `seq 0` |

## Audit log tips

From ModelGuard 0.4, every gate decision on a repo's `main` is also appended to the
hash-chained `audit.jsonl` on that repo's `modelguard-audit` branch. The tips recorded here
are the anchor: `verify --expect-tip` fails if the chain up to a recorded tip was rewritten or
cut off. Later entries don't break it. The README's [Audit log](../../README.md#audit-log)
section says what the chain proves and what it doesn't.

| Repository | Chain | Tip | Written by |
|---|---|---|---|
| [ModelGuard](https://github.com/Tejasvaidya10/modelguard/tree/modelguard-audit) | toy selftest entries, no real model | `0:sha256:c9f2e37d669a79bf9317c73c9fb68005c0f3bd413f1d6ea6de86c424ada7ef2c` | [selftest run 47549334632](https://github.com/Tejasvaidya10/modelguard/actions/runs/47549334632) (merge of [PR #33](https://github.com/Tejasvaidya10/modelguard/pull/33)), commit `e4ec86b` by `github-actions[bot]` |
| [SentryNet](https://github.com/Tejasvaidya10/SentryNet/tree/modelguard-audit) | sentrynet-fraud | `0:sha256:1fbe74d4bb8ae7e9e4d96ceadd90253baaa185645282683a524b54902b204b38` | [release run 47591197599](https://github.com/Tejasvaidya10/SentryNet/actions/runs/47591197599) (merge of [SentryNet PR #9](https://github.com/Tejasvaidya10/SentryNet/pull/9)), commit `d64f319` by `github-actions[bot]` |

To check them, from a ModelGuard checkout:

```bash
git fetch https://github.com/Tejasvaidya10/modelguard.git modelguard-audit
git show FETCH_HEAD:audit.jsonl > modelguard-audit.jsonl
uv run modelguard audit verify --log modelguard-audit.jsonl \
  --expect-tip 0:sha256:c9f2e37d669a79bf9317c73c9fb68005c0f3bd413f1d6ea6de86c424ada7ef2c

git fetch https://github.com/Tejasvaidya10/SentryNet.git modelguard-audit
git show FETCH_HEAD:audit.jsonl > sentrynet-audit.jsonl
uv run modelguard audit verify --log sentrynet-audit.jsonl \
  --expect-tip 0:sha256:1fbe74d4bb8ae7e9e4d96ceadd90253baaa185645282683a524b54902b204b38
```

Each prints `ok: N entries, tip seq S sha256:…` and exits 0, or names the first bad line and
exits 1.

## Provenance

### sentrynet-main-46287268115

- Artifact `modelguard-decision` (id 15320958658), zip digest
  `sha256:b492cf6280dce80a282617d094d5515dd95f8695897a931af1ac4944db742a51`, expires
  2026-12-29.
- `decision.json` sha256 `d74157b4c6617343f1e8d99f0d909d8942a4e3f545a20be7987f120f021df89c`
- `report.json` sha256 `fe50c4d0ff4ea8a74cc0e60778b09b7d141d72e1e5ffdc9cc06f546a8a3e388d`
- Attempt 1 failed before any step ran (the runner timed out downloading the `setup-uv`
  action); the gate never ran. Attempt 2 re-ran the same commit.
- `modelguard_commit` reads `b2c4aaa`, which is the `v0.2` tag object, not a commit. It
  resolves to ModelGuard commit `5472fd5` (the checkout log shows
  `HEAD is now at 5472fd5`). ModelGuard 0.2.1 records the resolved commit instead.
- The run log shows `Successfully registered model 'sentrynet-fraud'`, version 1. The
  `registered <name> v<N>, alias production` line arrived in ModelGuard 0.2.1, after this run.
- SentryNet's training was not yet reproducible at this commit (community ids depended on
  Python's string hashing), so re-running it gives slightly different numbers.

### sentrynet-pr2-46331228098

- Artifact `modelguard-decision` (id 15339000230), zip digest
  `sha256:164e8fa176898b746976a46ee7dbd0be7980497fe692d442da69b29c279665f6`, expires
  2026-12-30.
- `decision.json` sha256 `cc289162efef9674674ecb506c811e39bf31e4336b93f2a28b0374b2ad16c24b`
- `report.json` sha256 `a8a3747708e0665395209055614a4b0dbe9e1f7e3d1d55db79f4aca964ad6b52`
- The first run after training was made reproducible. Every other rule passed (AUC 0.882,
  recall 0.743 at threshold 0.27, parity 0.848). Score PSI had been 0.004 to 0.027 while the
  Louvain community ids varied from run to run. The ids are arbitrary labels, so
  [SentryNet PR #3](https://github.com/Tejasvaidya10/SentryNet/pull/3) stops using them as features.
- This run started before `v0.2` moved to 0.2.1, so `modelguard_commit` again reads the
  `v0.2` tag object `b2c4aaa` (ModelGuard commit `5472fd5`).

### sentrynet-pr3-46334538791

- Artifact `modelguard-decision` (id 15339428822), zip digest
  `sha256:56adf38655b74105e5fca4145bee58e98b2070003e852a51deb54cc9d3fb7050`, expires
  2026-12-30.
- `decision.json` sha256 `8817c382695f041b651b8cc85f1d4a279f2953090d34dd4567c4e0e5ea9864d7`
- `report.json` sha256 `7c7bc68b4106da9d041b22a78e7783147dbccf7918a35bb67ee22f8265dde457`
- Reproducible training without the community-id features. AUC 0.885, recall 0.739 at
  threshold 0.38, flag rate 0.143, parity 0.855, score PSI 0.005. `modelguard_commit` is
  `b494bca` (ModelGuard 0.2.1), the commit that ran.

### sentrynet-main-46335817709

- Artifact `modelguard-decision` (id 15340575713), zip digest
  `sha256:00edd6783b072bd377766a6366ff388c28ed50654fc0f1d8d17444fd4de96b54`, expires
  2026-12-30.
- `decision.json` sha256 `8817c382695f041b651b8cc85f1d4a279f2953090d34dd4567c4e0e5ea9864d7`
  (byte-identical to the SentryNet PR #3 run's)
- `report.json` sha256 `d945ad40d021a7ea9c52ef13633b3beb7fb66eb8ece83ac068255f01e3f76dd9`
- The run log prints `registered sentrynet-fraud v1, alias production` and
  `ModelGuard commit b494bca`.
- Reproducibility: of the 27 report fields, only `latency_ms_p95` differs from the SentryNet PR #3 run
  (AUC 0.8848724704870518 and threshold 0.38 in both).

### sentrynet-pr4-demo-46335870403

- Artifact `modelguard-decision` (id 15340266519), zip digest
  `sha256:67ecf866c9786d025ddfcae1ec321308ea39eec449d337061846fdf854a89c33`, expires
  2026-12-30.
- `decision.json` sha256 `625f1eff4754cd788cac00bad2dfa569c3c77ed9882fbe96dd17198cc820f32a`
- `report.json` sha256 `ad11dfb02c706fea73f2763b1a68df8af6b9b74a9e1cb1f930a2218355baa30c`
- Intentional failure: the model trains without the raw `V*`, `C*`, `D*`, `card1-5` and
  `addr1-2` columns. `card6` stays in the data, so the fairness failure is the weaker model's,
  not a missing column. Recall (0.637) and score PSI (0.021) pass.

### sentrynet-pr5-demo-46335872792

- Artifact `modelguard-decision` (id 15340915406), zip digest
  `sha256:7e9132e2499fe34f68bbd8f081b4e0f43943cfe87f7a3bb9012e4a227bd4ebd0`. It no longer
  exists: re-running the run on 2026-11-30 (attempt 2, below) replaced it, so these copies are
  the only record of attempt 1.
- `decision.json` sha256 `4c196cb22250b3055b0f19b5f929d52a1194f579380e0cb5fcd3bb183db4a9d2`
- `report.json` sha256 `9c3384db444b08b5285c5935a8c8f07c0a1e3f60d1b5e05fdc1453ed84c9d354`
- Intentional failure: `validator` set to the owner. The model is the one on `main`, and its
  metrics match the `main` run's exactly; every other rule passes.

### sentrynet-pr5-demo-46335872792-attempt2

- A full re-run of the same run (same commit `03c6006`), made to check that `@v0.2` picked up
  ModelGuard 0.2.2. The log shows `ModelGuard commit 9b8891e` (0.2.2).
- Artifact `modelguard-decision` (id 15342624377), zip digest
  `sha256:32648bf5e2bc3d8cef6273ddb678c1c6494fb343db9fb9d0617afbaa8c9e22ea`, expires
  2027-02-28 (90 days, up from 30 in 0.2.1).
- `decision.json` sha256 `42df22f7878100606f8f4115319af6ce8ec0efb22055f54239b85bcd87b18050`
- `report.json` sha256 `9f48f54846440c1f9f8d4b904fdafbcfdb87096e7669ec209336a0593cf76f94`
- Same decision as attempt 1 (DENY on `separation_of_duties` only), and the same AUC
  (0.8848724704870518) and threshold (0.38). New in 0.2.2: `excluded_segments` lists the
  small `card6` segments by name, `<missing>` (745 rows) and `debit or credit` (1 row).

### sentrynet-pr6-47387978573

- The first SentryNet run on ModelGuard 0.3.0 (`@v0.3`). ModelGuard split the raw CSVs by time
  before SentryNet's feature code ran: `features fit` on the training rows, then `features
  transform` on the holdout without labels, twice. The log shows `ModelGuard commit f87799d`.
- Artifact `modelguard-decision` (id 15870510163), zip digest
  `sha256:d5d793d5ef973a1b11b34a739bf7f3a2ce32622e1a0c0640a3a115c5c443c8bd`, expires
  2027-03-04.
- `decision.json` sha256 `8db0daafd4cf3bbd88877994b9a7b35c9f7a32a45baadac8f0da3069f90ed43b`
- `report.json` sha256 `c64320e119bb24a68368240528770ea383599580a7a8c4e5116f435b1eebd4b6`
- AUC 0.887, recall 0.767 at threshold 0.32, flag rate 0.162, parity 0.826, score PSI 0.020.
  `evaluation.past_only_check` passed: all 88,581 holdout rows before the cut were unchanged
  when the later 88,581 were added. `evaluation.raw_split`: 413,378 training and 177,162
  holdout events; `train_identity.csv` split 109,911 / 34,322, none dropped.

### sentrynet-main-47396129468

- Artifact `modelguard-decision` (id 15876076682), zip digest
  `sha256:3d2ab6bab65e231f1417f4ea817d0cf94ceeabe8d63376e2e2e58e19467f4a4a`, expires
  2027-03-04.
- `decision.json` sha256 `8db0daafd4cf3bbd88877994b9a7b35c9f7a32a45baadac8f0da3069f90ed43b`
  (byte-identical to the SentryNet PR #6 run's)
- `report.json` sha256 `580bcf1895b7de0f93efec031e157a812f242a4ee1339c830ec9d72a346ea928`
- The run log prints `registered sentrynet-fraud v1, alias production` and
  `ModelGuard commit f87799d`.
- Reproducibility: of the 42 report fields, only `latency_ms_p95` differs from the SentryNet PR #6
  run (AUC 0.8869350741986488 and threshold 0.32 in both).

### sentrynet-pr9-47561397550

- The first SentryNet run on ModelGuard 0.4.0 (`@v0.4`, commit `b7d51a5`). The caller now
  grants `contents: write` for ModelGuard's audit job and joins the `modelguard-${{ github.ref }}`
  concurrency group; nothing else in SentryNet changed. The audit job was skipped, as on every
  PR run.
- Artifact `modelguard-decision` (id 15951305298), zip digest
  `sha256:cf2cd86010172d0697d83e85acc026adc1d59f6af11d86fff9b3bcd15cfa1bef`, expires
  2027-03-05.
- `decision.json` sha256 `850166ca32aaa425b3389e13851225bc07b28d3b0986b18c478aef7d7ca675b6`
- `report.json` sha256 `9d1f7d56a7e44b066a1746610d73c6b607d03c005067f0e67b254243a3114bd0`
- `validation-report.md` sha256 `a1c79b5332f520f61ed60038a63f6009184bf49bf8db9d6904a6f6452505b01f`
- `outcome.json` sha256 `344c7ef7603b61dfa872c6938d9904039c02d42a4824f7900bccd279e79ec6c5`
  (exit 0, no error, `registered: null`, attempt 1)
- The validation report's owner commit is `5a9e87f`, the PR's merge commit, which is what a
  PR run checks out. The PR head is `d5b8532`.
- Reproducibility: `report.json` differs from the SentryNet PR #6 run's (ModelGuard 0.3.0) only
  in `latency_ms_p95`; AUC 0.8869350741986488 and threshold 0.32 in both. `decision.json`
  differs from PR #6's only in `policy_digest`, `modelguard_commit` and `effective_thresholds`,
  which gained 0.4's six floors (`min_approval_rate_parity`, `max_excluded_segment_share`,
  `min_segment_size`, `min_holdout_rows`, `min_holdout_positives`, `min_holdout_fraction`).

### sentrynet-main-47591197599

- Artifact `modelguard-decision` (id 15962517996), zip digest
  `sha256:7895e6eb0bf56a45777b2299536ec3a21b29fb95b2289c585d39e68a3028f67c`, expires
  2027-03-06.
- `decision.json` sha256 `850166ca32aaa425b3389e13851225bc07b28d3b0986b18c478aef7d7ca675b6`
  (byte-identical to the SentryNet PR #9 run's)
- `report.json` sha256 `e1d6148f58e33ca197533314896e380b4a05393c2615f3f2eebc76a9d5a174b6`
- `validation-report.md` sha256 `7e75bc3a9a8771c64a5f4ab9e74dc53305f85b2e524c3aca5c6953a264eb1995`
- `outcome.json` sha256 `4d0bbe377fc6e137bd53a6dc818a334c6dfb147eec3789d284c3cc0c90bd89ee`
  (exit 0, no error, `registered: "1"`, attempt 1)
- The validation report says `registered sentrynet-fraud v1, alias production`, and its
  ModelGuard commit is `b7d51a5`.
- The audit job wrote SentryNet's first audit log entry, `seq 0`: commit `d64f319` on
  `modelguard-audit`, by `github-actions[bot]`, with tip
  `0:sha256:1fbe74d4bb8ae7e9e4d96ceadd90253baaa185645282683a524b54902b204b38` (see
  [Audit log tips](#audit-log-tips)). The entry's `report_sha256` and `decision_sha256` match
  the files here.
- `validation-report.md` says "Audit log tip: not recorded" because the gate job writes it
  before the audit job runs. The tip is in the audit job's log and job summary, and above.
- Reproducibility: `report.json` differs only in `latency_ms_p95` from the SentryNet PR #9 run's,
  and from the ModelGuard 0.3.0 `main` run's (`sentrynet-main-47396129468`).
