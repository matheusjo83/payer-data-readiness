"""Offline tests of the SQL lambdas (item 13.1): DuckDB 2.0 no longer accepts `x -> ...`.

The scan finds the deprecated form in the dbt SQL and in SQL inside Python strings, and leaves
JSON extraction (`j -> '$.a'`, `j ->> '$.a'`) alone. The other tests run the two pieces of SQL that
used it, rendered from the dbt files, with the deprecated form switched off."""

import ast
import json
import re
import unittest
from pathlib import Path

import duckdb
import jinja2

ROOT = Path(__file__).resolve().parents[1]
# A name, or a list of names in parentheses, then an arrow that a string literal does not follow.
ARROW = re.compile(r"(?:\b[A-Za-z_]\w*|\(\s*[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s*\))\s*->(?![>])(?!\s*')")
LIST_FUNCTION = re.compile(r"\b(?:list|array)_(?:transform|apply|filter|reduce)\s*\(|\b(?:apply|filter|reduce)\s*\(")


def without_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", re.sub(r"\{#.*?#\}|/\*.*?\*/", "", sql, flags=re.S))


def deprecated_lambdas(sql: str) -> list[str]:
    return [m.group(0) for m in ARROW.finditer(without_comments(sql))]


def python_sql(source: str) -> list[str]:
    """The text of each string that calls a list function; an f-string's expressions become `x`."""
    texts = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.JoinedStr):
            texts.append("".join(v.value if isinstance(v, ast.Constant) else "x" for v in node.values))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            texts.append(node.value)
    return [t for t in texts if LIST_FUNCTION.search(t)]


def render(path: str, call: str = "") -> str:
    env = jinja2.Environment()
    macros = "".join((ROOT / "dbt/macros" / m).read_text() for m in ("npi_check_digit_valid.sql", "fhir_narrative.sql"))
    body = (ROOT / path).read_text() if path else ""
    return env.from_string(macros + body + call).render(ref=lambda name: name)


def connect():
    con = duckdb.connect(config={"autoinstall_known_extensions": False, "autoload_known_extensions": False})
    try:
        con.execute("SET lambda_syntax = 'DISABLE_SINGLE_ARROW'")
    except duckdb.CatalogException:
        pass    # a version without the setting has no deprecated form to switch off
    return con


def luhn_valid(npi) -> bool | None:
    if npi is None or not re.fullmatch(r"[0-9]{10}", npi):
        return None
    total = 0
    for i, digit in enumerate(reversed("80840" + npi)):
        d = int(digit) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


class SqlLambdaTests(unittest.TestCase):
    def test_scan_tells_lambdas_from_json_extraction(self):
        for sql in ("list_transform(l, x -> x + 1)", "list_filter(l, (x, i) -> i > 1)", "list_filter(l, a->not a)"):
            self.assertTrue(deprecated_lambdas(sql), sql)
        for sql in ("j -> '$.a'", "j->>'$.a'", "list_transform(l, lambda x: x->>'$.a')", "1 -- x -> y",
                    "{# x -> y #} 1"):
            self.assertFalse(deprecated_lambdas(sql), sql)

    def test_no_deprecated_lambda_left(self):
        files = [p for d in ("macros", "models", "tests", "analyses", "snapshots") for p in (ROOT / "dbt" / d).rglob("*.sql")]
        self.assertGreater(len(files), 50)
        found = {str(p.relative_to(ROOT)): hits for p in files if (hits := deprecated_lambdas(p.read_text()))}
        scripts = [p for d in ("dbt/models", "fhir", "ingestion", "scripts", "dashboard", "spikes", "perf", "legacy_db")
                   for p in (ROOT / d).rglob("*.py") if p != Path(__file__).resolve()]
        self.assertGreater(len(scripts), 30)
        for p in scripts:
            hits = [h for text in python_sql(p.read_text()) for h in deprecated_lambdas(text)]
            if hits:
                found[str(p.relative_to(ROOT))] = hits
        self.assertEqual(found, {})

    def test_npi_check_digit(self):
        values = [None, "", "123456789", "12345678901", "12345abcde", "0000000000", "1234567893", "1234567890"]
        values += [f"{1000000000 + i * 7919}" for i in range(5000)]
        with connect() as con:
            sql = f"select {render('', '{{ npi_check_digit_valid(\"n\") }}')} from (select unnest(?::varchar[]) as n)"
            got = [r[0] for r in con.execute(sql, [values]).fetchall()]
        self.assertEqual(got, [luhn_valid(v) for v in values])
        self.assertEqual({None, True, False}, set(got))

    def test_basis_claims(self):
        amount, status = {"amount": {"value": 1}}, {"reason": "in-network"}
        base = {"meta": {"profile": ["http://x/EOB-Oral|2.1.0"]}, "type": {"coding": [{"code": "oral"}]},
                "patient": {"reference": "Patient/M1"}, "billablePeriod": {"start": "2026-01-01", "end": "2026-01-02"},
                "total": [1], "payment": {"amount": 1}}
        cases = {   # item and header adjudication given -> expected
            "mixed": ([{"sequence": 1, "net": 5, "adjudication": [amount, status]}], [amount, status],
                      [{"sequence": 1, "adjudication": [status]}], [status]),
            "only_amounts": ([{"sequence": 1, "adjudication": [amount]}], [amount], [{"sequence": 1}], None),
            "empty_lists": ([{"sequence": 1, "adjudication": []}], [], [{"sequence": 1}], None),
            "absent": ([{"sequence": 1}, {"sequence": 2, "adjudication": [status]}], None,
                       [{"sequence": 1}, {"sequence": 2, "adjudication": [status]}], None),
            "null_adjudication": ([{"sequence": 1, "adjudication": None}], None, [{"sequence": 1}], None),
            "no_items": ([], None, [], None),
        }
        with connect() as con:
            con.execute("create table fhir_explanation_of_benefit (id varchar, resource varchar)")
            for name, (items, header, _, _) in cases.items():
                extra = {} if header is None else {"adjudication": header}
                con.execute("insert into fhir_explanation_of_benefit values (?, ?)",
                            [name, json.dumps(base | {"item": items} | extra)])
            got = dict(con.execute(render("dbt/models/marts/provider_access/fhir_explanation_of_benefit_basis.sql")).fetchall())
        self.assertEqual(set(got), set(cases))
        for name, (_, _, items, header) in cases.items():
            with self.subTest(case=name):
                resource = json.loads(got[name])
                self.assertEqual(resource["item"], items)
                self.assertEqual(resource.get("adjudication"), header)
                self.assertEqual(resource["meta"]["profile"], ["http://x/EOB-Oral-Basis|2.1.0"])
                self.assertFalse({"total", "payment"} & set(resource))


if __name__ == "__main__":
    unittest.main(verbosity=2)
