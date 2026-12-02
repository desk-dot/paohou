from contextlib import closing
import json
import sqlite3

from history_store import HistoryStore, DuplicateRunError
from longterm_models import validate_entity
from longterm_store import LongTermStore
from longterm_fixtures import StoreFixture, RAW, META


class LongTermStoreTests(StoreFixture):
    def test_annotation_refuses_stale_form_without_replacing_newer_notes(self):
        run = self.run_row()
        self.store.annotate(run["uid"], expected_revision=0, tags=["新标签"], note="新备注")
        for stale in (0, 9):
            with self.assertRaisesRegex(ValueError, "另一窗口"):
                self.store.annotate(run["uid"], expected_revision=stale, note="旧窗口内容")
        self.assertEqual(self.store.enriched_runs()[0]["annotation"]["note"], "新备注")
        self.store.annotate(run["uid"], expected_revision=1, note="核对后修订")
        annotation = self.store.enriched_runs()[0]["annotation"]
        self.assertEqual(annotation["note"], "核对后修订")
        self.assertEqual(annotation["tags"], ["新标签"])

    def test_old_database_is_registered_without_changing_numbers_or_ids(self):
        old = HistoryStore(self.store.path)
        ident = old.add(RAW, **META)
        before = old.list_runs()
        rows = self.store.enriched_runs()
        self.assertEqual(rows[0]["id"], ident)
        self.assertEqual(rows[0]["record"], before[0]["record"])
        self.assertEqual(len(rows[0]["uid"]), 32)
        self.assertEqual(len(self.store.changes("run", rows[0]["uid"])), 1)
        self.store.enriched_runs()
        self.assertEqual(len(self.store.changes("run", rows[0]["uid"])), 1)

    def test_edit_keeps_identity_and_captures_before_and_after(self):
        row = self.run_row()
        self.store.update(row["id"], RAW | {"total_duration_s": 1600}, **META, expected_revision=1)
        updated = self.store.enriched_runs()[0]
        self.assertEqual(updated["uid"], row["uid"])
        self.assertEqual(updated["revision"], 2)
        changes = self.store.changes("run", row["uid"])
        self.assertEqual(changes[0]["before_json"]["record"]["total_duration_s"], 1500)
        self.assertEqual(changes[0]["after_json"]["record"]["total_duration_s"], 1600)

    def test_stale_edit_rejects_without_extra_revision(self):
        row = self.run_row()
        self.store.update(row["id"], RAW | {"total_duration_s": 1600}, **META, expected_revision=1)
        with self.assertRaisesRegex(ValueError, "另一窗口"):
            self.store.update(row["id"], RAW | {"total_duration_s": 1700}, **META, expected_revision=1)
        self.assertEqual(self.store.enriched_runs()[0]["record"]["total_duration_s"], 1600)
        self.assertEqual(len(self.store.changes("run", row["uid"])), 2)

    def test_deleted_run_restores_same_uid_and_annotation(self):
        row = self.run_row()
        self.store.annotate(row["uid"], tags=["合成"], favorite=True)
        self.assertTrue(self.store.delete(row["id"]))
        self.assertEqual(self.store.list_runs(), [])
        ref = self.store.run_references(True)[0]
        self.assertTrue(ref["deleted"])
        new_id = self.store.restore_run(row["uid"], ref["revision"])
        restored = self.store.enriched_runs()[0]
        self.assertEqual(restored["uid"], row["uid"])
        self.assertEqual(restored["id"], new_id)
        self.assertEqual(restored["annotation"]["tags"], ["合成"])
        self.assertEqual(restored["revision"], 3)

    def test_restore_duplicate_preserves_trash_and_existing_run(self):
        row = self.run_row()
        self.store.delete(row["id"])
        self.store.add(RAW, **META)
        with self.assertRaisesRegex(ValueError, "相同记录"):
            self.store.restore_run(row["uid"], 2)
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(sum(r["deleted"] for r in self.store.run_references(True)), 1)

    def test_revert_produces_new_version_without_rewriting_report(self):
        row = self.run_row()
        report = self.store.save_report(kind="local", title="历史报告", run_date=META["run_date"],
                                       body="历史内容", snapshot={"seconds": 1500}, trace=[])
        original = self.store.changes("run", row["uid"])[0]
        self.store.update(row["id"], RAW | {"total_duration_s": 1600}, **META)
        self.store.revert_run(row["uid"], original["id"], 2)
        self.assertEqual(self.store.enriched_runs()[0]["record"]["total_duration_s"], 1500)
        self.assertEqual(self.store.enriched_runs()[0]["revision"], 3)
        self.assertEqual(self.store.get_report(report)["snapshot"], {"seconds": 1500})

    def test_revert_cannot_use_another_run_history(self):
        a, b = self.run_row(), self.run_row("2026-11-02")
        foreign = self.store.changes("run", b["uid"])[0]
        with self.assertRaisesRegex(ValueError, "可恢复"):
            self.store.revert_run(a["uid"], foreign["id"], a["revision"])
        self.assertEqual(self.store.enriched_runs()[1]["revision"], 1)

    def test_entity_stale_revision_and_type_change_are_rejected(self):
        gear = self.entity("gear", {"name": "合成跑鞋"})
        self.store.save_entity("gear", gear["payload"] | {"name": "改名"}, gear["id"], 1)
        for kind, payload in (("gear", gear["payload"]), ("journal", {"date": "2026-11-01"})):
            with self.assertRaises(ValueError):
                self.store.save_entity(kind, payload, gear["id"], 1)
        self.assertEqual(self.store.get_entity(gear["id"])["payload"]["name"], "改名")

    def test_entities_batch_rolls_back_when_second_is_invalid(self):
        with self.assertRaises(ValueError):
            self.store.save_entities([{"kind": "gear", "payload": {"name": "可用"}},
                                      {"kind": "gear", "payload": {"name": ""}}])
        self.assertEqual(self.store.list_entities("gear"), [])
        self.assertEqual(self.store.changes("gear"), [])

    def test_profile_journal_and_annotation_have_single_active_identity(self):
        self.entity("profile", {})
        self.entity("journal", {"date": "2026-11-01"})
        row = self.run_row()
        self.store.annotate(row["uid"], tags=["一"])
        for kind, payload in (("profile", {}), ("journal", {"date": "2026-11-01"}),
                              ("annotation", {"run_uid": row["uid"]})):
            with self.assertRaisesRegex(ValueError, "已存在"):
                self.store.save_entity(kind, payload)

    def test_archive_restore_detects_new_duplicate_identity(self):
        entry = self.entity("journal", {"date": "2026-11-01", "note": "旧"})
        self.store.archive_entity(entry["id"], 1)
        self.entity("journal", {"date": "2026-11-01", "note": "新"})
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.store.archive_entity(entry["id"], 2, archived=False)
        self.assertTrue(self.store.get_entity(entry["id"])["archived"])

    def test_session_range_and_plan_shrink_protect_existing_schedule(self):
        plan = self.plan()
        self.session(plan, "2026-11-20")
        with self.assertRaisesRegex(ValueError, "周期"):
            self.session(plan, "2026-12-01")
        with self.assertRaisesRegex(ValueError, "已有安排"):
            self.store.save_entity("plan", plan["payload"] | {"end_date": "2026-11-10"}, plan["id"], 1)
        self.assertEqual(self.store.get_entity(plan["id"])["revision"], 1)

    def test_completed_session_requires_run_or_written_outcome(self):
        with self.assertRaisesRegex(ValueError, "执行记录"):
            self.session(status="done")
        entity = self.session(status="done", outcome="本人记录无日志的执行")
        self.assertEqual(entity["payload"]["run_uids"], [])

    def test_one_run_cannot_count_in_two_sessions(self):
        row = self.run_row()
        self.session(status="done", run_uids=[row["uid"]])
        with self.assertRaisesRegex(ValueError, "多个安排"):
            self.session(stamp="2026-11-02", status="done", run_uids=[row["uid"]])
        self.assertEqual(len(self.store.list_entities("session")), 1)

    def test_deleted_reference_cannot_be_added_to_new_session(self):
        row = self.run_row()
        self.store.delete(row["id"])
        with self.assertRaisesRegex(ValueError, "已删除"):
            self.session(status="done", run_uids=[row["uid"]])

    def test_archived_equipment_remains_usable_in_old_annotation_edits(self):
        row = self.run_row()
        gear = self.entity("gear", {"name": "旧鞋"})
        self.store.annotate(row["uid"], gear_ids=[gear["id"]])
        self.store.archive_entity(gear["id"], 1)
        self.store.annotate(row["uid"], note="补写当时感受")
        self.assertEqual(self.store.enriched_runs()[0]["annotation"]["gear_ids"], [gear["id"]])

    def test_final_weekly_review_is_immutable_even_through_store_api(self):
        entry = self.entity("weekly_review", {"start_date": "2026-11-01", "end_date": "2026-11-07",
                                             "status": "final", "next_focus": "记录背景"})
        with self.assertRaisesRegex(ValueError, "定稿"):
            self.store.save_entity("weekly_review", entry["payload"] | {"next_focus": "覆盖"}, entry["id"], 1)

    def test_input_validators_reject_bad_numbers_dates_ids_and_states(self):
        cases = [("gear", {"name": "鞋", "initial_km": float("nan")}),
                 ("journal", {"date": "2026-02-30"}),
                 ("journal", {"date": "2026-11-01", "energy": True}),
                 ("session", {"title": "安排", "date": "2026-11-01", "run_uids": ["wrong"]}),
                 ("session", {"title": "安排", "date": "2026-11-01", "status": "skipped"}),
                 ("profile", {"journal_in_agent": "yes"}),
                 ("annotation", {"run_uid": "a" * 32, "tags": ["x"] * 21})]
        for kind, payload in cases:
            with self.subTest(kind=kind, payload=payload):
                with self.assertRaises(ValueError):
                    validate_entity(kind, payload)

    def test_sql_text_is_stored_as_data(self):
        payload = {"name": "'); DROP TABLE runs; --", "note": "合成输入"}
        entity = self.entity("gear", payload)
        self.assertEqual(entity["payload"]["name"], payload["name"])
        self.assertEqual(self.store.list_runs(), [])

    def test_registry_ids_survive_new_store_instance(self):
        row = self.run_row()
        reopened = LongTermStore(self.store.path)
        self.assertEqual(reopened.enriched_runs()[0]["uid"], row["uid"])
        self.assertEqual(reopened.run_for_uid(row["uid"])["id"], row["id"])

    def test_older_program_edits_are_reconciled_without_losing_identity(self):
        row = self.run_row()
        old = HistoryStore(self.store.path)
        old.update(row["id"], RAW | {"total_duration_s": 1800}, **META)
        updated = self.store.enriched_runs()[0]
        self.assertEqual(updated["uid"], row["uid"])
        self.assertEqual(updated["revision"], 2)
        self.assertEqual(self.store.changes("run", row["uid"])[0]["operation"], "external_edit")
        old.delete(row["id"])
        ref = self.store.run_references(True)[0]
        self.assertTrue(ref["deleted"])
        self.assertEqual(ref["revision"], 3)
        self.store.restore_run(ref["uid"], 3)
        self.assertEqual(self.store.list_runs()[0]["record"]["total_duration_s"], 1800)
