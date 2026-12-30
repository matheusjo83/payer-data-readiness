#!/usr/bin/env bash
# Every image a CI job starts, before the way out is closed (item 13.4): the others by digest, ours built from
# a base by digest and files by digest (the lock files and the Dockerfiles). Prints what each one is.
#
#   ci_images.sh [PROFILE...]    the services without a profile, and those of these Compose profiles
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
# The system of the stand-ins, of the generator and of the validator.
profiles=(); for p in "$@"; do profiles+=(--profile "$p"); done
system="$(sed -n 's/^VALIDATOR_SYSTEM = "\(.*\)"$/\1/p' fhir/validate.py)"
docker pull --quiet "$system"
docker compose "${profiles[@]}" pull --quiet --ignore-buildable
docker compose "${profiles[@]}" build --quiet
# The databases' images are the ones that were evaluated: their content, whatever the hour and the builder.
python scripts/image_content.py --check source catalog
docker compose "${profiles[@]}" config --images | sort -u | while read -r image; do
  docker image inspect --format "{{.Id}}  $image" "$image"
done
