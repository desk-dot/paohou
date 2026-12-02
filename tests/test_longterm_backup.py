from contextlib import closing
import json
from pathlib import Path

from import_workbench import stage_import
from longterm_backup import (export_longterm, preview_longterm, import_longterm, create_checkpoint,
                             read_checkpoint, list_checkpoints, workspace_health)
from longterm_fixtures import StoreFixture, RAW, META
from longterm_store import LongTermStore
from workspace_backup import export_workspace, import_workspace
from workspace_store import encode


class LongTermBackupTests(StoreFixture):
    def populated(self):
        run = self.run_row()
        plan = self.plan()
        gear = self.entity("gear", {"name": "合成鞋"})
        session = self.session(plan, status="done", run_uids=[run["uid"]])
        self.store.annotate(run["uid"], gear_ids=[gear["id"]], tags=["合成"])
        journal = self.entity("journal", {"date": "2026-11-01", "sleep_hours": 7, "energy": 3, "note": "合成"})
        stage_import(self.store, [{"record": RAW, "metadata": META, "line": 1}], "synthetic.json")
        return run, plan, gear, session, journal

    def other(self):
        return LongTermStore(self.folder / "other.sqlite3")

    def mutated_bundle(self, mutate):
        payload = json.loads(export_longterm(self.store))
        mutate(payload)
        return json.dumps(payload, ensure_ascii=False).encode()

    def test_full_roundtrip_preserves_stable_links_and_pending_work(self):
        run, plan, gear, session, journal = self.populated()
        data = export_longterm(self.store)
        preview = preview_longterm(data)
        self.assertEqual(preview["active_runs"], 1)
        self.assertEqual(preview["entities"]["session"], 1)
        target = self.other()
        result = import_longterm(target, data)
        self.assertEqual(result["runs_added"], 1)
        restored = target.enriched_runs()[0]
        self.assertEqual(restored["uid"], run["uid"])
        self.assertEqual(restored["annotation"]["gear_ids"], [gear["id"]])
        self.assertEqual(target.get_entity(session["id"])["payload"]["run_uids"], [run["uid"]])
        self.assertEqual(target.get_entity(journal["id"])["payload"]["sleep_hours"], 7)
        self.assertEqual(target.list_entities("inbox")[0]["payload"]["status"], "pending")
        self.assertEqual(workspace_health(target)["relations"], "ok")

    def test_repeat_restore_adds_no_records_entities_or_history(self):
        self.populated()
        data = export_longterm(self.store)
        target = self.other()
        import_longterm(target, data)
        first_history = len(target.changes(limit=1000))
        result = import_longterm(target, data)
        for field in ("runs_added", "entities_added", "history_added", "base_added"):
            self.assertEqual(result[field], 0)
        self.assertEqual(len(target.changes(limit=1000)), first_history)

    def test_target_existing_record_with_other_uid_is_reused_and_links_remapped(self):
        run, _, gear, session, _ = self.populated()
        target = self.other()
        target_id = target.add(RAW, **META)
        target_uid = target.uid_for_run(target_id)
        self.assertNotEqual(target_uid, run["uid"])
        result = import_longterm(target, export_longterm(self.store))
        self.assertEqual(result["runs_added"], 0)
        self.assertEqual(result["runs_reused"], 1)
        self.assertEqual(target.get_entity(session["id"])["payload"]["run_uids"], [target_uid])
        self.assertEqual(target.enriched_runs()[0]["annotation"]["gear_ids"], [gear["id"]])

    def test_restore_keeps_newer_local_run_and_reports_conflict(self):
        run = self.run_row()
        data = export_longterm(self.store)
        self.store.update(run["id"], RAW | {"total_duration_s": 1800}, **META)
        result = import_longterm(self.store, data)
        self.assertEqual(self.store.list_runs()[0]["record"]["total_duration_s"], 1800)
        self.assertTrue(any(c["kind"] == "run" for c in result["conflicts"]))

    def test_restore_keeps_local_entity_edit_instead_of_overwriting(self):
        gear = self.entity("gear", {"name": "旧名称"})
        data = export_longterm(self.store)
        self.store.save_entity("gear", gear["payload"] | {"name": "新名称"}, gear["id"], 1)
        result = import_longterm(self.store, data)
        self.assertEqual(self.store.get_entity(gear["id"])["payload"]["name"], "新名称")
        self.assertEqual(result["conflicts"][0]["kind"], "gear")

    def test_deleted_run_is_backupable_and_restores_into_trash(self):
        run = self.run_row()
        self.store.annotate(run["uid"], tags=["仍保留"])
        self.store.delete(run["id"])
        target = self.other()
        import_longterm(target, export_longterm(self.store))
        self.assertEqual(target.list_runs(), [])
        ref = target.run_references(True)[0]
        self.assertTrue(ref["deleted"])
        new_id = target.restore_run(ref["uid"], ref["revision"])
        self.assertEqual(target.enriched_runs()[0]["annotation"]["tags"], ["仍保留"])
        self.assertEqual(target.enriched_runs()[0]["id"], new_id)

    def test_active_backup_does_not_resurrect_a_locally_deleted_run(self):
        run = self.run_row()
        data = export_longterm(self.store)
        self.store.delete(run["id"])
        import_longterm(self.store, data)
        self.assertEqual(self.store.list_runs(), [])
        self.assertTrue(self.store.run_references(True)[0]["deleted"])

    def test_invalid_relationship_rejects_whole_bundle_before_target_write(self):
        self.populated()
        def break_link(payload):
            entity = next(e for e in payload["entities"] if e["kind"] == "session")
            entity["payload"]["run_uids"] = ["f" * 32]
        broken = self.mutated_bundle(break_link)
        target = self.other()
        with self.assertRaisesRegex(ValueError, "不存在的跑步"):
            import_longterm(target, broken)
        self.assertEqual(target.list_runs(), [])
        self.assertEqual(target.list_entities("plan"), [])

    def test_missing_or_duplicate_registry_identity_is_rejected(self):
        self.run_row()
        for mutate in (lambda p: p["registry"].clear(),
                       lambda p: p["registry"].append(p["registry"][0].copy())):
            with self.subTest(mutate=mutate):
                with self.assertRaises(ValueError):
                    preview_longterm(self.mutated_bundle(mutate))

    def test_invalid_entity_number_and_revision_are_rejected(self):
        self.entity("gear", {"name": "合成鞋"})
        for field, value in (("revision", 0), ("archived", "yes")):
            def mutate(payload, field=field, value=value):
                payload["entities"][0][field] = value
            with self.assertRaises(ValueError):
                import_longterm(self.other(), self.mutated_bundle(mutate))
        broken = self.mutated_bundle(lambda p: p["entities"][0]["payload"].update(initial_km=-1))
        with self.assertRaises(ValueError):
            preview_longterm(broken)

    def test_plan_conflict_that_breaks_incoming_session_rolls_back_merge(self):
        plan = self.plan()
        first = export_longterm(self.store)
        target = self.other()
        import_longterm(target, first)
        target_plan = target.get_entity(plan["id"])
        target.save_entity("plan", target_plan["payload"] | {"end_date": "2026-11-05"}, plan["id"], 1)
        self.session(plan, "2026-11-20")
        self.run_row()
        with self.assertRaisesRegex(ValueError, "日期冲突"):
            import_longterm(target, export_longterm(self.store))
        self.assertEqual(target.list_runs(), [])
        self.assertEqual(target.list_entities("session"), [])
        self.assertEqual(target.get_entity(plan["id"])["payload"]["end_date"], "2026-11-05")

    def test_archived_gear_and_plan_links_are_valid_in_full_backup(self):
        _, plan, gear, _, _ = self.populated()
        self.store.archive_entity(plan["id"], 1)
        self.store.archive_entity(gear["id"], 1)
        target = self.other()
        import_longterm(target, export_longterm(self.store))
        self.assertTrue(target.get_entity(gear["id"])["archived"])
        self.assertEqual(workspace_health(target)["relations"], "ok")

    def test_checkpoint_hash_detects_changed_file_before_restore(self):
        self.run_row()
        receipt = create_checkpoint(self.store)
        self.assertEqual(len(list_checkpoints(self.store)), 1)
        self.assertEqual(preview_longterm(read_checkpoint(self.store, receipt["filename"]))["active_runs"], 1)
        target = Path(receipt["path"])
        target.write_bytes(target.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "校验值"):
            read_checkpoint(self.store, receipt["filename"])

    def test_checkpoint_rejects_path_traversal_and_unknown_name(self):
        for name in ("../private.json", "paohou-unknown.json", "anything.json"):
            with self.assertRaises(ValueError):
                read_checkpoint(self.store, name)

    def test_missing_checkpoint_remains_visible_as_missing_receipt(self):
        receipt = create_checkpoint(self.store)
        Path(receipt["path"]).unlink()
        self.assertFalse(list_checkpoints(self.store)[0]["exists"])

    def test_old_workspace_backup_remains_supported_separately(self):
        self.run_row()
        old = export_workspace(self.store)
        with self.assertRaisesRegex(ValueError, "对应格式"):
            preview_longterm(old)
        target = self.other()
        import_workspace(target, old)
        self.assertEqual(len(target.enriched_runs()), 1)
        self.assertEqual(target.list_entities("plan"), [])

    def test_backup_preserves_report_snapshot_and_recoverable_run_versions(self):
        run = self.run_row()
        report = self.store.save_report(kind="local", title="合成报告", run_date=META["run_date"],
                                       body="不会被重写", snapshot={"seconds": 1500}, trace=[])
        self.store.update(run["id"], RAW | {"total_duration_s": 1600}, **META)
        target = self.other()
        import_longterm(target, export_longterm(self.store))
        reports = target.list_reports()
        self.assertEqual(reports[0]["id"], report)
        self.assertEqual(reports[0]["created_at"], self.store.get_report(report)["created_at"])
        self.assertEqual(target.get_report(reports[0]["id"])["body"], "不会被重写")
        original = next(change for change in target.changes("run", run["uid"]) if change["revision"] == 1)
        target.revert_run(run["uid"], original["id"], 2)
        self.assertEqual(target.list_runs()[0]["record"]["total_duration_s"], 1500)

    def test_inconsistent_metadata_snapshot_is_rejected(self):
        self.run_row()
        data = self.mutated_bundle(lambda p: p["registry"][0]["snapshot"].update(route="不一致"))
        with self.assertRaisesRegex(ValueError, "不一致"):
            preview_longterm(data)

    def test_base_entity_conflict_keeps_local_and_is_reported(self):
        ident = self.store.add_observation("合成观察任务", "2026-11-08")
        data = export_longterm(self.store)
        self.store.update_observation(ident, "done", "本人补记")
        result = import_longterm(self.store, data)
        self.assertTrue(any(c["kind"] == "observations" for c in result["conflicts"]))
        self.assertEqual(self.store.list_observations()[0]["outcome"], "本人补记")

    def test_health_checks_structure_and_counts_without_external_calls(self):
        self.populated()
        result = workspace_health(self.store)
        self.assertEqual(result["integrity"], ["ok"])
        self.assertEqual(result["relations"], "ok")
        self.assertEqual(result["counts"]["runs"], 1)
        self.assertGreater(result["database_bytes"], 0)
