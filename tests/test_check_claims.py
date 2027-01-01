import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ck", ROOT / "scripts/check_claims.py")
ck = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ck)
FIX = ROOT / "tests/claims"


def run(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = ck.main([str(a) for a in args])
    return code, buf.getvalue()


class RuleTests(unittest.TestCase):
    """texts/ 是 arXiv 1412.6980 与 2610.41391 的原段落（pdftotext 输出）；L03 是合成夹具。"""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.out = Path(self.d.name) / "r.json"
        self.code, self.log = run(FIX / "claims.csv", "--texts", FIX / "texts", "--json", self.out)
        self.res = json.loads(self.out.read_text())
        self.by = {r["claim_id"]: r for r in self.res["claims"]}

    def tearDown(self):
        self.d.cleanup()

    def test_inflated_number_fails(self):
        self.assertIn("0.582", self.by["C03"]["problems"][0])

    def test_paraphrased_quote_fails(self):
        self.assertIn("找不到原句", self.by["C05"]["problems"][0])

    def test_missing_locator_fails(self):
        self.assertEqual(self.by["C11"]["problems"], ["缺 locator"])

    def test_line_breaks_and_hyphenation_tolerated(self):
        for cid in ("C01", "C02", "C06", "C07", "C10"):
            self.assertEqual(self.by[cid]["rules"], "PASS", cid)

    def test_without_verdicts_everything_rule_clean_is_pending(self):
        self.assertEqual(self.by["C01"]["status"], "PENDING")
        self.assertEqual(self.code, 1)

    def test_numeric_conflict_across_sources_only(self):
        self.assertEqual([c["claim_ids"] for c in self.res["conflicts"]], [["C07", "C09"]])
        self.assertEqual(self.res["topics_compared"], [{"topic": "adam_lr", "claim_ids": ["C07", "C09"]}])


class JudgeTests(unittest.TestCase):
    """verdicts/ 是 2026-11-04 两个模型族的真实独立判断（Claude Sonnet、Codex gpt-5.6-luna）。"""

    def test_combined_verdicts(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "r.json"
            code, _ = run(FIX / "claims.csv", "--texts", FIX / "texts", "--verdicts", FIX / "verdicts", "--json", out)
            res = json.loads(out.read_text())
        by = {r["claim_id"]: r for r in res["claims"]}
        self.assertEqual(code, 1)
        self.assertEqual({k for k, r in by.items() if r["status"] == "PASS"}, {"C01", "C02", "C06", "C07", "C08", "C09"})
        self.assertEqual(by["C04"]["rules"], "PASS")          # 无数字的夸大，规则查不到
        self.assertEqual(by["C04"]["judged"], "contradicted")  # 独立判断拦下
        self.assertEqual(by["C10"]["judged"], "disputed")      # 两个评审不一致，交人工
        self.assertEqual(len(res["judge_conflicts"]), 2)

    def test_all_entailed_exits_zero(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "c.csv").write_text("claim_id,claim,source_key,locator,quote\nX1,ρ 升到 0.482,L02,p.6,raises ρ from 0.396 to 0.482\n")
            (d / "v").mkdir()
            (d / "v" / "a.json").write_text(json.dumps({"family": "claude", "claims": {"X1": {"verdict": "entailed"}}}))
            self.assertEqual(run(d / "c.csv", "--texts", FIX / "texts", "--verdicts", d / "v")[0], 0)

    def test_pack_hides_existing_verdicts_and_refuses_nonempty(self):
        with tempfile.TemporaryDirectory() as d:
            pack = Path(d) / "p"
            run(FIX / "claims.csv", "--pack", pack, "--seed", 1)
            prompt = (pack / "prompt.md").read_text()
            self.assertIn("### C04", prompt)
            self.assertIn("adam_lr：C07, C09", prompt)
            self.assertNotIn("0.001 vs 0.01", prompt)  # 不泄露规则层结论
            with self.assertRaises(SystemExit):
                run(FIX / "claims.csv", "--pack", pack)


class FormatTests(unittest.TestCase):
    def test_bad_value_and_duplicate_id_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.csv"
            p.write_text("claim_id,claim,source_key,locator,quote,value\nA,x,L,p1,q,约 3\n")
            self.assertEqual(run(p)[0], 2)
            p.write_text("claim_id,claim,source_key,locator,quote\nA,x,L,p1,q\nA,y,L,p1,q\n")
            self.assertEqual(run(p)[0], 2)

    def test_numbers_and_ranges(self):
        self.assertEqual(ck.parse_value("0.3-0.5"), (0.3, 0.5))
        self.assertEqual(ck.parse_value("5～3"), (3.0, 5.0))
        self.assertEqual(ck.numbers("1,160 次比较，ρ=0.482"), {1160.0, 0.482})
        self.assertEqual(ck.numbers("β1 = 0.9"), {0.9})


if __name__ == "__main__":
    unittest.main()
