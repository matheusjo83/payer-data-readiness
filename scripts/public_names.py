"""Frequency tables for the public-names scenario (item 8.5), derived from public files.

The original scenario draws first and last names from 15 and 14 names (210
combinations) and ZIP codes from one range whatever the state. The public-names
scenario, an additional one that never replaces it, draws them from these tables:

    legacy_db/seed/public_names/first_names.csv   decade,sex,name,count
        SSA national baby names (births with a Social Security card), years 1940
        to 2022 (the generator's birth dates) summed by decade of birth; the 1,000
        most frequent names per decade and sex (the SSA's own popular-names lists
        are 1,000 long).
    legacy_db/seed/public_names/last_names.csv    name,count
        Census 2010 surnames, the 10,000 most frequent ("ALL OTHER NAMES" left out).
    legacy_db/seed/public_names/zip_codes.csv     state,zip_code
        2020 ZCTAs of the generator's five states (TX, OK, LA, NM, AR), each
        assigned to the state where it has the most land (Census 2020 ZCTA to
        county relationship file).
    dbt/seeds/first_name_nicknames_public.csv     nickname,first_name
        carltonnorthern/nicknames (Apache-2.0), the "has_nickname" pairs whose
        formal name is in first_names.csv; a nickname of several formal names
        keeps the most frequent of them (one formal name per nickname, as the
        original seed has); letters only, as identity_people compares names.
    legacy_db/seed/public_names/SOURCES.json
        each original's URL, release, SHA-256 and terms, and these rules.

The SSA and Census files refuse automated downloads; they are downloaded once by
hand into data/public_names/ (ssa_names.zip, census2010_surnames.zip). The other
two are downloaded by this script. CI never downloads them: it uses the derived
tables, which are committed.

    python scripts/public_names.py derive    # from data/public_names/, checks every SHA-256
    python scripts/public_names.py verify    # derives again and compares with the committed tables
    python scripts/public_names.py selftest  # the committed tables as the generators expect them (CI)
"""

import csv
import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORIGINALS = ROOT / "data" / "public_names"
OUT = ROOT / "legacy_db" / "seed" / "public_names"
NICKNAME_SEED = ROOT / "dbt" / "seeds" / "first_name_nicknames_public.csv"

FIRST_YEARS = range(1940, 2023)
TOP_FIRST = 1000
TOP_LAST = 10000
STATE_FIPS = {"48": "TX", "40": "OK", "22": "LA", "35": "NM", "05": "AR"}

SOURCES = {
    "ssa_names.zip": {
        "what": "SSA national data on the relative frequency of given names in the population of U.S. births "
                "where the individual has a Social Security Number (yob1880.txt to yob2025.txt)",
        "url": "https://www.ssa.gov/oact/babynames/names.zip",
        "release": "data through 2025 (yob2025.txt), downloaded by hand on 2026-11-30",
        "sha256": "cd78e975ed7bb358e018dd62fbe14ced89295e9581c49172ca4eedcb011b3724",
        "terms": "U.S. government work (Social Security Administration), public domain; names with fewer than "
                 "5 occurrences in a year are not in the files",
        "manual": True,
    },
    "census2010_surnames.zip": {
        "what": "Frequently occurring surnames from the 2010 Census (Names_2010Census.csv)",
        "url": "https://www2.census.gov/topics/genealogy/2010surnames/names.zip",
        "release": "2010 Census, surnames occurring 100 or more times; downloaded by hand on 2026-12-07",
        "sha256": "117c41cb4668727b7627b2845b6df3f83eb2a22a1813f42c0ff4bdcab86de135",
        "terms": "U.S. government work (U.S. Census Bureau), public domain",
        "manual": True,
    },
    "zcta_county_2020.txt": {
        "what": "2020 ZIP Code Tabulation Area (ZCTA5) to county relationship file",
        "url": "https://www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520/tab20_zcta520_county20_natl.txt",
        "release": "2020 Census relationship files",
        "sha256": "3ed41278d637dc249e0323306f68be8a6c234e3090f4de88ef328dee71aeaaaf",
        "terms": "U.S. government work (U.S. Census Bureau), public domain; ZCTAs approximate USPS ZIP codes",
        "manual": False,
    },
    "nicknames.csv": {
        "what": "carltonnorthern/nicknames, names.csv (name1, relationship, name2)",
        "url": "https://raw.githubusercontent.com/carltonnorthern/nicknames/"
               "ed160b3af2d17e1af8ebd570f10a10e4dade4ff4/names.csv",
        "release": "commit ed160b3af2d17e1af8ebd570f10a10e4dade4ff4 (2026-08-02)",
        "sha256": "e6a4e5a55ca5b47a4146dbc118f26c71c63053d4b79ca9659de8e74efb65847e",
        "terms": "Apache License 2.0 (https://github.com/carltonnorthern/nicknames/blob/"
                 "ed160b3af2d17e1af8ebd570f10a10e4dade4ff4/License.txt)",
        "manual": False,
    },
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def originals() -> dict[str, Path]:
    ORIGINALS.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, src in SOURCES.items():
        path = ORIGINALS / name
        if not path.exists():
            if src["manual"]:
                raise SystemExit(f"{path} is missing: download {src['url']} by hand (the site refuses "
                                 f"automated downloads) and save it as {path.relative_to(ROOT)}")
            print(f"Downloading {src['url']} ...")
            with urllib.request.urlopen(src["url"]) as resp:
                path.write_bytes(resp.read())
        digest = sha256(path)
        if digest != src["sha256"]:
            raise SystemExit(f"{path}: SHA-256 {digest}, expected {src['sha256']}")
        paths[name] = path
    return paths


def first_names(path: Path) -> list[tuple]:
    counts = defaultdict(Counter)   # (decade, sex) -> name -> births
    with zipfile.ZipFile(path) as z:
        for year in FIRST_YEARS:
            for line in z.read(f"yob{year}.txt").decode("ascii").splitlines():
                name, sex, n = line.strip().split(",")
                counts[(year // 10 * 10, sex)][name] += int(n)
    rows = []
    for (decade, sex), c in sorted(counts.items()):
        rows += [(decade, sex, name, n) for name, n in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_FIRST]]
    return rows


def last_names(path: Path) -> list[tuple]:
    with zipfile.ZipFile(path) as z:
        reader = csv.DictReader(io.StringIO(z.read("Names_2010Census.csv").decode("ascii")))
        rows = [(r["name"], int(r["count"]), int(r["rank"])) for r in reader if r["name"] != "ALL OTHER NAMES"]
    rows.sort(key=lambda r: (r[2], r[0]))
    return [(name.title(), n) for name, n, _ in rows[:TOP_LAST]]


def zip_codes(path: Path) -> list[tuple]:
    land = defaultdict(Counter)   # zcta -> state -> land area
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f, delimiter="|"):
            zcta, county = r["GEOID_ZCTA5_20"], r["GEOID_COUNTY_20"]
            if zcta and county:
                land[zcta][county[:2]] += int(r["AREALAND_PART"] or 0)
    rows = []
    for zcta, by_state in land.items():
        fips = max(sorted(by_state), key=lambda s: by_state[s])
        if fips in STATE_FIPS:
            rows.append((STATE_FIPS[fips], zcta))
    return sorted(rows)


def nicknames(path: Path, first: list[tuple]) -> list[tuple]:
    total = Counter()
    for _, _, name, n in first:
        total[name.lower()] += n
    formal_of = defaultdict(set)
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["relationship"] == "has_nickname":
                formal, nick = r["name1"].strip().lower(), r["name2"].strip().lower()
                if formal in total and nick.isalpha() and nick != formal:
                    formal_of[nick].add(formal)
    return sorted((nick, max(sorted(forms), key=lambda f: total[f])) for nick, forms in formal_of.items())


def write_csv(path: Path, header: list[str], rows: list[tuple]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def derive(out: Path, nickname_seed: Path) -> dict:
    paths = originals()
    first = first_names(paths["ssa_names.zip"])
    last = last_names(paths["census2010_surnames.zip"])
    zips = zip_codes(paths["zcta_county_2020.txt"])
    nicks = nicknames(paths["nicknames.csv"], first)
    write_csv(out / "first_names.csv", ["decade", "sex", "name", "count"], first)
    write_csv(out / "last_names.csv", ["name", "count"], last)
    write_csv(out / "zip_codes.csv", ["state", "zip_code"], zips)
    write_csv(nickname_seed, ["nickname", "first_name"], nicks)
    summary = {
        "first_names": {"rows": len(first), "names": len({r[2] for r in first}),
                        "rule": f"years {FIRST_YEARS.start}-{FIRST_YEARS.stop - 1} summed by decade of birth; "
                                f"the {TOP_FIRST} most frequent names per decade and sex"},
        "last_names": {"rows": len(last), "rule": f"the {TOP_LAST} most frequent surnames, title case"},
        "zip_codes": {"rows": len(zips), "by_state": dict(sorted(Counter(s for s, _ in zips).items())),
                      "rule": "each ZCTA assigned to the state where it has the most land"},
        "nicknames": {"rows": len(nicks), "rule": "has_nickname pairs whose formal name is a first name above; "
                                                  "a nickname of several formal names keeps the most frequent"},
    }
    sources = {"sources": SOURCES, "derived": summary,
               "generated_by": "python scripts/public_names.py derive"}
    (out / "SOURCES.json").write_text(json.dumps(sources, indent=2) + "\n")
    return summary


def selftest() -> None:
    """The committed tables as the generators expect them (no original needed: it runs in CI)."""
    sys.path.insert(0, str(ROOT / "legacy_db" / "seed"))
    import name_scenarios
    from generate_legacy_data import STATES
    n = name_scenarios.PublicNames()
    with NICKNAME_SEED.open() as f:
        nicks = list(csv.DictReader(f))
    with (OUT / "first_names.csv").open() as f:
        firsts = {r["name"].lower() for r in csv.DictReader(f)}
    sources = json.loads((OUT / "SOURCES.json").read_text())
    import random
    rng = random.Random(1)
    checks = {
        "a first-name table per decade of birth (1940-2020) and sex, 1,000 names each":
            sorted(n.first) == [(d, s) for d in range(1940, 2030, 10) for s in "FM"]
            and all(len(w.values) == TOP_FIRST for w in n.first.values()),
        "10,000 last names": len(n.last_names.values) == TOP_LAST,
        "ZIP codes for every state the generator uses, five digits":
            set(STATES) <= set(n.zips) and all(len(z) == 5 and z.isdigit() for v in n.zips.values() for z in v),
        "no ZIP code in two states": len({z for v in n.zips.values() for z in v}) == sum(map(len, n.zips.values())),
        "nicknames unique, letters only, each mapped to a first name of the table":
            len({r["nickname"] for r in nicks}) == len(nicks)
            and all(r["nickname"].isalpha() and r["first_name"] in firsts for r in nicks),
        "every nickname the generator draws maps back to its name":
            all(next(r["first_name"] for r in nicks if r["nickname"] == nick.lower()) == name
                for name, options in n.nicks.items() for nick in options),
        "SOURCES.json pins the four originals with the script's SHA-256":
            {k: v["sha256"] for k, v in sources["sources"].items()} == {k: v["sha256"] for k, v in SOURCES.items()},
        "a draw is a function of the generator's random state":
            [n.first_name(random.Random(7), "F", None) for _ in range(2)] == [n.first_name(random.Random(7), "F", None)] * 2
            and n.zip_code(rng, "NM ") in n.zips["NM"],
    }
    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    failed = [k for k, ok in checks.items() if not ok]
    print(f"{len(checks) - len(failed)} of {len(checks)} checks passed")
    raise SystemExit(1 if failed else 0)


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "selftest":
        selftest()
    if cmd == "derive":
        print(json.dumps(derive(OUT, NICKNAME_SEED), indent=2))
    elif cmd == "verify":
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            derive(t / "public_names", t / "nicknames.csv")
            pairs = [(t / "public_names" / n, OUT / n) for n in
                     ("first_names.csv", "last_names.csv", "zip_codes.csv", "SOURCES.json")]
            pairs.append((t / "nicknames.csv", NICKNAME_SEED))
            differ = [str(b.relative_to(ROOT)) for a, b in pairs if not b.exists() or a.read_bytes() != b.read_bytes()]
        print("the committed tables equal a new derivation" if not differ else f"differ: {differ}")
        raise SystemExit(1 if differ else 0)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
