# Computational baseline: what was compared, and how

The state of the whole is **NOT SHOWN EQUIVALENT**, until every row under *Not shown* has its evidence. The runs are
those of the [plan](phase-13-plan.md); the data is one synthetic population (556 people, 609,078 FHIR records). What
is accepted here is accepted **provisionally, for what this project uses**.

| Run | Generator | Engine | State |
|---|---|---|---|
| E1 | official | DuckDB 1.5.6 | the control |
| E2a | rebuilt from the public source | DuckDB 1.5.6 | not accepted: other data |
| E2b | rebuilt, with the official simulation resources; local only | DuckDB 1.5.6 | functional equivalence, in this scope |
| E3a | the files of E1 | DuckDB 2.0.1 | experimental computational compatibility |
| E3b | the files of E2b | DuckDB 2.0.1 | the same |

## Kinds of comparison

The 246 tables are 123 of the lakehouse, before and after a batch of changes.

| Kind | What it covers | E2b with E1 | E3a with E1 | E3b with E2b |
|---|---|---|---|---|
| Bytes | 24 generated files | 23 equal; `Patient` differs in the version of the generator | the same files | the same files |
| Content, every row and column | 198 tables | 198 equal | 190 equal, and 8 but for the scores | 190 equal, and 8 but for the scores |
| Count, with the content compared apart | 48 tables: the 24 bronze copies of the FHIR files, twice | equal counts; content equal, but for that version in 556 `Patient` rows | equal counts and content | equal counts and content |
| dbt | 402 nodes, then 53, then 402 | same results | same results | same results |
| Identity decisions | links, clusters, reviews, duplicates | equal | equal | equal |

The bronze copies were counted by the comparison itself, and their content was compared later, in the final state of
each run: 609,078 rows by digest, without the load's own time and identifier.

**Metadata that varies, and is left out or explained:** the time and the identifier of each load; and `_lsn`, the position in
PostgreSQL's log, which also differs between two runs of one engine.

**FHIR servers and gateways on DuckDB 2.0.1:** every check of the project passed, with the pinned versions ([plan](phase-13-plan.md#with-the-fhir-servers-and-the-pins-2026-12-28)).

## Differences of number

| | |
|---|---|
| Where | the match weight and probability of Splink, in 8 tables: 1,310 of 3,206 pairs, and 92 of 130 pairs of the duplicates' model |
| Largest difference seen | 1.8e-14 in the weight, 3.1e-15 in the probability |
| Distance of the nearest probability to a threshold | 0.0047 to 0.95 and 0.0084 to 0.50: more than 10¹² times the difference |
| Exact ties of the best candidate | 3 cardholders, in both engines; the member ID decides |
| Cause | the order of the rows in sums of `DOUBLE`, and how 1.5.6 reads long decimal literals ([shown](phase-13-plan.md#5-duckdb-201-on-the-pipeline-e3-2026-12-27)) |

**No tolerance is set.** The raw scores are kept, and the comparison reports every difference in them. These numbers are of
one dataset: another one can have a score closer to a threshold. For other data, what has to be shown is that no pair changes
side, and by how much the nearest one is away; a small difference is not enough.

## Not compared, or not shown

| Left out | Why |
|---|---|
| The two JARs as a whole | only FHIR R4 in NDJSON with these settings was compared; the RIF exporter of the rebuild fails ([plan](phase-13-plan.md#the-exporter-that-fails-in-the-rebuild)) |
| 10 and 30 times the volume, on other data | one dataset was compared at each factor, on `fc6d630`: no decision differs, with [one accepted deviation](phase-13-approval.md#result-of-the-two-campaigns-2026-12-29) in a number that is shown |
| ARM64 | every pinned package, extension and tool is for x86-64 |
| S3 | not tried. A lost answer to a `COMMIT`, on local files, does the same on both engines ([plan](phase-13-plan.md#a-lost-answer-to-a-commit-2026-12-28)) |
| 38 questions about CPT, and 27 about systems the server does not have | asked and **not checked**: they are not counted as valid ([plan](phase-13-plan.md#preparation-with-network-work-without-it)) |
| Who built the third-party programs | [section 8 of the plan](phase-13-plan.md#8-programs-of-others-without-proof-of-their-build) |
