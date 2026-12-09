"""SMART on FHIR for the gateway: access token verification and scopes.

An access token is a JWT the authorization server (fhir/auth/server.py) signs
with RS256; the gateway verifies it with the server's public keys (its /jwks,
fetched again when a token names an unknown key), and requires the issuer, an
expiry in the future and, as audience, this gateway's own FHIR base, so a
token issued for one API is refused by the other.

A token the authorization server revoked (RFC 7009) is refused too (item 10.2),
by one of two modes:

  list        a revocation list: the access tokens revoked and not yet expired,
              read from the server's /revocations every LIST_SECONDS; a token is
              checked against it in memory. A revocation applies within that
              time; if the list cannot be read for STALE_SECONDS, requests are
              refused (503) rather than served on an old list.
  introspect  every request introspected (RFC 7662): a revocation applies at
              once, at the cost of a call to the server per request.

The gateway authenticates to the server as a resource server (a backend client,
gateway-<api>, with its own key).

Scopes are SMART v2 (`<context>/<type>.<permissions>`, permissions among c, r,
u, d, s), with the SMART v1 forms read, write and * understood as rs, cud and
cruds. Scopes with a query (granular scopes) are ignored: the gateway does not
apply their filter, so it does not grant them.
"""

import json
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import jwt

LIST_SECONDS = 5
STALE_SECONDS = 60
JWT_BEARER = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"

SCOPE_RE = re.compile(r"^(patient|user|system)/(\*|[A-Z][A-Za-z]+)\.(\*|read|write|c?r?u?d?s?)$")
V1_PERMISSIONS = {"read": "rs", "write": "cud", "*": "cruds"}
SMART_SECURITY_SYSTEM = "http://terminology.hl7.org/CodeSystem/restful-security-service"
OAUTH_URIS = "http://fhir-registry.smarthealthit.org/StructureDefinition/oauth-uris"


class Unauthorized(Exception):
    """No valid access token: 401 with a WWW-Authenticate challenge."""


class Token:
    def __init__(self, claims: dict):
        self.claims = claims
        self.client_id = claims.get("client_id")
        self.role = claims.get("role")              # backend clients: provider, payer or admin
        self.patient = claims.get("patient")        # Patient Access: the patient context
        self.fhir_user = claims.get("fhirUser")
        self.payer_identifier = claims.get("payer_identifier")
        self.scopes: dict[tuple[str, str], set[str]] = {}
        for scope in claims.get("scope", "").split():
            m = SCOPE_RE.match(scope)
            if m and m.group(3):
                context, rtype, perms = m.groups()
                self.scopes.setdefault((context, rtype), set()).update(V1_PERMISSIONS.get(perms, perms))

    def can(self, context: str, rtype: str, permission: str) -> bool:
        return any(permission in self.scopes.get((context, t), ()) for t in (rtype, "*"))


class RevocationUnavailable(Exception):
    """The revocation list could not be read for too long: requests are refused (503)."""


class Revocation:
    """Whether a verified token was revoked (item 10.2), by list or by introspection."""

    def __init__(self, mode: str, auth_url: str, token_audience: str, client_id: str, key_path: Path):
        self.mode, self.auth_url = mode, auth_url.rstrip("/")
        self.token_audience, self.client_id, self.key_path = token_audience, client_id, key_path
        self.revoked: set[str] = set()
        self.refreshed = 0.0
        self.lock = threading.Lock()
        if mode == "list":
            threading.Thread(target=self.poll, daemon=True).start()

    def assertion(self) -> str:
        now = int(time.time())
        return jwt.encode({"iss": self.client_id, "sub": self.client_id, "aud": self.token_audience,
                           "iat": now, "exp": now + 60, "jti": uuid.uuid4().hex},
                          self.key_path.read_bytes(), algorithm="ES384", headers={"kid": self.client_id})

    def post(self, path: str, form: dict) -> dict:
        data = urllib.parse.urlencode({"client_assertion_type": JWT_BEARER, "client_assertion": self.assertion(),
                                       **form}).encode()
        req = urllib.request.Request(f"{self.auth_url}/{path}", data=data, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())

    def refresh(self) -> bool:
        try:
            revoked = {r["jti"] for r in self.post("revocations", {})["revoked"]}
        except Exception as e:  # noqa: BLE001 - kept trying; a stale list refuses requests
            print(f"Revocation list not read: {type(e).__name__}: {e}", flush=True)
            return False
        with self.lock:
            self.revoked, self.refreshed = revoked, time.time()
        return True

    def poll(self) -> None:
        while True:
            self.refresh()
            time.sleep(LIST_SECONDS)

    def check(self, raw: str, claims: dict) -> None:
        if self.mode == "introspect":
            if not self.post("introspect", {"token": raw}).get("active"):
                raise Unauthorized("The access token was revoked or is not active")
        elif self.mode == "list":
            # A stale list (the gateway just started, or the server was away) is read once more
            # before a request is refused.
            if time.time() - self.refreshed > STALE_SECONDS and not self.refresh():
                raise RevocationUnavailable("The revocation list could not be read")
            with self.lock:
                if claims.get("jti") in self.revoked:
                    raise Unauthorized("The access token was revoked")


class Verifier:
    def __init__(self, jwks_url: str, issuer: str, audience: str, revocation: Revocation | None = None):
        self.jwks_url, self.issuer, self.audience = jwks_url, issuer.rstrip("/"), audience.rstrip("/")
        self.revocation = revocation
        self.keys: dict[str, object] = {}
        self.fetched = 0.0
        self.lock = threading.Lock()

    def key(self, kid: str | None):
        with self.lock:
            if kid not in self.keys and time.time() - self.fetched > 5:
                self.fetched = time.time()
                try:
                    with urllib.request.urlopen(self.jwks_url, timeout=10) as resp:
                        jwks = json.loads(resp.read())
                    self.keys = {k.get("kid"): jwt.PyJWK(k).key for k in jwks.get("keys", [])}
                except OSError as e:
                    raise Unauthorized(f"The authorization server's keys are not available: {e}") from e
            if kid not in self.keys:
                raise Unauthorized("The token is signed with an unknown key")
            return self.keys[kid]

    def verify(self, authorization: str | None) -> Token:
        if not authorization or not authorization.startswith("Bearer "):
            raise Unauthorized("An access token is required (Authorization: Bearer)")
        raw = authorization[len("Bearer "):].strip()
        try:
            header = jwt.get_unverified_header(raw)
            claims = jwt.decode(raw, self.key(header.get("kid")), algorithms=["RS256"], audience=self.audience,
                                issuer=self.issuer, options={"require": ["exp", "iss", "aud", "scope", "jti"]})
        except jwt.PyJWTError as e:
            raise Unauthorized(f"The access token is not valid: {e}") from e
        if self.revocation:
            self.revocation.check(raw, claims)
        return Token(claims)


def smart_configuration(auth_public: str, backend: bool) -> dict:
    """[base]/.well-known/smart-configuration (SMART App Launch 2.2)."""
    auth_public = auth_public.rstrip("/")
    config = {
        "issuer": auth_public,
        "jwks_uri": f"{auth_public}/jwks",
        "token_endpoint": f"{auth_public}/token",
        "grant_types_supported": ["client_credentials"],
        "token_endpoint_auth_methods_supported": ["private_key_jwt"],
        "token_endpoint_auth_signing_alg_values_supported": ["RS384", "ES384"],
        "scopes_supported": ["system/*.rs"],
        "capabilities": ["client-confidential-asymmetric", "permission-v2", "permission-v1"],
    }
    if not backend:
        config.update({
            "authorization_endpoint": f"{auth_public}/authorize",
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["openid", "fhirUser", "launch/patient", "offline_access", "online_access",
                                 "patient/*.rs"],
            "capabilities": ["launch-standalone", "client-public", "context-standalone-patient", "permission-patient",
                             "permission-offline", "permission-online", "permission-v2", "permission-v1",
                             "sso-openid-connect"],
        })
    return config


def security(auth_public: str, backend: bool) -> dict:
    """CapabilityStatement.rest.security: the SMART service and, for App Launch, the OAuth endpoints.

    The oauth-uris extension (deprecated by SMART 2 in favour of .well-known/smart-configuration)
    requires an authorize endpoint, which a Backend Services-only API does not have: it is left out
    there (item 11.3, close-out: with the validator reachable, Inferno's DTR and PAS kits found the
    Provider Access CapabilityStatement invalid for it). Its token endpoint is in the discovery."""
    auth_public = auth_public.rstrip("/")
    oauth = [] if backend else [{"url": OAUTH_URIS, "extension": [
        {"url": "token", "valueUri": f"{auth_public}/token"},
        {"url": "authorize", "valueUri": f"{auth_public}/authorize"}]}]
    return {**({"extension": oauth} if oauth else {}),
            "service": [{"coding": [{"system": SMART_SECURITY_SYSTEM, "code": "SMART-on-FHIR"}]}],
            "description": "SMART on FHIR: " + ("Backend Services (client credentials, private_key_jwt)" if backend
                                                else "App Launch (authorization code with PKCE), patient scopes")}
