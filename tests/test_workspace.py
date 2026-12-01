import copy
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from history_store import HistoryStore
from workspace_store import WorkspaceStore, validate_goal
from workspace_service import (offline_review, new_investigation, advance_investigation,
                               ensure_run, cancel_investigation)
from workspace_backup import export_workspace, import_workspace, preview_backup
from data_import import preview_csv, commit_csv, export_csv, duration_seconds
from training_analytics import (overview, period_series, calendar_days, period_comparison,
                                data_quality, route_summary, split_profile, goal_progress,
                                matched_cohort, filter_runs)
from investigation import _execute
from test_investigation import FakeClient, call, finish

RAW = {"total_distance_km": 5, "total_duration_s": 1800}
META = {"run_date": "2026-11-20", "purpose": "轻松跑", "route": "操场", "weather": "晴", "effort": 3}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "runs.sqlite3"
        self.store = WorkspaceStore(self.path)

    def add(self, raw=RAW, **meta):
        return self.store.add(raw, **(META | meta))

    def goal(self, **values):
        return dict(title="本月记录", metric="distance_km", target=20,
                    start_date="2026-11-01", end_date="2026-11-30", purpose="") | values

    def test_migrates_existing_history_without_losing_runs(self):
        original = HistoryStore(self.path)
        ident = original.add(RAW, **META)
        self.store.list_reports()
        self.store.list_cases()
        self.assertEqual(self.store.list_runs()[0]["id"], ident)
        self.assertEqual(self.store.list_runs()[0]["record"], RAW)

    def test_generate_saves_run_and_report_idempotently(self):
        first = offline_review(self.store, RAW, META)
        second = offline_review(self.store, RAW, META)
        self.assertEqual(first["report_id"], second["report_id"])
        self.assertEqual(len(self.store.list_runs()), 1)
        restarted = WorkspaceStore(self.path)
        self.assertEqual(len(restarted.list_reports()), 1)
        self.assertIn("6:00", restarted.get_report(first["report_id"])["body"])

    def test_numeric_text_representation_does_not_duplicate_run(self):
        a = ensure_run(self.store, RAW, META)
        b = ensure_run(self.store, {"total_distance_km": "5.0", "total_duration_s": "1800.0"}, META)
        self.assertEqual(a, b)
        self.assertEqual(len(self.store.list_runs()), 1)

    def test_report_snapshot_survives_edit_and_delete(self):
        result = offline_review(self.store, RAW, META)
        self.store.update(result["run_id"], dict(RAW, total_duration_s=1900), **META)
        self.store.delete(result["run_id"])
        snapshot = self.store.get_report(result["report_id"])["snapshot"]
        self.assertEqual(snapshot["record"]["total_duration_s"], 1800)
        with self.assertRaises(ValueError):
            ensure_run(self.store, RAW, META, result["run_id"])

    def test_case_resumes_after_new_store_with_no_secret_or_reasoning_persisted(self):
        case, ident, revision, run_id = new_investigation(self.store, RAW, META, "本次怎么复盘？", "无停顿")
        self.assertEqual(case["history"], [])
        case["api_key"] = "SECRET-MUST-NOT-PERSIST"
        client = FakeClient([call("inspect_current"), call("search_history"), call("ask_runner", question="体感如何？")])
        revision = advance_investigation(self.store, client, case, ident, revision)
        self.assertEqual(case["status"], "waiting")
        case["messages"].append({"role": "assistant", "reasoning_content": "PRIVATE-REASONING"})
        ident, revision = self.store.save_case(case, ident, revision)
        backup = export_workspace(self.store).decode()
        self.assertNotIn("SECRET-MUST-NOT-PERSIST", backup)
        self.assertNotIn("PRIVATE-REASONING", backup)
        restarted = WorkspaceStore(self.path)
        restored, revision = restarted.get_case(ident)
        self.assertEqual(restored["status"], "waiting")
        self.assertEqual(restored["messages"][-1]["tool_calls"][0]["function"]["name"], "ask_runner")
        advance_investigation(restarted, FakeClient([finish(["E1", "E2"])]), restored, ident, revision, "3/10")
        self.assertEqual(restarted.get_case(ident)[0]["status"], "complete")
        self.assertEqual(len(restarted.list_reports(kind="investigation")), 1)

    def test_stale_window_cannot_overwrite_or_invoke_model(self):
        case, ident, revision, _ = new_investigation(self.store, RAW, META, "复盘", "")
        self.store.save_case(case, ident, revision)
        class NoCall:
            def chat(self, *args, **kwargs):
                raise AssertionError("must not call remote API")
        with self.assertRaises(ValueError):
            advance_investigation(self.store, NoCall(), case, ident, revision)

    def test_cancellation_preserves_visible_history(self):
        case, ident, revision, _ = new_investigation(self.store, RAW, META, "复盘", "")
        cancel_investigation(self.store, ident, revision)
        self.assertEqual(self.store.get_case(ident)[0]["status"], "cancelled")

    def test_current_and_future_runs_excluded_from_investigation_history(self):
        self.add(run_date="2026-11-21")
        self.add(run_date="2026-11-19")
        case, _, _, run_id = new_investigation(self.store, RAW, META, "复盘", "")
        self.assertEqual(len(case["history"]), 1)
        self.assertNotEqual(case["history"][0]["id"], run_id)
        self.assertEqual(_execute(case, "inspect_period", {"days": 7})["current"]["full_run_count"], 2)

    def test_agent_queries_goals_and_observation_feedback(self):
        self.store.save_goal(self.goal())
        observation = self.store.add_observation("记录停顿", "2026-11-19")
        self.store.update_observation(observation, "done", "全程没有停顿")
        case, _, _, _ = new_investigation(self.store, RAW, META, "目标完成多少？", "")
        self.assertEqual(_execute(case, "inspect_goals", {})["goals"][0]["actual"], 5)
        self.assertEqual(_execute(case, "inspect_observations", {})["observations"][0]["outcome"], "全程没有停顿")
        self.assertEqual(_execute(case, "inspect_quality", {})["complete_context"], 1)
        self.assertFalse(_execute(case, "inspect_splits", {})["available"])

    def test_backup_round_trip_and_repeat_restore_are_non_destructive(self):
        offline_review(self.store, RAW, META)
        self.store.save_goal(self.goal())
        observation = self.store.add_observation("补记天气", "2026-11-25")
        self.store.update_observation(observation, "done", "晴，无风")
        case, ident, revision, _ = new_investigation(self.store, RAW, META, "复盘", "")
        advance_investigation(self.store, FakeClient([call("ask_runner", question="有停顿吗？")]), case, ident, revision)
        data = export_workspace(self.store)
        self.assertEqual(preview_backup(data)["counts"]["runs"], 1)
        other = WorkspaceStore(Path(self.temp.name) / "restored.sqlite3")
        counts = import_workspace(other, data)
        self.assertEqual(counts, {"runs": 1, "reports": 1, "cases": 1, "goals": 1, "observations": 1})
        self.assertEqual(other.get_case(ident)[0]["status"], "waiting")
        self.assertEqual(other.list_observations()[0]["outcome"], "晴，无风")
        self.assertTrue(all(v == 0 for v in import_workspace(other, data).values()))

    def test_bad_backup_rolls_back_entire_import(self):
        self.add()
        good = json.loads(export_workspace(self.store))
        good["goals"] = [{"id": "a" * 32, "payload": json.dumps(self.goal(target=-1)), "archived": 0}]
        other = WorkspaceStore(Path(self.temp.name) / "bad.sqlite3")
        with self.assertRaises(ValueError):
            import_workspace(other, json.dumps(good).encode())
        self.assertEqual(other.list_runs(), [])

    def test_goal_progress_counts_only_full_records_and_dates(self):
        self.add()
        self.add({"splits": [{"distance_km": 1, "pace": "6:00"}]}, run_date="2026-11-19")
        self.add(run_date="2026-12-01")
        progress = goal_progress(self.goal(), self.store.list_runs(), "2026-11-30")
        self.assertEqual(progress["actual"], 5)
        self.assertEqual(progress["remaining"], 15)
        self.assertEqual(goal_progress(self.goal(), self.store.list_runs(), "2026-10-31")["status"], "未开始")
        self.assertEqual(goal_progress(self.goal(), self.store.list_runs(), "2026-12-02")["status"], "周期已结束")

    def test_invalid_goals_and_empty_completed_observations_rejected(self):
        for goal in [self.goal(target=True), self.goal(target=float("nan")), self.goal(metric="run_count", target=1.5),
                     self.goal(end_date="2026-10-01"), self.goal(metric="injury_score")]:
            with self.assertRaises(ValueError):
                self.store.save_goal(goal)
        ident = self.store.add_observation("记录体感", "2026-11-22")
        with self.assertRaises(ValueError):
            self.store.update_observation(ident, "done", "")

    def test_goal_archiving_preserves_history(self):
        ident = self.store.save_goal(self.goal())
        self.store.archive_goal(ident)
        self.assertEqual(self.store.list_goals(), [])
        self.assertEqual(len(self.store.list_goals(True)), 1)
        self.store.archive_goal(ident, False)
        self.assertEqual(len(self.store.list_goals()), 1)

    def test_aggregates_weight_by_distance_and_separate_partial_scope(self):
        self.add({"total_distance_km": 1, "total_duration_s": 300})
        self.add({"total_distance_km": 9, "total_duration_s": 3600}, run_date="2026-11-19")
        self.add({"splits": [{"distance_km": 8, "pace": "2:00"}]}, run_date="2026-11-18")
        summary = overview(self.store.list_runs())
        self.assertEqual(summary["weighted_pace"], "6:30")
        self.assertEqual(summary["distance_km"], 10)
        self.assertEqual(summary["partial_distance_km"], 8)

    def test_calendar_includes_zero_days_and_week_crosses_year(self):
        self.add(run_date="2026-12-31")
        self.add(run_date="2027-01-01")
        rows = self.store.list_runs()
        self.assertEqual(len(period_series(rows, "2026-12-28", "2027-01-03")), 1)
        days = calendar_days(rows, "2026-12-30", "2027-01-02")
        self.assertEqual([r["count"] for r in days], [0, 1, 1, 0])
        comparison = period_comparison(rows, "2027-01-02", 2)
        self.assertEqual(comparison["current"]["full_run_count"], 1)
        self.assertEqual(comparison["previous"]["full_run_count"], 1)

    def test_zero_baseline_percentage_is_unknown(self):
        self.add()
        result = period_comparison(self.store.list_runs(), "2026-11-20", 7)
        self.assertIsNone(result["differences"]["distance_km"]["percent"])

    def test_split_statistics_are_distance_weighted(self):
        result = split_profile({"splits": [{"distance_km": 1, "pace": "5:00"}, {"distance_km": 3, "pace": "7:00"}]})
        self.assertEqual(result["weighted_mean_seconds"], 390)
        self.assertAlmostEqual(result["weighted_std_seconds"], (2700) ** .5)
        self.assertEqual(result["fastest_segment"], 1)

    def test_quality_routes_filters_and_cohort_minimum(self):
        self.add(route="", effort=None)
        history = self.store.list_runs()
        self.assertEqual(data_quality(history)["missing"]["route"], 1)
        self.assertEqual(route_summary(history)[0]["route"], "未标注")
        self.assertEqual(filter_runs(history, purpose="比赛"), [])
        current = dict(RAW, total_duration_s=1900)
        self.assertIsNone(matched_cohort(current, META, history)["median_seconds"])
        with self.assertRaises(ValueError):
            filter_runs(history, "2026-12-01", "2026-11-01")

    def test_csv_preview_atomic_import_and_duplicate_skip(self):
        data = b"run_date,distance_km,duration\n2026-11-20,5,30:00\n2026-11-21,5,31:00\n"
        preview = preview_csv(data)
        self.assertEqual(preview["rows"][0]["pace"], "6:00")
        self.assertEqual(commit_csv(self.store, data), 2)
        self.assertEqual(commit_csv(self.store, data), 0)
        bad = data + b"2026-11-22,-5,30:00\n"
        with self.assertRaises(ValueError):
            commit_csv(self.store, bad)
        self.assertEqual(len(self.store.list_runs()), 2)

    def test_csv_rejects_ambiguous_headers_and_bad_duration(self):
        for value in (b"run_date,distance_km,duration,duration\n", b"run_date,distance_km,wrong\n"):
            with self.assertRaises(ValueError):
                preview_csv(value)
        self.assertEqual(duration_seconds("1:02:03"), 3723)
        for value in ("1:60:00", "3:75", "1:2:x"):
            with self.assertRaises(ValueError):
                duration_seconds(value)

    def test_chinese_csv_and_formula_protection(self):
        data = "日期,距离,用时,路线\n2026-11-20,5,30:00,=1+1\n".encode("gb18030")
        self.assertEqual(preview_csv(data)["encoding"], "gb18030")
        commit_csv(self.store, data)
        self.assertIn("'=1+1", export_csv(self.store.list_runs()).decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
