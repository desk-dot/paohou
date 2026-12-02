from datetime import date
from planning import preview_move_pending, commit_move_pending

from longterm_fixtures import StoreFixture, RAW, META, PARTIAL
from planning import (preview_repeat, commit_repeat, move_session, move_pending, candidate_runs,
                      complete_session, plan_progress, agenda, today_actions, export_calendar, export_plan_csv)


class PlanningTests(StoreFixture):
    def test_shift_preview_checks_bounds_before_writing(self):
        plan = self.plan()
        session = self.session(plan, "2026-11-29", target_km=5)
        with self.assertRaisesRegex(ValueError, "超出计划"):
            preview_move_pending(self.store, plan["id"], "2026-11-01", "2026-11-30", 2)
        self.assertEqual(self.store.get_entity(session["id"])["payload"]["date"], "2026-11-29")
        preview = preview_move_pending(self.store, plan["id"], "2026-11-01", "2026-11-30", 1)
        self.assertEqual(preview["rows"][0]["to"], "2026-11-30")
        commit_move_pending(self.store, preview)
        changed = self.store.get_entity(session["id"])
        self.assertEqual(changed["payload"]["date"], "2026-11-30")
        self.assertEqual(changed["payload"]["target_km"], 5)
        self.assertEqual(changed["revision"], 2)

    def test_shift_rejects_new_sessions_after_preview_and_changed_plan(self):
        plan = self.plan()
        original = self.session(plan, "2026-11-01")
        preview = preview_move_pending(self.store, plan["id"], "2026-11-01", "2026-11-10", 1)
        self.session(plan, "2026-11-02")
        with self.assertRaisesRegex(ValueError, "修改"):
            commit_move_pending(self.store, preview)
        self.assertEqual(self.store.get_entity(original["id"])["payload"]["date"], "2026-11-01")
        self.store.save_entity("plan", plan["payload"] | {"name": "新计划名"}, plan["id"], 1)
        with self.assertRaisesRegex(ValueError, "计划已变更"):
            commit_move_pending(self.store, preview)

    def test_shift_rejects_zero_days_and_completed_plan(self):
        plan = self.plan()
        self.session(plan)
        with self.assertRaisesRegex(ValueError, "不能为0"):
            preview_move_pending(self.store, plan["id"], "2026-11-01", "2026-11-30", 0)
        self.store.save_entity("plan", plan["payload"] | {"status": "completed"}, plan["id"], 1)
        with self.assertRaisesRegex(ValueError, "结束"):
            preview_move_pending(self.store, plan["id"], "2026-11-01", "2026-11-30", 1)

    def test_weekday_expansion_has_exact_dates_and_no_automatic_progression(self):
        plan = self.plan("2026-11-02", "2026-11-15")
        preview = preview_repeat(self.store, plan["id"], title="自定安排", weekdays=[0, 2], target_km=4)
        self.assertEqual([r["payload"]["date"] for r in preview["rows"]],
                         ["2026-11-02", "2026-11-04", "2026-11-09", "2026-11-11"])
        self.assertEqual({r["payload"]["target_km"] for r in preview["rows"]}, {4})
        self.assertEqual(self.store.list_entities("session"), [])

    def test_repeat_commit_is_idempotent_for_same_date_title_and_plan(self):
        plan = self.plan("2026-11-02", "2026-11-08")
        preview = preview_repeat(self.store, plan["id"], title="自定", weekdays=[0, 1])
        self.assertEqual(len(commit_repeat(self.store, preview)), 2)
        self.assertEqual(commit_repeat(self.store, preview), [])
        again = preview_repeat(self.store, plan["id"], title="自定", weekdays=[0, 1])
        self.assertEqual(again["new_count"], 0)

    def test_repeat_rejects_plan_changed_after_preview(self):
        plan = self.plan()
        preview = preview_repeat(self.store, plan["id"], title="自定", weekdays=[0])
        self.store.save_entity("plan", plan["payload"] | {"status": "paused"}, plan["id"], 1)
        with self.assertRaisesRegex(ValueError, "发生变化"):
            commit_repeat(self.store, preview)
        self.assertEqual(self.store.list_entities("session"), [])

    def test_repeat_rejects_invalid_days_and_paused_plan(self):
        plan = self.plan()
        for weekdays in ([], [7], [-1], [True], "0,2"):
            with self.assertRaises(ValueError):
                preview_repeat(self.store, plan["id"], title="安排", weekdays=weekdays)
        self.store.save_entity("plan", plan["payload"] | {"status": "paused"}, plan["id"], 1)
        with self.assertRaisesRegex(ValueError, "进行中"):
            preview_repeat(self.store, plan["id"], title="安排", weekdays=[0])

    def test_move_pending_is_atomic_when_a_date_leaves_plan_range(self):
        plan = self.plan("2026-11-01", "2026-11-07")
        first = self.session(plan, "2026-11-02")
        second = self.session(plan, "2026-11-07")
        with self.assertRaisesRegex(ValueError, "周期"):
            move_pending(self.store, plan["id"], "2026-11-01", "2026-11-07", 1,
                         {first["id"]: 1, second["id"]: 1})
        self.assertEqual(self.store.get_entity(first["id"])["payload"]["date"], "2026-11-02")
        self.assertEqual(self.store.get_entity(first["id"])["revision"], 1)

    def test_move_pending_excludes_completed_and_detects_stale_preview(self):
        plan = self.plan()
        pending = self.session(plan, "2026-11-03")
        done = self.session(plan, "2026-11-04", status="done", outcome="已做本人记录")
        move_pending(self.store, plan["id"], "2026-11-01", "2026-11-07", 1, {pending["id"]: 1})
        self.assertEqual(self.store.get_entity(done["id"])["payload"]["date"], "2026-11-04")
        with self.assertRaisesRegex(ValueError, "重新预览"):
            move_pending(self.store, plan["id"], "2026-11-01", "2026-11-07", 1, {pending["id"]: 1})

    def test_move_single_preserves_note_and_requires_pending_state(self):
        plan = self.plan()
        session = self.session(plan, note="原有安排说明")
        move_session(self.store, session["id"], "2026-11-02", 1, "本人调整时间")
        updated = self.store.get_entity(session["id"])
        self.assertEqual(updated["payload"]["note"], "原有安排说明")
        self.assertEqual(updated["payload"]["outcome"], "本人调整时间")
        complete_session(self.store, session["id"], [], "实际完成但无日志", 2)
        with self.assertRaisesRegex(ValueError, "尚未执行"):
            move_session(self.store, session["id"], "2026-11-03", 3)

    def test_candidates_rank_date_and_show_purpose_mismatch(self):
        exact = self.run_row("2026-11-05", purpose="比赛")
        nearby = self.run_row("2026-11-06", seconds=1600)
        self.run_row("2026-11-20")
        session = self.session(stamp="2026-11-05", purpose="轻松跑", target_km=5)
        result = candidate_runs(self.store, session)
        self.assertEqual([r["uid"] for r in result], [exact["uid"], nearby["uid"]])
        self.assertIn("训练目的不同或未填写", result[0]["notes"])
        self.assertEqual(result[1]["day_offset"], 1)

    def test_candidates_exclude_run_already_linked_elsewhere(self):
        row = self.run_row()
        self.session(status="done", run_uids=[row["uid"]])
        candidate = self.session(stamp="2026-11-02")
        self.assertEqual(candidate_runs(self.store, candidate), [])

    def test_progress_uses_due_sessions_and_does_not_count_future_logs(self):
        plan = self.plan()
        past = self.run_row("2026-11-01")
        future = self.run_row("2026-11-20")
        self.session(plan, "2026-11-01", status="done", run_uids=[past["uid"]], target_km=5)
        self.session(plan, "2026-11-20", status="done", run_uids=[future["uid"]])
        self.session(plan, "2026-11-02", status="skipped", outcome="本人调整")
        self.session(plan, "2026-11-03", status="cancelled", outcome="本人取消")
        result = plan_progress(self.store, plan["id"], "2026-11-10")
        self.assertEqual(result["due_count"], 2)
        self.assertEqual(result["done_count"], 1)
        self.assertEqual(result["completion_percent"], 50)
        self.assertEqual(result["actual"]["distance_km"], 5)
        self.assertEqual(result["future_count"], 1)

    def test_progress_no_linked_run_does_not_invent_distance(self):
        plan = self.plan()
        self.session(plan, status="done", outcome="纸上记录完成", target_km=5)
        result = plan_progress(self.store, plan["id"], "2026-11-07")
        self.assertIsNone(result["sessions"][0]["actual_km"])
        self.assertEqual(result["actual"]["distance_km"], 0)
        self.assertEqual(result["done_count"], 1)

    def test_partial_and_deleted_linked_runs_are_visible_limits(self):
        plan = self.plan()
        ident = self.store.add(PARTIAL, **META)
        ref = self.store.uid_for_run(ident)
        self.session(plan, status="done", run_uids=[ref])
        before = plan_progress(self.store, plan["id"], "2026-11-07")
        self.assertEqual(before["actual"]["partial_count"], 1)
        self.assertEqual(before["actual"]["distance_km"], 0)
        self.store.delete(ident)
        after = plan_progress(self.store, plan["id"], "2026-11-07")
        self.assertEqual(after["sessions"][0]["missing_run_uids"], [ref])

    def test_calendar_includes_empty_days_and_links_journal(self):
        self.run_row("2026-11-01")
        self.session(stamp="2026-11-02")
        self.entity("journal", {"date": "2026-11-02", "note": "合成自记"})
        rows = agenda(self.store, "2026-11-01", "2026-11-03")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["distance_km"], 5)
        self.assertEqual(rows[1]["journal"]["note"], "合成自记")
        self.assertEqual(rows[2]["run_uids"], [])

    def test_today_actions_does_not_mark_future_sessions_overdue(self):
        past = self.session(stamp="2026-11-01")
        self.session(stamp="2026-11-20")
        self.store.add_observation("合成观察", "2026-11-03")
        actions = today_actions(self.store, "2026-11-05")
        self.assertEqual({item["type"] for item in actions}, {"session", "observation"})
        self.assertEqual(next(a for a in actions if a["type"] == "session")["id"], past["id"])

    def test_calendar_export_folds_utf8_and_escapes_injected_properties(self):
        title = "合成跑步记录" * 15 + "\nSUMMARY:不能注入"
        session = self.session(title=title, stamp="2026-12-31", note="逗号,分号;反斜杠\\")
        encoded = export_calendar([session], stamp="20261201T000000Z")
        physical_lines = encoded.split(b"\r\n")
        self.assertTrue(all(len(line) <= 75 for line in physical_lines))
        text = encoded.decode("utf-8").replace("\r\n ", "")
        self.assertIn("DTEND;VALUE=DATE:20270101", text)
        self.assertIn("\\nSUMMARY:不能注入", text)
        self.assertEqual(text.count("\r\nSUMMARY:"), 1)
        self.assertIn("\\,分号\\;反斜杠\\\\", text)

    def test_calendar_cancellation_and_csv_formula_protection(self):
        session = self.session(title="=1+1", status="cancelled", outcome="本人取消")
        self.assertIn(b"STATUS:CANCELLED", export_calendar([session]))
        self.assertIn("'=1+1", export_plan_csv([session]).decode("utf-8-sig"))
