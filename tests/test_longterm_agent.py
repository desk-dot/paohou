import copy
import json

from case_storage import persistent_case, restore_case
from investigation import TOOLS, run_case
from longterm_agent import freeze_longterm, execute_longterm, TOOL_DESCRIPTIONS
from longterm_fixtures import StoreFixture, RAW, META
from personal_insights import save_weekly_review
from test_investigation import FakeClient, call, finish
from workspace_service import new_investigation, advance_investigation
from workspace_store import WorkspaceStore


class LongTermAgentTests(StoreFixture):
    def private_context(self):
        self.entity("journal", {"date": "2026-11-01", "sleep_hours": 7, "energy": 4,
                                 "note": "PRIVATE DIARY NEVER SENT"})
        gear = self.entity("gear", {"name": "PRIVATE GEAR NAME", "note": "PRIVATE GEAR NOTE"})
        run = self.run_row()
        self.store.annotate(run["uid"], gear_ids=[gear["id"]])

    def test_default_snapshot_omits_diary_and_equipment(self):
        self.private_context()
        result = freeze_longterm(self.store, "2026-11-02")
        text = json.dumps(result)
        self.assertNotIn("PRIVATE", text)
        self.assertNotIn("journal", result)
        self.assertNotIn("equipment", result)
        self.assertFalse(result["journal_authorized"])
        self.assertFalse(result["gear_authorized"])
        self.assertTrue(all("journal" not in row for row in result["schedule"]))

    def test_explicit_consent_includes_summary_but_not_daily_note(self):
        self.private_context()
        self.entity("profile", {"journal_in_agent": True, "gear_in_agent": True})
        result = freeze_longterm(self.store, "2026-11-02")
        self.assertEqual(result["journal"]["sleep_hours"]["median"], 7)
        self.assertEqual(result["equipment"][0]["name"], "PRIVATE GEAR NAME")
        self.assertNotIn("PRIVATE DIARY NEVER SENT", json.dumps(result))
        self.assertNotIn("PRIVATE GEAR NOTE", json.dumps(result))

    def test_tools_enforce_consent_even_if_imported_payload_contains_data(self):
        case = {"longterm": {"as_of": "2026-11-02", "note": "合成",
                            "journal": {"secret": "ignored"}, "equipment": [{"secret": "ignored"}],
                            "journal_authorized": False, "gear_authorized": False}}
        for tool in ("inspect_journal", "inspect_equipment"):
            result = execute_longterm(case, tool)
            self.assertFalse(result["authorized"])
            self.assertNotIn("secret", json.dumps(result))

    def test_readonly_tool_returns_a_copy_and_does_not_change_store(self):
        plan = self.plan()
        self.session(plan)
        snapshot = freeze_longterm(self.store, "2026-11-02")
        before = copy.deepcopy(snapshot)
        count = len(self.store.changes())
        response = execute_longterm({"longterm": snapshot}, "inspect_schedule")
        response["data"].clear()
        self.assertEqual(snapshot, before)
        self.assertEqual(len(self.store.changes()), count)

    def test_snapshot_bounds_plans_and_ignores_future_and_completed_plans(self):
        for n in range(12):
            self.entity("plan", {"name": f"合成计划{n}", "start_date": "2026-11-01", "end_date": "2026-11-30"})
        self.entity("plan", {"name": "FUTURE PLAN", "start_date": "2026-12-01", "end_date": "2026-12-31"})
        self.entity("plan", {"name": "COMPLETED PLAN", "start_date": "2026-10-01", "end_date": "2026-10-31", "status": "completed"})
        result = freeze_longterm(self.store, "2026-11-02")
        self.assertEqual(len(result["plans"]), 10)
        self.assertEqual(len(result["schedule"]), 42)
        self.assertNotIn("FUTURE PLAN", json.dumps(result))
        self.assertNotIn("COMPLETED PLAN", json.dumps(result))

    def test_only_previous_final_weekly_focus_becomes_followup(self):
        save_weekly_review(self.store, "2026-10-25", "2026-10-31", {"next_focus": "PREVIOUS FINAL"}, finalize=True)
        save_weekly_review(self.store, "2026-11-01", "2026-11-07", {"next_focus": "FUTURE FINAL"}, finalize=True)
        save_weekly_review(self.store, "2026-10-25", "2026-10-31", {"next_focus": "DRAFT"})
        result = freeze_longterm(self.store, "2026-11-02")
        self.assertEqual([r["next_focus"] for r in result["followups"]], ["PREVIOUS FINAL"])

    def test_old_workspace_and_old_cases_remain_supported(self):
        old = WorkspaceStore(self.folder / "legacy.sqlite3")
        self.assertEqual(freeze_longterm(old, "2026-11-01"), {})
        result = execute_longterm({}, "inspect_schedule")
        self.assertFalse(result["available"])
        case, _, _, _ = new_investigation(old, RAW, META, "旧版兼容", "")
        self.assertEqual(case["longterm"], {})

    def test_new_tools_are_declared_and_unknown_writes_are_rejected(self):
        names = [tool["function"]["name"] for tool in TOOLS]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(set(TOOL_DESCRIPTIONS) <= set(names))
        case, _, _, _ = new_investigation(self.store, RAW, META, "合成只读调查", "")
        run_case(FakeClient([call("delete_plan"), call("inspect_current"), call("search_history"),
                            call("inspect_schedule"), finish(["E1", "E2", "E3"])]), case)
        self.assertEqual(case["status"], "complete")
        self.assertEqual(case["trace"][0]["status"], "rejected")
        self.assertEqual(case["evidence"]["E3"]["tool"], "inspect_schedule")

    def test_snapshot_survives_pause_restart_and_later_plan_edit(self):
        plan = self.plan()
        case, ident, revision, _ = new_investigation(self.store, RAW, META, "核对计划跟进", "")
        frozen = copy.deepcopy(case["longterm"])
        revision = advance_investigation(self.store, FakeClient([
            call("inspect_current"), call("search_history"), call("inspect_plan_execution"),
            call("ask_runner", question="是否按自己的安排执行？")]), case, ident, revision)
        self.assertEqual(case["status"], "waiting")
        self.store.save_entity("plan", plan["payload"] | {"name": "修改后的计划"}, plan["id"], 1)
        resumed, loaded_revision = self.store.get_case(ident)
        self.assertEqual(loaded_revision, revision)
        self.assertEqual(resumed["longterm"], frozen)
        self.assertEqual(resumed["calls"], case["calls"])
        advance_investigation(self.store, FakeClient([finish(["E1", "E2", "E3"])]),
                              resumed, ident, revision, "合成回答：已核对")
        self.assertEqual(resumed["status"], "complete")
        self.assertEqual(len(self.store.list_reports(kind="investigation")), 1)

    def test_persistence_excludes_provider_credentials_and_reasoning(self):
        case, _, _, _ = new_investigation(self.store, RAW, META, "合成调查", "")
        case["api_key"] = "SECRET API KEY"
        case["reasoning_content"] = "HIDDEN REASONING"
        case["messages"].append({"role": "assistant", "reasoning_content": "HIDDEN REASONING"})
        saved = persistent_case(case)
        self.assertNotIn("SECRET API KEY", json.dumps(saved))
        self.assertNotIn("HIDDEN REASONING", json.dumps(saved))
        restored = restore_case(saved)
        self.assertEqual(restored["longterm"], case["longterm"])
