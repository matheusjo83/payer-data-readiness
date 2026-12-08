"""Access audit of the FHIR gateways (item 10.2).

Every request a gateway answers is recorded in the payer's database, schema access_audit (outside
what CDC captures): when, which API, the client and its role, the subject (the patient in Patient
Access, the client otherwise), the method, the path and query, the status, and for a refusal the
reason. Never the token, nor any header: the token is reduced to its jti, which is enough to tie a
request to a token the authorization server issued (smart_auth.access_token) without making the
audit a store of credentials.

The rows are queued and written by one thread in batches, so a request does not wait for the
database. When the database is down they are kept in the queue (up to MAX_QUEUE, then dropped and
counted in the log): the audit is best-effort, a limitation the results record.
"""

import queue
import threading
import time

import psycopg

MAX_QUEUE = 50_000
BATCH = 500

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS access_audit;
CREATE TABLE IF NOT EXISTS access_audit.request (
    id          bigserial PRIMARY KEY,
    at          timestamptz NOT NULL,
    api         text NOT NULL,
    client_id   text,
    role        text,
    subject     text,
    token_jti   text,
    method      text NOT NULL,
    path        text NOT NULL,
    query       text,
    status      integer NOT NULL,
    reason      text,
    duration_ms double precision NOT NULL,
    remote      text
);
CREATE INDEX IF NOT EXISTS request_at ON access_audit.request (at);
CREATE INDEX IF NOT EXISTS request_client ON access_audit.request (client_id, at);
"""

COLUMNS = ("at", "api", "client_id", "role", "subject", "token_jti", "method", "path", "query", "status", "reason",
           "duration_ms", "remote")


class AccessAudit:
    def __init__(self, dsn: str, api: str):
        self.dsn, self.api = dsn, api
        self.queue: queue.Queue = queue.Queue(MAX_QUEUE)
        self.dropped = 0

    def ensure_schema(self) -> None:
        with psycopg.connect(self.dsn, autocommit=True) as con:
            con.execute("SELECT pg_advisory_lock(hashtext('access_audit schema'))")
            try:
                con.execute(SCHEMA)
            finally:
                con.execute("SELECT pg_advisory_unlock(hashtext('access_audit schema'))")

    def start(self) -> None:
        threading.Thread(target=self.writer, daemon=True).start()

    def record(self, *, client_id, role, subject, token_jti, method, path, query, status, reason, started,
               remote) -> None:
        row = (time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(started)) + f".{int(started % 1 * 1e6):06d}+00:00",
               self.api, client_id, role, subject, token_jti, method, path[:2000], (query or None) and query[:2000],
               status, (reason or None) and reason[:500], round((time.time() - started) * 1000, 2), remote)
        try:
            self.queue.put_nowait(row)
        except queue.Full:
            self.dropped += 1
            if self.dropped % 1000 == 1:
                print(f"Access audit: {self.dropped} row(s) dropped, the database is not keeping up", flush=True)

    def writer(self) -> None:
        pending: list = []
        con = None
        while True:
            try:
                pending.append(self.queue.get(timeout=1))
                while len(pending) < BATCH:
                    pending.append(self.queue.get_nowait())
            except queue.Empty:
                pass
            if not pending:
                continue
            try:
                if con is None or con.closed:
                    con = psycopg.connect(self.dsn, autocommit=True)
                with con.cursor() as cur:
                    cur.executemany(f"INSERT INTO access_audit.request ({', '.join(COLUMNS)}) "
                                    f"VALUES ({', '.join(['%s'] * len(COLUMNS))})", pending)
                pending = []
            except Exception as e:  # noqa: BLE001 - kept and retried
                print(f"Access audit not written ({len(pending)} row(s) kept): {type(e).__name__}", flush=True)
                con = None
                time.sleep(5)
