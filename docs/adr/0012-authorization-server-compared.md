# ADR 0012: The authorization server, compared again (item 10.1)

- **Status:** accepted (2026-12-08): alternative 1
- **Date:** 2026-12-08
- **Decided by:** Matheus Julio de Oliveira, from the comparison below that Claude Code prepared
- **Reopens:** [ADR 0009](0009-authorization-server.md) (decision 3 of the [backlog](../backlog.md#decisions-2026-11-28): reopened without assuming either outcome)
- **Evidence:** `spikes/keycloak/probe.py` (Keycloak 26.8.2, pinned by digest), its output `data/keycloak_probe.json` (this run kept in `spikes/keycloak/results-2026-12-08.json`); the project's server read in `fhir/auth/server.py` and checked by `make fhir-security-check`

## Context

The project's authorization server (`fhir/auth/server.py`, ADR 0009) issues the tokens for both
CMS APIs:

- the Patient Access app gets SMART App Launch with PKCE and a patient context;
- providers and other payers get SMART Backend Services with signed JWT assertions.

It is a demonstration:

- its signing key lives in memory, so a restart invalidates every token;
- clients come from a file, and codes, refresh tokens and used assertion IDs live in memory;
- it has no revocation, no introspection and no key rotation;
- the member login is simulated, and there is no TLS.

Item 10.1 asks whether to keep it, hardened, or to replace it.

## What was measured

The same questions were asked of plain Keycloak (no extension) by the probe, and of the project's
server from its code and its checks:

| Question | Keycloak 26.8.2, no extension | The project's server |
|---|---|---|
| SMART v2 scope names (`system/Group.rs`, `launch/patient`) | yes, as client scopes | yes |
| Backend Services: `client_credentials` with an ES384 signed assertion | yes | yes |
| An assertion replayed (same `jti`) refused | yes | yes |
| An assertion expiring an hour ahead refused (SMART: at most 5 minutes) | **no**: accepted | yes |
| An assertion signed with another key or algorithm refused | yes | yes |
| A scope the client may not have | the whole request refused (`invalid_scope`) | left out, the rest granted (refused only when none is allowed) |
| The FHIR base as the token's audience | yes, with an audience mapper per client | yes |
| `fhirUser`, the provider's role, the payer's identifier in the token | by a hardcoded-claim mapper per client | yes |
| App Launch: PKCE S256 required | yes | yes |
| App Launch: the `aud` parameter checked against the FHIR base | **no**: a wrong `aud` still got a code | yes |
| App Launch: the patient context (`patient`) in the token response | **no**: needs an extension (SPI) | yes |
| App Launch: the member chosen at login bound to the token | **no**: needs an extension or a custom authenticator | yes (simulated login) |
| Introspection (RFC 7662) | yes, for a client in the token's audience (the gateway as a resource server) | no |
| Revocation (RFC 7009) | yes, seen by introspection | no |
| Signing key rotation, both keys in the JWKS | yes | no |
| Keys, clients and sessions across a restart | with an external database in production mode | no (memory and a file) |
| Startup | 28-31 s | 0.2 s |
| Memory | 0.9-1.0 GB | 38 MB |

Measured on one machine (WSL2), one run each. The two servers were not run under the same load.

### SMART extensions for Keycloak

From their repositories, not tried:

- Keycloak has no SMART support of its own; its maintainers discussed in 2024 finding a new home
  for the community extension ([discussion #26753](https://github.com/keycloak/keycloak/discussions/26753)).
- [zedwerks/keycloak-smart-fhir](https://github.com/zedwerks/keycloak-smart-fhir) targets EHR launch
  and supports Keycloak 26.3.5. Its upgrade to 26.8.1 ([pull request #70](https://github.com/zedwerks/keycloak-smart-fhir/pull/70))
  notes runtime validation still pending, because of private SPIs.
- The original `keycloak-extensions-for-fhir` lineage has an open upgrade to 26.7.4 in a fork
  ([gointerop pull request #1](https://github.com/gointerop/keycloak-extensions-for-fhir/pull/1)),
  not merged when checked.

### A generic OAuth server (Ory Hydra)

Not probed. By its documentation's model, Hydra delegates the login and the consent to an
application the project would write, so the SMART-specific parts would still be the project's code.

### Lessons from the Open Finance project

Item 10.1 asks for what the Open Finance API Readiness project learned. The records of that
project available here hold only its stack decisions, not lessons about authorization servers, so
none are claimed.

## Alternatives

1. **The project's server, hardened.** It keeps what it does that Keycloak cannot without an
   extension: the patient context, the `aud` check and the 5-minute assertion limit. It would add:
   - a persistent signing key with a `kid`, and rotation (the JWKS publishes the current and the
     previous key);
   - revocation (RFC 7009) and introspection (RFC 7662);
   - clients, codes, refresh tokens and used assertion IDs in the legacy database, as the export
     jobs of item 9.1 are.

   Cost: the project keeps maintaining security code, and none of it is certified.
2. **Keycloak, no extension.**
   - Mature key rotation, revocation, introspection, persistence and administration.
   - Backend Services work with configuration.
   - Patient Access would not conform to SMART App Launch: the patient context, the `aud` check and
     the patient bound to the token are missing.
   - About 30 s and 1 GB more in every CI run that starts the APIs.
3. **Keycloak with a community SMART extension.** It closes the App Launch gaps on paper. The
   extensions are EHR-launch oriented, and none has been validated on the current Keycloak, so an
   upgrade of either one could break the APIs; the project would depend on Java SPI code it does
   not maintain.
4. **A generic OAuth server (Hydra).** Its persistence and token lifecycle are mature, but the login,
   consent and SMART parts remain the project's code (not probed).

## Recommendation

**Alternative 1**, with the token lifecycle that Keycloak showed:

- a persistent, rotating signing key;
- revocation and introspection;
- persistence in the legacy database.

The gateways would check revocation through a short-lived revocation list, or by introspecting on
each request; item 10.2's negative tests settle that choice by its measured cost.

This rests on what was measured. Plain Keycloak fails three App Launch requirements the
project's server meets, and its SMART extensions are not maintained for the current version.
Keycloak's advantages are the token lifecycle features, and alternative 1 adds them. The
comparison would change if a maintained SMART extension for the current Keycloak appeared, or if
the project needed federated login, which it does not.

## Decision

Alternative 1, chosen on 2026-12-08: the project's server, hardened. Implemented in the Phase 10
pull request:

- **State in the payer's database** (`fhir/auth/store.py`, schema `smart_auth`): the signing keys,
  the clients (imported from the registration file when it changes), the codes and refresh tokens
  (kept by their SHA-256), the used assertion IDs and each access token issued.
- **Key rotation:** `make fhir-auth-rotate`; a retired key stays in the JWKS for a day, longer than
  any token it signed.
- **Revocation** (`POST /revoke`, RFC 7009), by the client a token was issued to.
- **Introspection** (`POST /introspect`, RFC 7662), for resource servers only: the gateways are
  registered as clients with that role.
- **Checks:** `make fhir-security-check` (group "token lifecycle"): a restart keeps every key and
  grant, then introspection, revocation and a rotation.

How the gateways learn of a revocation (introspection on each request, or a revocation list) is
item 10.2's.

## Consequences

- The private signing keys are stored unencrypted in the database: there is no KMS or HSM in this
  demonstration.
- The authorization server depends on the legacy database, as the gateways already do (item 9.1).
