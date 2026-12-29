#!/bin/bash
# Debian's own libxml2 source, with one correction that Debian has not published for this release and Ubuntu has for the same
# version of the library (legacy_db/Dockerfile). Its tests run here: they need no network.
#   build_libxml2.sh PARTS OUT
set -euo pipefail
parts=$1 out=$2
export LC_ALL=C.UTF-8 SOURCE_DATE_EPOCH=1700000000
mkdir /tmp/source /tmp/ubuntu
tar xf "$parts/source.tar.xz" -C /tmp/source --strip-components 1
tar xf "$parts/debian.tar.xz" -C /tmp/source
tar xf "$parts/ubuntu.tar.xz" -C /tmp/ubuntu
cd /tmp/source
grep -v '^#' debian/patches/series | while read -r name; do patch -s -p1 < "debian/patches/$name"; done
patch -s -p1 < "$(grep -l "^From $CORRECTION" /tmp/ubuntu/debian/patches/*.patch)"
# The generated files are newer than what the patches touched: there is no automake here, and none is needed.
touch aclocal.m4; sleep 1; touch configure config.h.in; find . -name Makefile.in -exec touch {} +
export DEB_BUILD_MAINT_OPTIONS=hardening=+all DEB_CFLAGS_MAINT_APPEND="-O3 -g0" DEB_LDFLAGS_MAINT_APPEND=-Wl,--no-as-needed
eval "$(dpkg-buildflags --export=sh)"
./configure -q --prefix=/usr --libdir=/usr/lib/x86_64-linux-gnu --with-history --without-python --disable-static > /dev/null
make -j4 > /tmp/make.log 2>&1 || { tail -20 /tmp/make.log; exit 1; }
for name in testrecurse testapi testlimits testdict; do
  make -s "$name" > /dev/null 2>&1
  "./$name" > "/tmp/$name.log" 2>&1 || { tail -20 "/tmp/$name.log"; exit 1; }
done
# Debian's archive leaves out the data of one test, that of the threads: it is the only one that may fail.
make -s runtest > /dev/null 2>&1; ./runtest > /tmp/runtest.log 2>&1 || true
tail -n 1 /tmp/runtest.log | grep -q '^Total 508 tests, 1 errors, 0 leaks$' && grep -q 'test/threads/.* failed' /tmp/runtest.log \
  || { tail -20 /tmp/runtest.log; exit 1; }
strip --strip-unneeded -o "$out/libxml2.so.2.9.14" .libs/libxml2.so.2.9.14
