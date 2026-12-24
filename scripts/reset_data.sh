#!/usr/bin/env bash
# Delete the local data of this working copy (make reset), except the Synthea dataset and the
# evidence packages: they cannot always be made again as they were. Remove those by hand.
set -euo pipefail
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -d "$ROOT/data" ] || exit 0
# find does not follow symbolic links: a link in data/ goes, what it points to stays.
find "$ROOT/data" -mindepth 1 -maxdepth 1 ! -name synthea ! -name '*evidence*' -exec rm -rf -- {} +
for kept in "$ROOT"/data/synthea "$ROOT"/data/*evidence*; do
  if [ -e "$kept" ]; then echo "Kept: $kept"; fi
done
