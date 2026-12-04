package modelguard.release_test

# tier_config validation, skip semantics, and rules_evaluated sync. Broken
# configs are derived from the REAL data.json (json.remove / json.patch), built
# before the `with`, so these tests break if the real file's shape drifts.

import data.modelguard.release

decide_with(cfg, inp) := d if {
	d := release.decision with input as inp with data.modelguard.config as cfg
}

real_cfg := data.modelguard.config

without(paths) := json.remove(real_cfg, paths)

retype(path, value) := json.patch(real_cfg, [{"op": "replace", "path": path, "value": value}])

skipped(d) := {r | some r in d.rules_skipped}

dependent := {"tier_floor", "performance", "drift", "separation_of_duties", "documentation", "fairness", "evaluation"}

config_denied(d) if {
	"tier_config" in rules(d)
	d.allow == false
	is_object(d.effective_thresholds)
	is_array(d.rules_skipped)
}

# --- missing tier / missing config -----------------------------------------

test_unknown_tier_denies if {
	d := decide(variant([put("/manifest/model/risk_tier", 9)]))
	config_denied(d)

	# No tier-floor-derived thresholds. The owner's latency SLO remains, and so
	# do the config-wide floors, which the fairness and evaluation rules still apply.
	object.keys(d.effective_thresholds) == {
		"max_latency_ms_p95", "min_approval_rate_parity",
		"min_holdout_fraction", "min_holdout_rows", "min_holdout_positives",
		"min_segment_size", "max_excluded_segment_share",
	}
}

# A floor missing from the config is left out, and the map is still defined.
test_effective_thresholds_omit_a_missing_evaluation_floor if {
	d := decide_with(without(["evaluation_floors/min_holdout_rows"]), golden)
	is_object(d.effective_thresholds)
	not "min_holdout_rows" in object.keys(d.effective_thresholds)
	d.effective_thresholds.min_holdout_positives == 1000
}

test_config_not_loaded_denies if {
	config_denied(decide_with({}, golden))
}

# --- each required tier key: missing ---------------------------------------

test_missing_min_auc_denies if config_denied(decide_with(without(["tiers/1/min_auc"]), golden))

test_missing_max_psi_denies if config_denied(decide_with(without(["tiers/1/max_psi"]), golden))

test_missing_required_docs_denies if config_denied(decide_with(without(["tiers/1/required_docs"]), golden))

test_missing_requires_validator_denies if config_denied(decide_with(without(["tiers/1/requires_validator"]), golden))

test_missing_required_fairness_checks_denies if config_denied(decide_with(without(["tiers/1/required_fairness_checks"]), golden))

# --- each required tier key: wrong type ------------------------------------

test_wrong_type_min_auc_denies if config_denied(decide_with(retype("/tiers/1/min_auc", "0.85"), golden))

test_wrong_type_max_psi_denies if config_denied(decide_with(retype("/tiers/1/max_psi", "0.10"), golden))

test_wrong_type_required_docs_denies if config_denied(decide_with(retype("/tiers/1/required_docs", "intended_use"), golden))

test_wrong_type_requires_validator_denies if config_denied(decide_with(retype("/tiers/1/requires_validator", "yes"), golden))

test_wrong_type_required_fairness_checks_denies if {
	config_denied(decide_with(retype("/tiers/1/required_fairness_checks", "approval_rate_parity"), golden))
}

# --- Phase 2 tier keys and evaluation floors -------------------------------

test_missing_min_recall_denies if config_denied(decide_with(without(["tiers/1/min_recall"]), golden))

test_wrong_type_min_recall_denies if config_denied(decide_with(retype("/tiers/1/min_recall", "0.60"), golden))

test_missing_max_flag_rate_denies if config_denied(decide_with(without(["tiers/1/max_flag_rate"]), golden))

test_wrong_type_max_flag_rate_denies if config_denied(decide_with(retype("/tiers/1/max_flag_rate", "0.30"), golden))

floor_keys := ["min_holdout_fraction", "min_holdout_rows", "min_holdout_positives", "min_segment_size", "max_excluded_segment_share"]

test_missing_evaluation_floor_denies if {
	every key in floor_keys {
		config_denied(decide_with(without([sprintf("evaluation_floors/%s", [key])]), golden))
	}
}

test_wrong_type_evaluation_floor_denies if {
	every key in floor_keys {
		config_denied(decide_with(retype(sprintf("/evaluation_floors/%s", [key]), "1"), golden))
	}
}

test_missing_evaluation_floors_object_denies if {
	config_denied(decide_with(without(["evaluation_floors"]), golden))
}

# --- fairness floors -------------------------------------------------------

test_missing_floor_required_check_denies if {
	config_denied(decide_with(without(["fairness_floors/approval_rate_parity"]), golden))
}

# Tier 2 doesn't require the check; the owner declares it, so it still needs a floor.
test_missing_floor_declared_check_denies if {
	inp := variant([put("/manifest/model/risk_tier", 2)])
	config_denied(decide_with(without(["fairness_floors/approval_rate_parity"]), inp))
}

test_missing_fairness_floors_object_denies if {
	config_denied(decide_with(without(["fairness_floors"]), golden))
}

# --- skip semantics --------------------------------------------------------

broken := without(["tiers/1/max_psi"])

test_broken_config_skips_dependents if {
	d := decide_with(broken, golden)
	rules(d) == {"tier_config"}
	skipped(d) == dependent
}

test_broken_config_keeps_sod_violation if {
	d := decide_with(broken, variant([put("/manifest/model/validator", "tejas.vaidya")]))
	"separation_of_duties" in rules(d)
	not "separation_of_duties" in skipped(d)
}

test_broken_config_keeps_latency_violation if {
	d := decide_with(broken, variant([put("/report/metrics/latency_ms_p95", 180)]))
	"performance" in rules(d)
	not "performance" in skipped(d)
}

test_valid_config_skips_nothing if {
	d := decide(variant([put("/manifest/model/validator", "tejas.vaidya")]))
	d.rules_skipped == []
}

test_no_rule_violated_and_skipped if {
	cases := [
		[broken, golden],
		[broken, variant([put("/manifest/model/validator", "tejas.vaidya")])],
		[broken, variant([put("/report/metrics/latency_ms_p95", 180)])],
		[real_cfg, variant([put("/manifest/model/risk_tier", 9)])],
		[{}, golden],
	]
	every c in cases {
		d := decide_with(c[0], c[1])
		rules(d) & skipped(d) == set()
	}
}

# --- rules_evaluated stays in sync with the rules that can actually fire ---

# No single input can trigger every rule (with no tier config there is no
# floor for tier_floor to compare against), so take the union of two fixtures.
fixture_a := variant([
	put("/manifest/model/risk_tier", 9),
	put("/manifest/model/validator", "tejas.vaidya"),
	put("/report/data/dataset_hash", other_hash),
])

fixture_b := variant([
	put("/manifest/requirements/min_auc", 0.80),
	put("/report/metrics/auc", 0.5),
	put("/report/drift/psi", 0.5),
	rm("/manifest/model/validator"),
	rm("/manifest/model/out_of_scope"),
	put("/report/data/dataset_hash", other_hash),
	put("/report/fairness/approval_rate_parity", 0.1),
	put("/report/evaluation/holdout_rows", 5),
])

test_rules_evaluated_in_sync if {
	da := decide(fixture_a)
	db := decide(fixture_b)
	rules(da) | rules(db) == {r | some r in da.rules_evaluated}
}

# A config that isn't an object at all (e.g. a bad merge) must not fail open.
test_non_object_config_denies if {
	config_denied(decide_with(["not", "an", "object"], golden))
}

# Final review I3: the spec requires tier_config to deny a min_segment_size
# that isn't a positive integer (the evaluator ignores it, so parity would go
# missing and blame the model instead of the config).
test_non_integer_min_segment_size_denies if {
	every size in [0, -5, 1000.5] {
		config_denied(decide_with(retype("/evaluation_floors/min_segment_size", size), golden))
	}
}
