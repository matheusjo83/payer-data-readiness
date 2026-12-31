"""Offline tests of the quality report (scripts/quality_report.py) and of the check that reads it back: made from
snapshots alone, the same bytes each time, and each kind of defect in the page noticed."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import quality_check as qc  # noqa: E402
import quality_history as qh  # noqa: E402
import quality_report as qr  # noqa: E402

M = qh.metric
LOCK = "sha256:" + qr.hashlib.sha256((qr.ROOT / "requirements.lock").read_bytes()).hexdigest()


def snapshot(key, day, value, branch="main", scenario="base", **more):
    metrics = [M("load", "load_success_rate_pct", 100), M("load", "load_rows", 1000 + value), M("cdc", "cdc_p95_latency_seconds", 1 / 3 + value),
               M("fhir", "api_checks_passed", 10 - value, "security"), M("fhir", "api_checks_total", 10, "security"),
               M("fhir", "validation_errors", 0, "pdex"), M("fhir", "validation_errors", value, "carin-bb"), M("fhir", "validation_errors", None, "base"),
               M("linkage", "match_recall", 0.98291234, "splink_reviewed"), M("tests", "dbt_tests", 300, "pass"), M("tests", "dbt_tests", 0, "fail")]
    if scenario != "base":
        metrics += [M("scale", "scale_factor", int(scenario[:-1])), M("scale", "step_seconds", 10 * value + 1, "seed"), M("scale", "candidate_pairs", 50, "link"),
                    M("scale", "scored_pairs", 0, "link"), M("scale", "candidate_pairs", 5, "link:birth_date")]
    return {"run_key": key, "run_at": f"2030-01-{day:02d}T10:00:00+00:00", "commit": f"{day:040x}", "branch": branch, "scenario": scenario, "source": "ci",
            "ci_run_id": day, "ci_event": "push", "conclusion": "success", "duration_seconds": 600.0 + day, "metrics_from": "snapshot", "release": None,
            "seeds": {"legacy": 42}, "rules_version": "sha256:rules", "metrics": metrics, **more}


RECORDS = [snapshot("ci-1", 1, 0), snapshot("ci-2", 2, 2), snapshot("ci-3", 3, 1, "a<b>&\"c", duration_seconds=None),
           snapshot("ci-4-1x", 4, 0, scenario="1x"), snapshot("ci-5-1x", 5, 3, scenario="1x"), snapshot("ci-5-10x", 5, 4, scenario="10x"),
           snapshot("ci-6", 6, 1, None, metrics_from="reports")]
TRACE = {"run_id": "1", "counts": {"passed": 1}, "requirements": [{"id": "X-1", "guide": "G", "version": "1", "requirement": "a <b> & c", "component": "x.py",
                                                                  "result": "passed", "limitation": ""}]}


class Report(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = qr.from_records(RECORDS)
        cls.addClassCleanup(cls.con.close)
        cls.html = qr.render(*qr.load(cls.con), "ci-2", TRACE, LOCK)

    def problems(self, html):
        """What the check of the CI says of a page."""
        checks = qc.Checks()
        with tempfile.TemporaryDirectory() as temp, patch.object(qr, "OUT", Path(temp, "page.html")), patch.object(qc, "load", lambda path: TRACE):
            qr.OUT.write_text(html)
            qc.check_report(checks, self.con, RECORDS[1])
        json.dumps(checks.results)      # the check writes them to a file
        return [c["check"] for c in checks.failed]

    def test_the_page_is_right_and_the_same_each_time(self):
        self.assertEqual(self.problems(self.html), [])
        con = qr.from_records(RECORDS[::-1])        # the order in which the snapshots are read changes nothing
        self.assertEqual(qr.render(*qr.load(con), "ci-2", TRACE, LOCK), self.html)

    def test_what_it_says(self):
        page = qc.Page(self.html)
        self.assertEqual(sorted(n for k, n in page.charts if k == "series"), sorted({f"ci · {r['branch'] or '?'} · {r['scenario']}" for r in RECORDS}))
        self.assertEqual(page.tiles["series", "ci · main · base"]["API checks failed"], "2")
        self.assertEqual(page.facts["Commit"], RECORDS[1]["commit"])
        # The exact value, not the one that is shown.
        self.assertIn(("ci-2", "", 1 / 3 + 2), page.charts["series", "ci · main · base"]["CDC p95 latency, slowest table"])
        # The latest run of each factor, in the order of the factors.
        steps = page.charts["benchmark", "ci · main"]["Initial load: time per step"]
        self.assertEqual(sorted(steps), [("ci-5-10x", "seed", 41.0), ("ci-5-1x", "seed", 31.0)])
        self.assertIn("a &lt;b&gt; &amp; c", self.html)

    def test_defects_are_noticed(self):
        value = f'<data value="{1 / 3 + 2!r}">'
        row = re.search(r'<tr data-run="ci-1" data-of=""><td>.*?(?=<tr)', self.html)[0]
        for name, old, new in (
                ("no script, and nothing outside the page", "</body>", "<script>1</script></body>"),
                ("no script, and nothing outside the page", "</body>", '<img alt=""></body>'),
                ("no script, and nothing outside the page", "</style>", "a{background:url(x)}</style>"),
                ("no script, and nothing outside the page", "<h2>History", "<p onclick='1'></p><h2>History"),
                ("the page's own policy lets nothing in", "default-src 'none'", "default-src *"),
                ("no path, address or credential of the machine", "<h2>History", "/home/someone/x<h2>History"),
                ("the run, its commit and its rules", RECORDS[1]["commit"], "0" * 40),
                ("the packages are those of requirements.lock", LOCK, "sha256:0"),
                ("every metric of this run (11), as the snapshot has it", '<data value="1002.0">', '<data value="1003.0">'),
                ("every value of every chart equals gold", value, '<data value="9.0">'),
                ("every value of every chart equals gold", row, ""),
                ("every series", 'data-series="ci · main · 10x"', 'data-series="ci · main · 11x"'),
                ("headline numbers of the latest run of every series", "<b>2</b>", "<b>7</b>"),
                ("the same data gives the same bytes", "Quality report</h1>", "Quality report </h1>")):
            with self.subTest(name=name, new=new[:30]):
                self.assertIn(old, self.html)
                self.assertTrue([p for p in self.problems(self.html.replace(old, new)) if p.startswith(name)])

    def test_the_comparison_with_the_dashboard(self):
        page, name = qc.Page(self.html), "ci · main · base"
        drawn = [[t, [list(v) for v in page.charts["series", name][t]]] for t in (c[0] for _, g in qr.CHARTS for c in g)]
        drawn += [[c[0], [list(v) for v in page.charts["benchmark", "ci · main"][c[0]]]] for c in qr.SCALE_CHARTS]
        self.assertEqual(qc.differing_charts(page, name, "ci · main", drawn), [])
        changed = json.loads(json.dumps(drawn))
        changed[2][1][0][2] += 1
        self.assertEqual(qc.differing_charts(page, name, "ci · main", changed), [drawn[2][0]])
        changed = json.loads(json.dumps(drawn))
        changed[2][1].pop()
        self.assertEqual(qc.differing_charts(page, name, "ci · main", changed), [drawn[2][0]])
        self.assertEqual(qc.differing_charts(page, name, "ci · main", drawn[1:]), ["not the same charts"])

    def test_an_empty_history_and_an_unknown_run(self):
        with self.assertRaises(SystemExit):
            qr.render([], [])
        with self.assertRaises(SystemExit):
            qr.render(*qr.load(self.con), "ci-99")

    def test_axes(self):
        for low, high, log in ((0, 0, False), (5, 5, False), (100, 100, False), (0.97, 0.99, False), (3, 1e6, False), (-2, 4, False), (1, 1, True), (7, 90000, True)):
            marks = qr.ticks(low, high, log)
            self.assertTrue(marks[0] <= low and marks[-1] >= high and 2 <= len(marks) <= 8 and marks == sorted(set(marks)), (low, high, marks))


class FromFiles(unittest.TestCase):
    """The history is computed without network or token, from what `fetch` kept."""

    def test_the_same_answers_and_no_other(self):
        def answer(self, path):
            if path == "gone":
                raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
            return {"path": path}
        with tempfile.TemporaryDirectory() as temp, patch.object(qh, "FETCHED", Path(temp)):
            with patch.object(qh.GitHub, "json", answer), patch.object(qh.GitHub, "download", lambda self, i: b"zip %d" % i):
                live = qh.Fetching("o/r", "token")
                self.assertEqual((live.json("runs?page=1"), live.download(7)), ({"path": "runs?page=1"}, b"zip 7"))
                self.assertRaises(urllib.error.HTTPError, live.json, "gone")
            with patch.dict("os.environ", {"QUALITY_GITHUB": "fetched", "GITHUB_REPOSITORY": "o/r"}), \
                    patch.object(qh, "token", side_effect=AssertionError("asked for the token")), \
                    patch("socket.socket.connect", side_effect=AssertionError("used the network")):
                kept = qh.client()
                self.assertEqual((kept.json("runs?page=1"), kept.download(7)), ({"path": "runs?page=1"}, b"zip 7"))
                with self.assertRaises(urllib.error.HTTPError) as gone:
                    kept.json("gone")
                self.assertEqual(gone.exception.code, 404)
                self.assertRaisesRegex(RuntimeError, "not brought", kept.json, "runs?page=2")
                self.assertRaisesRegex(RuntimeError, "not brought", kept.download, 8)

    def test_what_has_the_token_loads_only_pythons_library(self):
        code = ("import sys; sys.path.insert(0, 'scripts'); import quality_history, quality_archive; "
                "print([m for m in sys.modules if 'site-packages' in (getattr(sys.modules[m], '__file__', None) or '')])")
        done = subprocess.run([sys.executable, "-S", "-c", code], cwd=qr.ROOT, capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"), done.stderr)

    def test_the_ends_of_the_rebuilt_runs(self):
        self.assertEqual(qh.rebuilt_ends([("b", "reports", 9), ("a", "reports", 2), ("c", "snapshot", 1), ("d", "reports", 5)]), [2, 9])
        self.assertEqual((qh.rebuilt_ends([("a", "reports", 2)]), qh.rebuilt_ends([])), ([2], []))


if __name__ == "__main__":
    unittest.main()
