import json
import os
from pathlib import Path
import subprocess
import sys

from import_workbench import stage_import
from longterm_fixtures import StoreFixture, RAW, META
from longterm_store import LongTermStore
from test_activity_files import gpx, POINTS

SCRIPT = str(Path(__file__).parents[1] / "longterm_cli.py")


class LongTermCLITests(StoreFixture):
    def invoke(self, *args, code=0, database=None):
        environment = os.environ.copy()
        environment.update(PYTHONIOENCODING="utf-8", RUN_API_KEY="")
        process = subprocess.run([sys.executable, SCRIPT, "--db", str(database or self.store.path), *map(str, args)],
            cwd=self.folder, env=environment, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        self.assertNotIn("Traceback", process.stderr)
        if code == 0:
            return json.loads(process.stdout)
        return process.stderr

    def json_file(self, name, value):
        path = self.folder / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def test_status_health_and_empty_list_without_ui_or_api(self):
        result = self.invoke("status", "--date", "2026-11-30")
        self.assertEqual(result["recent"]["full_run_count"], 0)
        self.assertEqual(self.invoke("list", "plan"), [])
        self.assertEqual(self.invoke("health")["integrity"], ["ok"])

    def test_save_preview_commit_and_optimistic_revision(self):
        path = self.json_file("gear.json", {"name": "合成CLI装备"})
        preview = self.invoke("save", "gear", path)
        self.assertFalse(preview["will_write"])
        self.assertEqual(self.store.list_entities("gear"), [])
        created = self.invoke("save", "gear", path, "--commit")
        self.json_file("gear.json", {"name": "更新后"})
        self.invoke("save", "gear", path, "--id", created["id"], "--revision", 0, "--commit", code=1)
        updated = self.invoke("save", "gear", path, "--id", created["id"], "--revision", 1, "--commit")
        self.assertEqual(updated["revision"], 2)
        self.assertEqual(self.store.get_entity(created["id"])["payload"]["name"], "更新后")

    def test_plan_schedule_shift_matching_complete_and_calendar_export(self):
        plan = self.plan()
        preview = self.invoke("schedule", plan["id"], "--title", "合成周日", "--weekdays", "6", "--km", 5)
        self.assertEqual(preview["new_count"], 5)
        self.assertEqual(self.store.list_entities("session"), [])
        added = self.invoke("schedule", plan["id"], "--title", "合成周日", "--weekdays", "6", "--km", 5, "--commit")
        self.assertEqual(len(added["added_ids"]), 5)
        run = self.run_row()
        session = next(e for e in self.store.list_entities("session") if e["payload"]["date"] == "2026-11-01")
        matches = self.invoke("match", session["id"])
        self.assertEqual(matches[0]["uid"], run["uid"])
        self.invoke("complete", session["id"], "--runs", run["uid"], "--revision", 1, "--commit")
        progress = self.invoke("plan", plan["id"], "--date", "2026-11-02")
        self.assertEqual(progress["done_count"], 1)
        before = self.invoke("shift", plan["id"], "--start", "2026-11-08", "--end", "2026-11-08", "--days", 1)
        self.assertEqual(before["rows"][0]["to"], "2026-11-09")
        self.invoke("shift", plan["id"], "--start", "2026-11-08", "--end", "2026-11-08", "--days", 1, "--commit")
        destination = self.folder / "my calendar.ics"
        self.invoke("calendar", "--start", "2026-11-01", "--end", "2026-11-30", "--output", destination)
        self.assertIn(b"BEGIN:VCALENDAR", destination.read_bytes())
        original = destination.read_bytes()
        self.invoke("calendar", "--start", "2026-11-01", "--end", "2026-11-30", "--output", destination, code=1)
        self.assertEqual(destination.read_bytes(), original)

    def test_json_import_stages_then_requires_specific_confirmed_batch(self):
        path = self.json_file("run.json", RAW)
        preview = self.invoke("import", path, "--format", "json", "--date", "2026-11-01")
        self.assertEqual(preview["count"], 1)
        self.assertEqual(self.store.list_entities("inbox"), [])
        staged = self.invoke("import", path, "--format", "json", "--date", "2026-11-01", "--commit")
        self.assertEqual(self.store.list_runs(), [])
        self.invoke("inbox", "--commit", code=1)
        self.assertEqual(len(self.invoke("inbox")), 1)
        self.assertEqual(self.invoke("inbox", "--batch", staged["batch_id"])["invalid"], 0)
        result = self.invoke("inbox", "--batch", staged["batch_id"], "--commit")
        self.assertEqual(result["added"], 1)
        self.assertEqual(len(self.store.list_runs()), 1)

    def test_csv_custom_mapping_units_and_bad_rows_stay_pending(self):
        path = self.folder / "mapped.csv"
        path.write_text("DAY,METERS,MINUTES\n2026/11/01,2500,15.5\n2026/11/02,0,12\n", encoding="utf-8")
        mapping = self.json_file("mapping.json", {"run_date": "DAY", "distance": "METERS", "duration": "MINUTES"})
        args = ("import", path, "--format", "csv", "--mapping", mapping, "--distance-unit", "m",
                "--duration-unit", "minutes", "--date-format", "slash")
        preview = self.invoke(*args)
        self.assertEqual(preview["count"], 2)
        self.assertEqual(preview["invalid"], 1)
        self.assertEqual(preview["rows"][0]["record"]["total_duration_s"], 930)
        batch = self.invoke(*args, "--commit")
        self.invoke("inbox", "--batch", batch["batch_id"], "--commit", code=1)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(len(self.store.list_entities("inbox")), 2)

    def test_gpx_import_offline_reaches_inbox(self):
        path = self.folder / "synthetic.gpx"
        path.write_bytes(gpx(POINTS))
        preview = self.invoke("import", path, "--format", "gpx")
        self.assertEqual(preview["invalid"], 0)
        batch = self.invoke("import", path, "--format", "gpx", "--commit")
        result = self.invoke("inbox", "--batch", batch["batch_id"], "--commit")
        self.assertEqual(result["added"], 1)
        self.assertGreater(self.store.list_runs()[0]["metrics"]["distance_km"], 1)

    def test_tags_bulk_filters_export_and_version_history(self):
        run = self.run_row(route="", effort=None)
        self.invoke("tags", "--runs", run["uid"], "--tags", "合成,收藏")
        self.assertFalse(self.store.enriched_runs()[0]["annotation"])
        self.invoke("tags", "--runs", run["uid"], "--tags", "合成,收藏", "--commit")
        self.invoke("bulk", "--runs", run["uid"], "--field", "route", "--value", "合成操场", "--commit")
        filters = self.json_file("filters.json", {"tags": ["收藏"], "route": "操场"})
        selected = self.invoke("search", "--filters", filters)
        self.assertEqual(selected[0]["uid"], run["uid"])
        output = self.folder / "filtered.csv"
        self.invoke("search", "--filters", filters, "--output", output)
        self.assertIn("合成操场", output.read_text(encoding="utf-8-sig"))
        changes = self.invoke("history", run["uid"])
        self.assertEqual(changes[0]["revision"], 2)
        self.assertTrue(self.invoke("quality")["missing"])

    def test_review_export_finalize_and_existing_output_preserved_before_save(self):
        self.run_row()
        output = self.folder / "review.md"
        args = ("review", "--start", "2026-11-01", "--end", "2026-11-07")
        self.invoke(*args, "--finalize", "--commit", code=1)
        self.assertEqual(self.store.list_entities("weekly_review"), [])
        self.invoke(*args, "--next-focus", "合成观察重点", "--finalize", "--commit", "--output", output)
        original = output.read_bytes()
        self.assertIn("合成观察重点", original.decode())
        self.invoke(*args, "--next-focus", "不会保存的第二份", "--commit", "--output", output, code=1)
        self.assertEqual(len(self.store.list_entities("weekly_review")), 1)
        self.assertEqual(output.read_bytes(), original)

    def test_annual_backup_restore_isolated_and_idempotent(self):
        self.run_row()
        self.plan()
        year = self.folder / "year.json"
        self.invoke("annual", 2026, "--output", year)
        self.assertEqual(json.loads(year.read_text(encoding="utf-8"))["summary"]["distance_km"], 5)
        backup = self.folder / "backup.json"
        self.invoke("backup", backup)
        target = self.folder / "restored.sqlite3"
        preview = self.invoke("restore", backup, database=target)
        self.assertEqual(preview["active_runs"], 1)
        self.assertEqual(LongTermStore(target).list_runs(), [])
        result = self.invoke("restore", backup, "--commit", database=target)
        self.assertEqual(result["runs_added"], 1)
        repeat = self.invoke("restore", backup, "--commit", database=target)
        self.assertEqual(repeat["runs_added"], 0)
        self.assertEqual(repeat["entities_added"], 0)
        self.assertEqual(len(self.invoke("checkpoint", database=target)), 2)

    def test_recycle_and_revert_use_explicit_revision(self):
        run = self.run_row()
        self.store.update(run["id"], RAW | {"total_duration_s": 1600}, **META)
        history = self.invoke("history", run["uid"])
        old = next(h for h in history if h["revision"] == 1)
        self.invoke("revert", run["uid"], "--change", old["id"], "--revision", 1, "--commit", code=1)
        self.invoke("revert", run["uid"], "--change", old["id"], "--revision", 2, "--commit")
        self.assertEqual(self.store.list_runs()[0]["metrics"]["duration_s"], 1500)
        self.store.delete(run["id"])
        ref = self.invoke("recycle")[0]
        self.invoke("recycle", "--restore", ref["uid"], "--revision", ref["revision"], "--commit")
        self.assertEqual(self.store.enriched_runs()[0]["uid"], run["uid"])

    def test_missing_malformed_and_invalid_input_exit_one_without_traceback(self):
        self.invoke("import", self.folder / "missing.json", "--format", "json", code=1)
        path = self.folder / "broken.json"
        path.write_text("{", encoding="utf-8")
        self.invoke("save", "plan", path, "--commit", code=1)
        self.invoke("status", "--date", "not-a-date", code=1)
        self.invoke("annual", 1800, code=1)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.store.list_entities("plan"), [])
