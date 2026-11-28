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

cfg := data.modelguard.config

manifest := input.manifest

report := input.report

# JSON object keys are strings; never look a tier up by the raw integer.
tier := cfg.tiers[format_int(manifest.model.risk_tier, 10)]

rules_evaluated := [
	"tier_config", "tier_floor", "performance", "drift",
	"separation_of_duties", "documentation", "data_integrity", "fairness",
]

rules_skipped := []

default allow := false

allow if count(violations) == 0

decision := {
	"allow": allow,
	"violations": [v | some v in violations],
	"rules_evaluated": rules_evaluated,
	"rules_skipped": rules_skipped,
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

# The stricter of the manifest's value and the tier floor.
default effective_thresholds := {}

effective_thresholds := {
	"min_auc": max([manifest.requirements.min_auc, tier.min_auc]),
	"max_psi": min([manifest.requirements.max_psi, tier.max_psi]),
	"max_latency_ms_p95": manifest.requirements.max_latency_ms_p95,
} if {
	is_number(manifest.requirements.min_auc)
	is_number(tier.min_auc)
	is_number(manifest.requirements.max_psi)
	is_number(tier.max_psi)
	is_number(manifest.requirements.max_latency_ms_p95)
}

# Tier-required checks plus any the owner adds. The owner can only add.
fairness_checks_to_run := {c | some c in tier.required_fairness_checks} | {c | some c in manifest.requirements.fairness_checks}

# --- tier_floor: the manifest may not be looser than its tier ---------------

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

# --- performance ------------------------------------------------------------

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

violations contains {"rule": "fairness", "msg": msg} if {
	some check in fairness_checks_to_run
	not number_at(["report", "fairness", check])
	msg := sprintf("%v result missing from report (fairness.%v)", [check, check])
}

violations contains {"rule": "fairness", "msg": msg} if {
	some check in fairness_checks_to_run
	value := report.fairness[check]
	floor := cfg.fairness_floors[check]
	is_number(value)
	is_number(floor)
	value < floor
	msg := sprintf("%v %v below floor %v", [check, value, floor])
}
