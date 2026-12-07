# ADR 0007: A HAPI FHIR server behind a gateway

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-11-11 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, from options Claude Code presented with recommendations ([write-up](../write-up.md#a-fhir-api-and-prior-authorizations))
- **Sources:** pull requests [#17](https://github.com/matheusjo83/payer-data-readiness/pull/17) (HAPI FHIR, commit `39714c9`), [#19](https://github.com/matheusjo83/payer-data-readiness/pull/19) (gateway, commit `ef5db7d`), [#21](https://github.com/matheusjo83/payer-data-readiness/pull/21) (security in the gateway); [architecture.md](../architecture.md#the-fhir-api); [write-up](../write-up.md#a-fhir-api-and-prior-authorizations)

## Context

CMS-0057-F asks for APIs, and until then the project produced FHIR resources but served none. The
Provider Access and Payer-to-Payer APIs then needed Da Vinci PDex operations.

## Decision

- **HAPI FHIR 8.12.0** in Docker, loaded from the gold models by a publish step
  (`fhir/publish.py`), with search and Bulk `$export` (pull request #17).
- **A gateway** (`fhir/gateway/gateway.py`, standard library) in front of it, which implements
  the PDex operations (`$davinci-data-export`, `$bulk-member-match`, `$member-match`) and refuses
  HAPI's own `$export` (pull request #19). A second HAPI server serves the claims without
  financial data.
- Since pull request #21 the gateways verify the access tokens and decide what each caller may
  see, and the HAPI servers have no host port ([ADR 0009](0009-authorization-server.md)).

## Alternatives considered

The sources do not record which other FHIR servers, or which way of implementing the PDex
operations other than a gateway, were considered: unknown. For the enforcement of security, HAPI
interceptors were considered and not chosen ([ADR 0009](0009-authorization-server.md)).

## Consequences

- The gateway is the only way into the servers, so the policies (attribution, opt-outs, consent,
  ownership of export jobs) are written once, in Python, and checked by `make
  fhir-security-check` and the API checks.
- HAPI reuses identical searches for a minute, so the checks send `Cache-Control: no-cache`
  (pull request #17).
