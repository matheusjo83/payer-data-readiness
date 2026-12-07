# ADR 0010: PAS notifications kept in the payer's database, with an outbox

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-11-15 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, from a design Claude Code presented (pull request #25)
- **Sources:** pull request [#25](https://github.com/matheusjo83/payer-data-readiness/pull/25) (commit `80517e3`); [architecture.md](../architecture.md#prior-authorization-exchange-da-vinci-crd-dtr-pas)

## Context

Before pull request #25 the PAS subscriptions and the record of what had been notified lived in
the gateway's memory, so a restart forgot them; a failed delivery sent the subscription to error at
once; and any http(s) URL was accepted as an endpoint.

## Decision

- A schema of its own in the legacy database, `pas_notify`, which CDC never reads: the
  subscriptions, each decision as an event once, and an outbox of deliveries written in the same
  transaction as the event. A request approved in the `$submit` answer is recorded in the same
  transaction, so it is never notified.
- Deliveries in event order per subscription; a failed one is retried after 2, 4, 8, 16, 32 and
  64 s, then the subscription goes to `error`.
- A subscription may notify only an endpoint its provider registered with the authorization
  server; any other is refused (422).

## Alternatives considered

The sources record the previous design (state in the gateway's memory) and why it was replaced;
which other designs were weighed (for example a message broker): unknown.

## Consequences

- A restart forgets nothing, and a decision made while the gateway was down is notified when it is
  back. `fhir-prior-auth-check` gained 11 checks (102 of 102); four faults put into the service made
  10 fail (pull request #25).
- The payer's legacy database holds operational state of the API, in a schema apart from the
  tables CDC captures.
