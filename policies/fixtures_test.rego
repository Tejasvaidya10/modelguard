package modelguard.release_test

# Golden input: mirrors examples/sentrynet/model.yaml + report.json exactly
# (tests/test_consistency.py keeps them in sync).

golden_hash := "sha256:4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d4e7d"

other_hash := "sha256:0000000000000000000000000000000000000000000000000000000000000000"

golden := {
	"manifest": {
		"model": {
			"name": "sentrynet-fraud",
			"version": "1.4.0",
			"owner": "tejas.vaidya",
			"validator": "independent-reviewer",
			"intended_use": "Real-time card transaction fraud scoring",
			"out_of_scope": "Credit decisioning, AML case prioritization",
			"risk_tier": 1,
		},
		"data": {
			"training_dataset": "s3://datasets/ieee-cis/v3",
			"dataset_hash": golden_hash,
			"contains_pii": false,
		},
		"requirements": {
			"min_auc": 0.85,
			"max_psi": 0.10,
			"max_latency_ms_p95": 150,
			"fairness_checks": ["approval_rate_parity"],
		},
		"monitoring": {
			"drift_metric": "psi",
			"alert_threshold": 0.25,
			"rollback_on_alert": true,
		},
	},
	"report": {
		"model": {"name": "sentrynet-fraud", "version": "1.4.0"},
		"metrics": {"auc": 0.91, "latency_ms_p95": 120},
		"drift": {"psi": 0.07},
		"data": {"dataset_hash": golden_hash},
		"fairness": {"approval_rate_parity": 0.93},
	},
}

# Rule IDs that produced at least one violation.
rules(d) := {v.rule | some v in d.violations}

# Shorthand JSON-patch ops.
put(path, value) := {"op": "replace", "path": path, "value": value}

add(path, value) := {"op": "add", "path": path, "value": value}

rm(path) := {"op": "remove", "path": path}

variant(ops) := json.patch(golden, ops)
