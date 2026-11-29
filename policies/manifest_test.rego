package modelguard.release_test

# Manifest-side defense in depth. The CLI's pydantic schema makes these inputs
# unreachable today, but the policy is the single source of truth and will be
# called directly (Phase 2 CI, Phase 4 OPA server), so a missing or wrong-typed
# manifest field must deny, never switch checks off.

bad_report := [
	put("/report/metrics/auc", 0.10),
	put("/report/drift/psi", 0.99),
]

# The final reviewer's exact probe: allow was true.
test_reviewer_probe_missing_latency_limit_denies if {
	d := decide(variant([
		put("/report/metrics/auc", 0.10),
		put("/report/metrics/latency_ms_p95", 99999),
		put("/report/drift/psi", 0.99),
		rm("/manifest/requirements/max_latency_ms_p95"),
	]))
	d.allow == false
	{"performance", "drift"} - rules(d) == set()
}

test_manifest_min_auc_missing_denies if {
	d := decide(variant(array.concat(bad_report, [rm("/manifest/requirements/min_auc")])))
	{"tier_floor", "performance", "drift"} - rules(d) == set()
	d.effective_thresholds.min_auc == 0.85 # report still judged against the floor
}

test_manifest_min_auc_wrong_type_denies if {
	"tier_floor" in rules(decide(variant([put("/manifest/requirements/min_auc", "0.85")])))
}

test_manifest_max_psi_missing_denies if {
	d := decide(variant(array.concat(bad_report, [rm("/manifest/requirements/max_psi")])))
	{"tier_floor", "performance", "drift"} - rules(d) == set()
}

test_manifest_max_psi_null_denies if {
	d := decide(variant(array.concat(bad_report, [put("/manifest/requirements/max_psi", null)])))
	{"tier_floor", "drift"} - rules(d) == set()
}

test_manifest_latency_missing_denies if {
	"performance" in rules(decide(variant([rm("/manifest/requirements/max_latency_ms_p95")])))
}

test_manifest_latency_wrong_type_denies if {
	"performance" in rules(decide(variant([put("/manifest/requirements/max_latency_ms_p95", "150")])))
}

test_requirements_section_missing_denies if {
	d := decide(variant(array.concat(bad_report, [rm("/manifest/requirements")])))
	d.allow == false
	{"tier_floor", "performance", "drift"} - rules(d) == set()
}

test_owner_missing_denies if {
	"separation_of_duties" in rules(decide(variant([rm("/manifest/model/owner")])))
}

test_owner_wrong_type_denies if {
	"separation_of_duties" in rules(decide(variant([put("/manifest/model/owner", 5)])))
}

test_version_missing_on_both_sides_denies if {
	d := decide(variant([rm("/manifest/model/version"), rm("/report/model/version")]))
	"data_integrity" in rules(d)
}

test_name_missing_on_both_sides_denies if {
	d := decide(variant([rm("/manifest/model/name"), rm("/report/model/name")]))
	"data_integrity" in rules(d)
}

test_fairness_checks_not_a_list_denies if {
	d := decide(variant([
		put("/manifest/model/risk_tier", 2),
		put("/manifest/requirements/fairness_checks", "approval_rate_parity"),
		put("/report/fairness/approval_rate_parity", 0.10),
	]))
	"fairness" in rules(d)
}

test_manifest_min_recall_missing_denies if {
	d := decide(variant([rm("/manifest/requirements/min_recall")]))
	"tier_floor" in rules(d)
	d.effective_thresholds.min_recall == 0.60 # report still judged against the floor
}

test_manifest_train_fraction_missing_denies if {
	"evaluation" in rules(decide(variant([rm("/manifest/evaluation/split/train_fraction")])))
}

test_manifest_evaluation_section_missing_denies if {
	d := decide(variant([rm("/manifest/evaluation")]))
	"evaluation" in rules(d)
	d.evaluation_context.label_column == null
}

test_fractional_tier_denies if {
	"tier_config" in rules(decide(variant([put("/manifest/model/risk_tier", 3.7)])))
}
