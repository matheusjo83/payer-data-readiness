#!/usr/bin/env bash
# Run the project's pipeline in the sandbox, on given Synthea files and with given Python packages (runs E1,
# E2 and E3, docs/phase-13-plan.md). Nothing is installed and there is no network: every input is a directory.
#
#   spikes/engine/isolated_pipeline.sh OUTPUT SYNTHEA PACKAGES EXTENSIONS POSTGRES REFERENCE
#
#   OUTPUT      must not exist, outside this repository
#   SYNTHEA     a generated dataset (the directory that has fhir/)
#   PACKAGES    Python packages: a site-packages directory
#   EXTENSIONS  DuckDB extension files of the same version as the packages, or - for this project's own build, which has them inside
#   POSTGRES    the usr directory of PostgreSQL 16 with wal2json
#   REFERENCE   a directory with terminology/ and sof_tests/, already downloaded
#
# The code is the last commit's. The limits are the same for every run: 4 processors, 8 GB, 1,024 processes and
# threads; each connection has 4 threads, 3 GB and, from DuckDB 2.0, 16 threads for files.
set -euo pipefail
# PYTHON_HOME: a Python of its own, for example the CI's version, with bin/ and lib/. Without it, the system's.
python=/usr/bin/python3 own=()
if [ -n "${PYTHON_HOME:-}" ]; then python=/python/bin/python3 own=(--ro "$(realpath "$PYTHON_HOME"):/python"); fi
[ $# = 6 ] || { sed -n '2,17p' "${BASH_SOURCE[0]}"; exit 2; }
root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
out="$(realpath -m "$1")"
fail() { echo "Not run: $1" >&2; exit 1; }
[ ! -e "$out" ] || fail "$out exists"
case "$out/" in "$root"/*) fail "$out is inside the repository" ;; esac
[ -d "$2/fhir" ] || fail "$2 has no fhir/"
version="$(sed -n 's/^Version: //p' "$3"/duckdb-*.dist-info/METADATA)"
limits='"threads": "4", "memory_limit": "3GB"'
case "$version" in 1.*) ;; *) limits="$limits, \"async_threads\": \"16\"" ;; esac

ext=()
[ "$4" = - ] || ext=(--ro "$4:/ext")
mkdir -p "$out"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
git -C "$root" archive HEAD dbt fhir ingestion legacy_db scripts requirements.txt | tar x -C "$stage"
git -C "$root" rev-parse HEAD > "$out/commit"
echo "user:x:$(id -u):$(id -g)::/out/home:/bin/false" > "$stage/passwd"
echo "127.0.0.1 localhost" > "$stage/hosts"
python3 "$root/spikes/sandbox/run.py" --self-test > "$out/preflight.txt" || { cat "$out/preflight.txt" >&2; fail "the isolation does not hold here"; }
python3 "$root/spikes/sandbox/run.py" --name pipeline --cpus 4 --memory 8G --tasks 1024 --disk 14G --tmp 1G --seconds "${SECONDS_LIMIT:-1500}" \
  --ro "$stage:/project" --ro "$stage/passwd:/etc/passwd" --ro "$stage/hosts:/etc/hosts" --ro "$root/spikes/engine:/work" --ro "$2:/synthea" --ro "$3:/env" "${ext[@]}" \
  --ro "$5:/pg" --ro "$6:/reference" --rw "$out:/out" --chdir /out --report "$out/run.json" \
  --env HOME=/out/home --env TZ=UTC --env PYTHONPATH=/work/hook:/env --env PYTHONDONTWRITEBYTECODE=1 \
  --env LD_LIBRARY_PATH=/pg/lib/x86_64-linux-gnu:/python/lib --env DBT_SEND_ANONYMOUS_USAGE_STATS=false --env DO_NOT_TRACK=1 \
  --env CONNECTIONS_LOG=/out/connections.jsonl --env CONNECTION_DEFAULTS="{$limits}" \
  "${own[@]}" -- "$python" /work/pipeline_run.py
