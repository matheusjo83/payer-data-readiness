#!/bin/bash
# One rebuild, inside the container rebuild.py starts: no network, /in read-only, a different build directory each time.
#   build.sh PACKAGE BUILD_DIR
set -euo pipefail
package=$1 work=$2
umask 022
export HOME=/tmp/home SOURCE_DATE_EPOCH=1700000000 PYTHONHASHSEED=0 LC_ALL=C.UTF-8 TZ=UTC PYTHONPATH=/tmp/tools PIP_DISABLE_PIP_VERSION_CHECK=1
mkdir -p "$HOME" /tmp/tools "$work"
pip install -q --no-index --no-deps --target /tmp/tools /in/*.whl
tar xf "/in/$(python -c "import json, sys; print(json.load(open('/recipe/inputs.json'))['files'][sys.argv[1]]['file'])" "$package")" \
    -C "$work" --strip-components 1 --no-same-owner
cd "$work"
case "$package" in
  cffi)
    export CFLAGS="-g0 -ffile-prefix-map=$work=."
    pip wheel -q --no-deps --no-build-isolation --no-index -w /out . ;;
  pyyaml)
    # Without its optional native part: PyYAML then uses its own code in Python.
    export PYYAML_FORCE_LIBYAML=0 PYYAML_FORCE_CYTHON=0
    pip wheel -q --no-deps --no-build-isolation --no-index -w /out . ;;
  pydantic-core)
    mkdir /tmp/rust && tar xf /in/rust.tar.xz -C /tmp/rust --strip-components 1 --no-same-owner
    /tmp/rust/install.sh --prefix=/tmp/rustc --components=rustc,cargo,rust-std-x86_64-unknown-linux-gnu --disable-ldconfig > /dev/null
    # The libraries Cargo.lock names, as a directory in the place of the registry. Cargo compares their digests with the lock.
    python - <<'EOF'
import hashlib, json, pathlib, tarfile
target = pathlib.Path("/tmp/crates")
target.mkdir()
for name, expected in json.load(open("/in/crates/listed.json")).items():
    path = pathlib.Path("/in/crates", name)
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise SystemExit(f"{name}: another digest")
    tarfile.open(path).extractall(target, filter="data")
    (target / name.removesuffix(".crate") / ".cargo-checksum.json").write_text(json.dumps({"files": {}, "package": expected}))
EOF
    export PATH=/tmp/rustc/bin:/tmp/tools/bin:$PATH CARGO_HOME=/tmp/cargo CARGO_NET_OFFLINE=true CARGO_INCREMENTAL=0
    mkdir -p "$CARGO_HOME"
    printf '[source.crates-io]\nreplace-with = "local"\n[source.local]\ndirectory = "/tmp/crates"\n' > "$CARGO_HOME/config.toml"
    export RUSTFLAGS="--remap-path-prefix=$work=/build --remap-path-prefix=/tmp/crates=/crates --remap-path-prefix=/tmp/rustc=/rustc"
    maturin build -q --release --locked --offline --interpreter python3.12 --compatibility linux --out /out
    cargo tree --locked --offline --prefix none --edges normal,build --format '{p}|{l}' | sed 's/ (.*)|/|/; s/ (\*)$//' | sort -u > /out/libraries.txt ;;
esac
