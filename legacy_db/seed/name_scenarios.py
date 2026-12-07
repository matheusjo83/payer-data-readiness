"""The public-names scenario of the generators (item 8.5).

The original scenario (the default, unchanged) draws names from 15 first and 14
last names and ZIP codes from 73301-79999 whatever the state. With --names public
the generators draw instead from the tables scripts/public_names.py derives from
the SSA, Census and ZCTA files (legacy_db/seed/public_names/):

- a first name by the person's sex and decade of birth, weighted by births
  (a person of unknown sex, or with an invalid birth date, gets either sex or any
  decade at random);
- a last name weighted by its 2010 Census count;
- a ZIP code among the state's 2020 ZCTAs, uniformly, so it agrees with the state;
- a nickname among those dbt/seeds/first_name_nicknames_public.csv maps back to
  the name, so the generator only makes nicknames the matching seed knows, as in
  the original scenario.

The rates of every injected variation (typos, nicknames, missing values, moves,
duplicates, look-alikes) are the generators' own and do not depend on the scenario.
"""

import bisect
import csv
import random
from collections import defaultdict
from datetime import date
from itertools import accumulate
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TABLES = ROOT / "legacy_db" / "seed" / "public_names"
NICKNAME_SEED = ROOT / "dbt" / "seeds" / "first_name_nicknames_public.csv"
SCENARIOS = ("original", "public")


class Weighted:
    """Values drawn by weight with one random() call each (bisect on cumulative weights)."""

    def __init__(self, values: list[str], weights: list[int]):
        self.values = values
        self.cum = list(accumulate(weights))

    def draw(self, rng) -> str:
        return self.values[bisect.bisect_right(self.cum, rng.random() * self.cum[-1])]


class PublicNames:
    def __init__(self):
        first = defaultdict(lambda: ([], []))
        with (TABLES / "first_names.csv").open() as f:
            for r in csv.DictReader(f):
                names, weights = first[(int(r["decade"]), r["sex"])]
                names.append(r["name"])
                weights.append(int(r["count"]))
        self.first = {k: Weighted(*v) for k, v in first.items()}
        self.decades = sorted({d for d, _ in self.first})
        with (TABLES / "last_names.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.last_names = Weighted([r["name"] for r in rows], [int(r["count"]) for r in rows])
        zips = defaultdict(list)
        with (TABLES / "zip_codes.csv").open() as f:
            for r in csv.DictReader(f):
                zips[r["state"]].append(r["zip_code"])
        self.zips = dict(zips)
        nicks = defaultdict(list)
        with NICKNAME_SEED.open() as f:
            for r in csv.DictReader(f):
                nicks[r["first_name"]].append(r["nickname"].capitalize())
        self.nicks = {k: sorted(v) for k, v in nicks.items()}

    def first_name(self, rng, sex: str | None, dob: date | None) -> str:
        if sex not in ("M", "F"):
            sex = rng.choice(["M", "F"])
        decade = dob.year // 10 * 10 if dob and dob.year // 10 * 10 in self.decades else rng.choice(self.decades)
        return self.first[(decade, sex)].draw(rng)

    def other_first_name(self, rng, sex: str | None, dob: date | None, name: str) -> str:
        for _ in range(50):
            other = self.first_name(rng, sex, dob)
            if other != name:
                return other
        return name + "a"

    def last_name(self, rng) -> str:
        return self.last_names.draw(rng)

    def other_last_name(self, rng, name: str) -> str:
        for _ in range(50):
            other = self.last_name(rng)
            if other != name:
                return other
        return name + "s"

    def zip_code(self, rng, state: str) -> str:
        return rng.choice(self.zips[state.strip()])

    def nickname(self, rng, name: str) -> str | None:
        options = self.nicks.get(name.lower())
        return rng.choice(options) if options else None


def load(scenario: str) -> PublicNames | None:
    """None for the original scenario (the generators keep their own code path)."""
    if scenario not in SCENARIOS:
        raise SystemExit(f"--names must be one of {SCENARIOS}")
    return PublicNames() if scenario == "public" else None


if __name__ == "__main__":
    n = PublicNames()
    rng = random.Random(1)
    print([f"{n.first_name(rng, 'M', date(1960, 1, 1))} {n.last_name(rng)} {n.zip_code(rng, 'NM')}" for _ in range(5)])
    print({s: len(z) for s, z in n.zips.items()}, sum(len(v) for v in n.nicks.values()), "nicknames")
