"""The SMART authorization server's state in the payer's database (item 10.1, ADR 0012).

Schema smart_auth in the legacy database, outside what CDC captures:

  signing_key     the RS256 keys that sign the tokens: the newest one not retired signs, a
                  retired one stays in the JWKS for RETIRED_KEY_SECONDS, longer than any token
                  it signed lives, so a rotation invalidates nothing
  client          the registered clients, imported from the registration file (clients.py
                  writes it) whenever it changes; the server reads them from here
  grant_code      authorization codes, single use, kept by their SHA-256 (never in clear)
  refresh_token   refresh tokens, by their SHA-256, rotated on use, revocable
  assertion_jti   the client assertions' jti until they expire (no replay, across restarts)
  access_token    each access token issued (jti, client, subject, expiry) and when it was
                  revoked: what introspection and revocation work from

The private keys are stored unencrypted: a demonstration without a KMS or HSM (a limitation the
results record).
"""

import hashlib
import json
import time
import uuid

import psycopg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

RETIRED_KEY_SECONDS = 24 * 3600 + 600  # past the longest-lived token (refresh tokens are opaque; ids 5 min)

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS smart_auth;
CREATE TABLE IF NOT EXISTS smart_auth.signing_key (
    kid         text PRIMARY KEY,
    private_pem text NOT NULL,
    created     timestamptz NOT NULL DEFAULT now(),
    retired     timestamptz
);
CREATE TABLE IF NOT EXISTS smart_auth.client (
    client_id    text PRIMARY KEY,
    registration jsonb NOT NULL,
    updated      timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS smart_auth.grant_code (
    code_hash text PRIMARY KEY,
    grant_data jsonb NOT NULL,
    expires   double precision NOT NULL
);
CREATE TABLE IF NOT EXISTS smart_auth.refresh_token (
    token_hash text PRIMARY KEY,
    client_id  text NOT NULL,
    grant_data jsonb NOT NULL,
    expires    double precision NOT NULL,
    used       timestamptz,
    revoked    timestamptz
);
CREATE TABLE IF NOT EXISTS smart_auth.assertion_jti (
    key     text PRIMARY KEY,
    expires double precision NOT NULL
);
CREATE TABLE IF NOT EXISTS smart_auth.access_token (
    jti       text PRIMARY KEY,
    client_id text NOT NULL,
    subject   text NOT NULL,
    issued    double precision NOT NULL,
    expires   double precision NOT NULL,
    revoked   timestamptz
);
CREATE INDEX IF NOT EXISTS access_token_expires ON smart_auth.access_token (expires);
"""


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class AuthStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def connect(self):
        return psycopg.connect(self.dsn, autocommit=True)

    def ensure_schema(self) -> None:
        with self.connect() as con:
            con.execute("SELECT pg_advisory_lock(hashtext('smart_auth schema'))")
            try:
                con.execute(SCHEMA)
            finally:
                con.execute("SELECT pg_advisory_unlock(hashtext('smart_auth schema'))")

    # --- signing keys -------------------------------------------------------------------

    def signing_keys(self) -> list[tuple[str, object, bool]]:
        """(kid, private key, current) for the keys to publish: the current one first, then those
        retired less than RETIRED_KEY_SECONDS ago. Creates the first key when there is none."""
        with self.connect() as con:
            rows = con.execute(
                "SELECT kid, private_pem, retired IS NULL FROM smart_auth.signing_key "
                "WHERE retired IS NULL OR retired > now() - make_interval(secs => %s) "
                "ORDER BY retired IS NULL DESC, created DESC", (RETIRED_KEY_SECONDS,)).fetchall()
            if not any(current for _, _, current in rows):
                con.execute("SELECT pg_advisory_lock(hashtext('smart_auth key'))")
                try:
                    if not con.execute("SELECT 1 FROM smart_auth.signing_key WHERE retired IS NULL").fetchone():
                        self._insert_key(con)
                finally:
                    con.execute("SELECT pg_advisory_unlock(hashtext('smart_auth key'))")
                return self.signing_keys()
        return [(kid, serialization.load_pem_private_key(pem.encode(), password=None), current)
                for kid, pem, current in rows]

    @staticmethod
    def _insert_key(con) -> str:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        kid = uuid.uuid4().hex[:16]
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        con.execute("INSERT INTO smart_auth.signing_key (kid, private_pem) VALUES (%s, %s)", (kid, pem))
        return kid

    def rotate_key(self) -> tuple[str | None, str]:
        """A new signing key; the one it replaces is retired (still published for a while).
        Returns (the retired kid, the new kid)."""
        with self.connect() as con:
            with con.transaction():
                con.execute("SELECT pg_advisory_xact_lock(hashtext('smart_auth key'))")
                old = con.execute("UPDATE smart_auth.signing_key SET retired = now() WHERE retired IS NULL "
                                  "RETURNING kid").fetchall()
                new = self._insert_key(con)
        return (old[0][0] if old else None), new

    # --- clients ------------------------------------------------------------------------

    def import_clients(self, clients: list[dict]) -> None:
        """The registration file's clients become the stored ones (the absent ones removed)."""
        with self.connect() as con:
            with con.transaction():
                con.execute("SELECT pg_advisory_xact_lock(hashtext('smart_auth clients'))")
                ids = [c["client_id"] for c in clients]
                con.execute("DELETE FROM smart_auth.client WHERE NOT (client_id = ANY(%s))", (ids,))
                with con.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO smart_auth.client (client_id, registration) VALUES (%s, %s) "
                        "ON CONFLICT (client_id) DO UPDATE SET registration = EXCLUDED.registration, updated = now() "
                        "WHERE smart_auth.client.registration IS DISTINCT FROM EXCLUDED.registration",
                        [(c["client_id"], json.dumps(c)) for c in clients])

    def clients(self) -> dict[str, dict]:
        with self.connect() as con:
            return {cid: reg for cid, reg in con.execute("SELECT client_id, registration FROM smart_auth.client")}

    # --- codes, refresh tokens, assertions ----------------------------------------------

    def put_code(self, code: str, grant: dict, expires: float) -> None:
        with self.connect() as con:
            con.execute("INSERT INTO smart_auth.grant_code VALUES (%s, %s, %s)", (digest(code), json.dumps(grant), expires))

    def take_code(self, code: str) -> dict | None:
        """The grant of a code, which can be taken once."""
        with self.connect() as con:
            row = con.execute("DELETE FROM smart_auth.grant_code WHERE code_hash = %s RETURNING grant_data, expires",
                              (digest(code),)).fetchone()
            con.execute("DELETE FROM smart_auth.grant_code WHERE expires < %s", (time.time() - 3600,))
        return {**row[0], "expires": row[1]} if row else None

    def put_refresh(self, token: str, client_id: str, grant: dict, expires: float) -> None:
        with self.connect() as con:
            con.execute("INSERT INTO smart_auth.refresh_token (token_hash, client_id, grant_data, expires) "
                        "VALUES (%s, %s, %s, %s)", (digest(token), client_id, json.dumps(grant), expires))

    def take_refresh(self, token: str) -> dict | None:
        """The grant of a refresh token not used, revoked or expired; it is used up (rotation)."""
        with self.connect() as con:
            row = con.execute("UPDATE smart_auth.refresh_token SET used = now() WHERE token_hash = %s "
                              "AND used IS NULL AND revoked IS NULL AND expires > %s "
                              "RETURNING client_id, grant_data", (digest(token), time.time())).fetchone()
        return {**row[1], "client_id": row[0]} if row else None

    def first_use_of_assertion(self, key: str, expires: float) -> bool:
        """Whether this assertion jti was never seen (recorded until it expires)."""
        with self.connect() as con:
            con.execute("DELETE FROM smart_auth.assertion_jti WHERE expires < %s", (time.time(),))
            return con.execute("INSERT INTO smart_auth.assertion_jti VALUES (%s, %s) ON CONFLICT DO NOTHING "
                               "RETURNING 1", (key, expires)).fetchone() is not None

    # --- access tokens: issue, revoke, introspect -----------------------------------------

    def issued(self, jti: str, client_id: str, subject: str, issued: float, expires: float) -> None:
        with self.connect() as con:
            con.execute("INSERT INTO smart_auth.access_token VALUES (%s, %s, %s, %s, %s, NULL)",
                        (jti, client_id, subject, issued, expires))
            con.execute("DELETE FROM smart_auth.access_token WHERE expires < %s", (time.time() - 3600,))

    def revoke_access(self, jti: str, client_id: str) -> bool:
        with self.connect() as con:
            return con.execute("UPDATE smart_auth.access_token SET revoked = coalesce(revoked, now()) "
                               "WHERE jti = %s AND client_id = %s RETURNING 1", (jti, client_id)).fetchone() is not None

    def revoke_refresh(self, token: str, client_id: str) -> bool:
        with self.connect() as con:
            return con.execute("UPDATE smart_auth.refresh_token SET revoked = coalesce(revoked, now()) "
                               "WHERE token_hash = %s AND client_id = %s RETURNING 1",
                               (digest(token), client_id)).fetchone() is not None

    def access_state(self, jti: str) -> tuple[bool, bool] | None:
        """(known, revoked) of an access token, None when never issued here."""
        with self.connect() as con:
            row = con.execute("SELECT revoked IS NOT NULL FROM smart_auth.access_token WHERE jti = %s",
                              (jti,)).fetchone()
        return (True, row[0]) if row else None

    def revoked_since(self, since: float) -> list[dict]:
        """Access tokens revoked since `since` and not yet expired (the gateways' revocation list)."""
        with self.connect() as con:
            rows = con.execute("SELECT jti, expires, extract(epoch FROM revoked)::float8 FROM smart_auth.access_token "
                               "WHERE revoked IS NOT NULL AND expires > %s AND revoked > to_timestamp(%s) "
                               "ORDER BY revoked", (time.time(), since)).fetchall()
        return [{"jti": j, "exp": int(e), "revoked": r} for j, e, r in rows]
