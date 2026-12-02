from datetime import date
import json
import os
from pathlib import Path
from unittest import mock

from demo_workspace import create_demo
from import_workbench import pending_preview, commit_inbox
from longterm_backup import export_longterm, import_longterm, workspace_health
from longterm_fixtures import StoreFixture
from longterm_store import LongTermStore
from personal_insights import experiment_result, save_weekly_review
from planning import plan_progress
from test_investigation import FakeClient, call, finish
from workspace_service import new_investigation, advance_investigation


class DemoWorkflowTests(StoreFixture):
    def test_bootstrap_demo_uses_separate_environment_without_changing_parent(self):
        import bootstrap
        from types import SimpleNamespace
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.folder), "PAOHOU_DATA_DIR": "PERSONAL"}):
            with mock.patch("bootstrap.ensure_environment", return_value=Path("local-python")), \
                 mock.patch("bootstrap.dependencies_ready", return_value=True), \
                 mock.patch("demo_workspace.create_demo", return_value={"synthetic": True}) as seed, \
                 mock.patch("bootstrap.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
                self.assertEqual(bootstrap.main(["--demo"]), 0)
                target = self.folder / "PaohouDemo-v3" / "runs.sqlite3"
                seed.assert_called_once_with(target)
                launched = run.call_args.kwargs["env"]
                self.assertEqual(launched["PAOHOU_DATA_DIR"], str(target.parent))
                self.assertEqual(launched["PAOHOU_DEMO"], "1")
                self.assertEqual(os.environ["PAOHOU_DATA_DIR"], "PERSONAL")

    def test_bootstrap_preserves_existing_demo_and_prepare_does_not_seed(self):
        import bootstrap
        from types import SimpleNamespace
        folder = self.folder / "PaohouDemo-v3"
        folder.mkdir()
        target = folder / "runs.sqlite3"
        target.write_bytes(b"existing demo is not replaced")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.folder)}):
            with mock.patch("bootstrap.ensure_environment", return_value=Path("local-python")), \
                 mock.patch("bootstrap.dependencies_ready", return_value=True), \
                 mock.patch("demo_workspace.create_demo") as seed, \
                 mock.patch("bootstrap.subprocess.run", return_value=SimpleNamespace(returncode=0)):
                self.assertEqual(bootstrap.main(["--demo"]), 0)
                self.assertEqual(bootstrap.main(["--demo", "--prepare"]), 0)
                seed.assert_not_called()
                self.assertEqual(target.read_bytes(), b"existing demo is not replaced")

    def demo(self):
        path = self.folder / "separate-demo" / "runs.sqlite3"
        result = create_demo(path, "2026-12-01")
        return LongTermStore(path), result

    def test_synthetic_seed_is_complete_isolated_and_never_overwrites(self):
        personal = self.run_row()
        store, result = self.demo()
        self.assertTrue(result["synthetic"])
        self.assertGreater(result["runs"], 20)
        for kind in ("plan", "session", "journal", "gear", "annotation", "collection", "experiment", "weekly_review", "inbox", "profile"):
            self.assertTrue(store.list_entities(kind), kind)
        self.assertEqual(len(store.list_goals()), 1)
        self.assertEqual(len(store.list_observations()), 1)
        self.assertEqual(len(store.list_reports()), 2)
        self.assertEqual(len([r for r in store.run_references(True) if r["deleted"]]), 1)
        self.assertEqual(self.store.enriched_runs()[0]["uid"], personal["uid"])
        before = store.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "已存在"):
            create_demo(store.path, "2026-12-02")
        self.assertEqual(store.path.read_bytes(), before)

    def test_seed_failure_does_not_publish_partial_database(self):
        target = self.folder / "bad-date.sqlite3"
        with self.assertRaises(ValueError):
            create_demo(target, "bad-date")
        self.assertFalse(target.exists())
        with mock.patch("demo_workspace.populate_demo", side_effect=ValueError("injected failure")):
            with self.assertRaisesRegex(ValueError, "injected"):
                create_demo(target, "2026-12-01")
        self.assertFalse(target.exists())

    def test_full_journey_correct_import_followup_agent_and_restore(self):
        store, _ = self.demo()
        pending = store.list_entities("inbox")[0]
        self.assertEqual(pending_preview(store, pending["payload"]["batch_id"])["invalid"], 1)
        changed = pending["payload"] | {"record": {"total_distance_km": 2.5, "total_duration_s": 930}}
        store.save_entity("inbox", changed, pending["id"], pending["revision"])
        imported = commit_inbox(store, {pending["id"]: 2}, confirmed=True)
        self.assertEqual(imported["added"], 1)
        run = next(r for r in store.enriched_runs() if r["metrics"]["distance_km"] == 2.5)
        plan = store.list_entities("plan")[0]
        progress = plan_progress(store, plan["id"], "2026-12-01")
        self.assertGreater(progress["done_count"], 20)
        self.assertGreater(progress["due_count"], progress["done_count"])
        study = store.list_entities("experiment")[0]
        result = experiment_result(store, study["payload"], "2026-12-01")
        self.assertTrue(result["sufficient"])
        draft = next(e for e in store.list_entities("weekly_review") if e["payload"]["status"] == "draft")
        save_weekly_review(store, draft["payload"]["start_date"], draft["payload"]["end_date"],
            {"went_well": "合成：已核对导入", "next_focus": "合成：观察天气"}, finalize=True, existing=draft)
        meta = {k: run[k] for k in ("run_date", "purpose", "effort", "route", "weather")}
        case, ident, revision, _ = new_investigation(store, run["record"], meta, "合成：跟进计划与上周观察", "", run["id"])
        advance_investigation(store, FakeClient([call("inspect_current"), call("search_history"),
            call("inspect_trend"), call("inspect_plan_execution"), call("inspect_review_followup"),
            finish(["E1", "E2", "E3", "E4", "E5"])]), case, ident, revision)
        self.assertEqual(case["status"], "complete")
        target = LongTermStore(self.folder / "migrated.sqlite3")
        import_longterm(target, export_longterm(store))
        self.assertEqual(workspace_health(target)["relations"], "ok")
        self.assertEqual(target.get_case(ident)[0]["status"], "complete")
        self.assertEqual(target.get_entity(draft["id"])["payload"]["status"], "final")
        self.assertEqual({r["uid"] for r in target.enriched_runs()}, {r["uid"] for r in store.enriched_runs()})

    def test_demo_repeats_for_a_different_date_without_calendar_assumptions(self):
        path = self.folder / "other-day.sqlite3"
        create_demo(path, "2027-01-03")
        store = LongTermStore(path)
        self.assertEqual(workspace_health(store)["relations"], "ok")
        plans = store.list_entities("plan")
        self.assertEqual(plans[0]["payload"]["end_date"], "2027-01-17")
        self.assertTrue(all("人工合成" in row["record"]["uncertainties"][0] for row in store.list_runs()))
