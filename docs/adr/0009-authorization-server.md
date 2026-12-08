# ADR 0009: An authorization server written for the project, enforcement in the gateway

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-11-12 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, from alternatives Claude Code presented ([architecture.md](../architecture.md#api-security-smart-on-fhir), [README](../../README.md))
- **Sources:** pull request [#21](https://github.com/matheusjo83/payer-data-readiness/pull/21) (commit `0e491b0`); [architecture.md](../architecture.md#api-security-smart-on-fhir); [backlog](../backlog.md#phase-10--v380-security-and-conformance) item 10.1

## Context

The FHIR APIs had no authentication, and a provider's plain search could return an opted-out
member's data (only the bulk export applied opt-outs).

## Decision

- A minimal SMART authorization server (`fhir/auth/server.py`, service `fhir-auth`): SMART App
  Launch with PKCE for the Patient Access app (simulated member login), SMART Backend Services
  (`client_credentials` with a signed JWT) for providers and other payers, RS256 JWT access tokens
  per API, SMART v2 scopes.
- The policy enforced in the gateways ([ADR 0007](0007-hapi-behind-a-gateway.md)), request by
  request; a provider's plain search must name one attributed member who has not opted out.

## Alternatives considered

As architecture.md and the README record them:

- **Keycloak.** Not chosen: the SMART specifics (patient context, asymmetric client
  authentication, v2 scopes) would need custom mappers.
- **HAPI interceptors** for the enforcement. Not chosen: the gateway already implemented the PDex
  operations.
- **A server written here, enforcement in the gateway** (chosen). It covers the SMART specifics
  and starts in seconds in CI.

## Consequences

- `make fhir-security-check`: 73 checks at the time, all passing; a deliberately weakened gateway
  failed 7 (pull request #21).
- It is a demonstration server: clients in a file, keys and codes in memory, a simulated login, no
  TLS, no revocation or introspection.
- The backlog reopens this decision (item 10.1: a comparative ADR on the authorization server,
  then its implementation).
