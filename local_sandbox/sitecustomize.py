"""Loaded by every Python process of the local context, where the kernel refuses new threads (docs/local-sandbox.md). It asks the
libraries not to try: nothing here enforces anything. The project's code is the same as everywhere."""

import ast
import concurrent.futures
import contextvars
import ctypes.util
import multiprocessing.pool
import os
import re
import sys
import threading

# As in the gateways' image (fhir/gateway/sitecustomize.py): ctypes has neither ldconfig nor a compiler to ask.
KNOWN = {"c": "libc.so.6", "pq": "libpq.so.5"}
search = ctypes.util.find_library
ctypes.util.find_library = lambda name: KNOWN.get(name) or search(name)


DEPTH = 0


def own_identity() -> object:
    """What dbt keeps its connections by. A task that runs in the thread that gave it has its own, as in a thread of its own."""
    return threading.get_ident() if DEPTH == 0 else ("task", DEPTH)


def here(function, args, kwargs):
    """Run a task now, in this thread, with a connection of its own."""
    global DEPTH
    connections = sys.modules.get("dbt.adapters.base.connections")
    if connections:
        connections.get_ident = own_identity
    DEPTH += 1
    try:
        return contextvars.copy_context().run(function, *args, **kwargs)
    finally:
        DEPTH -= 1


class Pool:
    """multiprocessing.pool.ThreadPool, for what dbt asks of it: its nodes run one after another, as with one thread."""

    def __init__(self, processes=None, initializer=None, initargs=()):
        pass

    def apply_async(self, function, args=(), kwds=None, callback=None):
        result = here(function, args, kwds or {})
        if callback:
            callback(result)

    def close(self):
        pass

    terminate = join = close


class Executor(concurrent.futures.Executor):
    """concurrent.futures.ThreadPoolExecutor, the same way."""

    def __init__(self, max_workers=None, thread_name_prefix="", initializer=None, initargs=()):
        pass

    def submit(self, function, /, *args, **kwargs):
        future = concurrent.futures.Future()
        try:
            future.set_result(here(function, args, kwargs))
        except Exception as error:
            future.set_exception(error)
        return future


multiprocessing.pool.ThreadPool = Pool
concurrent.futures.ThreadPoolExecutor = Executor

import dbt_extractor  # noqa: E402
import duckdb  # noqa: E402


def one_call(source: str) -> dict:
    """dbt_extractor's answer for `{{ ref(...) }}` or `{{ source(...) }}` alone, with constants. Its own code creates threads. For anything
    else, what it does itself with what it cannot read: dbt then takes the full way, through Jinja."""
    try:
        call = ast.parse(re.fullmatch(r"\{\{(.*)\}\}", source.strip(), re.S)[1].strip(), mode="eval").body
        names = [ast.literal_eval(a) for a in call.args]
        more = {k.arg: ast.literal_eval(k.value) for k in call.keywords}
        if not all(isinstance(n, str) for n in names) or len(names) not in (1, 2):
            raise ValueError("not names")
        if call.func.id == "source" and len(names) == 2 and not more:
            return {"refs": [], "sources": {tuple(names)}, "configs": []}
        if call.func.id == "ref" and not more.keys() - {"version", "v"} and len(more) < 2:
            package = {"package": names[0]} if len(names) == 2 else {}
            return {"refs": [{"name": names[-1], **package, **{"version": v for v in more.values()}}], "sources": set(), "configs": []}
        raise ValueError("another call")
    except (TypeError, ValueError, SyntaxError, AttributeError) as error:
        raise dbt_extractor.ExtractionError(str(error)) from error


dbt_extractor.py_extract_from_source = one_call

connect = duckdb.connect


def one_thread(database=":memory:", read_only=False, config=None, **more):
    """DuckDB with the thread that calls it, and no extension from outside. The extensions it needs are inside this project's build."""
    settings = {"threads": "1", "async_threads": "0", "autoinstall_known_extensions": "false", "allow_community_extensions": "false",
                "memory_limit": os.environ.get("PDR_DUCKDB_MEMORY_LIMIT", "3GB"),
                # A recursive query that reads Parquet in its recursive part waits for ever for another thread to read ahead.
                "disable_parquet_prefetching": "true"}
    con = connect(database, read_only=read_only, config={**settings, **(config or {})}, **more)
    # The extension for PostgreSQL keeps a thread that closes idle connections: they are closed when they are used again, or at the end.
    con.execute("LOAD postgres_scanner; SET GLOBAL pg_pool_enable_reaper_thread = false")
    return con


duckdb.connect = one_thread
