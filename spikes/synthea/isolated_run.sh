#!/usr/bin/env bash
# Generate a Synthea dataset without network and without a view of the project's data (runs E1 and E2 of
# item 13.2, docs/phase-13-plan.md). Running it with the official JAR needs its own approval.
#
#   spikes/synthea/isolated_run.sh JAR JAR_SHA256 OUTPUT
#
# OUTPUT must not exist and must be outside this repository. The process sees the system's programs, a
# copy of the scripts and the JAR, read-only, and can write only in OUTPUT and in its own /tmp. No
# environment, home, credentials or other processes. SEED, CLINICIAN_SEED, POPULATION, REFERENCE_DATE
# and END_DATE are passed on if set. THREADS=1 generates with one thread, which is what gives the same
# records in any conditions; without it Synthea uses the machine's processors.
#
# spikes/sandbox/run.py isolates it and limits all of it, not only Java's heap: MEMORY (6G), CPUS (4),
# 512 processes and threads, 5 GB written, 15 minutes. It tests those limits first; if one does not hold
# on this machine, nothing is generated. What the run used is written to OUTPUT/run.json.
set -euo pipefail

[ $# = 3 ] || { echo "usage: isolated_run.sh JAR JAR_SHA256 OUTPUT" >&2; exit 2; }
root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
jar="$(realpath -e "$1")"
expected="$2"
output="$(realpath -m "$3")"

fail() { echo "Not generated: $1" >&2; exit 1; }
for tool in bwrap java systemd-run python3; do command -v "$tool" > /dev/null || fail "$tool is not installed"; done
[ ! -e "$output" ] || fail "$output exists"
case "$output/" in "$root"/*) fail "$output is inside the repository" ;; esac
[ "$(sha256sum "$jar" | cut -d' ' -f1)" = "$expected" ] || fail "the JAR does not have the digest given"

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/scripts" "$stage/tools" "$stage/data" "$output"
cp "$root"/scripts/{generate_synthea.sh,check_synthea_output.py,synthea.properties} "$stage/scripts/"
# The name generate_synthea.sh looks for, so that it downloads nothing.
version="${SYNTHEA_VERSION:-v4.0.0}"
name="synthea-with-dependencies-$version.jar"
touch "$stage/tools/$name"

if [ -n "${THREADS:-}" ]; then
  [[ "$THREADS" =~ ^[1-9][0-9]*$ ]] || fail "THREADS=$THREADS is not a number"
  echo "generate.thread_pool_size = $THREADS" >> "$stage/scripts/synthea.properties"
fi
sha256sum "$stage/scripts/synthea.properties" | cut -d' ' -f1 > "$output/properties.sha256"

settings=()
for v in SEED CLINICIAN_SEED POPULATION REFERENCE_DATE END_DATE; do
  if [ -n "${!v:-}" ]; then settings+=(--env "$v=${!v}"); fi
done

sandbox="$root/spikes/sandbox/run.py"
python3 "$sandbox" --self-test > "$output/preflight.txt" || { cat "$output/preflight.txt" >&2; fail "the isolation does not hold here"; }
# The heap is three quarters of the limit: Java needs memory outside it.
memory="${MEMORY:-6G}"
python3 "$sandbox" --name synthea --ro "$stage:/work" --ro "$jar:/work/tools/$name" --rw "$output:/output" \
  --cpus "${CPUS:-4}" --memory "$memory" --tasks 512 --disk 5G --seconds 900 --report "$output/run.json" \
  --env JAVA_TOOL_OPTIONS="-XX:MaxRAM=$memory -XX:MaxRAMPercentage=75" --env SYNTHEA_VERSION="$version" \
  --env SYNTHEA_SHA256="$expected" --env SYNTHEA_OUTPUT_DIR=/output/dataset "${settings[@]}" --chdir /work \
  -- /usr/bin/bash scripts/generate_synthea.sh
echo "Generated in $output/dataset"
