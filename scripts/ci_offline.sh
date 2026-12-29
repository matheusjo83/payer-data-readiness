#!/usr/bin/env bash
# The shell of the CI's steps that work on data (item 13.4): the step runs without a way out of the runner.
#
#   shell: bash scripts/ci_offline.sh {0}
#   shell: bash scripts/ci_offline.sh --without-docker {0}
#
# The second is for the steps that load PyArrow: they only compute, and Docker, which starts a container with any network,
# would be a way around the rest. Its socket is covered, for this step alone, and the step is not in Docker's group.
#
# A systemd scope lets it and everything it starts reach only this machine and Docker's networks, and limits
# its memory and processes. What the step needs from outside was brought in before, by scripts/ci_inputs.py.
# The step is the job's user again, with its groups (Docker's too), and sudo does not work in it: it cannot leave the
# scope. Before the step, the scope is tried: if an address outside answers, the step does not run. It gets the
# environment of the job, and is refused if that has a credential of GitHub's.
#
# Not covered: names can still be looked up, through the runner's own resolver; and Docker, which works for
# the step but outside its scope (scripts/ci_isolation.py firewall is for the containers).
set -euo pipefail
groups=--init-groups
if [ "$1" = --without-docker ]; then groups=--clear-groups; shift; fi
step="$(realpath -e -- "$1")"
for name in GITHUB_TOKEN GH_TOKEN ACTIONS_RUNTIME_TOKEN ACTIONS_ID_TOKEN_REQUEST_TOKEN; do
  if [ -n "${!name:-}" ]; then echo "Not run: the step would have $name" >&2; exit 1; fi
done
mapfile -d '' -t environment < <(env -0)
exec sudo systemd-run --scope --quiet --collect \
  -p IPAddressDeny=any -p "IPAddressAllow=127.0.0.0/8 ::1/128 172.16.0.0/12 192.168.0.0/16" \
  -p MemoryMax=14G -p MemorySwapMax=0 -p TasksMax=4096 \
  unshare --mount bash -euc '
    if [ "$1" = --clear-groups ]; then
      for socket in /run/docker.sock /var/run/docker.sock; do if [ -S "$socket" ]; then mount --bind /dev/null "$socket"; fi; done
    fi
    groups=$1; user=$2; group=$3; shift 3
    exec setpriv --reuid "$user" --regid "$group" "$groups" --no-new-privs -- "$@"' covered "$groups" "$(id -u)" "$(id -g)" \
  env -i "${environment[@]}" bash --noprofile --norc -eo pipefail -c '
    for address in 1.1.1.1/443 140.82.112.3/443 169.254.169.254/80; do
      if timeout 3 bash -c "exec 3<>/dev/tcp/$address" 2> /dev/null; then echo "Not run: $address answers" >&2; exit 1; fi
    done
    if [ "$1" = --clear-groups ] && [ -S /var/run/docker.sock ]; then echo "Not run: Docker can be reached" >&2; exit 1; fi
    exec bash --noprofile --norc -eo pipefail "$0"' "$step" "$groups"
