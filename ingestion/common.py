"""Shared helpers for the bronze-layer loaders."""

import time
import uuid
from contextlib import contextmanager

import duckdb

import lakehouse


def connect() -> duckdb.DuckDBPyConnection:
    con = lakehouse.connect()
    con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
    con.execute("""
        CREATE TABLE IF NOT EXISTS bronze._load_log (
            run_id      VARCHAR,
            source      VARCHAR,
            target      VARCHAR,
            row_count   BIGINT,
            started_at  TIMESTAMP,
            finished_at TIMESTAMP,
            seconds     DOUBLE,
            status      VARCHAR
        )
    """)
    # The data quality history (scripts/quality_history.py collect replaces
    # them); created here so dbt finds them before anything is collected.
    con.execute("""
        CREATE TABLE IF NOT EXISTS bronze._quality_runs (
            run_key          VARCHAR,
            run_at           TIMESTAMPTZ,
            commit           VARCHAR,
            branch           VARCHAR,
            scenario         VARCHAR,
            source           VARCHAR,
            ci_run_id        BIGINT,
            ci_event         VARCHAR,
            conclusion       VARCHAR,
            duration_seconds DOUBLE,
            metrics_from     VARCHAR,
            release          VARCHAR,
            seeds            VARCHAR,
            rules_version    VARCHAR
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS bronze._quality_metrics (
            run_key   VARCHAR,
            area      VARCHAR,
            metric    VARCHAR,
            dimension VARCHAR,
            value     DOUBLE
        )
    """)
    return con


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def log_load(con, run_id: str, source: str, target: str, row_count, started: float,
             finished: float, status: str) -> None:
    con.execute(
        "INSERT INTO bronze._load_log VALUES (?, ?, ?, ?, to_timestamp(?), to_timestamp(?), ?, ?)",
        [run_id, source, target, row_count, started, finished, finished - started, status],
    )
    print(f"[{status}] {source} -> {target} ({row_count} rows, {finished - started:.2f}s)")


@contextmanager
def logged_load(con, run_id: str, source: str, target: str):
    """Time a load step and record it in bronze._load_log (success or failure).

    These records are the raw material for the reliability metrics
    (load success rate, duration, volume).
    """
    started = time.time()
    status = "success"
    try:
        yield
    except Exception:
        status = "failed"
        raise
    finally:
        finished = time.time()
        row_count = None
        if status == "success":
            row_count = con.execute(f"SELECT count(*) FROM {target}").fetchall()[0][0]
        log_load(con, run_id, source, target, row_count, started, finished, status)
