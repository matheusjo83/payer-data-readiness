#!/bin/bash
# For a job on GitHub: the CPython of this project's images (fhir/gateway/Dockerfile), first in the job's PATH.
# The address and the digest are read from there, so there is one of each. Its OpenSSL, SQLite and expat are inside it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
read -r digest address < <(sed -n '/^ADD --checksum=sha256:/{N;s/^ADD --checksum=sha256:\([0-9a-f]\{64\}\) *\\\n *\(https:[^ ]*cpython-[^ ]*\).*/\1 \2/p}' fhir/gateway/Dockerfile)
target="$RUNNER_TEMP/python"
curl --fail --silent --show-error --location --proto '=https' --retry 3 --max-time 180 --output "$RUNNER_TEMP/python.tar.gz" "$address"
echo "$digest  $RUNNER_TEMP/python.tar.gz" | sha256sum --check --strict
mkdir "$target"
tar xzf "$RUNNER_TEMP/python.tar.gz" -C "$target" --strip-components 1 --no-same-owner
rm "$RUNNER_TEMP/python.tar.gz"
echo "$target/bin" >> "$GITHUB_PATH"
"$target/bin/python3" -I -c "import platform; print(f'CPython of the images ({platform.python_version()})')"
