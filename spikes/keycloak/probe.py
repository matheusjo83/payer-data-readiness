"""Keycloak probe for item 10.1: what plain Keycloak covers of the SMART flows this project uses.

Starts Keycloak (pinned by digest) in a throwaway container, configures a realm through the admin
REST API, and tries, without any extension:

  Backend Services   a confidential client authenticated with a signed JWT (ES384, as the
                     project's provider and payer clients), SMART v2 scopes as client scopes,
                     the FHIR base as audience; assertion replay, a far expiry and a wrong key;
                     token introspection (RFC 7662), revocation (RFC 7009), signing key rotation.
  App Launch         a public client with PKCE (S256), the member logging in on Keycloak's form,
                     the scope launch/patient: is the patient context (`patient`) in the token
                     response, as SMART requires? Is the `aud` parameter checked?

It measures the startup time and the container's memory. Nothing of the project is used or
changed (its own keys are generated here). Writes data/keycloak_probe.json.

Usage:
    python spikes/keycloak/probe.py [--keep]
"""

import argparse
import base64
import hashlib
import html
import http.cookiejar
import json
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

IMAGE = "quay.io/keycloak/keycloak:26.8.2@sha256:b12c63c23040beff917078db3d32acfefae21383dc96362cd4b47dd7a9e3ec43"
CONTAINER = "pdr-keycloak-probe"
PORT = 8180
BASE = f"http://localhost:{PORT}"
REALM = "pdr"
TOKEN_URL = f"{BASE}/realms/{REALM}/protocol/openid-connect/token"
FHIR_BASE = "http://localhost:8092/fhir"
REDIRECT = "http://localhost:9999/callback"
OUT = Path(__file__).resolve().parents[2] / "data" / "keycloak_probe.json"

results: list[dict] = []


def record(area: str, question: str, outcome: str, detail="") -> None:
    results.append({"area": area, "question": question, "outcome": outcome, "detail": detail})
    print(f"[{outcome:>13}] {area}: {question}" + (f" ({detail})" if detail else ""), flush=True)


def call(method: str, url: str, data=None, token=None, form=False, opener=None):
    headers = {}
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with (opener or urllib.request.build_opener()).open(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw and r.headers.get_content_type() == "application/json" else raw)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def admin_token() -> str:
    _, body = call("POST", f"{BASE}/realms/master/protocol/openid-connect/token",
                   {"grant_type": "password", "client_id": "admin-cli", "username": "admin",
                    "password": "admin"}, form=True)
    return body["access_token"]


def assertion(client_id: str, key, alg="ES384", exp_seconds=240, jti=None) -> str:
    now = int(time.time())
    return jwt.encode({"iss": client_id, "sub": client_id, "aud": TOKEN_URL, "exp": now + exp_seconds,
                       "iat": now, "jti": jti or str(uuid.uuid4())}, key, algorithm=alg)


def backend_token(client_id, key, scope, **kw):
    return call("POST", TOKEN_URL, {"grant_type": "client_credentials", "scope": scope,
                                     "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                                     "client_assertion": assertion(client_id, key, **kw)}, form=True)


def claims(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def memory_mb() -> float:
    out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", CONTAINER],
                         capture_output=True, text=True).stdout.split("/")[0].strip()
    num = float(re.match(r"[\d.]+", out).group())
    return round(num * (1024 if "GiB" in out else 1 if "MiB" in out else 1 / 1024), 1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true", help="leave the container running")
    args = ap.parse_args()
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    started = time.time()
    subprocess.run(["docker", "run", "-d", "--name", CONTAINER, "-p", f"{PORT}:8080",
                    "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin", "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD=admin",
                    IMAGE, "start-dev"], check=True, capture_output=True)
    facts = {"image": IMAGE}
    try:
        while True:
            try:
                if call("GET", f"{BASE}/realms/master")[0] == 200:
                    break
            except OSError:
                pass
            if time.time() - started > 300:
                raise SystemExit("Keycloak did not start in 5 minutes")
            time.sleep(1)
        facts["startup_seconds"] = round(time.time() - started, 1)
        facts["memory_mb_idle"] = memory_mb()
        tok = admin_token()
        A = f"{BASE}/admin/realms"
        call("POST", A, {"realm": REALM, "enabled": True, "accessTokenLifespan": 300}, tok)

        # --- SMART v2 scopes as client scopes -------------------------------------------------
        scope_names = ["system/Group.rs", "system/Patient.rs", "system/ExplanationOfBenefit.rs",
                       "patient/Patient.rs", "patient/ExplanationOfBenefit.rs", "launch/patient", "fhirUser"]
        ids = {}
        for name in scope_names:
            status, _ = call("POST", f"{A}/{REALM}/client-scopes",
                             {"name": name, "protocol": "openid-connect",
                              "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "false"}},
                             tok)
            ids[name] = next((s["id"] for s in call("GET", f"{A}/{REALM}/client-scopes", token=tok)[1]
                              if s["name"] == name), None)
        record("scopes", "SMART v2 scope names (system/Group.rs, launch/patient) accepted as client scopes",
               "yes" if all(ids.values()) else "no", f"{sum(1 for v in ids.values() if v)}/{len(ids)} created")

        # --- Backend Services -----------------------------------------------------------------
        key = ec.generate_private_key(ec.SECP384R1())
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
        jwk.update({"kid": "probe-1", "use": "sig", "alg": "ES384"})
        cid = "provider-probe"
        status, _ = call("POST", f"{A}/{REALM}/clients", {
            "clientId": cid, "publicClient": False, "serviceAccountsEnabled": True, "standardFlowEnabled": False,
            "directAccessGrantsEnabled": False, "clientAuthenticatorType": "client-jwt",
            "attributes": {"use.jwks.string": "true", "jwks.string": json.dumps({"keys": [jwk]}),
                           "use.jwks.url": "false", "token.endpoint.auth.signing.alg": "ES384"},
            "protocolMappers": [{"name": "fhir-audience", "protocol": "openid-connect",
                                 "protocolMapper": "oidc-audience-mapper",
                                 "config": {"included.custom.audience": FHIR_BASE, "access.token.claim": "true"}},
                                # Keycloak introspects a token only for a client in its audience: the
                                # gateway, as a resource server, is that client.
                                {"name": "gateway-audience", "protocol": "openid-connect",
                                 "protocolMapper": "oidc-audience-mapper",
                                 "config": {"included.client.audience": "fhir-gateway",
                                            "access.token.claim": "true"}}],
        }, tok)
        client_uuid = call("GET", f"{A}/{REALM}/clients?clientId={cid}", token=tok)[1][0]["id"]
        for name in ("system/Group.rs", "system/Patient.rs"):
            call("PUT", f"{A}/{REALM}/clients/{client_uuid}/optional-client-scopes/{ids[name]}", {}, tok)

        status, body = backend_token(cid, key, "system/Group.rs system/Patient.rs")
        ok = status == 200
        record("backend", "client_credentials with a signed JWT (ES384) assertion", "yes" if ok else "no",
               f"HTTP {status}" + ("" if ok else f": {body}"))
        if ok:
            c = claims(body["access_token"])
            granted = set(c.get("scope", "").split())
            record("backend", "the SMART scopes asked for are granted and in the token",
                   "yes" if {"system/Group.rs", "system/Patient.rs"} <= granted else "no", c.get("scope", ""))
            aud = c.get("aud")
            record("backend", "the FHIR base as the token's audience (audience mapper)",
                   "yes" if FHIR_BASE in (aud if isinstance(aud, list) else [aud]) else "no", str(aud))
            record("backend", "token lifetime 5 minutes as configured", "yes" if c["exp"] - c["iat"] == 300 else "no",
                   f"{c['exp'] - c['iat']} s")
            record("backend", "SMART fhirUser / role claims for the provider", "needs configuration",
                   "a hardcoded-claim mapper per client; no SMART-specific claim")
            access = body["access_token"]
        status, body = backend_token(cid, key, "system/Group.rs system/ExplanationOfBenefit.rs")
        granted = set(claims(body["access_token"]).get("scope", "").split()) if status == 200 else set()
        record("backend", "a scope the client may not have is left out (not granted)",
               "yes" if status == 200 and "system/ExplanationOfBenefit.rs" not in granted
               else ("refused" if status != 200 else "no"), f"HTTP {status}, granted {sorted(granted)}")
        status, body = backend_token(cid, key, "system/Group.rs system/Patient.rs")
        jti = str(uuid.uuid4())
        s1, _ = backend_token(cid, key, "system/Group.rs", jti=jti)
        s2, b2 = backend_token(cid, key, "system/Group.rs", jti=jti)
        record("backend", "an assertion replayed (same jti) is refused", "yes" if s1 == 200 and s2 != 200 else "no",
               f"HTTP {s1} then {s2}")
        s, b = backend_token(cid, key, "system/Group.rs", exp_seconds=3600)
        record("backend", "an assertion expiring an hour ahead is refused (SMART: at most 5 minutes)",
               "yes" if s != 200 else "no", f"HTTP {s}")
        other = ec.generate_private_key(ec.SECP384R1())
        s, _ = backend_token(cid, other, "system/Group.rs")
        record("backend", "an assertion signed with another key is refused", "yes" if s != 200 else "no", f"HTTP {s}")
        s, _ = backend_token(cid, rsa.generate_private_key(public_exponent=65537, key_size=2048), "system/Group.rs",
                             alg="RS384")
        record("backend", "an assertion with another algorithm (RS384, unregistered key) is refused",
               "yes" if s != 200 else "no", f"HTTP {s}")

        # --- Introspection, revocation, rotation ---------------------------------------------
        # The gateway as a confidential client of its own (a resource server), created before the
        # tokens below so the audience mapper can name it.
        gateway_secret = secrets.token_urlsafe(24)
        call("POST", f"{A}/{REALM}/clients", {"clientId": "fhir-gateway", "publicClient": False,
                                              "secret": gateway_secret, "standardFlowEnabled": False,
                                              "serviceAccountsEnabled": False}, tok)
        s, b = backend_token(cid, key, "system/Group.rs system/Patient.rs")
        access = b["access_token"]
        auth = {"client_id": "fhir-gateway", "client_secret": gateway_secret}
        s, b = call("POST", f"{TOKEN_URL}/introspect",
                    {**auth, "token": access}, form=True)
        record("lifecycle", "introspection (RFC 7662) of a live token: active",
               "yes" if s == 200 and isinstance(b, dict) and b.get("active") else "no",
               f"HTTP {s}, {json.dumps(b)[:200] if isinstance(b, dict) else b[:200]}")
        s, b = call("POST", f"{BASE}/realms/{REALM}/protocol/openid-connect/revoke",
                    {"client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                     "client_assertion": assertion(cid, key), "token": access, "token_type_hint": "access_token"}, form=True)
        s2, b2 = call("POST", f"{TOKEN_URL}/introspect",
                      {**auth, "token": access}, form=True)
        record("lifecycle", "revocation (RFC 7009) of an access token, then introspection: inactive",
               "yes" if s == 200 and isinstance(b2, dict) and b2.get("active") is False else "no",
               f"revoke HTTP {s}, then active={b2.get('active') if isinstance(b2, dict) else b2}")
        record("lifecycle", "a revoked self-contained JWT still verifies offline (the gateways verify by JWKS)",
               "limitation", "revocation reaches only who introspects; a gateway verifying the signature alone "
                             "accepts it until it expires")
        s, b = backend_token(cid, key, "system/Group.rs")
        before = claims(b["access_token"]) if s == 200 else {}
        old_kid = jwt.get_unverified_header(b["access_token"])["kid"] if s == 200 else None
        realm_id = call("GET", f"{A}/{REALM}", token=tok)[1]["id"]
        call("POST", f"{A}/{REALM}/components", {
            "name": "rsa-rotated", "providerId": "rsa-generated", "providerType": "org.keycloak.keys.KeyProvider",
            "parentId": realm_id, "config": {"priority": ["200"], "keySize": ["2048"], "algorithm": ["RS256"]}}, tok)
        s, b = backend_token(cid, key, "system/Group.rs")
        new_kid = jwt.get_unverified_header(b["access_token"])["kid"] if s == 200 else None
        jwks = call("GET", f"{BASE}/realms/{REALM}/protocol/openid-connect/certs")[1]
        kids = {k["kid"] for k in jwks["keys"] if k.get("use") == "sig" and k.get("alg") == "RS256"}
        record("lifecycle", "signing key rotation: new tokens with the new key, both keys in the JWKS",
               "yes" if new_kid and new_kid != old_kid and {old_kid, new_kid} <= kids else "no",
               f"{len(kids)} RS256 keys published")
        record("lifecycle", "keys, clients and sessions persist across a restart", "needs configuration",
               "start-dev uses an embedded H2 file; production mode needs an external database (PostgreSQL)")

        # --- App Launch (public client, PKCE) ------------------------------------------------
        call("POST", f"{A}/{REALM}/clients", {
            "clientId": "member-app", "publicClient": True, "standardFlowEnabled": True,
            "directAccessGrantsEnabled": False, "redirectUris": [REDIRECT],
            "attributes": {"pkce.code.challenge.method": "S256"}}, tok)
        app_uuid = call("GET", f"{A}/{REALM}/clients?clientId=member-app", token=tok)[1][0]["id"]
        for name in ("launch/patient", "patient/Patient.rs", "fhirUser"):
            call("PUT", f"{A}/{REALM}/clients/{app_uuid}/optional-client-scopes/{ids[name]}", {}, tok)
        call("POST", f"{A}/{REALM}/users", {"username": "m0000001", "enabled": True, "email": "m@example.org",
                                            "emailVerified": True, "firstName": "Probe", "lastName": "Member",
                                            "attributes": {"patient": ["Patient/M0000001"]},
                                            "credentials": [{"type": "password", "value": "probe",
                                                             "temporary": False}]}, tok)

        def authorize(pkce=True, aud=FHIR_BASE):
            class LocalPolicy(http.cookiejar.DefaultCookiePolicy):
                # Keycloak marks its login cookies Secure; on http://localhost browsers send them
                # anyway (a secure context), Python's cookie jar does not.
                def return_ok_secure(self, cookie, request):
                    return True
            jar = http.cookiejar.CookieJar(LocalPolicy())

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
            verifier = secrets.token_urlsafe(48)
            q = {"response_type": "code", "client_id": "member-app", "redirect_uri": REDIRECT,
                 "scope": "openid launch/patient patient/Patient.rs fhirUser", "state": "s1", "aud": aud}
            if pkce:
                q.update(code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                         .rstrip(b"=").decode(), code_challenge_method="S256")
            s, page = call("GET", f"{BASE}/realms/{REALM}/protocol/openid-connect/auth?{urllib.parse.urlencode(q)}",
                           opener=opener)
            text = page.decode() if isinstance(page, bytes) else str(page)
            m = re.search(r'action="([^"]+)"', text)
            if s != 200 or not m:
                return s, None, verifier, text[:300]
            req = urllib.request.Request(html.unescape(m.group(1)), method="POST",
                                         data=urllib.parse.urlencode({"username": "m0000001",
                                                                      "password": "probe"}).encode(),
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            try:
                opener.open(req, timeout=30)
                return 200, None, verifier, "no redirect"
            except urllib.error.HTTPError as e:
                loc = e.headers.get("Location", "")
                code = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("code", [None])[0]
                return e.code, code, verifier, loc[:200]

        s, code, verifier, info = authorize(pkce=False)
        record("app launch", "an authorization request without PKCE is refused (S256 required)",
               "yes" if code is None else "no", f"HTTP {s}")
        s, code, verifier, info = authorize()
        good_login = code is not None
        s2, code2, _, info2 = authorize(aud="http://evil.example/fhir")
        record("app launch", "the SMART `aud` parameter is checked against the FHIR base",
               "inconclusive" if not good_login else ("no" if code2 else "yes"),
               "the login with the right aud failed too" if not good_login else
               ("a wrong aud still got a code: Keycloak ignores the parameter" if code2 else info2))
        if code:
            s, body = call("POST", TOKEN_URL, {"grant_type": "authorization_code", "code": code,
                                               "redirect_uri": REDIRECT, "client_id": "member-app",
                                               "code_verifier": verifier}, form=True)
            record("app launch", "authorization code with PKCE, the member logging in on Keycloak's form",
                   "yes" if s == 200 else "no", f"HTTP {s}")
            if s == 200:
                record("app launch", "the patient context (`patient`) in the token response, as SMART requires",
                       "yes" if "patient" in body else "no",
                       "absent: plain Keycloak adds no parameter to the token response; a claim inside the "
                       "token needs a user-attribute mapper, and the response parameter an extension (SPI)")
                c = claims(body["access_token"])
                record("app launch", "launch/patient and patient/Patient.rs granted in the token",
                       "yes" if {"launch/patient", "patient/Patient.rs"} <= set(c.get("scope", "").split()) else "no",
                       c.get("scope", ""))
                record("app launch", "a patient picker / the member chosen at login bound to the token",
                       "no", "would need an extension (SPI) or a custom authenticator")
        else:
            record("app launch", "authorization code with PKCE, the member logging in on Keycloak's form", "no",
                   f"HTTP {s}: {info}")
        facts["memory_mb_after"] = memory_mb()
    finally:
        if not args.keep:
            subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"facts": facts, "results": results}, indent=2))
    print(json.dumps(facts, indent=1))
    print(f"Written to {OUT}")


if __name__ == "__main__":
    main()
