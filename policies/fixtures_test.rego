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
			"training_dataset": "kaggle://competitions/ieee-fraud-detection",
			"dataset_hash": golden_hash,
			"contains_pii": false,
			"event_table": {"file": "train_transaction.csv", "key": "TransactionID"},
			"joined_tables": [{"file": "train_identity.csv", "key": "TransactionID"}],
		},
		"requirements": {
			"min_auc": 0.85,
			"max_psi": 0.10,
			"max_latency_ms_p95": 150,
			"min_recall": 0.60,
			"fairness_checks": ["approval_rate_parity"],
		},
		"monitoring": {
			"drift_metric": "psi",
			"alert_threshold": 0.25,
			"rollback_on_alert": true,
		},
		"training": {
			"fetch": "uv run sentrynet-fetch",
			"features": {
				"fit": "uv run sentrynet-features fit",
				"transform": "uv run sentrynet-features transform",
			},
			"train": "uv run sentrynet-train",
		},
		"evaluation": {
			"label_column": "isFraud",
			"split": {"method": "temporal", "time_column": "TransactionDT", "train_fraction": 0.7},
			"fairness_segment_column": "card6",
		},
	},
	"report": {
		"model": {"name": "sentrynet-fraud", "version": "1.4.0"},
		"metrics": {"auc": 0.91, "latency_ms_p95": 120, "recall_at_threshold": 0.76, "flag_rate": 0.17},
		"drift": {"psi": 0.07},
		"data": {"dataset_hash": golden_hash},
		"fairness": {"approval_rate_parity": 0.93},
		"evaluation": {
			"decision_threshold": 0.34,
			"threshold_selection": {
				"method": "min_expected_cost",
				"cost_fp": 5.0,
				"cost_fn": 100.0,
				"selected_on": "last 20% of the training data by TransactionDT",
			},
			"holdout_rows": 177162,
			"holdout_positives": 6125,
			"train_rows": 413378,
			"label_column": "isFraud",
			"segment_column": "card6",
			"min_segment_size": 1000,
			"excluded_segment_share": 0.0042,
			"raw_split": {
				"event_table": "train_transaction.csv",
				"cutoff": 10437998.1,
				"train_events": 413378,
				"holdout_events": 177162,
				"joined_tables": [{"file": "train_identity.csv", "train_rows": 109911, "holdout_rows": 34322, "dropped_rows": 0}],
			},
			"past_only_check": {
				"cut_fraction": 0.5,
				"cut_time": 13151860.0,
				"rows_before_cut": 88581,
				"rows_after_cut": 88581,
				"passed": true,
				"changed_rows": 0,
				"changed_columns": [],
			},
		},
	},
}

# Rule IDs that produced at least one violation.
rules(d) := {v.rule | some v in d.violations}

# Shorthand JSON-patch ops.
put(path, value) := {"op": "replace", "path": path, "value": value}

add(path, value) := {"op": "add", "path": path, "value": value}

rm(path) := {"op": "remove", "path": path}

variant(ops) := json.patch(golden, ops)
