import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cc", ROOT / "scripts/check_citations.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)
FIX = ROOT / "tests"


def offline(url):
    raise cc.NetError(f"测试中禁止联网：{url}")


class FixtureTests(unittest.TestCase):
    """fixture_cache.json 是 2026-11-04 真实 Crossref/OpenAlex/doi.org 响应。"""

    def setUp(self):
        self._orig = cc.http_get_json
        cc.http_get_json = offline
        self.client = cc.Client(FIX / "fixture_cache.json", delay=0)

    def tearDown(self):
        cc.http_get_json = self._orig

    def run_file(self, name):
        return {r["key"]: r for r in (cc.check_one(self.client, rec) for rec in cc.parse_input(FIX / name))}

    def test_bib_verdicts(self):
        r = self.run_file("refs.bib")
        self.assertEqual(r["lecun2015"]["verdict"], "verified")
        self.assertEqual(r["wrongdoi"]["verdict"], "mismatch")
        self.assertIn("DOI 指向另一篇文献", r["wrongdoi"]["problems"][0])
        self.assertEqual(r["fakedoi"]["verdict"], "doi_unregistered")
        self.assertIn("retraction", r["wakefield"]["flags"])
        self.assertEqual(r["nodoi"]["verdict"], "verified")
        self.assertEqual(r["fakenodoi"]["verdict"], "not_found")
        self.assertEqual(r["cnbook"]["verdict"], "not_found")

    def test_bibitem_gbt_parsed_and_matched_to_right_paper(self):
        r = self.run_file("refs.tex")
        self.assertEqual(r["b"]["verdict"], "verified")
        self.assertIn("1412.6980", r["b"]["matched"]["doi"])
        self.assertEqual(r["c"]["verdict"], "not_found")

    def test_ledger_csv_doi_from_url_and_given_family_order(self):
        r = self.run_file("ledger.csv")
        self.assertEqual(r["S1"]["verdict"], "verified")

    def test_exit_code_nonzero_on_retraction(self):
        with tempfile.TemporaryDirectory() as d:
            bib = Path(d) / "w.bib"
            bib.write_text((FIX / "refs.bib").read_text().split("\n")[3] + "\n")
            cache = Path(d) / "c.json"
            cache.write_text((FIX / "fixture_cache.json").read_text())
            self.assertEqual(cc.main([str(bib), "--cache", str(cache)]), 1)


class LogicTests(unittest.TestCase):
    def test_network_failure_is_not_run(self):
        orig, cc.http_get_json = cc.http_get_json, offline
        try:
            rec = cc.make_rec("x", {"title": "Deep learning", "doi": "10.1038/nature14539"})
            self.assertEqual(cc.check_one(cc.Client(None, delay=0), rec)["verdict"], "NOT_RUN")
        finally:
            cc.http_get_json = orig

    def test_near_title_without_author_confirmation_is_not_verified(self):
        rec = cc.make_rec("x", {"title": "Adam optimization method for stochastic problems", "author": "Wang, Li"})
        cand = {"title": "Adam: A Method for Stochastic Optimization", "authors": ["Kingma", "Ba"],
                "year": None, "container": "", "flags": [], "source": "crossref", "doi": ""}
        ts, problems, _ = cc.compare(rec, cand)
        self.assertTrue(problems)

    def test_author_order_insensitive(self):
        self.assertTrue(cc.author_match("LeCun Yann", ["LeCun", "Bengio"]))
        self.assertTrue(cc.author_match("Yann LeCun", ["LeCun"]))
        self.assertFalse(cc.author_match("Smith, John", ["LeCun", "Bengio"]))


if __name__ == "__main__":
    unittest.main()
