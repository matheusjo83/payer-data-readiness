#!/usr/bin/env bash
# Unofficial rebuild of Synthea v4.0.0 with updated libraries. Local use only: nothing is published.
#
#   spikes/synthea/rebuild/rebuild.sh prepare WORK      with network, to four named hosts at most
#   spikes/synthea/rebuild/rebuild.sh build WORK NAME   without network; a new directory each time
#   spikes/synthea/rebuild/rebuild.sh test WORK         upstream's checkstyle and tests, without network
#   spikes/synthea/rebuild/rebuild.sh resources WORK OFFICIAL_JAR    for the second rebuild, see below
#
# REVISION=2 builds and tests the second rebuild: the same, with the simulation resources that only the official
# JAR has (official_resources.py). They stay in WORK, and are never published. The first rebuild needs none.
#
# `prepare` gets the source by its commit, the JDK and Gradle by their digests, and the dependencies of
# the lock file, checked against verification-metadata.xml. Gradle runs in the sandbox there too. To
# change a version: edit the patch, delete the two files, run `prepare`, and review what they became.
# Two builds with other names must give the same digest.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sandbox="$here/../../sandbox"
commit=0185c09ea9d10a822c6f5f3ef9bdcbcbe960c813
tree=3560f3c00eb6ae2a7e391f1d3b18241f4ce0b61f
gradle=9.2.1
gradle_sha256=72f44c9f8ebcb1af43838f45ee5c4aa9c5444898b3468ab3f4af7b6076c5bc3f
jdk=17.0.21.1_2
jdk_sha256=0b0ac5eab6db6abaec68c9913bcddb31321e5da411c45073d520d9c125e6f7b4
revision="${REVISION:-1}"
case "$revision" in 1|2) ;; *) echo "REVISION is 1 or 2" >&2; exit 2 ;; esac
jar="pdr-synthea-4.0.0-rebuild.$revision.jar"
suffix=""
[ "$revision" = 1 ] || suffix="-r$revision"

fail() { echo "Not done: $1" >&2; exit 1; }

# gradle DIR MEMORY SECONDS [run.py's options...] -- TASKS...
run_gradle() {
  local dir="$1" memory="$2" seconds="$3" options=()
  shift 3
  while [ "$1" != -- ]; do options+=("$1"); shift; done
  shift
  python3 "$sandbox/run.py" --name synthea-gradle --ro "$work/gradle-$gradle:/gradle" --ro "$work/jdk:/jdk" \
    --rw "$dir/home:$dir/home" --rw "$dir/src:$dir/src" --chdir "$dir/src" --memory "$memory" --seconds "$seconds" \
    --tasks 1024 --tmp 1G --cpus "${CPUS:-4}" --env JAVA_HOME=/jdk --env GRADLE_USER_HOME="$dir/home" \
    "${options[@]}" --report "$dir/run.json" -- /gradle/bin/gradle --no-daemon --no-build-cache --console=plain "$@"
}

copy() {   # a new directory with its own source and its own copy of the dependencies
  [ -d "$work/prepared" ] || fail "run prepare first"
  mkdir "$1"
  cp -a "$work/prepared/src" "$1/src"
  cp -a "$work/prepared/home" "$1/home"
  echo "org.gradle.jvmargs=-Xmx1500m" > "$1/home/gradle.properties"
  if [ "$revision" = 2 ]; then
    [ -d "$work/resources" ] || fail "run resources first"
    cp -rn "$work/resources/files/." "$1/src/src/main/resources/"
    sed -i "s/v4\.0\.0-pdr-rebuild\.1/v4.0.0-pdr-rebuild.2/g; s/rebuild 1 of Synthea v4\.0\.0 with updated libraries\./rebuild 2 of Synthea v4.0.0 with updated libraries and resources of the official JAR./" "$1/src/build.gradle"
    [ "$(grep -c 'rebuild[. ]2' "$1/src/build.gradle")" = 3 ] || fail "the build file does not name the revision"
  fi
}

[ $# -ge 2 ] || { sed -n '2,17p' "${BASH_SOURCE[0]}"; exit 2; }
mkdir -p "$2"
work="$(cd "$2" && pwd)"
python3 "$sandbox/run.py" --self-test > "$work/preflight.txt" || { cat "$work/preflight.txt" >&2; fail "the isolation does not hold here"; }

case "$1" in
  prepare)
    [ ! -e "$work/prepared" ] || fail "$work/prepared exists"
    mkdir "$work/prepared" "$work/prepared/home"
    git clone -q https://github.com/synthetichealth/synthea.git "$work/prepared/src"
    git -C "$work/prepared/src" checkout -q "$commit"
    [ "$(git -C "$work/prepared/src" rev-parse 'HEAD^{tree}')" = "$tree" ] || fail "another source tree"
    git -C "$work/prepared/src" apply "$here/synthea-4.0.0.patch"
    # HAPI 8 needs this code system of US Core 4 for the tests of the later versions too: the same file.
    core="$work/prepared/src/src/test/resources/structureDefinitions/r4"
    for v in 5 6 7; do cp "$core/uscore4/CodeSystem-cdcrec.json" "$core/uscore$v/"; done
    curl -sSfL -o "$work/gradle.zip" "https://services.gradle.org/distributions/gradle-$gradle-bin.zip"
    echo "$gradle_sha256  $work/gradle.zip" | sha256sum -c --quiet -
    curl -sSfL -o "$work/jdk.tar.gz" \
      "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-${jdk/_/%2B}/OpenJDK17U-jdk_x64_linux_hotspot_$jdk.tar.gz"
    echo "$jdk_sha256  $work/jdk.tar.gz" | sha256sum -c --quiet -
    python3 -I -m zipfile -e "$work/gradle.zip" "$work"
    chmod +x "$work/gradle-$gradle/bin/gradle"
    mkdir "$work/jdk"
    tar xzf "$work/jdk.tar.gz" -C "$work/jdk" --strip-components=1
    options=(--write-locks --write-verification-metadata sha256)
    if [ -f "$here/gradle.lockfile" ]; then
      cp "$here/gradle.lockfile" "$work/prepared/src/"
      cp "$here/verification-metadata.xml" "$work/prepared/src/gradle/"
      options=()
    fi
    printf 'systemProp.https.proxyHost=127.0.0.1\nsystemProp.https.proxyPort=3128\norg.gradle.jvmargs=-Xmx1500m\n' \
      > "$work/prepared/home/gradle.properties"
    python3 "$sandbox/allow_proxy.py" outside "$work/proxy.sock" "$work/proxy.log" \
      repo.maven.apache.org plugins.gradle.org plugins-artifacts.gradle.org &
    trap 'kill %1' EXIT
    sleep 1
    # Resolving the graph gets the POMs; the build and the tests, once, get the JARs.
    run_gradle "$work/prepared" 3G 900 --proxy "$work/proxy.sock" -- "${options[@]}" dependencies resolveAll
    rm -rf "$work/prepared/home/daemon"
    ;;
  resources)
    python3 -I "$here/official_resources.py" "${3:?the official JAR}" "$work/prepared/src" "$work/resources"
    ;;
  build)
    out="$work/build$suffix-${3:?a name for the build}"
    copy "$out"
    run_gradle "$out" 3G 900 -- --offline shadowJar
    mv "$out/src/build/libs/synthea-with-dependencies.jar" "$out/$jar"
    python3 -I "$here/sbom.py" "$out/src" "$out/$jar" "$out/home" $([ "$revision" = 1 ] || echo "$work/resources/manifest.json") > "$out/${jar%.jar}.cdx.json"
    (cd "$out" && sha256sum "$jar" "${jar%.jar}.cdx.json" | tee SHA256SUMS)
    ;;
  test)
    copy "$work/test$suffix"
    CPUS="${CPUS:-8}" run_gradle "$work/test$suffix" 9G 3600 -- --offline --continue checkstyleMain checkstyleTest test
    ;;
  *) fail "unknown command: $1" ;;
esac
