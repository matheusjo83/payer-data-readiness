#!/usr/bin/env bash
# Generate the canonical Synthea data in a container without network, and check it file by file against
# scripts/synthea_dataset.json. For the CI: one job generates, and the others take its files.
#
#   JAVA_HOME=... scripts/generate_synthea_isolated.sh [OUTPUT]      default data/synthea; new or empty
#
# generate_synthea.sh does the work, with one thread: with more, two resource types vary between runs. The
# container has a read-only system, no capabilities, no network and no view of the repository but the
# scripts it needs. The JAR is downloaded and verified before, outside it. The image only gives a system with
# Python: Java is the one of JAVA_HOME, which must be a complete directory (no links out of it).
set -euo pipefail

ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
output="$(realpath -m -- "${1:-$ROOT/data/synthea}")"
fail() { echo "Not generated: $1" >&2; exit 1; }

[ -x "${JAVA_HOME:-}/bin/java" ] || fail "JAVA_HOME has no Java"
if [ -e "$output" ]; then
  [ -d "$output" ] && [ -z "$(ls -A -- "$output")" ] || fail "$output is not an empty directory"
fi
for v in POPULATION SEED CLINICIAN_SEED REFERENCE_DATE END_DATE STATE CITY SYNTHEA_VERSION SYNTHEA_SHA256; do
  [ -z "${!v+set}" ] || fail "$v is set: this script only makes the canonical data"
done
version="$(sed -n 's/^SYNTHEA_VERSION="${SYNTHEA_VERSION:-\(.*\)}"$/\1/p' "$ROOT/scripts/generate_synthea.sh")"
sha256="$(sed -n 's/^SYNTHEA_SHA256="${SYNTHEA_SHA256-\([0-9a-f]\{64\}\)}"$/\1/p' "$ROOT/scripts/generate_synthea.sh")"
[ -n "$version" ] && [ -n "$sha256" ] || fail "no pinned version in generate_synthea.sh"

name="synthea-with-dependencies-$version.jar"
jar="$ROOT/tools/$name"
if [ ! -f "$jar" ]; then
  mkdir -p "$ROOT/tools"
  curl -fL --retry 3 -o "$jar.tmp" "https://github.com/synthetichealth/synthea/releases/download/$version/synthea-with-dependencies.jar"
  mv "$jar.tmp" "$jar"
fi
echo "$sha256  $jar" | sha256sum -c --quiet - || fail "$name does not have its digest"

mkdir -p -- "$(dirname -- "$output")"
stage="$(mktemp -d)"
made="$(mktemp -d -- "$output.isolated.XXXXXXXX")"
trap 'rm -rf -- "$stage" "$made"' EXIT
mkdir -p "$stage/scripts" "$stage/tools" "$stage/data"
cp "$ROOT"/scripts/{generate_synthea.sh,check_synthea_output.py,synthea.properties} "$stage/scripts/"
echo "generate.thread_pool_size = 1" >> "$stage/scripts/synthea.properties"
touch "$stage/tools/$name"

# The first command shows, from inside, that there is no network: only the loopback interface.
docker pull --quiet "$IMAGE" > /dev/null
docker run --rm --init --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" --cpus 4 --memory 4g --memory-swap 4g --pids-limit 512 --tmpfs /tmp:size=512m \
  --mount "type=bind,src=$stage,dst=/work,readonly" --mount "type=bind,src=$jar,dst=/work/tools/$name,readonly" \
  --mount "type=bind,src=$(realpath "$JAVA_HOME"),dst=/java,readonly" --mount "type=bind,src=$made,dst=/output" \
  --env PATH=/java/bin:/usr/local/bin:/usr/bin:/bin --env HOME=/tmp --env SYNTHEA_OUTPUT_DIR=/output/dataset \
  --env JAVA_TOOL_OPTIONS="-XX:MaxRAM=4g -XX:MaxRAMPercentage=75" --workdir /work "$IMAGE" \
  bash -c '[ "$(ls /sys/class/net)" = lo ] || { echo "The container has a network" >&2; exit 1; }
           timeout 900 bash scripts/generate_synthea.sh'
python3 "$ROOT/scripts/ci_jobs.py" dataset-check "$made/dataset"
[ ! -d "$output" ] || rmdir -- "$output"
mv -T -- "$made/dataset" "$output"
echo "The canonical data is in $output"
