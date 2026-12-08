"""SMART authorization server for the FHIR APIs (service fhir-auth, port 8093).

A minimal authorization server for the two SMART flows the CMS APIs use. It is
a demonstration, not a production identity provider: clients are registered in
a file, signing keys live in memory, and the member login is simulated.

  Patient Access (SMART App Launch 2.2, standalone launch)
      GET  /authorize   authorization code request with PKCE (S256 required),
                        `aud` the Patient Access FHIR base. Shows a login form.
      POST /authorize   the member logs in with their member ID and birth date
                        (a stand-in for the payer's member portal), checked
                        against the Patient Access FHIR server; a redirect to the
                        app with a one-time code (60 s).
      POST /token       grant_type=authorization_code: the code and the PKCE
                        verifier for an access token with the patient context
                        (`patient`), an `id_token` with `fhirUser` when openid
                        and fhirUser were asked for, and a refresh token with
                        offline_access or online_access;
                        grant_type=refresh_token: a new access token (the refresh
                        token is rotated).

  Provider Access and Payer-to-Payer (SMART Backend Services)
      POST /token       grant_type=client_credentials with a signed JWT
                        (client_assertion, RS384 or ES384) checked against the
                        public key registered for the client: iss = sub = the
                        client, aud = this token endpoint, exp at most 5 minutes
                        ahead, a jti never seen before.

  POST /revoke          token revocation (RFC 7009): an access token or a refresh
                        token, by the client it was issued to (a backend client
                        authenticated with its assertion, the public app by its
                        client_id); 200 even for an unknown token.
  POST /introspect      token introspection (RFC 7662), for resource servers only (a
                        backend client registered with role resource-server: the
                        gateways): active, with the token's claims, or active false
                        for one expired, revoked, not issued here or badly signed.

  POST /revocations     the access tokens revoked and not yet expired ({"revoked":
                        [{"jti", "exp", "revoked"}]}, those revoked after `since`),
                        for resource servers only: the gateways' revocation list.

  GET  /jwks            the public keys that sign the access tokens (RS256): the
                        current one and those retired less than a day ago; the FHIR
                        gateways verify tokens with them.

State (item 10.1, ADR 0012): the signing keys, the clients, codes, refresh tokens,
used assertion IDs and the access tokens issued live in the payer's database
(schema smart_auth, fhir/auth/store.py), so a restart invalidates nothing and
several instances could share them. `--rotate-key` makes a new signing key and
retires the current one, which stays published until every token it signed has
expired (make fhir-auth-rotate).

Scopes are SMART v2 (patient/ExplanationOfBenefit.rs, system/Group.rs, ...); a
client gets the scopes it asked for that its registration allows, and a request
with none of them is refused (invalid_scope). The access token is a JWT for
the FHIR base of one API (`aud`): its claims carry the scopes, the client, the
patient context, and for a backend client its role (provider or payer), the
provider it acts for (`fhirUser`, Organization/<id>) or the payer's identifier.

Clients are registered in a JSON file (`--clients`, written by fhir/auth/clients.py),
imported into the database whenever it changes. Each client has: client_id, api
(patient-access or provider-access), type (public: the Patient Access app,
with redirect_uris; backend: with jwks, its public keys), scopes (the ones it
may get), and for a backend client role, fhirUser or payer_identifier.

Usage:
    python fhir/auth/server.py [--port 8093] [--clients data/fhir_auth/clients.json]
        [--public-url http://localhost:8093] [--patient-fhir http://localhost:8090/fhir] [--dsn DSN]
    python fhir/auth/server.py --rotate-key [--dsn DSN]
"""

import argparse
import base64
import hashlib
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import sys

import jwt

sys.path.insert(0, str(Path(__file__).resolve().parent))  # run with python -I in the container
from store import AuthStore  # noqa: E402

ACCESS_TOKEN_SECONDS = 300
KEYS_CACHE_SECONDS = 5
CODE_SECONDS = 60
REFRESH_TOKEN_SECONDS = 24 * 3600
ASSERTION_MAX_SECONDS = 300
ASSERTION_ALGORITHMS = ["RS384", "ES384"]
JWT_BEARER = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
MEMBER_ID_SYSTEM = "https://payer-data-readiness.example/member-id"


class OAuthError(Exception):
    """An OAuth error response (RFC 6749 section 5.2)."""

    def __init__(self, error: str, description: str, status: int = 400):
        super().__init__(description)
        self.error, self.description, self.status = error, description, status


RESOURCE_SCOPE = re.compile(r"^(patient|user|system)/(\*|[A-Z][A-Za-z]+)\.(\*|read|write|c?r?u?d?s?)$")
V1_PERMISSIONS = {"read": "rs", "write": "cud", "*": "cruds"}


def within(requested: str, allowed: set[str]) -> bool:
    """Whether a requested scope is one the client may get: listed, or a resource scope
    narrower than a listed one (same context, the same type or *, fewer permissions)."""
    if requested in allowed:
        return True
    m = RESOURCE_SCOPE.match(requested)
    if not m or not m.group(3):
        return False
    context, rtype, perms = m.groups()
    perms = set(V1_PERMISSIONS.get(perms, perms))
    for scope in allowed:
        a = RESOURCE_SCOPE.match(scope)
        if a and a.group(1) == context and a.group(2) in (rtype, "*") \
                and perms <= set(V1_PERMISSIONS.get(a.group(3), a.group(3))):
            return True
    return False


def b64url_sha256(text: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()


class Clients:
    """The registered clients: the registration file imported into the database when it
    changes, then read from the database (at most every few seconds)."""

    def __init__(self, path: Path, store: AuthStore):
        self.path, self.store, self.mtime, self.by_id, self.read = path, store, None, {}, 0.0
        self.lock = threading.Lock()

    def get(self, client_id: str | None) -> dict | None:
        with self.lock:
            try:
                mtime = self.path.stat().st_mtime
            except FileNotFoundError:
                mtime = None
            if mtime is not None and mtime != self.mtime:
                self.store.import_clients(json.loads(self.path.read_text())["clients"])
                self.mtime, self.read = mtime, 0.0
            if time.time() - self.read > KEYS_CACHE_SECONDS:
                self.by_id, self.read = self.store.clients(), time.time()
            return self.by_id.get(client_id or "")


class Authority:
    def __init__(self, public_url: str, clients: Clients, audiences: dict, patient_fhir: str, store: AuthStore):
        self.public_url = public_url.rstrip("/")
        self.token_url = f"{self.public_url}/token"
        self.clients, self.audiences, self.patient_fhir = clients, audiences, patient_fhir.rstrip("/")
        self.store = store
        self.keys, self.keys_read = [], 0.0
        self.lock = threading.Lock()

    # --- keys and tokens ---------------------------------------------------------

    def signing_keys(self) -> list:
        """(kid, private key, current), the current key first; read again every few seconds,
        so a rotation by another process is picked up."""
        with self.lock:
            if time.time() - self.keys_read > KEYS_CACHE_SECONDS or not self.keys:
                self.keys, self.keys_read = self.store.signing_keys(), time.time()
            return self.keys

    def jwks(self) -> dict:
        keys = []
        for kid, key, _ in self.signing_keys():
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
            keys.append({**jwk, "kid": kid, "alg": "RS256", "use": "sig"})
        return {"keys": keys}

    def sign(self, claims: dict) -> str:
        kid, key, _ = self.signing_keys()[0]
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})

    def verify_own(self, token: str, verify_exp: bool = True) -> dict | None:
        """The claims of an access token this server signed (any published key), else None."""
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.PyJWTError:
            return None
        for k, key, _ in self.signing_keys():
            if k == kid:
                try:
                    return jwt.decode(token, key.public_key(), algorithms=["RS256"], issuer=self.public_url,
                                      options={"verify_aud": False, "verify_exp": verify_exp,
                                               "require": ["exp", "iss", "jti"]})
                except jwt.PyJWTError:
                    return None
        return None

    def granted(self, client: dict, requested: str) -> list[str]:
        allowed = set(client.get("scopes", []))
        scopes = [s for s in requested.split() if within(s, allowed)]
        if not scopes:
            raise OAuthError("invalid_scope", f"None of the requested scopes is allowed for {client['client_id']}")
        return scopes

    def access_token(self, client: dict, scopes: list[str], sub: str, extra: dict) -> dict:
        now = int(time.time())
        # A client may be registered with a shorter lifetime (token_seconds): the failure
        # check's, whose tokens expire in seconds (item 9.4).
        seconds = int(client.get("token_seconds", ACCESS_TOKEN_SECONDS))
        claims = {"iss": self.public_url, "aud": self.audiences[client["api"]], "sub": sub,
                  "client_id": client["client_id"], "scope": " ".join(scopes), "api": client["api"],
                  "iat": now, "exp": now + seconds, "jti": uuid.uuid4().hex, **extra}
        self.store.issued(claims["jti"], client["client_id"], sub, now, now + seconds)
        return {"access_token": self.sign(claims), "token_type": "Bearer", "expires_in": seconds,
                "scope": " ".join(scopes)}

    # --- Patient Access: authorization code with PKCE ------------------------------

    def check_authorize(self, q: dict) -> dict:
        """The authorization request, checked; errors that cannot go back to the app raise OAuthError."""
        client = self.clients.get(q.get("client_id"))
        if not client or client.get("type") != "public":
            raise OAuthError("unauthorized_client", "Unknown client_id")
        if q.get("redirect_uri") not in client.get("redirect_uris", []):
            raise OAuthError("invalid_request", "redirect_uri is not registered for this client")
        problems = []
        if q.get("response_type") != "code":
            problems.append(("unsupported_response_type", "response_type must be code"))
        if q.get("aud", "").rstrip("/") != self.audiences["patient-access"]:
            problems.append(("invalid_request", f"aud must be {self.audiences['patient-access']}"))
        if q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
            problems.append(("invalid_request", "PKCE with code_challenge_method=S256 is required"))
        if not q.get("state"):
            problems.append(("invalid_request", "state is required"))
        if problems:
            raise RedirectError(q["redirect_uri"], q.get("state"), *problems[0])
        try:
            scopes = self.granted(client, q.get("scope", ""))
        except OAuthError as e:
            raise RedirectError(q["redirect_uri"], q.get("state"), e.error, e.description) from e
        return {"client": client, "scopes": scopes, "redirect_uri": q["redirect_uri"], "state": q["state"],
                "code_challenge": q["code_challenge"]}

    def find_member(self, member_id: str, birth_date: str) -> str | None:
        """The Patient id of the member with this member ID and birth date, from the Patient Access server."""
        query = urllib.parse.urlencode({"identifier": f"{MEMBER_ID_SYSTEM}|{member_id}"})
        req = urllib.request.Request(f"{self.patient_fhir}/Patient?{query}", headers={"Accept": "application/fhir+json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                bundle = json.loads(resp.read())
        except (urllib.error.URLError, json.JSONDecodeError):
            return None
        found = [e["resource"] for e in bundle.get("entry", []) if e["resource"].get("birthDate") == birth_date]
        return found[0]["id"] if len(found) == 1 else None

    def issue_code(self, request: dict, patient: str) -> str:
        code = secrets.token_urlsafe(32)
        self.store.put_code(code, {**request, "patient": patient}, time.time() + CODE_SECONDS)
        return code

    def token_from_code(self, form: dict) -> dict:
        grant = self.store.take_code(form.get("code", ""))
        if not grant or grant["expires"] < time.time():
            raise OAuthError("invalid_grant", "The code is unknown, used or expired")
        client = grant["client"]
        if form.get("client_id") != client["client_id"] or form.get("redirect_uri") != grant["redirect_uri"]:
            raise OAuthError("invalid_grant", "client_id or redirect_uri differ from the authorization request")
        if b64url_sha256(form.get("code_verifier", "")) != grant["code_challenge"]:
            raise OAuthError("invalid_grant", "The PKCE code_verifier does not match the code_challenge")
        return self.patient_tokens(client, grant["scopes"], grant["patient"])

    def patient_tokens(self, client: dict, scopes: list[str], patient: str) -> dict:
        extra = {"patient": patient} if "launch/patient" in scopes else {}
        if "fhirUser" in scopes:
            extra["fhirUser"] = f"{self.audiences['patient-access']}/Patient/{patient}"
        response = {**self.access_token(client, scopes, f"Patient/{patient}", extra), **({"patient": patient}
                                                                                          if "patient" in extra else {})}
        if "openid" in scopes and "fhirUser" in scopes:
            now = int(time.time())
            response["id_token"] = self.sign({"iss": self.public_url, "aud": client["client_id"],
                                              "sub": f"Patient/{patient}", "fhirUser": extra["fhirUser"],
                                              "iat": now, "exp": now + ACCESS_TOKEN_SECONDS})
        if "offline_access" in scopes or "online_access" in scopes:
            refresh = secrets.token_urlsafe(32)
            self.store.put_refresh(refresh, client["client_id"], {"scopes": scopes, "patient": patient},
                                   time.time() + REFRESH_TOKEN_SECONDS)
            response["refresh_token"] = refresh
        return response

    def token_from_refresh(self, form: dict) -> dict:
        grant = self.store.take_refresh(form.get("refresh_token", ""))
        if not grant or grant["client_id"] != form.get("client_id"):
            raise OAuthError("invalid_grant", "The refresh token is unknown, used, revoked, expired or not this "
                                              "client's")
        client = self.clients.get(grant["client_id"])
        scopes = grant["scopes"]
        if form.get("scope"):
            narrower = [s for s in form["scope"].split() if s in scopes]
            if not narrower:
                raise OAuthError("invalid_scope", "A refreshed token cannot have scopes the original grant lacks")
            scopes = narrower
        return self.patient_tokens(client, scopes, grant["patient"])

    # --- Backend Services: client credentials with a signed JWT ---------------------

    def token_from_assertion(self, form: dict) -> dict:
        client = self.authenticate_backend(form)
        scopes = self.granted(client, form.get("scope", ""))
        extra = {"role": client["role"]}
        if client.get("fhirUser"):
            extra["fhirUser"] = client["fhirUser"]
        if client.get("payer_identifier"):
            extra["payer_identifier"] = client["payer_identifier"]
        return self.access_token(client, scopes, client["client_id"], extra)

    def authenticate_backend(self, form: dict) -> dict:
        """The backend client a signed assertion (private_key_jwt) authenticates."""
        if form.get("client_assertion_type") != JWT_BEARER or not form.get("client_assertion"):
            raise OAuthError("invalid_client", f"client_assertion_type must be {JWT_BEARER}", 401)
        assertion = form["client_assertion"]
        try:
            unverified = jwt.decode(assertion, options={"verify_signature": False})
            header = jwt.get_unverified_header(assertion)
        except jwt.PyJWTError as e:
            raise OAuthError("invalid_client", f"The client assertion is not a JWT: {e}", 401) from e
        client = self.clients.get(unverified.get("iss"))
        if not client or client.get("type") != "backend":
            raise OAuthError("invalid_client", "Unknown client", 401)
        if header.get("alg") not in ASSERTION_ALGORITHMS:
            raise OAuthError("invalid_client", f"The assertion must be signed with {ASSERTION_ALGORITHMS}", 401)
        keys = [k for k in client["jwks"]["keys"] if not header.get("kid") or k.get("kid") == header["kid"]]
        claims = None
        for key in keys:
            try:
                claims = jwt.decode(assertion, jwt.PyJWK(key).key, algorithms=[header["alg"]], audience=self.token_url,
                                    options={"require": ["iss", "sub", "aud", "exp", "jti"]})
                break
            except jwt.InvalidSignatureError:
                continue
            except jwt.PyJWTError as e:
                raise OAuthError("invalid_client", f"The client assertion is not valid: {e}", 401) from e
        if claims is None:
            raise OAuthError("invalid_client", "The client assertion signature does not verify", 401)
        if claims["sub"] != claims["iss"]:
            raise OAuthError("invalid_client", "iss and sub of the assertion must both be the client_id", 401)
        if claims["exp"] > time.time() + ASSERTION_MAX_SECONDS:
            raise OAuthError("invalid_client", "The assertion expires more than 5 minutes ahead", 401)
        if not self.store.first_use_of_assertion(f"{claims['iss']}|{claims['jti']}", claims["exp"]):
            raise OAuthError("invalid_client", "The assertion jti was already used", 401)
        return client

    # --- Revocation (RFC 7009) and introspection (RFC 7662) -------------------------

    def authenticate_any(self, form: dict) -> dict:
        """A backend client by its assertion, or the public app by its client_id (RFC 7009 2.1)."""
        if form.get("client_assertion"):
            return self.authenticate_backend(form)
        client = self.clients.get(form.get("client_id"))
        if not client or client.get("type") != "public":
            raise OAuthError("invalid_client", "Client authentication failed", 401)
        return client

    def revoke(self, form: dict) -> None:
        client = self.authenticate_any(form)
        token = form.get("token", "")
        if not token:
            raise OAuthError("invalid_request", "token is required")
        # The hint only orders the lookups (RFC 7009 2.1); a token of another client is left
        # alone, and the answer is 200 either way, so it says nothing about other clients' tokens.
        claims = self.verify_own(token, verify_exp=False)
        if claims and claims.get("client_id") == client["client_id"]:
            self.store.revoke_access(claims["jti"], client["client_id"])
        elif not claims:
            self.store.revoke_refresh(token, client["client_id"])

    def resource_server(self, form: dict) -> dict:
        client = self.authenticate_backend(form)
        if client.get("role") != "resource-server":
            raise OAuthError("invalid_client", "Only a resource server may introspect tokens or read revocations", 403)
        return client

    def revocations(self, form: dict) -> dict:
        """The access tokens revoked and not yet expired (item 10.2: a gateway's revocation list)."""
        self.resource_server(form)
        return {"revoked": self.store.revoked_since(float(form.get("since") or 0))}

    def introspect(self, form: dict) -> dict:
        self.resource_server(form)
        claims = self.verify_own(form.get("token", ""))
        state = self.store.access_state(claims["jti"]) if claims else None
        if not claims or state is None or state[1]:
            return {"active": False}
        return {"active": True, "token_type": "Bearer",
                **{k: claims[k] for k in ("scope", "client_id", "sub", "aud", "iss", "exp", "iat", "jti", "patient",
                                          "fhirUser", "role", "payer_identifier") if k in claims}}


class RedirectError(Exception):
    """An authorization error sent back to the app's redirect URI."""

    def __init__(self, redirect_uri: str, state: str | None, error: str, description: str):
        super().__init__(description)
        self.location = redirect_uri + "?" + urllib.parse.urlencode(
            {"error": error, "error_description": description, **({"state": state} if state else {})})


LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Member login</title></head>
<body><h1>Sign in to share your health plan data</h1>
<p>{client} asks for: {scopes}</p>{error}
<form method="post" action="/authorize">{hidden}
<label>Member ID <input name="member_id" autocomplete="off"></label>
<label>Birth date <input name="birth_date" placeholder="YYYY-MM-DD"></label>
<button name="decision" value="allow">Sign in and allow</button>
<button name="decision" value="deny">Deny</button>
</form></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "payer-fhir-auth"
    authority: Authority = None

    def send(self, status: int, body: dict | str, headers: dict | None = None) -> None:
        data = (json.dumps(body) if isinstance(body, dict) else body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json" if isinstance(body, dict) else "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def form(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        return {k: v[0] for k, v in urllib.parse.parse_qs(body, keep_blank_values=True).items()}

    def login_page(self, request: dict, params: dict, error: str = "", status: int = 200) -> None:
        hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                         for k, v in params.items() if k in ("client_id", "redirect_uri", "response_type", "scope",
                                                             "state", "aud", "code_challenge",
                                                             "code_challenge_method"))
        self.send(status, LOGIN_PAGE.format(client=html.escape(request["client"].get("name", request["client"]
                                                                                    ["client_id"])),
                                            scopes=html.escape(" ".join(request["scopes"])),
                                            error=f"<p role=alert>{html.escape(error)}</p>" if error else "",
                                            hidden=hidden))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        try:
            if parsed.path == "/jwks":
                return self.send(200, self.authority.jwks())
            if parsed.path == "/authorize":
                params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                return self.login_page(self.authority.check_authorize(params), params)
            self.send(404, {"error": "not_found"})
        except RedirectError as e:
            self.send(302, "", {"Location": e.location})
        except OAuthError as e:
            self.send(e.status, {"error": e.error, "error_description": e.description})

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        form = self.form()
        try:
            if path == "/authorize":
                request = self.authority.check_authorize(form)
                if form.get("decision") != "allow":
                    raise RedirectError(request["redirect_uri"], request["state"], "access_denied",
                                        "The member did not allow access")
                patient = self.authority.find_member(form.get("member_id", ""), form.get("birth_date", ""))
                if patient is None:
                    return self.login_page(request, form, "Member ID and birth date do not match a member", 401)
                code = self.authority.issue_code(request, patient)
                location = request["redirect_uri"] + "?" + urllib.parse.urlencode(
                    {"code": code, "state": request["state"]})
                return self.send(302, "", {"Location": location})
            if path == "/token":
                grant = form.get("grant_type")
                if grant == "authorization_code":
                    return self.send(200, self.authority.token_from_code(form))
                if grant == "refresh_token":
                    return self.send(200, self.authority.token_from_refresh(form))
                if grant == "client_credentials":
                    return self.send(200, self.authority.token_from_assertion(form))
                raise OAuthError("unsupported_grant_type", f"grant_type {grant} is not supported")
            if path == "/revoke":
                self.authority.revoke(form)
                return self.send(200, {})
            if path == "/introspect":
                return self.send(200, self.authority.introspect(form))
            if path == "/revocations":
                return self.send(200, self.authority.revocations(form))
            self.send(404, {"error": "not_found"})
        except RedirectError as e:
            self.send(302, "", {"Location": e.location})
        except OAuthError as e:
            self.send(e.status, {"error": e.error, "error_description": e.description})

    def log_message(self, fmt, *args) -> None:
        print(f"{self.address_string()} {fmt % args}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8093)
    ap.add_argument("--clients", default=os.environ.get("AUTH_CLIENTS", "data/fhir_auth/clients.json"))
    ap.add_argument("--public-url", default=os.environ.get("AUTH_PUBLIC_URL", "http://localhost:8093"))
    ap.add_argument("--patient-access-aud", default=os.environ.get("PATIENT_ACCESS_URL", "http://localhost:8090/fhir"))
    ap.add_argument("--provider-access-aud", default=os.environ.get("PROVIDER_ACCESS_URL",
                                                                   "http://localhost:8092/fhir"))
    ap.add_argument("--patient-fhir", default=os.environ.get("PATIENT_FHIR_UPSTREAM", "http://localhost:8090/fhir"),
                    help="Patient Access FHIR server the member login is checked against")
    ap.add_argument("--dsn", default=os.environ.get("LEGACY_PG_DSN", "host=localhost port=5433 dbname=payer_legacy "
                                                                     "user=legacy password=legacy"),
                    help="the payer's database, where the keys, clients and grants are kept (schema smart_auth)")
    ap.add_argument("--rotate-key", action="store_true", help="make a new signing key, retire the current one, exit")
    args = ap.parse_args()
    store = AuthStore(args.dsn)
    for attempt in range(60):  # the database may still be starting
        try:
            store.ensure_schema()
            break
        except Exception as e:  # noqa: BLE001
            if attempt == 59:
                raise
            print(f"Waiting for the database: {type(e).__name__}", flush=True)
            time.sleep(2)
    if args.rotate_key:
        old, new = store.rotate_key()
        print(f"Signing key {new} now signs; {old or 'no key'} retired (still published for a day)")
        return
    Handler.authority = Authority(args.public_url, Clients(Path(args.clients), store),
                                  {"patient-access": args.patient_access_aud.rstrip("/"),
                                   "provider-access": args.provider_access_aud.rstrip("/")}, args.patient_fhir, store)
    Handler.authority.signing_keys()
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"SMART authorization server on port {args.port}, issuer {args.public_url}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
