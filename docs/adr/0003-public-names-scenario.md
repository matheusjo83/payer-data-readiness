# ADR 0003: An additional scenario with public name and ZIP code distributions

- **Status:** accepted
- **Date:** 2026-11-30 (decisions); implemented 2026-12-07
- **Backlog item:** [8.5](../backlog.md#85-demographic-scenario-from-public-distributions)
- **Decided by:** Matheus Julio de Oliveira, who chose the sources, the states and the nickname list
  among the options Claude Code presented for item 8.5; the alternatives below were written down
  with this record

## Context

The synthetic generator draws first names from 15 and last names from 14 (210 combinations) and ZIP
codes from 73301–79999 whatever the state. At 30x (150,000 members) that is about 700 members per
name, so record linkage and deduplication meet far more people with the same name than a real
population has, and the state never agrees with the ZIP code. Items 8.6 and 8.7 found their remaining
wrong links and merges among such look-alikes, and item 8.4 found one at the base volume on another
seed. Whether those limits belong to the models or to the generator cannot be told on the original
data alone.

## Decision

An additional scenario, `--names public` (`make scale NAMES=public`, the scale workflow's `names`
input), draws:

- first names by sex and decade of birth from the SSA national baby names (1940–2022, the 1,000 most
  frequent per decade and sex), weighted by births;
- last names from the 2010 Census surnames (the 10,000 most frequent), weighted by count;
- ZIP codes among the 2020 ZCTAs of the member's state (each ZCTA assigned to the state where it has
  the most land), so ZIP code and state agree, in the generators and in the change batch's moves;
- nicknames from carltonnorthern/nicknames (Apache-2.0), only in this scenario, with a nickname
  seed of its own (`first_name_nicknames_public`, selected by the dbt var `name_scenario`).

The original scenario is unchanged and stays the default: its generators take the same code path and
draw the same random numbers, so its data is identical (the same dataset fingerprint). Every rate of
injected variation (typos, nicknames, missing values, moves, duplicates, look-alikes) is the same in
both scenarios; only where the names and ZIP codes come from differs. Results of the public scenario
are reported apart.

`scripts/public_names.py derive` builds compact frequency tables (`legacy_db/seed/public_names/`,
committed) from the four originals, each checked against its pinned SHA-256; `SOURCES.json`
records each original's URL, release, SHA-256 and terms and the derivation rules. The SSA and Census
sites refuse automated downloads, so those two files are downloaded once by hand; CI never downloads
any of them.

## Alternatives considered

- **Replace the original scenario.** Rejected: the figures published since v1 and the campaign
  stages of Phase 8 compare runs of the original data; replacing it would break every comparison.
- **More names in the generator's own lists.** Simpler, but invented frequencies would still decide
  how many look-alikes there are; the point is a distribution a reviewer can check against a source.
- **Download the originals in CI.** The SSA and Census sites answer automated requests with 403, and
  a run should not depend on a third-party site being up; the derived tables are committed instead.
- **The original nickname seed for both scenarios.** Its 29 nicknames cover the original 15 first
  names; with SSA names most nicknames would be unknown to the model and the comparison would
  measure the seed, not the linkage. Extending the original seed (for example mapping maria to mary)
  would change the original scenario's results, so the public list has its own seed.
- **ZIP codes weighted by population.** The relationship file has land area, not population, and a
  second source would add another pin; ZCTAs are drawn uniformly within the state.

## Consequences

- With the public tables a nickname may stand for several formal names (bill for william and
  robert); the seed keeps the most frequent formal name, and the generator only uses nicknames the
  seed maps back to the name, as in the original scenario. A real population's ambiguous nicknames
  are therefore not tested.
- The quality history and the dashboard key the scale runs by factor (`1x`, `10x`, `30x`), not by
  scenario or seed; the evidence packages state both (`parameters.names`, `seeds.*`) and the stage,
  and the results of this scenario are reported in their own tables.
- Names with fewer than five births in a year are not in the SSA files and surnames with fewer than
  100 people are not in the Census list, so rare names are missing from the scenario.
