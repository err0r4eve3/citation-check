import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ck2", ROOT / "scripts/check_claims.py")
ck = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ck)

HEAD = "claim_id,claim,source_key,locator,quote,role,polarity\n"
Q = "raises rho from 0.396 to 0.482"


def run(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = ck.main([str(a) for a in args])
    return code, buf.getvalue()


class RoleTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def case(self, rows, verdicts):
        (self.d / "c.csv").write_text(HEAD + "\n".join(rows) + "\n")
        (self.d / "v").mkdir(exist_ok=True)
        (self.d / "v" / "a.json").write_text(json.dumps(
            {"family": "claude", "claims": {k: {"verdict": v} for k, v in verdicts.items()}}))
        out = self.d / "o.json"
        code, log = run(self.d / "c.csv", "--verdicts", self.d / "v", "--json", out)
        return code, log, {r["claim_id"]: r for r in json.loads(out.read_text())["claims"]}, json.loads(out.read_text())

    def test_background_partial_is_warn_exit_0(self):
        code, log, by, _ = self.case([f"B1,x,L,p1,{Q},background,mentioning"], {"B1": "partial"})
        self.assertEqual(by["B1"]["status"], "WARN")
        self.assertEqual(by["B1"]["role"], "background")
        self.assertEqual(code, 0)
        self.assertIn("background", log)

    def test_core_partial_still_fails(self):
        code, _, by, _ = self.case([f"C1,x,L,p1,{Q},core,supporting", f"C2,x,L,p1,{Q},,"], {"C1": "partial", "C2": "not_entailed"})
        self.assertEqual((by["C1"]["status"], by["C2"]["status"]), ("FAIL", "FAIL"))
        self.assertEqual(by["C2"]["role"], "core")  # 缺省 core
        self.assertEqual(code, 1)

    def test_background_contradicted_and_rule_fail_still_fail(self):
        code, _, by, _ = self.case([f"B1,x,L,p1,{Q},background,", "B2,x 99,L,p1,%s,background," % Q],
                                   {"B1": "contradicted", "B2": "not_entailed"})
        self.assertEqual((by["B1"]["status"], by["B2"]["status"]), ("FAIL", "FAIL"))
        self.assertEqual(code, 1)

    def test_old_csv_without_role_columns(self):
        (self.d / "c.csv").write_text(f"claim_id,claim,source_key,locator,quote\nX,x,L,p1,{Q}\n")
        out = self.d / "o.json"
        code, _ = run(self.d / "c.csv", "--json", out)
        res = json.loads(out.read_text())
        self.assertEqual(res["claims"][0]["role"], "core")
        self.assertIsNone(res["polarity"])
        self.assertEqual(code, 1)  # PENDING，与旧行为一致

    def test_bad_role_exit_2(self):
        (self.d / "c.csv").write_text(HEAD + f"X,x,L,p1,{Q},minor,\n")
        self.assertEqual(run(self.d / "c.csv")[0], 2)

    def test_polarity_counts_and_hint(self):
        rows = [f"P{i},x,L,p1,{Q},core,supporting" for i in range(9)] + [f"P9,x,L,p1,{Q},background,mentioning"]
        _, log, _, res = self.case(rows, {f"P{i}": "entailed" for i in range(10)})
        self.assertEqual(res["polarity"]["supporting"], 9)
        self.assertEqual(res["polarity"]["contrasting"], 0)
        self.assertIn("缺少批驳性引文，检查是否被润色抹平了学术分歧", log)
        rows[0] = f"P0,x,L,p1,{Q},core,contrasting"
        _, log, _, res = self.case(rows, {f"P{i}": "entailed" for i in range(10)})
        self.assertNotIn("缺少批驳性引文", log)

    def test_no_hint_under_10_claims(self):
        _, log, _, _ = self.case([f"P{i},x,L,p1,{Q},core,supporting" for i in range(5)], {f"P{i}": "entailed" for i in range(5)})
        self.assertNotIn("缺少批驳性引文", log)


if __name__ == "__main__":
    unittest.main()
