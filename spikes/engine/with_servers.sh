#!/usr/bin/env bash
# The project with its FHIR servers and gateways on another DuckDB (run E3 with servers, docs/phase-13-plan.md).
#
#   spikes/engine/with_servers.sh OUTPUT SYNTHEA PACKAGES EXTENSIONS REFERENCE
#
# The arguments are those of isolated_pipeline.sh; PACKAGES/lib has libpq, for a system without it. EXTENSIONS is - for this project's
# own build of DuckDB, which has them inside.
# The services are the project's, in a Compose project of their own with new
# volumes: they need the project's ports and container names free. The images have to be there. Everything that uses DuckDB runs in the
# sandbox, without network: it reaches the services' ports and nothing else (ports.py), and Docker, because the checks restart containers.
set -euo pipefail
# PYTHON_HOME: a Python of its own, for example the CI's version, with bin/ and lib/. Without it, the system's.
python=/usr/bin/python3 own=()
if [ -n "${PYTHON_HOME:-}" ]; then python=/python/bin/python3 own=(--ro "$(realpath "$PYTHON_HOME"):/python"); fi
[ $# = 5 ] || { sed -n '2,10p' "${BASH_SOURCE[0]}"; exit 2; }
root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
out="$(realpath -m "$1")"
fail() { echo "Not run: $1" >&2; exit 1; }
[ ! -e "$out" ] || fail "$out exists"
case "$out/" in "$root"/*) fail "$out is inside the repository" ;; esac
python3 "$root/scripts/ci_jobs.py" dataset-check "$2" || fail "$2 is not the canonical data"
# The gateway reaches the check through Docker's own bridge, so the engine has to be this system's. The same socket may belong to
# Docker Desktop, whose bridge is in another system and can have the same address: its name tells them apart.
engine="$(docker info --format '{{.Name}}')" || fail "no Docker engine answers"
[ "$engine" = "$(uname -n)" ] || fail "the Docker engine that answers is $engine, not this system's"
[ -z "$(docker ps -aq --filter name=payer-)" ] || fail "there are containers of the project already"
version="$(sed -n 's/^Version: //p' "$3"/duckdb-*.dist-info/METADATA)"
limits='"threads": "4", "memory_limit": "3GB"'
case "$version" in 1.*) ;; *) limits="$limits, \"async_threads\": \"16\"" ;; esac

mkdir -p "$out/data/synthea" "$out/home/.duckdb/extensions/v$version/linux_amd64" "$out/bin" "$out/ports"
git -C "$root" archive HEAD | tar x -C "$out"
git -C "$root" rev-parse HEAD > "$out/commit"
[ "$4" = - ] || cp "$4"/{ducklake,postgres_scanner}.duckdb_extension "$out/home/.duckdb/extensions/v$version/linux_amd64/"
cp -r "$5"/{terminology,sof_tests} "$out/data/"
# The packages already built, if they are here: `make` checks their digests, and would build them all again without them.
[ ! -d "$root/data/wheels" ] || cp -r "$root/data/wheels" "$out/data/"
ln -s /synthea/fhir "$out/data/synthea/fhir"
printf '#!/bin/sh\nexec %s -m dbt.cli.main "$@"\n' "$python" > "$out/bin/dbt"
printf '#!/bin/sh\nexec %s "$@"\n' "$python" > "$out/bin/python"
chmod +x "$out/bin/"*
echo "user:x:$(id -u):$(id -g)::$out/home:/bin/false" > "$out/passwd"
echo "127.0.0.1 localhost" > "$out/hosts"
export COMPOSE_PROJECT_NAME=pdr-e3-servers
cd "$out"
finish() {
  kill "${ports:-}" 2>/dev/null || true
  # Docker Desktop, when it starts, takes the socket: the containers are then out of reach, and what answers is not ours to clean.
  if [ "$(docker info --format '{{.Name}}' 2>/dev/null)" != "$engine" ]; then
    echo "NOT CLEANED: another Docker engine answers now. The project $COMPOSE_PROJECT_NAME is still in $engine" >&2; return
  fi
  docker compose --profile api logs --no-color > logs/services.log 2>&1 || true
  docker compose --profile api down -v --timeout 5
}
trap finish EXIT
make up fhir-up COMPOSE_UP="--no-build --pull never"
python3 "$out/scripts/ci_isolation.py" containers
bridge="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
python3 "$root/spikes/engine/ports.py" outside "$out/ports" "$bridge" & ports=$!
python3 "$root/spikes/sandbox/run.py" --name servers --cpus 6 --memory 6G --tasks 2048 --disk 14G --tmp 1G --seconds 3000 \
  --ro "$out/passwd:/etc/passwd" --ro "$out/hosts:/etc/hosts" --ro "$root/spikes/engine:/work" --ro "$2:/synthea" --ro "$3:/env" --ro /run/docker.sock:/run/docker.sock \
  --rw "$out:$out" --chdir "$out" --report "$out/run.json" \
  --env HOME="$out/home" --env TZ=UTC --env PATH="$out/bin:/usr/bin" --env PYTHONPATH=/work/hook:/env --env LD_LIBRARY_PATH=/env/lib:/python/lib --env PYTHONDONTWRITEBYTECODE=1 \
  --env DBT_SEND_ANONYMOUS_USAGE_STATS=false --env DO_NOT_TRACK=1 --env HOST_UID="$(id -u)" --env HOST_GID="$(id -g)" \
  --env DOCKER_HOST=unix:///run/docker.sock --env CONNECTIONS_LOG="$out/connections.jsonl" --env CONNECTION_DEFAULTS="{$limits}" \
  "${own[@]}" -- "$python" /work/ports.py inside "$out/ports" "$python" /work/servers_run.py
