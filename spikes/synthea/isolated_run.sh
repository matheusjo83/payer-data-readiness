#!/usr/bin/env bash
# Generate a Synthea dataset without network and without a view of the project's data (runs E1 and E2 of
# item 13.2, docs/phase-13-plan.md). Running it with the official JAR needs its own approval.
#
#   spikes/synthea/isolated_run.sh JAR JAR_SHA256 OUTPUT
#
# OUTPUT must not exist and must be outside this repository. The process sees the system's programs, a
# copy of the scripts and the JAR, read-only, and can write only in OUTPUT and in its own /tmp. No
# environment, home, credentials or other processes. SEED, CLINICIAN_SEED, POPULATION, REFERENCE_DATE
# and END_DATE are passed on if set. MEMORY (8G) and CPUS (0-3) limit it.
set -euo pipefail

[ $# = 3 ] || { echo "usage: isolated_run.sh JAR JAR_SHA256 OUTPUT" >&2; exit 2; }
root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
jar="$(realpath -e "$1")"
expected="$2"
output="$(realpath -m "$3")"

fail() { echo "Not generated: $1" >&2; exit 1; }
for tool in bwrap java taskset; do command -v "$tool" > /dev/null || fail "$tool is not installed"; done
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

settings=()
for v in SEED CLINICIAN_SEED POPULATION REFERENCE_DATE END_DATE; do
  if [ -n "${!v:-}" ]; then settings+=(--setenv "$v" "${!v}"); fi
done
links=()
for d in bin sbin lib lib64; do if [ -L "/$d" ]; then links+=(--symlink "usr/$d" "/$d"); fi; done

# Java's own configuration is in /etc on Debian and Ubuntu.
taskset -c "${CPUS:-0-3}" bwrap --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind /usr /usr "${links[@]}" --ro-bind-try /etc/java-17-openjdk /etc/java-17-openjdk \
  --ro-bind-try /etc/alternatives /etc/alternatives --proc /proc --dev /dev --tmpfs /tmp \
  --ro-bind "$stage" /work --ro-bind "$jar" "/work/tools/$name" --bind "$output" /output \
  --setenv PATH /usr/bin --setenv HOME /tmp --setenv JAVA_TOOL_OPTIONS "-Xmx${MEMORY:-8G}" \
  --setenv SYNTHEA_VERSION "$version" --setenv SYNTHEA_SHA256 "$expected" --setenv SYNTHEA_OUTPUT_DIR /output/dataset "${settings[@]}" --chdir /work \
  bash scripts/generate_synthea.sh
echo "Generated in $output/dataset"
