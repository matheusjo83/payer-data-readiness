#!/bin/bash
# One rebuild, inside the container rebuild.py starts: no network, /in read-only, a different build directory each time.
#   build.sh PACKAGE BUILD_DIR
set -euo pipefail
package=$1 work=$2
umask 022
export HOME=/tmp/home SOURCE_DATE_EPOCH=1700000000 PYTHONHASHSEED=0 LC_ALL=C.UTF-8 TZ=UTC PYTHONPATH=/tmp/tools PIP_DISABLE_PIP_VERSION_CHECK=1
export PATH=/tmp/tools/bin:$PATH CFLAGS="-g0 -ffile-prefix-map=$work=."
jobs=$(($(nproc) < 8 ? $(nproc) : 8)) heavy=$(($(nproc) < 4 ? $(nproc) : 4))     # the large C++ files take over 2 GB each
mkdir -p "$HOME" /tmp/tools "$work"

# A line for each input, in the order of inputs.json: its name and its file (rebuild.py writes them).
file() { sed -n "s|^$1 |/in/|p" /names; }

unpack() {    # INPUT DIRECTORY
  mkdir -p "$2" && tar xf "$(file "$1")" -C "$2" --strip-components 1 --no-same-owner
}

quiet() {     # COMMAND...: its output only if it fails
  "$@" > /tmp/quiet.log 2>&1 || { grep -E 'error|undefined' /tmp/quiet.log | head -30; tail -30 /tmp/quiet.log; return 1; }
}

wheel() { pip wheel -q --no-deps --no-build-isolation --no-index -w /out "${1:-.}"; }

openssl() {   # INPUT: static, with cryptography's authors' options and without the client of certificate management (CMP): nothing here uses it.
  unpack "$1" /tmp/openssl
  (cd /tmp/openssl
   # -O3 and -Wall are its own; naming CFLAGS takes them away.
   CFLAGS="-Wall -O3 -g0 -ffile-prefix-map=/tmp/openssl=." quiet ./Configure linux-x86_64 --prefix=/tmp/prefix --libdir=lib --openssldir=/etc/ssl \
     no-shared no-module no-tests no-apps no-docs no-comp no-atexit no-cmp enable-ec_nistp_64_gcc_128
   quiet make -j"$jobs" build_libs
   quiet make install_dev)
}

libffi() {    # Static, so that cffi needs nothing of the system it runs on.
  unpack libffi /tmp/libffi
  (cd /tmp/libffi
   export CFLAGS="-O2 -g0 -fPIC -ffile-prefix-map=/tmp/libffi=."
   quiet ./autogen.sh
   quiet ./configure --prefix=/tmp/ffi --libdir=/tmp/ffi/lib --disable-shared --disable-multi-os-directory --disable-docs --disable-exec-static-tramp
   quiet make -j"$jobs" install)
  export PKG_CONFIG_PATH=/tmp/ffi/lib/pkgconfig
}

rust() {      # The compiler, and the libraries Cargo.lock names as a directory in the place of the registry.
  unpack rust /tmp/rust
  /tmp/rust/install.sh --prefix=/tmp/rustc --components=rustc,cargo,rust-std-x86_64-unknown-linux-gnu --disable-ldconfig > /dev/null
  # Cargo compares their digests with the lock.
  python - "$package" <<'EOF'
import hashlib, json, pathlib, sys, tarfile
target = pathlib.Path("/tmp/crates")
target.mkdir()
for name, expected in json.load(open(f"/in/crates/{sys.argv[1]}.json")).items():
    path = pathlib.Path("/in/crates", name)
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise SystemExit(f"{name}: another digest")
    tarfile.open(path).extractall(target, filter="data")
    (target / name.removesuffix(".crate") / ".cargo-checksum.json").write_text(json.dumps({"files": {}, "package": expected}))
EOF
  export PATH=/tmp/rustc/bin:$PATH CARGO_HOME=/tmp/cargo CARGO_NET_OFFLINE=true CARGO_INCREMENTAL=0
  mkdir -p "$CARGO_HOME"
  printf '[source.crates-io]\nreplace-with = "local"\n[source.local]\ndirectory = "/tmp/crates"\n' > "$CARGO_HOME/config.toml"
  export RUSTFLAGS="--remap-path-prefix=$work=/build --remap-path-prefix=/tmp/crates=/crates --remap-path-prefix=/tmp/rustc=/rustc"
}

rust_wheel() {
  maturin build -q --release --locked --offline --interpreter python3.12 --compatibility linux --out /out
  cargo tree --locked --offline --prefix none --edges normal,build --format '{p}|{l}' "$@" | sed 's/ (.*)|/|/; s/ (\*)$//' | sort -u > /out/libraries.txt
}

# The wheels among the inputs of this package are the tools of its build.
tools="$(sed -n 's|^.* \(.*\.whl\)$|/in/\1|p' /names)"
[ -z "$tools" ] || pip install -q --no-index --no-deps --target /tmp/tools $tools
unpack "$package" "$work"
cd "$work"
case "$package" in
  tomcat)
    # Not used: it shows that the published files, which the FHIR servers' image takes, are what the source gives.
    unset SOURCE_DATE_EPOCH       # the source has its own date
    unpack ant /tmp/ant
    base=/tmp/base
    place() { mkdir -p "$base/$2" && cp "$(file "$1")" "$base/$2/"; }
    place bnd bnd-7.5.0; place ecj ecj-4.27; place jaxrpc jaxrpc-1.1-rc4; place wsdl4j wsdl4j-1.6.3; place jakartaee-migration migration-1.0.13
    unpack commons-daemon "$base/commons-daemon-1.6.1"
    quiet /tmp/ant/bin/ant -Dbase.path="$base" -Dexecute.validate=false embed-jars
    cp output/embed/tomcat-embed-{core,el,websocket}.jar /out/ ;;
  markupsafe|msgpack)
    wheel ;;
  pytz)
    # Its own Makefile compiles IANA's zones with the program that comes with them. rsync is not here, and cp does what it is asked for.
    mkdir /tmp/shims && printf '#!/bin/sh\nexec cp -r "$2" "$3"\n' > /tmp/shims/rsync && chmod +x /tmp/shims/rsync
    PATH=/tmp/shims:$PATH quiet make build PYTHON=python PYTHON3=python IANA=./tz
    wheel ./build/dist ;;
  cffi)
    libffi
    wheel
    echo "libffi v3.8.3|MIT" > /out/libraries.txt ;;
  pyyaml)
    # Without its optional native part: PyYAML then uses its own code in Python.
    export PYYAML_FORCE_LIBYAML=0 PYYAML_FORCE_CYTHON=0
    wheel ;;
  babel)
    # Its data on languages, made by its own program from Unicode's release.
    mkdir -p cldr/cldr-47
    python -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall('cldr/cldr-47')" "$(file cldr)"
    quiet python scripts/import_cldr.py -f cldr/cldr-47/common
    wheel ;;
  dbt-core|splink)
    # Without the files for a browser and for Java, which nothing here opens (inputs.json, left_out). The result says in itself that it is this project's.
    python /recipe/leave_out.py source "$package" "$work"
    wheel
    python /recipe/leave_out.py mark "$package" /out/*.whl ;;
  rapidfuzz)
    export CXXFLAGS="$CFLAGS" CMAKE_BUILD_PARALLEL_LEVEL=$heavy CMAKE_GENERATOR=Ninja SKBUILD_BUILD_DIR=/tmp/skbuild RAPIDFUZZ_BUILD_EXTENSION=1
    export CFLAGS="$CFLAGS -ffile-prefix-map=/tmp/skbuild=." CXXFLAGS="$CXXFLAGS -ffile-prefix-map=/tmp/skbuild=."
    wheel ;;
  pydantic-core|rpds-py)
    rust
    rust_wheel ;;
  dbt-extractor)
    rust
    # The one library that is not in the registry: its commit, as Cargo.lock names it.
    unpack tree-sitter-jinja2 /tmp/crates/tree-sitter-jinja2
    echo '{"files": {}}' > /tmp/crates/tree-sitter-jinja2/.cargo-checksum.json
    printf '[source.jinja2]\ngit = "https://github.com/dbt-labs/tree-sitter-jinja2"\ntag = "v0.2.0"\nreplace-with = "local"\n' >> "$CARGO_HOME/config.toml"
    export CFLAGS="$CFLAGS -ffile-prefix-map=/tmp/crates=."
    rust_wheel ;;
  cryptography)
    openssl openssl-4
    # cffi writes a part of its code during the build: the project's own cffi.
    libffi
    mkdir /tmp/cffi && unpack cffi /tmp/cffi && pip install -q --no-deps --no-build-isolation --no-index --target /tmp/tools /tmp/cffi
    rust
    export OPENSSL_DIR=/tmp/prefix OPENSSL_STATIC=1 CFLAGS="$CFLAGS -ffile-prefix-map=/tmp/crates=."
    rust_wheel
    echo "openssl v4.1.1|Apache-2.0" >> /out/libraries.txt ;;
  duckdb)
    # Its authors' engine, with DuckLake and the PostgreSQL extension inside the package: nothing is downloaded later, and nothing is
    # loaded from a file. The versions are those that DuckDB 2.0.1 names, but for two: libpq is the last correction of the same series,
    # and OpenSSL is of the long-term series 3.5, because 3.6, which DuckDB names, has no support since 2026-11-01.
    openssl openssl-3
    for name in bison flex m4; do dpkg-deb -x "$(file $name)" /tmp/debian; done
    export PATH=/tmp/debian/usr/bin:$PATH BISON_PKGDATADIR=/tmp/debian/usr/share/bison M4=/tmp/debian/usr/bin/m4
    unpack postgresql /tmp/postgresql
    (cd /tmp/postgresql
     export CFLAGS="-O2 -fPIC -g0 -ffile-prefix-map=/tmp/postgresql=."
     quiet env CPPFLAGS=-I/tmp/prefix/include LDFLAGS=-L/tmp/prefix/lib LIBS="-lpthread -ldl" \
       ./configure --prefix=/tmp/prefix --with-openssl --without-icu --without-readline --without-zlib
     quiet make -j"$jobs" -C src/include install
     for part in "src/common install" "src/port install" "src/interfaces/libpq libpq.a"; do quiet make -j"$jobs" -C $part; done
     cd src/interfaces/libpq
     cp libpq.a /tmp/prefix/lib/
     cp libpq-fe.h libpq-events.h /tmp/prefix/include/
     mkdir -p /tmp/prefix/include/postgresql/internal
     cp libpq-int.h fe-auth-sasl.h pqexpbuffer.h /tmp/prefix/include/postgresql/internal/)
    # CMake takes one file as libpq: with all that it needs.
    (cd /tmp/prefix/lib && printf '%s\n' "create libpq-all.a" "addlib libpq.a" "addlib libpgcommon_shlib.a" "addlib libpgport_shlib.a" \
      "addlib libssl.a" "addlib libcrypto.a" save end | ar -M)
    for name in duckdb-engine ducklake duckdb-postgres croaring; do unpack $name /tmp/$name; done
    unpack database-connector /tmp/duckdb-postgres/database-connector
    for patch in /tmp/duckdb-engine/.github/patches/extensions/ducklake/*.patch; do patch -s -p1 -d /tmp/ducklake < "$patch"; done
    flags="-g0"
    for place in duckdb-engine ducklake duckdb-postgres croaring ninja tools prefix; do flags="$flags -ffile-prefix-map=/tmp/$place=."; done
    export CFLAGS="$flags -ffile-prefix-map=$work=." CXXFLAGS="$flags -ffile-prefix-map=$work=." LDFLAGS="-static-libstdc++ -static-libgcc"
    export CMAKE_GENERATOR=Ninja CMAKE_BUILD_PARALLEL_LEVEL=$heavy
    quiet cmake -S /tmp/croaring -B /tmp/croaring/b -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/tmp/prefix -DCMAKE_INSTALL_LIBDIR=lib \
      -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DENABLE_ROARING_TESTS=OFF -DROARING_USE_CPM=OFF
    quiet cmake --build /tmp/croaring/b --target install
    printf '%s\n' "duckdb_extension_load(ducklake SOURCE_DIR /tmp/ducklake EXTENSION_VERSION 08089b16dc)" \
      "duckdb_extension_load(postgres_scanner SOURCE_DIR /tmp/duckdb-postgres EXTENSION_VERSION 8b9d0bbe8d)" > /tmp/extensions.cmake
    set_() { settings+=("-Ccmake.define.$1"); }
    settings=()
    set_ DUCKDB_SOURCE_PATH=/tmp/duckdb-engine
    set_ DUCKDB_EXTENSION_CONFIGS=/tmp/extensions.cmake
    set_ "LINK_EXTENSIONS=core_functions;json;parquet;icu;ducklake;postgres_scanner"
    set_ CMAKE_PREFIX_PATH=/tmp/prefix
    set_ OPENSSL_ROOT_DIR=/tmp/prefix
    set_ OPENSSL_USE_STATIC_LIBS=TRUE
    set_ PostgreSQL_INCLUDE_DIR=/tmp/prefix/include
    set_ PostgreSQL_TYPE_INCLUDE_DIR=/tmp/prefix/include/postgresql/server
    set_ PostgreSQL_LIBRARY=/tmp/prefix/lib/libpq-all.a
    # The extension's own files ask for libpq only when it is built apart.
    set_ CMAKE_CXX_STANDARD_LIBRARIES=/tmp/prefix/lib/libpq-all.a
    quiet pip wheel --no-deps --no-build-isolation --no-index -w /out . -Cbuild-dir=/tmp/ninja "${settings[@]}" -v
    # What is missing in it would be seen only when it is loaded.
    pip install -q --no-index --no-deps --target /tmp/try /out/*.whl
    PYTHONPATH=/tmp/try python -c "
import duckdb
linked = duckdb.sql(\"SELECT extension_name FROM duckdb_extensions() WHERE install_mode = 'STATICALLY_LINKED' AND loaded\").fetchall()
assert {'ducklake', 'postgres_scanner', 'parquet', 'icu', 'json'} <= {name for name, in linked}, linked"
    # Those put in here, and those that DuckDB's authors keep in their own source and compile in.
    printf '%s\n' "croaring v4.7.1|Apache-2.0 OR MIT" "duckdb-postgres 8b9d0bbe|MIT" "ducklake 08089b16|MIT" "libpq v18.7|PostgreSQL" \
      "nanobind v3.1.0|BSD-3-Clause" "openssl v3.5.10|Apache-2.0" \
      "brotli v1.1.0|MIT" "cpp-httplib v0.53.1|MIT" "fmt v6.1.2|MIT" "jemalloc v5.3.0-196|BSD-2-Clause" "lz4 v1.9.4|BSD-2-Clause" "mbedtls v3.6.7|Apache-2.0 OR GPL-2.0-or-later" \
      "miniz v10.0.3|MIT" "utf8proc v2.9.0|MIT" "yyjson v0.9.0|MIT" "zstd v1.5.6|BSD-3-Clause OR GPL-2.0-only" > /out/libraries.txt
    # Of these the source says no version.
    (cd /tmp/duckdb-engine/third_party && ls -d concurrentqueue fast_float fastpforlib fsst hyperloglog jaro_winkler parquet pcg pdqsort re2 ska_sort \
      skiplist snappy tdigest thrift vergesort) | sed 's/$/ (in DuckDB)|see the licence file of DuckDB/' >> /out/libraries.txt
    echo "icu (in DuckDB)|Unicode-3.0" >> /out/libraries.txt ;;
esac
