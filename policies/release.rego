# ModelGuard release policy: decides whether a model may be promoted.
#
# All allow/deny logic lives here. Python only checks that the inputs are
# well-formed. Risk-owned thresholds come from data.modelguard.config
# (policies/modelguard/config/data.json); a manifest may be stricter than its
# tier floor, never looser.
#
# Fail-closed rules of thumb used throughout:
#   - every required value has an explicit "missing -> violation" rule, and it
#     reads the value via object.get(input, path, null). On OPA 1.23,
#     `not is_number(input.a.b)` is *undefined* (not true) when input.a.b is
#     missing, so a bare guard silently never fires. `not number_at(path)` does;
#   - comparisons are guarded with is_number on both sides, because Rego orders
#     mixed types instead of failing (a string is "greater" than any number);
#   - every field of `decision` is always defined (defaults), because an object
#     with one undefined value is itself undefined.
package modelguard.release

# Always defined: if the config file never loaded (wrong path) or isn't an
# object, cfg is {} and tier_config denies. Without the default, cfg would be
# undefined, every config check would be undefined too, and the model would
# be allowed.
default cfg := {}

cfg := c if {
	c := data.modelguard.config
	is_object(c)
}

manifest := input.manifest

report := input.report

# JSON object keys are strings; never look a tier up by the raw integer.
default tier_key := null

# Integers only: format_int truncates, so 3.7 would otherwise become tier 3.
tier_key := format_int(tier_number, 10) if {
	tier_number := value_at(["manifest", "model", "risk_tier"])
	is_number(tier_number)
	floor(tier_number) == tier_number
}

tier := cfg.tiers[tier_key]

# Config values read with a null default, so a missing key is a defined null
# that the type checks below can see (see the object.get note at the top).
# Reads only data.modelguard.config: referencing data.modelguard as a whole
# would pull in this package itself (and its tests) and recurse.
config_value(path) := object.get(cfg, path, null)

tier_value(key) := config_value(["tiers", tier_key, key])

rules_evaluated := [
	"tier_config", "tier_floor", "performance", "drift",
	"separation_of_duties", "documentation", "data_integrity", "fairness",
	"evaluation",
]

# Rules that need the risk config. When the config is broken, any of these
# that found no violation is reported as skipped: it was never really checked.
dependent_rules := ["tier_floor", "performance", "drift", "separation_of_duties", "documentation", "fairness", "evaluation"]

violated := {v.rule | some v in violations}

tier_config_ok if count(config_errors) == 0

rules_skipped := [r |
	some r in dependent_rules
	not tier_config_ok
	not r in violated
]

default allow := false

allow if count(violations) == 0

decision := {
	"allow": allow,
	"violations": [v | some v in violations],
	"rules_evaluated": rules_evaluated,
	"rules_skipped": rules_skipped,
	"checks_skipped": checks_skipped,
	"evaluation_context": evaluation_context,
	"effective_thresholds": effective_thresholds,
}

# --- helpers ----------------------------------------------------------------

non_blank(x) if {
	is_string(x)
	trim_space(x) != ""
}

same_person(a, b) if lower(trim_space(a)) == lower(trim_space(b))

# Look up a value by path from the whole input, with null for "missing". Every
# presence check and every report-vs-manifest equality goes through this, so a
# missing value is a defined null (a violation), never an undefined no-op.
value_at(path) := object.get(input, path, null)

number_at(path) if is_number(value_at(path))

text_at(path) if non_blank(value_at(path))

# The stricter of the manifest's value and the tier floor, computed per key so
# one missing manifest value can't switch the other checks off. If the manifest
# value is missing, the report is still judged against the floor; the missing
# value is its own violation (tier_floor / performance below).
effective_threshold["min_auc"] := max([declared, minimum]) if {
	declared := value_at(["manifest", "requirements", "min_auc"])
	minimum := tier_value("min_auc")
	is_number(declared)
	is_number(minimum)
}

effective_threshold["min_auc"] := minimum if {
	not number_at(["manifest", "requirements", "min_auc"])
	minimum := tier_value("min_auc")
	is_number(minimum)
}

effective_threshold["max_psi"] := min([declared, maximum]) if {
	declared := value_at(["manifest", "requirements", "max_psi"])
	maximum := tier_value("max_psi")
	is_number(declared)
	is_number(maximum)
}

effective_threshold["max_psi"] := maximum if {
	not number_at(["manifest", "requirements", "max_psi"])
	maximum := tier_value("max_psi")
	is_number(maximum)
}

effective_threshold["min_recall"] := max([declared, minimum]) if {
	declared := value_at(["manifest", "requirements", "min_recall"])
	minimum := tier_value("min_recall")
	is_number(declared)
	is_number(minimum)
}

effective_threshold["min_recall"] := minimum if {
	not number_at(["manifest", "requirements", "min_recall"])
	minimum := tier_value("min_recall")
	is_number(minimum)
}

# Risk-only: there is no manifest field for the flag rate.
effective_threshold["max_flag_rate"] := limit if {
	limit := tier_value("max_flag_rate")
	is_number(limit)
}

effective_threshold["max_latency_ms_p95"] := limit if {
	limit := value_at(["manifest", "requirements", "max_latency_ms_p95"])
	is_number(limit)
}

# One floor per fairness check that runs, and every evaluation floor. These
# come from the config, not the tier, so they are listed even when the tier
# config is broken: the fairness and evaluation rules still apply them.
effective_threshold[key] := floor if {
	some check in fairness_checks_to_run
	floor := config_value(["fairness_floors", check])
	is_number(floor)
	key := concat("", ["min_", check])
}

effective_threshold[key] := floor if {
	some key in evaluation_floor_keys
	floor := floor_value(key)
	is_number(floor)
}

# A comprehension is always defined, even when no threshold could be derived.
effective_thresholds := {k: v | some k, v in effective_threshold}

# Tier-required checks plus any the owner adds. The owner can only add.
fairness_checks_to_run := {c | some c in tier.required_fairness_checks} | {c | some c in manifest.requirements.fairness_checks}

# --- tier_config: the risk config must be able to support a decision -------

config_errors contains msg if {
	not is_object(config_value(["tiers", tier_key]))
	msg := sprintf("No risk config for tier %v", [value_at(["manifest", "model", "risk_tier"])])
}

config_errors contains msg if {
	is_object(config_value(["tiers", tier_key]))
	some key in ["min_auc", "max_psi", "min_recall", "max_flag_rate"]
	not is_number(tier_value(key))
	msg := sprintf("Tier %v config missing numeric %v", [tier_key, key])
}

config_errors contains msg if {
	is_object(config_value(["tiers", tier_key]))
	some key in ["required_docs", "required_fairness_checks"]
	not is_array(tier_value(key))
	msg := sprintf("Tier %v config missing list %v", [tier_key, key])
}

config_errors contains msg if {
	is_object(config_value(["tiers", tier_key]))
	not is_boolean(tier_value("requires_validator"))
	msg := sprintf("Tier %v config missing boolean requires_validator", [tier_key])
}

config_errors contains msg if {
	some check in fairness_checks_to_run
	not is_number(config_value(["fairness_floors", check]))
	msg := sprintf("No fairness floor configured for %v", [check])
}

# Risk-owned, the same at every tier, so always required.
config_errors contains msg if {
	some key in evaluation_floor_keys
	not is_number(floor_value(key))
	msg := sprintf("Risk config missing numeric evaluation_floors.%v", [key])
}

# The evaluator ignores a segment size that isn't a positive integer, which
# would leave parity missing and blame the model instead of the config.
config_errors contains msg if {
	size := floor_value("min_segment_size")
	is_number(size)
	not positive_integer(size)
	msg := sprintf("Risk config evaluation_floors.min_segment_size must be a positive integer, got %v", [size])
}

positive_integer(x) if {
	x >= 1
	floor(x) == x
}

violations contains {"rule": "tier_config", "msg": msg} if {
	some msg in config_errors
}

# --- tier_floor: the manifest may not be looser than its tier ---------------

violations contains {"rule": "tier_floor", "msg": msg} if {
	some key in ["min_auc", "max_psi", "min_recall"]
	not number_at(["manifest", "requirements", key])
	msg := sprintf("Manifest requirements.%v missing or not a number", [key])
}

violations contains {"rule": "tier_floor", "msg": msg} if {
	declared := manifest.requirements.min_auc
	floor := tier.min_auc
	is_number(declared)
	is_number(floor)
	declared < floor
	msg := sprintf("Manifest min_auc %v is looser than tier %v floor %v", [declared, manifest.model.risk_tier, floor])
}

violations contains {"rule": "tier_floor", "msg": msg} if {
	declared := manifest.requirements.max_psi
	floor := tier.max_psi
	is_number(declared)
	is_number(floor)
	declared > floor
	msg := sprintf("Manifest max_psi %v is looser than tier %v floor %v", [declared, manifest.model.risk_tier, floor])
}

violations contains {"rule": "tier_floor", "msg": msg} if {
	declared := manifest.requirements.min_recall
	floor := tier.min_recall
	is_number(declared)
	is_number(floor)
	declared < floor
	msg := sprintf("Manifest min_recall %v is looser than tier %v floor %v", [declared, manifest.model.risk_tier, floor])
}

# --- performance ------------------------------------------------------------

violations contains {"rule": "performance", "msg": "Manifest requirements.max_latency_ms_p95 missing or not a number"} if {
	not number_at(["manifest", "requirements", "max_latency_ms_p95"])
}

violations contains {"rule": "performance", "msg": "AUC missing from report (metrics.auc)"} if {
	not number_at(["report", "metrics", "auc"])
}

violations contains {"rule": "performance", "msg": msg} if {
	auc := report.metrics.auc
	required := effective_thresholds.min_auc
	is_number(auc)
	is_number(required)
	auc < required
	msg := sprintf("AUC %v below required %v", [auc, required])
}

violations contains {"rule": "performance", "msg": "p95 latency missing from report (metrics.latency_ms_p95)"} if {
	not number_at(["report", "metrics", "latency_ms_p95"])
}

violations contains {"rule": "performance", "msg": msg} if {
	latency := report.metrics.latency_ms_p95
	limit := manifest.requirements.max_latency_ms_p95
	is_number(latency)
	is_number(limit)
	latency > limit
	msg := sprintf("p95 latency %vms exceeds limit %vms", [latency, limit])
}

# Recall and flag rate are measured at the decision threshold. Without a
# valid threshold they are skipped (see checks_skipped); the missing
# threshold itself is the one violation, under `evaluation`.
violations contains {"rule": "performance", "msg": "Recall at threshold missing from report (metrics.recall_at_threshold)"} if {
	threshold_ok
	not number_at(["report", "metrics", "recall_at_threshold"])
}

violations contains {"rule": "performance", "msg": msg} if {
	threshold_ok
	recall := report.metrics.recall_at_threshold
	required := effective_thresholds.min_recall
	is_number(recall)
	is_number(required)
	recall < required
	msg := sprintf("Recall %v at threshold %v below required %v", [recall, report.evaluation.decision_threshold, required])
}

violations contains {"rule": "performance", "msg": "Flag rate missing from report (metrics.flag_rate)"} if {
	threshold_ok
	not number_at(["report", "metrics", "flag_rate"])
}

violations contains {"rule": "performance", "msg": msg} if {
	threshold_ok
	rate := report.metrics.flag_rate
	limit := effective_thresholds.max_flag_rate
	is_number(rate)
	is_number(limit)
	rate > limit
	msg := sprintf(
		"Flag rate %v at threshold %v exceeds tier %v limit %v",
		[rate, report.evaluation.decision_threshold, manifest.model.risk_tier, limit],
	)
}

# --- drift ------------------------------------------------------------------

violations contains {"rule": "drift", "msg": "PSI missing from report (drift.psi)"} if {
	not number_at(["report", "drift", "psi"])
}

violations contains {"rule": "drift", "msg": msg} if {
	psi := report.drift.psi
	limit := effective_thresholds.max_psi
	is_number(psi)
	is_number(limit)
	psi > limit
	msg := sprintf("PSI %v exceeds limit %v", [psi, limit])
}

# --- separation_of_duties ---------------------------------------------------

violations contains {"rule": "separation_of_duties", "msg": "Manifest model.owner missing or blank"} if {
	not text_at(["manifest", "model", "owner"])
}

violations contains {"rule": "separation_of_duties", "msg": msg} if {
	tier.requires_validator == true
	not text_at(["manifest", "model", "validator"])
	msg := sprintf("Tier %v requires a validator (model.validator)", [manifest.model.risk_tier])
}

# Applies at every tier: tier 3 doesn't require a validator, but a named
# validator must still be someone other than the owner.
violations contains {"rule": "separation_of_duties", "msg": msg} if {
	text_at(["manifest", "model", "validator"])
	is_string(manifest.model.owner)
	same_person(manifest.model.owner, manifest.model.validator)
	msg := sprintf(
		"Owner and validator must be different people (owner: %v, validator: %v)",
		[manifest.model.owner, manifest.model.validator],
	)
}

# --- documentation ----------------------------------------------------------

violations contains {"rule": "documentation", "msg": msg} if {
	some field in tier.required_docs
	not text_at(["manifest", "model", field])
	msg := sprintf("Tier %v requires model.%v", [manifest.model.risk_tier, field])
}

# --- data_integrity ---------------------------------------------------------

# Without this, a manifest and report both missing `version` compare equal
# ([null, null] == [null, null]) and the identity check passes.
violations contains {"rule": "data_integrity", "msg": msg} if {
	some key in ["name", "version"]
	not text_at(["manifest", "model", key])
	msg := sprintf("Manifest model.%v missing or blank", [key])
}

violations contains {"rule": "data_integrity", "msg": "Dataset hash missing from report (data.dataset_hash)"} if {
	not is_string(value_at(["report", "data", "dataset_hash"]))
}

violations contains {"rule": "data_integrity", "msg": msg} if {
	reported := value_at(["report", "data", "dataset_hash"])
	declared := value_at(["manifest", "data", "dataset_hash"])
	is_string(reported)
	reported != declared
	msg := sprintf("Dataset hash mismatch: report %v, manifest %v", [reported, declared])
}

violations contains {"rule": "data_integrity", "msg": msg} if {
	reported := [value_at(["report", "model", "name"]), value_at(["report", "model", "version"])]
	declared := [value_at(["manifest", "model", "name"]), value_at(["manifest", "model", "version"])]
	reported != declared
	msg := sprintf(
		"Report is for model %v %v, but the manifest declares %v %v",
		[reported[0], reported[1], declared[0], declared[1]],
	)
}

# --- fairness ---------------------------------------------------------------

# A non-list fairness_checks would silently declare nothing.
violations contains {"rule": "fairness", "msg": "Manifest requirements.fairness_checks must be a list"} if {
	declared := value_at(["manifest", "requirements", "fairness_checks"])
	declared != null
	not is_array(declared)
}

violations contains {"rule": "fairness", "msg": msg} if {
	some check in fairness_checks_to_run
	not skipped_for_threshold(check)
	not number_at(["report", "fairness", check])
	msg := sprintf("%v result missing from report (fairness.%v)", [check, check])
}

violations contains {"rule": "fairness", "msg": msg} if {
	some check in fairness_checks_to_run
	not skipped_for_threshold(check)
	value := report.fairness[check]
	floor := cfg.fairness_floors[check]
	is_number(value)
	is_number(floor)
	value < floor
	msg := sprintf("%v %v below floor %v", [check, value, floor])
}

# Segment sizes don't depend on the threshold, so this runs even without one.
violations contains {"rule": "fairness", "msg": "Excluded segment share missing from report (evaluation.excluded_segment_share)"} if {
	count(fairness_checks_to_run) > 0
	not number_at(["report", "evaluation", "excluded_segment_share"])
}

violations contains {"rule": "fairness", "msg": msg} if {
	count(fairness_checks_to_run) > 0
	share := report.evaluation.excluded_segment_share
	limit := floor_value("max_excluded_segment_share")
	is_number(share)
	is_number(limit)
	share > limit
	msg := sprintf("Segments below the minimum size hold %v of holdout rows, above the %v limit", [share, limit])
}

# --- evaluation: was the model evaluated in a way the result can be trusted? -

violations contains {"rule": "evaluation", "msg": "Manifest evaluation.split.train_fraction missing or not a number"} if {
	not number_at(["manifest", "evaluation", "split", "train_fraction"])
}

# 1 - 0.8 is not exactly 0.2 in binary floating point; allow a 1e-9 tolerance.
violations contains {"rule": "evaluation", "msg": msg} if {
	train_fraction := value_at(["manifest", "evaluation", "split", "train_fraction"])
	minimum := floor_value("min_holdout_fraction")
	is_number(train_fraction)
	is_number(minimum)
	1 - train_fraction < minimum - 0.000000001
	msg := sprintf(
		"Holdout share %v is below the %v floor (evaluation.split.train_fraction %v)",
		[1 - train_fraction, minimum, train_fraction],
	)
}

violations contains {"rule": "evaluation", "msg": "Training rows missing from report (evaluation.train_rows)"} if {
	not number_at(["report", "evaluation", "train_rows"])
}

# The declared split can pass while the realized one doesn't: rows tied at the
# cutoff go to train. Same 1e-9 tolerance as above.
violations contains {"rule": "evaluation", "msg": msg} if {
	holdout := report.evaluation.holdout_rows
	train := report.evaluation.train_rows
	minimum := floor_value("min_holdout_fraction")
	is_number(holdout)
	is_number(train)
	is_number(minimum)
	holdout + train > 0
	share := holdout / (holdout + train)
	share < minimum - 0.000000001
	msg := sprintf(
		"Realized holdout share %v is below the %v floor (%v holdout rows, %v training rows)",
		[share, minimum, holdout, train],
	)
}

violations contains {"rule": "evaluation", "msg": "Holdout rows missing from report (evaluation.holdout_rows)"} if {
	not number_at(["report", "evaluation", "holdout_rows"])
}

violations contains {"rule": "evaluation", "msg": msg} if {
	rows := report.evaluation.holdout_rows
	minimum := floor_value("min_holdout_rows")
	is_number(rows)
	is_number(minimum)
	rows < minimum
	msg := sprintf("Holdout has %v rows, below the %v floor", [rows, minimum])
}

violations contains {"rule": "evaluation", "msg": "Holdout positives missing from report (evaluation.holdout_positives)"} if {
	not number_at(["report", "evaluation", "holdout_positives"])
}

violations contains {"rule": "evaluation", "msg": msg} if {
	positives := report.evaluation.holdout_positives
	minimum := floor_value("min_holdout_positives")
	is_number(positives)
	is_number(minimum)
	positives < minimum
	msg := sprintf("Holdout has %v positive cases, below the %v floor", [positives, minimum])
}

violations contains {"rule": "evaluation", "msg": "Decision threshold missing or not strictly between 0 and 1 (evaluation.decision_threshold)"} if {
	not threshold_ok
}

violations contains {"rule": "evaluation", "msg": "Threshold selection criterion missing (evaluation.threshold_selection.method)"} if {
	not threshold_selection_ok
}

# Past-only check: ModelGuard ran the owner's transform on the holdout rows
# before a cut, then on all of them; an early row whose features changed used
# later rows. Python only records the result; the decision is made here.
violations contains {"rule": "evaluation", "msg": "Past-only check result missing or malformed (evaluation.past_only_check)"} if {
	not past_only_well_formed
}

# A check with nothing on one side of the cut compared nothing, so it can't pass.
violations contains {"rule": "evaluation", "msg": "Past-only check compared no rows on one side of the cut"} if {
	past_only_well_formed
	not past_only_both_sides
}

# Only when both sides had rows, so an empty side is one clear violation, not two.
violations contains {"rule": "evaluation", "msg": msg} if {
	past_only_well_formed
	past_only_both_sides
	check := report.evaluation.past_only_check
	check.passed == false
	msg := sprintf(
		"Holdout features changed when later rows were added: column %v first changed (%v rows, %v columns)",
		[
			first_change_field(check, "column"),
			number_or_unknown(object.get(check, "changed_rows", null)), changed_column_count(check),
		],
	)
}

# --- threshold helpers, skipped checks, evaluation context ------------------

floor_value(key) := config_value(["evaluation_floors", key])

evaluation_floor_keys := [
	"min_holdout_fraction", "min_holdout_rows", "min_holdout_positives",
	"min_segment_size", "max_excluded_segment_share",
]

threshold_ok if {
	t := value_at(["report", "evaluation", "decision_threshold"])
	is_number(t)
	t > 0
	t < 1
}

threshold_selection_ok if {
	selection := value_at(["report", "evaluation", "threshold_selection"])
	is_object(selection)
	non_blank(object.get(selection, "method", null))
}

past_only_well_formed if {
	check := value_at(["report", "evaluation", "past_only_check"])
	is_object(check)
	is_boolean(object.get(check, "passed", null))
	cut := object.get(check, "cut_fraction", null)
	is_number(cut)
	cut > 0
	cut < 1
}

past_only_both_sides if {
	check := report.evaluation.past_only_check
	before := object.get(check, "rows_before_cut", null)
	after := object.get(check, "rows_after_cut", null)
	is_number(before)
	is_number(after)
	before > 0
	after > 0
}

first_change_field(check, field) := v if {
	first := object.get(check, "first_change", null)
	is_object(first)
	v := object.get(first, field, null)
	is_string(v)
} else := "<unknown>"

number_or_unknown(v) := v if {
	is_number(v)
} else := "<unknown>"

changed_column_count(check) := count(columns) if {
	columns := object.get(check, "changed_columns", null)
	is_array(columns)
} else := "<unknown>"

threshold_reason := "no valid decision threshold"

# Fairness checks computed at the decision threshold: skipped (not violated) without one.
threshold_fairness_checks := {"approval_rate_parity"}

skipped_for_threshold(check) if {
	check in threshold_fairness_checks
	not threshold_ok
}

# Safe to skip: a check is skipped only when `evaluation` has already denied.
checks_skipped := array.concat(
	[{"rule": "performance", "check": c, "reason": threshold_reason} |
		not threshold_ok
		some c in ["recall_at_threshold", "flag_rate"]
	],
	[{"rule": "fairness", "check": c, "reason": threshold_reason} |
		some c in sort(fairness_checks_to_run)
		skipped_for_threshold(c)
	],
)

string_or_null(path) := v if {
	v := value_at(path)
	is_string(v)
} else := null

number_or_null(path) := v if {
	v := value_at(path)
	is_number(v)
} else := null

object_or_null(path) := v if {
	v := value_at(path)
	is_object(v)
} else := null

# What the validator needs to judge the evaluation, on every decision.
evaluation_context := {
	"label_column": string_or_null(["manifest", "evaluation", "label_column"]),
	"segment_column": string_or_null(["manifest", "evaluation", "fairness_segment_column"]),
	"decision_threshold": number_or_null(["report", "evaluation", "decision_threshold"]),
	"threshold_selection": object_or_null(["report", "evaluation", "threshold_selection"]),
}
