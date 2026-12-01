import json
from pathlib import Path
import tempfile
import unittest

from analysis_tools import compare_runs, pace_question_card
from history_review import comparable_history, context_notes, offline_comparison_report, recent_pace
from history_store import DuplicateRunError, HistoryStore


def run(seconds, distance=1):
    return {"total_distance_km": distance, "total_duration_s": seconds}


class HistoryTests(unittest.TestCase):
    def test_saved_run_survives_restart_and_backup_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            first = HistoryStore(Path(temp) / "first.sqlite3")
            run_id = first.add(run(300), run_date="2026-11-01", purpose="轻松跑",
                               effort=4, route="操场")
            loaded = HistoryStore(first.path).list_runs()
            self.assertEqual(loaded[0]["id"], run_id)
            self.assertEqual(loaded[0]["metrics"]["average_pace"], "5:00")
            self.assertEqual(loaded[0]["route"], "操场")
            with self.assertRaises(DuplicateRunError):
                first.add(run(300), run_date="2026-11-01")
            first.update(run_id, run(301), run_date="2026-11-01", purpose="轻松跑",
                         effort=5, route="操场")
            self.assertEqual(first.list_runs()[0]["metrics"]["average_pace"], "5:01")
            second = HistoryStore(Path(temp) / "second.sqlite3")
            self.assertEqual(second.import_json(first.export_json()), 1)
            self.assertEqual(second.import_json(first.export_json()), 0)
            self.assertEqual(second.list_runs()[0]["effort"], 5)
            self.assertTrue(first.delete(run_id))
            self.assertEqual(first.list_runs(), [])

    def test_bad_backup_does_not_partially_import(self):
        with tempfile.TemporaryDirectory() as temp:
            store = HistoryStore(Path(temp) / "runs.sqlite3")
            backup = {"format": "paohou-history-v1", "runs": [
                {"run_date": "2026-11-01", "record": run(300)},
                {"run_date": "2026-11-02", "record": run(-1)},
            ]}
            with self.assertRaisesRegex(ValueError, "第 2 条"):
                store.import_json(json.dumps(backup, ensure_ascii=False))
            self.assertEqual(store.list_runs(), [])

    def test_selects_same_purpose_and_near_distance_before_recent(self):
        with tempfile.TemporaryDirectory() as temp:
            store = HistoryStore(Path(temp) / "runs.sqlite3")
            target = store.add(run(300), run_date="2026-11-01", purpose="轻松跑")
            store.add(run(295), run_date="2026-11-02", purpose="节奏跑")
            store.add(run(600, 2), run_date="2026-11-03", purpose="轻松跑")
            store.add({"splits": [{"distance_km": 1, "pace": "5:00"}]},
                      run_date="2026-11-03", purpose="轻松跑")
            result = comparable_history(run(310), run_date="2026-11-04",
                                        purpose="轻松跑", history=store.list_runs())
            self.assertTrue(result["purpose_matched"])
            self.assertEqual([r["id"] for r in result["runs"]], [target])
            self.assertEqual(result["distance_scope_matches"], 2)

    def test_three_run_median_and_offline_report(self):
        with tempfile.TemporaryDirectory() as temp:
            store = HistoryStore(Path(temp) / "runs.sqlite3")
            for day, seconds in ((1, 300), (2, 305), (3, 310)):
                store.add(run(seconds), run_date=f"2026-11-{day:02d}", purpose="轻松跑")
            history = comparable_history(run(290), run_date="2026-11-04",
                                         purpose="轻松跑", history=store.list_runs())
            trend = recent_pace(run(290), history["runs"])
            self.assertEqual(trend["prior_three_median"], 305)
            self.assertEqual(trend["current_minus_median"], -15)
            baseline = history["runs"][0]
            card = pace_question_card(compare_runs([baseline["record"], run(290)]))
            report = offline_comparison_report(card, current_metadata={
                "run_date": "2026-11-04", "purpose": "轻松跑", "effort": 4,
                "route": "操场", "weather": "阴"},
                                               baseline=baseline, trend=trend,
                                               purpose_matched=True)
            self.assertIn("最近 3 条基线", report)
            self.assertIn("15.0 秒/km", report)
            self.assertIn("不能推断体能变化", report)

    def test_context_difference_is_reported_without_causal_claim(self):
        notes = context_notes(
            {"purpose": "节奏跑", "effort": 8, "route": "操场", "weather": "晴"},
            {"purpose": "轻松跑", "effort": 4, "route": "公园", "weather": "雨"})
        self.assertTrue(any("训练目的不同" in note for note in notes))
        self.assertTrue(any("路线" in note for note in notes))
        self.assertTrue(any("主观用力" in note for note in notes))
        self.assertFalse(any("导致" in note for note in notes))

    def test_shipped_history_example_exercises_trend(self):
        examples = Path(__file__).parents[1] / "examples"
        current = json.loads((examples / "demo.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temp:
            store = HistoryStore(Path(temp) / "runs.sqlite3")
            self.assertEqual(store.import_json((examples / "demo-history.json").read_text(encoding="utf-8")), 3)
            selection = comparable_history(current, run_date="2026-11-21", purpose="轻松跑",
                                           history=store.list_runs())
            self.assertEqual(len(selection["runs"]), 3)
            trend = recent_pace(current, selection["runs"])
            self.assertEqual(trend["prior_three_median"], 364)
            self.assertEqual(trend["current_minus_median"], 8)


if __name__ == "__main__":
    unittest.main()
