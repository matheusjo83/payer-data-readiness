#!/usr/bin/env bash
# Delete from data/ what the pipeline writes again when it runs (make reset). Only the names listed
# here go. Everything else stays and is named in the output: the Synthea dataset, evidence packages,
# scale results, the quality history, downloaded releases, and whatever this script does not know.
#
#   reset_data.sh --check   only say whether the listed entries can be deleted
#
# A listed entry that is not what it should be (a symbolic link, something with a mount in it, or with
# evidence in it) is kept too, and the script ends with an error: the reset is then not complete.
set -euo pipefail

GENERATED=(
  # The lakehouse, the generators' output and the CDC's intermediate file
  lakehouse lakehouse_catalog.dump generation pbm cdc_batch.ndjson
  # Keys and registrations of the local servers, made again by make fhir-up and fhir-clients
  fhir_auth
  # Messages and samples of the API checks and of the validator
  fhir_provider_api fhir_prior_auth fhir_validation fhir_validation_carin-bb fhir_validation_pdex
  fhir_validation_provider-access fhir_validation_payer-to-payer fhir_validation_prior-auth fhir_validation_combined
  fhir_reference_audit fhir_reference_integrity sof_tests
  # The last run's reports: with another database they would describe data that is gone
  cdc_reconcile.json dbt_run_results.json fhir_api.json fhir_failure.json fhir_prior_auth.json fhir_provider_api.json
  fhir_publish.json fhir_publish_provider.json fhir_publish_check.json
  fhir_publish_check_patient-access_incremental.json fhir_publish_check_patient-access_again.json
  fhir_publish_check_provider-access_incremental.json fhir_publish_check_provider-access_again.json
  fhir_reference_audit_patient-access.json fhir_reference_audit_provider-access.json
  fhir_reference_integrity_patient-access.json fhir_reference_integrity_provider-access.json
  fhir_reference_profiles.json fhir_security.json quality_check.json quality_report.html quality_snapshot.json slot_drill.json
  sof_conformance.json terminology_equivalence.json traceability.json traceability.md
)

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="$ROOT/data"
check_only=false
case "${1:-}" in
  "") ;;
  --check) check_only=true ;;
  *) echo "usage: reset_data.sh [--check]" >&2; exit 2 ;;
esac
if [ -L "$DATA" ]; then
  echo "Nothing deleted: $DATA is a symbolic link." >&2
  exit 1
fi
[ -d "$DATA" ] || exit 0

# Where something is mounted. The kernel writes spaces and the like as \040.
mounts="$(if [ -r /proc/self/mountinfo ]; then awk '{print $5}' /proc/self/mountinfo; fi)"
mounts="$(printf '%b' "${mounts//\\/\\0}")"

# Why a listed entry must not be deleted; nothing if it can be.
obstacle() {
  local path="$1" mount found
  if [ -L "$path" ]; then echo "a symbolic link"; return; fi
  while IFS= read -r mount; do
    case "$mount/" in "$path"/*) echo "something is mounted at $mount"; return ;; esac
  done <<< "$mounts"
  # An entry that cannot be read could hide anything.
  if ! found="$(find "$path" -iname '*evidence*' -print -quit 2>&1)" || [ -n "$found" ]; then
    echo "it has evidence, or parts that cannot be read"
  fi
}

listed=" ${GENERATED[*]} "
incomplete=0
shopt -s nullglob dotglob
for path in "$DATA"/*; do
  name="${path##*/}"
  if [[ "$name" == *[[:space:]]* || "$listed" != *" $name "* ]]; then
    $check_only || echo "Kept: data/$name"
    continue
  fi
  reason="$(obstacle "$path")"
  if [ -n "$reason" ]; then
    echo "Not deleted: data/$name ($reason)" >&2
    incomplete=1
  elif ! $check_only; then
    rm -rf --one-file-system -- "$path"
  fi
done
exit "$incomplete"
