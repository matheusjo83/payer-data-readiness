#!/bin/bash
# PostgreSQL and wal2json from their authors' source, with only what this project uses (legacy_db/Dockerfile). No network.
#   build_postgres.sh PARTS OUT
# Left out, with the libraries each one brings: TLS (no service asks for it: the databases answer on this machine and on
# Docker's networks only; passwords are still by SCRAM), compression, LDAP, Kerberos, PAM, SELinux, systemd, XML, ICU, JIT (LLVM), Perl, Python and Tcl,
# readline, and the additional modules (contrib). Text is ordered by the system's library, as before.
set -euo pipefail
parts=$1 out=$2
export LC_ALL=C.UTF-8 SOURCE_DATE_EPOCH=1700000000
mkdir /tmp/postgres /tmp/wal2json /tmp/locales /tmp/dash
tar xf "$parts/postgresql.tar.bz2" -C /tmp/postgres --strip-components 1 --no-same-owner
tar xf "$parts/wal2json.tar.gz" -C /tmp/wal2json --strip-components 1 --no-same-owner
tar xf "$parts/dash.tar.gz" -C /tmp/dash --strip-components 1 --no-same-owner
cd /tmp/postgres
# The options of protection are Debian's for this package.
export CFLAGS="-O2 -g0 -fstack-protector-strong -fstack-clash-protection -Wformat -Werror=format-security -fcf-protection -fno-omit-frame-pointer"
export CPPFLAGS="-D_FORTIFY_SOURCE=2" LDFLAGS="-Wl,-z,relro -Wl,-z,now"
# The socket's place is Debian's too.
sed -i 's|^#define DEFAULT_PGSOCKET_DIR .*|#define DEFAULT_PGSOCKET_DIR "/var/run/postgresql"|' src/include/pg_config_manual.h
grep -q 'PGSOCKET_DIR "/var/run' src/include/pg_config_manual.h
./configure -q --prefix=/usr/local/pgsql --without-icu --without-readline --without-zlib --disable-rpath
make -s -j"$(nproc)" > /tmp/make.log 2>&1 || { tail -30 /tmp/make.log; exit 1; }
make -s install DESTDIR="$out" > /dev/null
export PATH="$out/usr/local/pgsql/bin:$PATH"
cd /tmp/wal2json
make -s USE_PGXS=1 > /tmp/wal2json.log 2>&1 || { tail -30 /tmp/wal2json.log; exit 1; }
strip --strip-unneeded -o /tmp/wal2json.so wal2json.so
cd "$out/usr/local/pgsql"
# To develop with, not to run: headers, static libraries, the regression tests' programs, and pg_config's makefiles.
rm -r include lib/pgxs lib/pkgconfig lib/*.a
rm -f bin/ecpg lib/libecpg* lib/libpgtypes*
find bin lib -type f -exec strip --strip-unneeded {} +
sed -i "s/^#listen_addresses = 'localhost'/listen_addresses = '*'/" share/postgresql.conf.sample
grep -q "^listen_addresses = '\*'" share/postgresql.conf.sample
mkdir -p "$out/legacy/usr/local/pgsql/lib"
cp /tmp/wal2json.so "$out/legacy/usr/local/pgsql/lib/wal2json.so"
# The order of text of the databases made until now, en_US.utf8: the same rules, whatever the release of the base image's C library.
dpkg-deb -x "$parts/locales.deb" /tmp/locales
mkdir -p "$out/usr/lib/locale"
I18NPATH=/tmp/locales/usr/share/i18n localedef -i en_US -f UTF-8 --no-archive "$out/usr/lib/locale/en_US.utf8"
# The shell that initdb and pg_ctl call.
cd /tmp/dash
{ ./configure --prefix=/usr && make -j"$(nproc)"; } > /tmp/dash.log 2>&1 || { tail -30 /tmp/dash.log; exit 1; }
mkdir -p "$out/usr/bin" "$out/usr/share/doc/dash"
strip -o "$out/usr/bin/dash" src/dash && ln -s dash "$out/usr/bin/sh"
cp COPYING "$out/usr/share/doc/dash/copyright"
mkdir -p "$out/usr/share/doc/postgresql" "$out/usr/share/doc/wal2json"
cp /tmp/postgres/COPYRIGHT "$out/usr/share/doc/postgresql/copyright"
cp /tmp/wal2json/LICENSE "$out/usr/share/doc/wal2json/copyright"
