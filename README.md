# ModelGuard audit log

This branch holds `audit.jsonl`, the hash-chained log of every release decision
ModelGuard made on this repository's default branch: allow, deny and error, one
line per gate run attempt. Only ModelGuard's `audit` job writes to it, with the
workflow's `GITHUB_TOKEN`, and never with a force push.

The chain starts at `seq 0` with the ModelGuard 0.4 rollout. Decisions made
before that are kept as evidence in ModelGuard's `docs/evidence/`, not here.

This is ModelGuard's own repository, so the entries here are toy entries from
ModelGuard's selftest (the toy model in `tests/fixtures/toy-model`), not real
release decisions.

## Checking it

```
modelguard audit verify --log audit.jsonl
modelguard audit verify --log audit.jsonl --expect-tip SEQ:sha256:HEX
```

`verify` exits 0 for an intact chain, or 1 naming the first bad line. Every
push to this branch runs it (`.github/workflows/audit-verify.yml`), and every
release run verifies the whole chain before appending.

## The ruleset on this branch

Protect `modelguard-audit` with a ruleset that has only two rules:
"Restrict deletions" and "Block force pushes". Don't add others:
"Require signed commits", "Require a pull request before merging",
"Restrict updates" or required status checks would block the audit job's own
pushes (unsigned, direct pushes by `github-actions[bot]`), and decisions would
stop being logged.

## What the chain proves, and what it doesn't

It proves the log is internally consistent: no entry was edited, inserted,
removed or reordered without every later hash being recomputed.

It doesn't prove more than that:

- Anyone with write access to this repository can rewrite the branch, recompute
  every hash from the edit onward and force-push. The result verifies. A
  ruleset on this branch helps, but repo admins can bypass or remove it.
- Cutting off the newest entries leaves a valid, shorter chain.
- An entry shows the hashes of the files the gate job produced. It can't show
  the gate was run honestly.

The anchor: each release run writes the new tip (seq and hash) to its job
summary, and evidenced runs record it in ModelGuard's `docs/evidence/` index.
`--expect-tip` with a recorded tip fails if the chain up to it was rewritten or
cut off. It can't help against someone who can also change those records, or
for a tip that was never recorded. Job summaries expire with the run logs (90
days by default).
