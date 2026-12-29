"""Where the C library and libpq are, for psycopg. ctypes asks ldconfig or a compiler for a library by its short name, and the
gateways' image has neither, so it gets the two names that are needed here and answers the rest as before."""

import ctypes.util

KNOWN = {"c": "libc.so.6", "pq": "libpq.so.5"}
search = ctypes.util.find_library
ctypes.util.find_library = lambda name: KNOWN.get(name) or search(name)
