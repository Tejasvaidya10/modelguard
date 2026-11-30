package modelguard.release_test

# Phase 2 evaluation checks: holdout floors, the decision threshold and how it
# was chosen, recall and flag rate at that threshold, excluded segments, and
# the two always-defined decision fields (checks_skipped, evaluation_context).
# Like release_test.rego, these run against the real risk config.

golden_context := {
	"label_column": "isFraud",
	"segment_column": "card6",
	"decision_threshold": 0.34,
	"threshold_selection": {
		"method": "min_expected_cost",
		"cost_fp": 5.0,
		"cost_fn": 100.0,
		"selected_on": "last 20% of the training data by TransactionDT",
	},
}

skip(rule, check) := {"rule": rule, "check": check, "reason": "no valid decision threshold"}

no_fairness_tier3 := [
	put("/manifest/model/risk_tier", 3),
	put("/manifest/requirements/fairness_checks", []),
]

# --- decision fields ------------------------------------------------------

test_golden_evaluation_context if decide(golden).evaluation_context == golden_context

test_golden_skips_nothing if decide(golden).checks_skipped == []

# --- a missing threshold is one violation, not four -------------------------

test_missing_threshold_is_one_violation if {
	d := decide(variant([
		rm("/report/evaluation/decision_threshold"),
		put("/report/metrics/recall_at_threshold", 0.1),
		put("/report/metrics/flag_rate", 0.9),
		put("/report/fairness/approval_rate_parity", 0.1),
	]))
	d.allow == false
	rules(d) == {"evaluation"}
	count(d.violations) == 1
	d.checks_skipped == [
		skip("performance", "recall_at_threshold"),
		skip("performance", "flag_rate"),
		skip("fairness", "approval_rate_parity"),
	]
	d.evaluation_context.decision_threshold == null
}

test_threshold_bounds_deny if {
	every v in [0, 1, "0.34"] {
		d := decide(variant([put("/report/evaluation/decision_threshold", v)]))
		rules(d) == {"evaluation"}
		count(d.checks_skipped) == 3
	}
}

test_valid_threshold_missing_recall_is_violation if {
	d := decide(variant([rm("/report/metrics/recall_at_threshold")]))
	rules(d) == {"performance"}
	d.checks_skipped == []
}

test_tier3_without_fairness_skips_only_performance if {
	d := decide(variant(array.concat(no_fairness_tier3, [rm("/report/evaluation/decision_threshold")])))
	d.checks_skipped == [
		skip("performance", "recall_at_threshold"),
		skip("performance", "flag_rate"),
	]
}

# --- recall and flag rate ---------------------------------------------------

test_recall_below_floor_denies if {
	rules(decide(variant([put("/report/metrics/recall_at_threshold", 0.59)]))) == {"performance"}
}

test_manifest_stricter_recall_applies if {
	d := decide(variant([put("/manifest/requirements/min_recall", 0.80)]))
	rules(d) == {"performance"}
	d.effective_thresholds.min_recall == 0.80
}

test_min_recall_looser_than_floor_denies if {
	rules(decide(variant([put("/manifest/requirements/min_recall", 0.50)]))) == {"tier_floor"}
}

test_flag_rate_above_tier1_denies if {
	rules(decide(variant([put("/report/metrics/flag_rate", 0.31)]))) == {"performance"}
}

test_flag_rate_missing_denies if {
	rules(decide(variant([rm("/report/metrics/flag_rate")]))) == {"performance"}
}

test_flag_rate_tier2_limit if {
	tier2 := put("/manifest/model/risk_tier", 2)
	decide(variant([tier2, put("/report/metrics/flag_rate", 0.35)])).allow == true
	rules(decide(variant([tier2, put("/report/metrics/flag_rate", 0.41)]))) == {"performance"}
}

# --- how the threshold was chosen -------------------------------------------

test_selection_missing_denies if {
	rules(decide(variant([rm("/report/evaluation/threshold_selection")]))) == {"evaluation"}
}

test_selection_blank_method_denies if {
	rules(decide(variant([put("/report/evaluation/threshold_selection/method", " ")]))) == {"evaluation"}
}

test_selection_not_object_denies if {
	rules(decide(variant([put("/report/evaluation/threshold_selection", "cost")]))) == {"evaluation"}
}

# --- holdout floors ---------------------------------------------------------

test_holdout_share_at_floor_allowed if {
	d := decide(variant([put("/manifest/evaluation/split/train_fraction", 0.8)]))
	d.allow == true
}

test_holdout_share_below_floor_denies if {
	rules(decide(variant([put("/manifest/evaluation/split/train_fraction", 0.81)]))) == {"evaluation"}
}

test_holdout_rows_below_floor_denies if {
	rules(decide(variant([put("/report/evaluation/holdout_rows", 9999)]))) == {"evaluation"}
}

test_holdout_rows_missing_denies if {
	rules(decide(variant([rm("/report/evaluation/holdout_rows")]))) == {"evaluation"}
}

test_holdout_positives_below_floor_denies if {
	rules(decide(variant([put("/report/evaluation/holdout_positives", 999)]))) == {"evaluation"}
}

test_holdout_positives_missing_denies if {
	rules(decide(variant([rm("/report/evaluation/holdout_positives")]))) == {"evaluation"}
}

# The declared split can look fine while the realized one isn't: rows tied at
# the cutoff go to train. 100000 / (100000 + 500000) = 0.1667 < 0.20.
test_realized_holdout_share_below_floor_denies if {
	d := decide(variant([
		put("/report/evaluation/holdout_rows", 100000),
		put("/report/evaluation/train_rows", 500000),
	]))
	rules(d) == {"evaluation"}
	some v in d.violations
	startswith(v.msg, "Realized holdout share")
}

# 100000 / (100000 + 400000) = 0.2 exactly passes.
test_realized_holdout_share_at_floor_allows if {
	d := decide(variant([
		put("/report/evaluation/holdout_rows", 100000),
		put("/report/evaluation/train_rows", 400000),
	]))
	d.allow == true
}

test_train_rows_missing_denies if {
	rules(decide(variant([rm("/report/evaluation/train_rows")]))) == {"evaluation"}
}

# --- segments too small to count --------------------------------------------

test_excluded_share_above_limit_denies if {
	rules(decide(variant([put("/report/evaluation/excluded_segment_share", 0.06)]))) == {"fairness"}
}

# The cap denies more than 5%; exactly 5% passes.
test_excluded_share_at_limit_allows if {
	decide(variant([put("/report/evaluation/excluded_segment_share", 0.05)])).allow == true
}

test_excluded_share_missing_denies if {
	rules(decide(variant([rm("/report/evaluation/excluded_segment_share")]))) == {"fairness"}
}

test_excluded_share_ignored_without_fairness if {
	d := decide(variant(array.concat(no_fairness_tier3, [rm("/report/evaluation/excluded_segment_share")])))
	d.allow == true
}

test_excluded_share_checked_without_threshold if {
	d := decide(variant([
		rm("/report/evaluation/decision_threshold"),
		put("/report/evaluation/excluded_segment_share", 0.06),
	]))
	rules(d) == {"evaluation", "fairness"}
}
