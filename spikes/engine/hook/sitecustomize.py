"""Loaded by every Python process of pipeline_run.py, before the project's code: each DuckDB connection
gets the run's limits and brings no extension from outside, unless the code asks for its own value. The project's code
is not changed by it, and each connection is written to CONNECTIONS_LOG with the values it has."""
import json
import os
import sys

if os.environ.get("CONNECTIONS_LOG"):
    import duckdb

    _connect = duckdb.connect
    _defaults = {"autoinstall_known_extensions": "false", "autoload_known_extensions": "true",
                 "allow_community_extensions": "false", **json.loads(os.environ.get("CONNECTION_DEFAULTS", "{}"))}

    def connect(database=":memory:", read_only=False, config=None, **more):
        con = _connect(database, read_only=read_only, config={**_defaults, **(config or {})}, **more)
        values = con.execute("SELECT name, value FROM duckdb_settings() WHERE name IN ('threads', 'async_threads', "
                             "'memory_limit', 'autoinstall_known_extensions', 'autoload_known_extensions', 'TimeZone')").fetchall()
        with open(os.environ["CONNECTIONS_LOG"], "a") as f:
            f.write(json.dumps({"version": duckdb.__version__, "program": sys.argv[0] if hasattr(sys, "argv") else "", **dict(values)}) + "\n")
        return con

    duckdb.connect = connect
