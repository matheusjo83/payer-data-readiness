#!/usr/bin/env bash
# Generate synthetic FHIR R4 data (bulk NDJSON) with Synthea.
# Requires Java (17+ recommended).
#
# The Synthea release, the seeds, the reference date and the end date are pinned
# so that the same settings always produce the same data (without -e, Synthea
# simulates up to the moment it runs). To use another release, change
# SYNTHEA_VERSION and SYNTHEA_SHA256 (the digest is listed on the release page;
# set SYNTHEA_SHA256="" to skip the check).
#
# The time zone is part of those settings: Synthea turns dates into instants in the
# JVM's zone, so another zone gives other records. The data is always generated in
# UTC, whatever the machine's zone, and the zone is recorded in settings.json.
#
# Existing data is never replaced. The output directory (SYNTHEA_OUTPUT_DIR, by
# default data/synthea, which the rest of the pipeline reads) must be new or empty,
# and must not be the project's dataset, inside it or around it, by whatever path.
# The data is written next to the output directory and takes its name only when it is
# complete. No option turns this off: to generate again, choose another
# directory, or move the earlier one away yourself.
set -euo pipefail

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SYNTHEA_VERSION="${SYNTHEA_VERSION:-v4.0.0}"
SYNTHEA_SHA256="${SYNTHEA_SHA256-ed43c20ad40ba5c3bc724503a5af032715fe3c491620b766148e7c2361e6ecc1}"
SYNTHEA_OUTPUT_DIR="${SYNTHEA_OUTPUT_DIR:-$ROOT/data/synthea}"
POPULATION="${POPULATION:-500}"
SEED="${SEED:-42}"
CLINICIAN_SEED="${CLINICIAN_SEED:-$SEED}"
REFERENCE_DATE="${REFERENCE_DATE:-20260928}"   # YYYYMMDD; date of the published figures
END_DATE="${END_DATE:-$REFERENCE_DATE}"         # YYYYMMDD; the simulation stops here, not at the current time
STATE="${STATE:-Texas}"
CITY="${CITY:-Austin}"
GENERATION_TIMEZONE="UTC"                       # not an option: see above

refuse() {
  echo "Not generated: $1" >&2
  echo "Nothing was deleted. Set SYNTHEA_OUTPUT_DIR to a new directory." >&2
  exit 1
}

# True for a directory with any entry. One that cannot be listed counts as having some.
has_content() {
  [ -d "$1" ] || return 1
  local entries
  entries="$(ls -A -- "$1" 2>/dev/null)" || return 0
  [ -n "$entries" ]
}

# --- The output directory, checked before anything is downloaded, run or written -------
# realpath resolves "..", relative paths and symbolic links, also of parts that do not exist.
output="$(realpath -m -- "$SYNTHEA_OUTPUT_DIR")" || refuse "cannot resolve '$SYNTHEA_OUTPUT_DIR'."
dataset="$(realpath -m -- "$ROOT/data/synthea")"
if has_content "$dataset"; then
  case "$dataset/" in
    "$output"/*) refuse "$output is, or contains, the existing dataset $dataset." ;;
  esac
  # -ef compares the directories themselves, so another mount of the dataset is seen too.
  parent="$output"
  while :; do
    if [ "$parent" -ef "$dataset" ]; then
      refuse "$output is inside the existing dataset $dataset."
    fi
    [ "$parent" = / ] && break
    parent="$(dirname -- "$parent")"
  done
fi
if [ -e "$output" ] && [ ! -d "$output" ]; then
  refuse "$output is not a directory."
fi
if has_content "$output"; then
  refuse "$output is not empty."
fi

# --- The generator ---------------------------------------------------------------------
cd "$ROOT"
JAR="tools/synthea-with-dependencies-${SYNTHEA_VERSION}.jar"
JAR_URL="https://github.com/synthetichealth/synthea/releases/download/${SYNTHEA_VERSION}/synthea-with-dependencies.jar"
mkdir -p tools
if [ ! -f "$JAR" ]; then
  echo "Downloading Synthea ${SYNTHEA_VERSION}..."
  curl -fL -o "$JAR.tmp" "$JAR_URL"
  mv "$JAR.tmp" "$JAR"
fi
if [ -n "$SYNTHEA_SHA256" ]; then
  echo "$SYNTHEA_SHA256  $JAR" | sha256sum -c --quiet - \
    || { echo "Checksum mismatch for $JAR (expected Synthea ${SYNTHEA_VERSION})." >&2; exit 1; }
fi

# The zone the JVM really uses, asked of it before it generates. The -D comes last on
# the command line, so it wins over JAVA_TOOL_OPTIONS and TZ, but not over
# _JAVA_OPTIONS: that case stops here.
export TZ="$GENERATION_TIMEZONE"
JAVA_ZONE=(-Duser.timezone="$GENERATION_TIMEZONE")
effective_zone="$(java "${JAVA_ZONE[@]}" -XshowSettings:properties -version 2>&1 \
  | sed -n 's/^ *user\.timezone = *//p')"
if [ "$effective_zone" != "$GENERATION_TIMEZONE" ]; then
  echo "Java would run in time zone '${effective_zone:-unknown}', not ${GENERATION_TIMEZONE} (_JAVA_OPTIONS?)." >&2
  exit 1
fi

# --- Generation, in a new directory next to the output ---------------------------------
mkdir -p -- "$(dirname -- "$output")"
partial="$(mktemp -d -- "$output.partial.XXXXXXXX")"
# Only ever removes the directory that mktemp has just created.
trap 'rm -rf -- "$partial"' EXIT
chmod 755 "$partial"

java "${JAVA_ZONE[@]}" -jar "$JAR" -c scripts/synthea.properties --exporter.baseDirectory="$partial/" \
  -s "$SEED" -cs "$CLINICIAN_SEED" -r "$REFERENCE_DATE" -e "$END_DATE" -p "$POPULATION" "$STATE" "$CITY"
# An exit code of 0 is not enough: an error in one of its threads does not change it.
python3 "$ROOT/scripts/check_synthea_output.py" "$partial" --population "$POPULATION" --seed "$SEED" \
  --clinician-seed "$CLINICIAN_SEED" --reference-date "$REFERENCE_DATE" --end-date "$END_DATE"
# What this run used, for the quality snapshot and the evidence packages
# (scripts/evidence.py).
cat > "$partial/settings.json" <<EOF
{"version": "${SYNTHEA_VERSION}", "jar_sha256": "${SYNTHEA_SHA256}", "population": ${POPULATION},
 "seed": ${SEED}, "clinician_seed": ${CLINICIAN_SEED}, "reference_date": "${REFERENCE_DATE}",
 "end_date": "${END_DATE}", "state": "${STATE}", "city": "${CITY}",
 "timezone": "${effective_zone}"}
EOF
# A rename: it replaces an empty directory, and fails if one with content appeared meanwhile.
mv -T -- "$partial" "$output" || refuse "$output was filled while Synthea ran."
echo "FHIR NDJSON files written to $output/fhir/ (Synthea ${SYNTHEA_VERSION}, reference date ${REFERENCE_DATE}, end date ${END_DATE}, ${effective_zone})"
