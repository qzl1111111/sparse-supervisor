"""Independent synthetic fixtures. No model or external application required."""
import importlib.util
import json
from pathlib import Path
import unittest

DIR = Path(__file__).resolve().parents[1] / "skills/sparse-supervisor/scripts/theory"
if not DIR.exists():
    DIR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("expert", DIR / "expert.py")
expert = importlib.util.module_from_spec(spec)
spec.loader.exec_module(expert)

CASES = {
    "relax": ([-0.03, 0.02], "margin_eV_A", 0.01),
    "bader": ([6, 6.25], "net_charge_e", -0.25),
    "workfunction": ([3.3, -1.8], "workfunction_eV", 5.1),
    "adsorption": ([-25, -18, -3, 2], "mean_adsorption_eV", -0.5),
    "increment": ([-28.9, -26, -3], "incremental_adsorption_eV", 0.1),
    "surface": ([-12, -4, 4, 20], "gamma_eV_A2", 0.1),
    "barrier": ([-4, -3, -4.5], "reverse_eV", 1.5),
    "oxygen": ([[1.07, 1.57, 1.33, 0.95]], "ORR_UL_V", 0.95),
}


def fixture(task):
    schema = expert.schema(task)
    return {**dict(zip(schema["values"], CASES[task][0], strict=True)),
            **dict.fromkeys(schema["require_true"], True)}


class TestTheory(unittest.TestCase):
    def test_answers(self):
        self.assertEqual(set(CASES), set(expert.SCHEMAS))
        for task, (_, key, expected) in CASES.items():
            with self.subTest(task=task):
                out = expert.check(task, fixture(task))
                self.assertEqual(out["status"], "conditional")
                self.assertAlmostEqual(out["result"][key], expected)

    def test_each_missing_and_unverified_field(self):
        for task in CASES:
            for k in fixture(task):
                data = fixture(task)
                del data[k]
                out = expert.check(task, data)
                self.assertEqual(out, dict(status="missing", missing=[k]))
            for k in expert.schema(task)["require_true"]:
                for value in (False, "true", 1):
                    out = expert.check(task, {**fixture(task), k: value})
                    self.assertEqual(out["status"], "blocked")
                    self.assertNotIn("result", out)

    def test_invalid_numbers_and_references(self):
        for task, fields in [
            ("relax", {"ediffg_eV_A": 0.01}),
            ("relax", {"max_free_force_eV_A": 0.03}),
            ("bader", {"basin_e": True}),
            ("workfunction", {"vacuum_eV": float("nan")}),
            ("workfunction", {"vacuum_Ha": 1.0}),
            ("adsorption", {"count": 0}),
            ("adsorption", {"count": 1.5}),
            ("increment", {"molecule_eV": "3"}),
            ("surface", {"area_A2": -10}),
            ("barrier", {"saddle_eV": -5}),
            ("oxygen", {"oer_steps_eV": [1, 1, 1]}),
            ("oxygen", {"oer_steps_eV": [1, 2, 3, 4]}),
        ]:
            with self.subTest(task=task, fields=fields):
                out = expert.check(task, {**fixture(task), **fields})
                self.assertIn(out["status"], ("invalid", "blocked"))
                self.assertNotIn("result", out)

    def test_reverse_and_ties(self):
        x = expert.check("oxygen", fixture("oxygen"))["result"]
        self.assertEqual(x["OER_limiting_steps"], [2])
        self.assertEqual(x["ORR_limiting_steps"], [1])
        self.assertEqual(x["ORR_steps_eV"], [-0.95, -1.33, -1.57, -1.07])
        y = expert.check("oxygen", {**fixture("oxygen"), "oer_steps_eV": [1.23]*4})["result"]
        self.assertEqual(y["ORR_limiting_steps"], [1, 2, 3, 4])
        self.assertEqual(y["OER_eta_V"], 0)

    def test_retrieval_is_not_execution(self):
        routes = json.loads((DIR / "routes.json").read_text("utf8"))["routes"]
        for r in routes:
            self.assertEqual(expert.guide(r["id"], routes)["id"], r["id"])
        self.assertEqual(expert.guide("ACF.dat Bader", routes)["check"], "bader")
        for q in ("", "NELM = 60", "7 1 8", "unrelated request"):
            self.assertEqual(expert.guide(q, routes)["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
