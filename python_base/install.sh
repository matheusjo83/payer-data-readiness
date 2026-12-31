#!/bin/bash
# Python and the packages of one lock file as a directory tree for an image that has no shell and no package manager.
#   install.sh ARCHIVE_OF_PYTHON LOCK TARGET [WHEELS]
# The archive is python-build-standalone's, whose build has a signed statement of origin. What a service does not use goes:
# pip, Tcl/Tk and IDLE, curses, readline, SQLite and the tests of the interpreter.
set -euo pipefail
archive=$1 lock=$2 target=$3 wheels=${4:-}
mkdir -p "$target/usr/local"
tar xzf "$archive" -C "$target/usr/local" --strip-components 1 --no-same-owner
"$target/usr/local/bin/python3.12" -I -m pip install --no-cache-dir --disable-pip-version-check --no-deps --no-compile --only-binary :all: \
  --require-hashes ${wheels:+--find-links "$wheels"} -r "$lock"
cd "$target/usr/local"
rm -rf include share lib/pkgconfig lib/libtcl* lib/tcl* lib/tk* lib/itcl* lib/thread* lib/libncurses* lib/libpython*
cd lib/python3.12
rm -rf ensurepip idlelib tkinter turtledemo turtle.py lib2to3 curses sqlite3 test site-packages/pip site-packages/pip-*.dist-info config-3.12-* \
  EXTERNALLY-MANAGED
rm -f lib-dynload/{_curses,_curses_panel,_tkinter,_sqlite3,_dbm,readline,_xxtestfuzz,xxsubtype,ossaudiodev,_crypt}.*.so
cd "$target/usr/local/bin"
find . -mindepth 1 ! -name 'python*' -delete
rm -f python*-config
