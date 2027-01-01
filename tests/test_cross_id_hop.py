import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cc2", ROOT / "scripts/check_citations.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

CR = "https://api.crossref.org/works/"
OA = "https://api.openalex.org/works/"


def crossref(doi, title, family, year):
    return [200, {"message": {"DOI": doi, "title": [title], "author": [{"family": family}],
                              "issued": {"date-parts": [[year]]}, "container-title": ["J"]}}]


def oa_doc(doi, title, family, year, refs=None):
    return [200, {"id": "https://openalex.org/W1", "doi": "https://doi.org/" + doi, "title": title,
                  "publication_year": year, "authorships": [{"author": {"display_name": "A " + family}}],
                  "referenced_works": refs or [], "is_retracted": False}]


def make_client(table):
    """离线：只认 table 里的 URL，其余一律 NetError。"""
    calls = []

    def fake(url):
        calls.append(url)
        if url in table:
            return tuple(table[url])
        raise cc.NetError("offline: " + url)

    cc.http_get_json = fake
    return cc.Client(None, delay=0), calls


class Base(unittest.TestCase):
    def setUp(self):
        self._orig = cc.http_get_json

    def tearDown(self):
        cc.http_get_json = self._orig


class ArxivExtractionTests(unittest.TestCase):
    def test_sources_of_arxiv_id(self):
        r = cc.make_rec("a", {"title": "T", "doi": "10.1/x", "eprint": "1412.6980v2", "archiveprefix": "arXiv"})
        self.assertEqual(r["arxiv"], "1412.6980")
        r = cc.make_rec("a", {"title": "T", "doi": "10.1/x", "eprint": "1412.6980", "archiveprefix": "other"})
        self.assertEqual(r["arxiv"], "")
        r = cc.make_rec("a", {"title": "T", "doi": "10.1/x", "url": "https://arxiv.org/abs/2101.00001"})
        self.assertEqual(r["arxiv"], "2101.00001")
        r = cc.make_rec("a", {"title": "T", "doi": "10.1/x", "note": "arXiv:hep-th/9901001"})
        self.assertEqual(r["arxiv"], "hep-th/9901001")
        r = cc.make_rec("a", {"title": "T", "doi": "10.48550/arXiv.1412.6980"})
        self.assertEqual((r["arxiv"], r["doi_arxiv"]), ("", "1412.6980"))

    def test_entry_without_arxiv_unaffected(self):
        self.assertEqual(cc.make_rec("a", {"title": "T", "doi": "10.1038/nature14539"})["arxiv"], "")


class CrossIdTests(Base):
    TABLE = {
        CR + "10.1038/nature14539": crossref("10.1038/nature14539", "Deep learning", "LeCun", 2015),
        OA + "doi:10.48550/arXiv.1412.6980": oa_doc("10.48550/arxiv.1412.6980",
                                                    "Adam: A Method for Stochastic Optimization", "Kingma", 2015),
        OA + "doi:10.48550/arXiv.1500.00001": oa_doc("10.48550/arxiv.1500.00001", "Deep Learning", "LeCun", 2015),
        OA + "doi:10.1038/nature14539": [200, {"is_retracted": False}],
    }

    def run_one(self, fields):
        client, calls = make_client(self.TABLE)
        return cc.check_one(client, cc.make_rec("k", fields)), calls

    def test_conflict_when_titles_differ(self):
        res, _ = self.run_one({"title": "Deep learning", "author": "LeCun, Yann", "year": "2015",
                               "doi": "10.1038/nature14539", "eprint": "1412.6980", "archiveprefix": "arXiv"})
        self.assertIn("cross_id_conflict", res["marks"])
        self.assertTrue(res["cross_id"]["conflict"])
        self.assertEqual(res["verdict"], "verified")  # 书目本身一致，冲突单独标记

    def test_consistent_titles_no_mark(self):
        res, _ = self.run_one({"title": "Deep learning", "author": "LeCun, Yann", "year": "2015",
                               "doi": "10.1038/nature14539", "eprint": "1500.00001", "archiveprefix": "arXiv"})
        self.assertEqual(res["marks"], [])
        self.assertGreater(res["cross_id"]["similarity"], 0.9)

    def test_no_arxiv_no_extra_requests(self):
        res, calls = self.run_one({"title": "Deep learning", "author": "LeCun", "year": "2015", "doi": "10.1038/nature14539"})
        self.assertIsNone(res["cross_id"])
        self.assertFalse([u for u in calls if "arXiv" in u])

    def test_arxiv_title_unavailable_is_note_only(self):
        res, _ = self.run_one({"title": "Deep learning", "author": "LeCun", "year": "2015",
                               "doi": "10.1038/nature14539", "eprint": "9999.99999", "archiveprefix": "arXiv"})
        self.assertEqual(res["marks"], [])
        self.assertTrue(any("跨 ID 未核对" in n for n in res["notes"]))

    def test_exit_code_and_markdown(self):
        client, _ = make_client(self.TABLE)
        with tempfile.TemporaryDirectory() as d:
            bib = Path(d) / "x.bib"
            bib.write_text("@article{k, author={LeCun, Yann}, title={Deep learning}, year={2015}, "
                           "doi={10.1038/nature14539}, eprint={1412.6980}, archiveprefix={arXiv}}\n")
            cache = Path(d) / "c.json"
            cache.write_text(json.dumps(client.cache or {}))
            md, js = Path(d) / "r.md", Path(d) / "r.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cc.main([str(bib), "--md", str(md), "--json", str(js)])
            self.assertEqual(code, 1)
            self.assertIn("cross_id_conflict", buf.getvalue())
            self.assertIn("cross_id_conflict", md.read_text())
            self.assertEqual(json.loads(js.read_text())[0]["marks"], ["cross_id_conflict"])


class HopTests(Base):
    def refs(self, n):
        return [f"https://openalex.org/W{1000 + i}" for i in range(n)]

    def table(self, n_refs, retracted):
        refs = self.refs(n_refs)
        t = {CR + "10.1/a": crossref("10.1/a", "Some study", "Smith", 2020),
             OA + "doi:10.1/a": [200, {"is_retracted": False}],
             OA + "doi:10.1/a?select=id,referenced_works": [200, {"id": "https://openalex.org/W1", "referenced_works": refs}]}
        for i in range(0, n_refs, 50):
            chunk = [r.rsplit("/", 1)[-1] for r in refs[i:i + 50]]
            results = [{"id": "https://openalex.org/" + w, "is_retracted": w in retracted} for w in chunk]
            t["https://api.openalex.org/works?filter=openalex:" + "|".join(chunk)
              + "&select=id,is_retracted&per-page=50"] = [200, {"results": results}]
        return t

    def run_one(self, n_refs, retracted, **kw):
        client, calls = make_client(self.table(n_refs, retracted))
        rec = cc.make_rec("k", {"title": "Some study", "author": "Smith", "year": "2020", "doi": "10.1/a"})
        return cc.check_one(client, rec, hop=True, **kw), calls

    def test_ratio_over_threshold_flags_with_batches(self):
        res, calls = self.run_one(120, {"W1005"})  # 1/120 = 0.0083 < 0.05：不标
        self.assertEqual(res["marks"], [])
        self.assertEqual(res["hop"]["checked"], 120)
        self.assertEqual(len([u for u in calls if "filter=openalex:" in u]), 3)  # 50+50+20
        res, _ = self.run_one(40, {"W1005", "W1006", "W1007"})  # 3/40 = 0.075 > 0.05
        self.assertEqual(res["marks"], ["reference_unreliable"])
        self.assertEqual(res["hop"]["retracted"], 3)

    def test_two_retracted_always_flags(self):
        res, _ = self.run_one(300, {"W1000", "W1299"})  # 比例 0.0067，但撤稿数 >= 2
        self.assertEqual(res["marks"], ["reference_unreliable"])
        res, _ = self.run_one(300, {"W1000"}, hop_threshold=0.0)  # 阈值调为 0：1 篇也超过
        self.assertEqual(res["marks"], ["reference_unreliable"])

    def test_hop_off_by_default_and_exit_code_unchanged(self):
        client, calls = make_client(self.table(40, {"W1005", "W1006", "W1007"}))
        rec = cc.make_rec("k", {"title": "Some study", "author": "Smith", "year": "2020", "doi": "10.1/a"})
        res = cc.check_one(client, rec)
        self.assertIsNone(res["hop"])
        self.assertFalse([u for u in calls if "referenced_works" in u])
        with tempfile.TemporaryDirectory() as d:
            bib = Path(d) / "x.bib"
            bib.write_text("@article{k, author={Smith}, title={Some study}, year={2020}, doi={10.1/a}}\n")
            client, _ = make_client(self.table(40, {"W1005", "W1006", "W1007"}))
            with contextlib.redirect_stdout(io.StringIO()):
                # main 自建 Client；用缓存文件提供响应
                cache = Path(d) / "c.json"
                cache.write_text(json.dumps({u: list(v) for u, v in self.table(40, {"W1005", "W1006", "W1007"}).items()}))
                code = cc.main([str(bib), "--cache", str(cache), "--hop"])
            self.assertEqual(code, 0)  # reference_unreliable 只提示

    def test_hop_requires_openalex(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                cc.main(["x.bib", "--hop", "--no-openalex"])

    def test_hop_network_failure_is_note(self):
        t = self.table(10, set())
        del t[OA + "doi:10.1/a?select=id,referenced_works"]
        client, _ = make_client(t)
        rec = cc.make_rec("k", {"title": "Some study", "author": "Smith", "year": "2020", "doi": "10.1/a"})
        res = cc.check_one(client, rec, hop=True)
        self.assertEqual(res["verdict"], "verified")
        self.assertIn("error", res["hop"])


if __name__ == "__main__":
    unittest.main()
