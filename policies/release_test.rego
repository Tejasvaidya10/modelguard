package modelguard.release_test

# Rule tests. None of these mock data.modelguard.config: they run against the
# real policies/modelguard/config/data.json, so a wrong data path or tier-key
# type bug fails here instead of hiding behind a mock.

import data.modelguard.release

decide(inp) := d if {
	d := release.decision with input as inp
}

all_rules := [
	"tier_config", "tier_floor", "performance", "drift",
	"separation_of_duties", "documentation", "data_integrity", "fairness",
	"evaluation",
]

# --- golden ---------------------------------------------------------------

test_golden_allows if {
	d := decide(golden)
	d.allow == true
	rules(d) == set()
	d.rules_skipped == []
}

test_golden_effective_thresholds if {
	d := decide(golden)
	d.effective_thresholds == {
		"min_auc": 0.85, "max_psi": 0.10, "min_recall": 0.60,
		"max_flag_rate": 0.3, "max_latency_ms_p95": 150, "min_approval_rate_parity": 0.8,
		"min_holdout_fraction": 0.2, "min_holdout_rows": 10000, "min_holdout_positives": 1000,
		"min_segment_size": 1000, "max_excluded_segment_share": 0.05,
	}
}

# A fairness floor is listed only for the checks that run.
test_effective_thresholds_no_fairness_floor_when_no_check_runs if {
	d := decide(variant([
		put("/manifest/model/risk_tier", 3),
		put("/manifest/requirements/fairness_checks", []),
	]))
	not "min_approval_rate_parity" in object.keys(d.effective_thresholds)
	d.effective_thresholds.min_holdout_rows == 10000
}

test_rules_evaluated_order if {
	decide(golden).rules_evaluated == all_rules
}

# --- tier_floor -----------------------------------------------------------

test_manifest_stricter_than_floor_allowed if {
	d := decide(variant([put("/manifest/requirements/min_auc", 0.90)]))
	d.allow == true
	d.effective_thresholds.min_auc == 0.90
}

test_min_auc_looser_than_floor_denies if {
	d := decide(variant([put("/manifest/requirements/min_auc", 0.80)]))
	rules(d) == {"tier_floor"}
	some v in d.violations
	contains(v.msg, "0.8")
	contains(v.msg, "0.85")
}

test_max_psi_looser_than_floor_denies if {
	d := decide(variant([put("/manifest/requirements/max_psi", 0.20)]))
	rules(d) == {"tier_floor"}
}

test_effective_threshold_uses_floor if {
	d := decide(variant([
		put("/manifest/requirements/min_auc", 0.80),
		put("/report/metrics/auc", 0.82),
	]))
	rules(d) == {"tier_floor", "performance"}
}

# --- performance ----------------------------------------------------------

test_auc_below_denies if {
	rules(decide(variant([put("/report/metrics/auc", 0.84)]))) == {"performance"}
}

test_auc_missing_denies if {
	rules(decide(variant([rm("/report/metrics/auc")]))) == {"performance"}
}

test_auc_wrong_type_denies if {
	rules(decide(variant([put("/report/metrics/auc", "0.91")]))) == {"performance"}
}

test_latency_over_denies if {
	rules(decide(variant([put("/report/metrics/latency_ms_p95", 180)]))) == {"performance"}
}

test_latency_missing_denies if {
	rules(decide(variant([rm("/report/metrics/latency_ms_p95")]))) == {"performance"}
}

# --- drift ----------------------------------------------------------------

test_psi_over_denies if {
	rules(decide(variant([put("/report/drift/psi", 0.11)]))) == {"drift"}
}

test_psi_missing_denies if {
	rules(decide(variant([rm("/report/drift/psi")]))) == {"drift"}
}

# --- separation_of_duties -------------------------------------------------

test_owner_equals_validator_denies if {
	rules(decide(variant([put("/manifest/model/validator", "Tejas.Vaidya ")]))) == {"separation_of_duties"}
}

test_validator_missing_tier1_denies if {
	rules(decide(variant([rm("/manifest/model/validator")]))) == {"separation_of_duties"}
}

test_tier3_without_validator_allowed if {
	d := decide(variant([
		put("/manifest/model/risk_tier", 3),
		rm("/manifest/model/validator"),
		rm("/manifest/model/out_of_scope"),
	]))
	d.allow == true
}

test_tier3_owner_equals_validator_denies if {
	d := decide(variant([
		put("/manifest/model/risk_tier", 3),
		put("/manifest/model/validator", "tejas.vaidya"),
	]))
	rules(d) == {"separation_of_duties"}
}

# --- documentation --------------------------------------------------------

test_out_of_scope_missing_tier1_denies if {
	rules(decide(variant([rm("/manifest/model/out_of_scope")]))) == {"documentation"}
}

test_out_of_scope_blank_tier1_denies if {
	rules(decide(variant([put("/manifest/model/out_of_scope", "   ")]))) == {"documentation"}
}

test_out_of_scope_missing_tier2_allowed if {
	d := decide(variant([
		put("/manifest/model/risk_tier", 2),
		rm("/manifest/model/out_of_scope"),
	]))
	d.allow == true
}

# --- data_integrity -------------------------------------------------------

test_hash_mismatch_denies if {
	rules(decide(variant([put("/report/data/dataset_hash", other_hash)]))) == {"data_integrity"}
}

test_hash_missing_denies if {
	rules(decide(variant([rm("/report/data/dataset_hash")]))) == {"data_integrity"}
}

test_report_model_mismatch_denies if {
	rules(decide(variant([put("/report/model/version", "1.3.0")]))) == {"data_integrity"}
}

test_report_model_missing_denies if {
	rules(decide(variant([rm("/report/model")]))) == {"data_integrity"}
}

# --- fairness -------------------------------------------------------------

test_tier_required_fairness_cannot_be_skipped if {
	d := decide(variant([
		put("/manifest/requirements/fairness_checks", []),
		rm("/report/fairness"),
	]))
	rules(d) == {"fairness"}
}

test_declared_fairness_missing_tier2_denies if {
	d := decide(variant([
		put("/manifest/model/risk_tier", 2),
		rm("/report/fairness"),
	]))
	rules(d) == {"fairness"}
}

test_fairness_below_floor_denies if {
	d := decide(variant([put("/report/fairness/approval_rate_parity", 0.79)]))
	rules(d) == {"fairness"}
	some v in d.violations
	contains(v.msg, "0.79")
	contains(v.msg, "0.8")
}

# --- whole-report edge case ---------------------------------------------

test_empty_report_denies if {
	d := decide(variant([put("/report", {})]))
	d.allow == false
	{"performance", "drift", "data_integrity", "fairness"} - rules(d) == set()
}
