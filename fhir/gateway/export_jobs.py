"""The $davinci-data-export jobs, kept in the payer's database (item 9.1).

Schema bulk_export of the legacy database (like pas_notify, not read by CDC):

  job     one row per export: who started it (owner, the client), on which
          gateway instance (instance, its public base), the request (group,
          parameters, export type, types), its state, the progress the status
          shows, the upstream (HAPI) job it is waiting on, the manifest or the
          error, and when it was accepted, started, ended and expires;
  output  the files of a finished job (NDJSON, bytea), served by the gateway.

States: accepted -> in-progress -> complete | error; a client's DELETE takes an
accepted, running or finished job to cancelled (its files deleted); the sweeper
takes a finished job past its expiry to expired (its files deleted). Cancelled
and expired jobs answer 404, as before; a revoked consent (a match group deleted
by the new payer) takes the group's jobs, on every instance, to error with 410.

A restart forgets nothing: a finished job keeps answering until it expires, and
a job that was accepted or running when the gateway stopped is resumed from
scratch when it starts again (its upstream job, if any, is deleted first);
attempts counts the runs. A client's cap on the exports it has running
(accepted or in progress) is checked in the database, under an advisory lock on
the instance and the client, so it holds with several threads or processes. The
same request sent twice is two jobs (Bulk Data does not ask for more).
"""

import json
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS bulk_export;
CREATE TABLE IF NOT EXISTS bulk_export.job (
    id text PRIMARY KEY, instance text NOT NULL, owner text, group_id text NOT NULL,
    request_url text NOT NULL, public_base text NOT NULL, params jsonb NOT NULL,
    kind text NOT NULL, export_type text NOT NULL, types jsonb NOT NULL,
    state text NOT NULL CHECK (state IN ('accepted', 'in-progress', 'complete', 'error', 'cancelled', 'expired')),
    progress text, attempts integer NOT NULL DEFAULT 0, upstream_poll text,
    manifest jsonb, error_status integer, error jsonb, revoked boolean NOT NULL DEFAULT false,
    accepted_at timestamptz NOT NULL DEFAULT now(), started_at timestamptz, ended_at timestamptz,
    expires_at timestamptz);
CREATE INDEX IF NOT EXISTS job_instance_owner_state ON bulk_export.job (instance, owner, state);
CREATE INDEX IF NOT EXISTS job_group ON bulk_export.job (group_id);
CREATE TABLE IF NOT EXISTS bulk_export.output (
    job_id text NOT NULL REFERENCES bulk_export.job ON DELETE CASCADE, name text NOT NULL,
    content bytea NOT NULL, PRIMARY KEY (job_id, name));
-- The members whose data a file holds (item 9.2): a file holding a member whose
-- Payer-to-Payer consent was revoked after it was written answers 410.
ALTER TABLE bulk_export.output ADD COLUMN IF NOT EXISTS members text[] NOT NULL DEFAULT '{}';
-- Every Payer-to-Payer consent revocation the gateway receives or applies (item 9.2):
-- the new payer's (one member of its match group made inactive), and each time a
-- revocation, the new payer's or the member's (received by this payer, a Consent
-- published from legacy mbr_p2p_rvk), leaves a member out of an export or makes a
-- finished export's file answer 410.
CREATE SCHEMA IF NOT EXISTS p2p_consent;
CREATE TABLE IF NOT EXISTS p2p_consent.revocation (
    id bigserial PRIMARY KEY, group_id text NOT NULL, member text NOT NULL,
    source text NOT NULL CHECK (source IN ('new-payer', 'member')), reference text,
    event text NOT NULL CHECK (event IN ('revoked', 'left-out', 'file-refused')),
    job_id text, file text, actor text, at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS revocation_once ON p2p_consent.revocation
    (group_id, member, source, event, coalesce(job_id, ''), coalesce(file, ''));
"""
ACTIVE = ("accepted", "in-progress")
FINISHED = ("complete", "error")
COLS = ("id", "instance", "owner", "group_id", "request_url", "public_base", "params", "kind", "export_type",
        "types", "state", "progress", "attempts", "upstream_poll", "manifest", "error_status", "error", "revoked",
        "accepted_at", "started_at", "ended_at", "expires_at")


class Throttled(Exception):
    def __init__(self, running: int):
        super().__init__(running)
        self.running = running


class JobStore:
    def __init__(self, dsn: str, instance: str, retention: timedelta, max_running: int):
        self.dsn, self.instance, self.retention, self.max_running = dsn, instance, retention, max_running

    def connect(self):
        import psycopg  # only the Provider Access gateway exports
        return psycopg.connect(self.dsn)

    def ensure_schema(self) -> None:
        with self.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('bulk_export'))")
            conn.execute(SCHEMA)

    def create(self, job: dict) -> None:
        """Insert an accepted job; Throttled when its client already has max_running."""
        with self.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"bulk_export|{self.instance}|{job['owner']}"])
            running = conn.execute("SELECT count(*) FROM bulk_export.job WHERE instance = %s AND owner = %s "
                                   "AND state IN ('accepted', 'in-progress')",
                                   [self.instance, job["owner"]]).fetchone()[0]
            if running >= self.max_running:
                raise Throttled(running)
            conn.execute(
                "INSERT INTO bulk_export.job (id, instance, owner, group_id, request_url, public_base, params, kind, "
                "export_type, types, state, progress) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'accepted', "
                "'queued')",
                [job["id"], self.instance, job["owner"], job["group_id"], job["request_url"], job["public_base"],
                 json.dumps(job["params"]), job["kind"], job["export_type"], json.dumps(job["types"])])

    def get(self, job_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(f"SELECT {', '.join(COLS)} FROM bulk_export.job WHERE id = %s AND instance = %s",
                               [job_id, self.instance]).fetchone()
        return dict(zip(COLS, row)) if row else None

    def state(self, job_id: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT state FROM bulk_export.job WHERE id = %s", [job_id]).fetchone()
        return row[0] if row else None

    def claim(self, job_id: str) -> bool:
        """accepted -> in-progress, for one runner."""
        with self.connect() as conn:
            return conn.execute("UPDATE bulk_export.job SET state = 'in-progress', attempts = attempts + 1, "
                                "started_at = now(), progress = 'starting' WHERE id = %s AND state = 'accepted' "
                                "RETURNING id", [job_id]).fetchone() is not None

    def set(self, job_id: str, **values) -> None:
        """progress or upstream_poll of a running job."""
        assignments = ", ".join(f"{k} = %s" for k in values)
        with self.connect() as conn:
            conn.execute(f"UPDATE bulk_export.job SET {assignments} WHERE id = %s AND state = 'in-progress'",
                         [*values.values(), job_id])

    def finish(self, job_id: str, manifest: dict | None, files: dict[str, bytes],
               error: tuple[int, dict] | None = None, members: dict[str, list[str]] | None = None) -> bool:
        """in-progress -> complete (the manifest and files) or error; False when the job was
        cancelled or revoked meanwhile (nothing written). The expiry is fixed here."""
        with self.connect() as conn:
            row = conn.execute("SELECT state FROM bulk_export.job WHERE id = %s FOR UPDATE", [job_id]).fetchone()
            if row is None or row[0] != "in-progress":
                return False
            for name, content in files.items():
                conn.execute("INSERT INTO bulk_export.output (job_id, name, content, members) VALUES (%s, %s, %s, %s)",
                             [job_id, name, content, sorted((members or {}).get(name, []))])
            conn.execute("UPDATE bulk_export.job SET state = %s, manifest = %s, error_status = %s, error = %s, "
                         "progress = NULL, upstream_poll = NULL, ended_at = now(), expires_at = now() + %s "
                         "WHERE id = %s",
                         ["error" if error else "complete", json.dumps(manifest) if manifest else None,
                          error[0] if error else None, json.dumps(error[1]) if error else None, self.retention,
                          job_id])
            return True

    def cancel(self, job_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE bulk_export.job SET state = 'cancelled', ended_at = coalesce(ended_at, now()) "
                         "WHERE id = %s AND state IN ('accepted', 'in-progress', 'complete', 'error')", [job_id])
            conn.execute("DELETE FROM bulk_export.output WHERE job_id = %s", [job_id])

    def revoke_group(self, group_id: str, error: tuple[int, dict]) -> int:
        """The group's jobs, on every instance, to error (the revocation's), their files deleted."""
        with self.connect() as conn:
            ids = [r[0] for r in conn.execute(
                "UPDATE bulk_export.job SET state = 'error', revoked = true, manifest = NULL, error_status = %s, "
                "error = %s, progress = NULL, ended_at = now(), expires_at = now() + %s "
                "WHERE group_id = %s AND state IN ('accepted', 'in-progress', 'complete', 'error') RETURNING id",
                [error[0], json.dumps(error[1]), self.retention, group_id]).fetchall()]
            if ids:
                conn.execute("DELETE FROM bulk_export.output WHERE job_id = ANY(%s)", [ids])
        return len(ids)

    def file(self, job_id: str, name: str) -> tuple[bytes, list[str]] | None:
        """A finished job's file and the members whose data it holds."""
        with self.connect() as conn:
            row = conn.execute("SELECT content, members FROM bulk_export.output WHERE job_id = %s AND name = %s",
                               [job_id, name]).fetchone()
        return (bytes(row[0]), list(row[1])) if row else None

    def audit(self, group_id: str, member: str, source: str, event: str, reference: str | None = None,
              job_id: str | None = None, file: str | None = None, actor: str | None = None) -> None:
        """A Payer-to-Payer consent revocation received or applied (p2p_consent.revocation), once."""
        with self.connect() as conn:
            conn.execute("INSERT INTO p2p_consent.revocation (group_id, member, source, reference, event, job_id, "
                         "file, actor) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                         [group_id, member, source, reference, event, job_id, file, actor])

    def sweep(self, now: datetime | None = None) -> int:
        """Finished jobs past their expiry (on this instance) to expired, their files deleted."""
        with self.connect() as conn:
            ids = [r[0] for r in conn.execute(
                "UPDATE bulk_export.job SET state = 'expired' WHERE instance = %s AND state IN ('complete', 'error') "
                "AND expires_at <= %s RETURNING id",
                [self.instance, now or datetime.now(timezone.utc)]).fetchall()]
            if ids:
                conn.execute("DELETE FROM bulk_export.output WHERE job_id = ANY(%s)", [ids])
        return len(ids)

    def interrupted(self) -> list[dict]:
        """At startup: this instance's jobs left accepted or running, back to accepted (to run
        again from scratch), with the upstream job each was waiting on."""
        with self.connect() as conn:
            rows = conn.execute(
                "UPDATE bulk_export.job j SET state = 'accepted', progress = 'queued (resumed after a restart)', "
                "upstream_poll = NULL FROM (SELECT id, upstream_poll FROM bulk_export.job WHERE instance = %s "
                "AND state IN ('accepted', 'in-progress') FOR UPDATE) old WHERE j.id = old.id "
                "RETURNING j.id, old.upstream_poll", [self.instance]).fetchall()
            if rows:
                conn.execute("DELETE FROM bulk_export.output WHERE job_id = ANY(%s)", [[r[0] for r in rows]])
        return [{"id": r[0], "upstream_poll": r[1]} for r in rows]
