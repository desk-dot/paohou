import json

from import_workbench import (inspect_csv, parse_mapped_csv, parse_json_records, stage_import,
                              preview_import, pending_preview, pending_batches, commit_inbox, dismiss_inbox, export_inbox)
from longterm_fixtures import StoreFixture, RAW, META


class ImportWorkbenchTests(StoreFixture):
    def draft(self, raw=None, metadata=None, line=1):
        return {"record": raw or RAW, "metadata": metadata or META, "line": line, "issues": []}

    def selected(self, batch):
        preview = pending_preview(self.store, batch)
        return {row["entity_id"]: row["revision"] for row in preview["rows"]}

    def test_custom_columns_and_explicit_units_convert_without_guessing(self):
        data = "日期列,米数,分钟,厘米\n01/11/2026,5000,30,95\n".encode()
        rows = parse_mapped_csv(data, {"run_date": "日期列", "distance": "米数", "duration": "分钟", "step_length": "厘米"},
                                distance_unit="m", duration_unit="minutes", step_unit="cm", date_format="day_first")
        self.assertEqual(rows[0]["metadata"]["run_date"], "2026-11-01")
        self.assertEqual(rows[0]["record"]["total_distance_km"], 5)
        self.assertEqual(rows[0]["record"]["total_duration_s"], 1800)
        self.assertEqual(rows[0]["record"]["step_length_m"], .95)

    def test_utf8_bom_and_chinese_encoding_are_supported(self):
        source = "日期,距离,用时\n2026-11-01,5,30:00\n"
        for encoding in ("utf-8-sig", "gb18030"):
            with self.subTest(encoding=encoding):
                rows = parse_mapped_csv(source.encode(encoding), duration_unit="clock")
                self.assertEqual(rows[0]["record"]["total_duration_s"], 1800)

    def test_duplicate_headers_and_duplicate_column_mapping_are_rejected(self):
        with self.assertRaises(ValueError):
            inspect_csv(b"date,date,duration\nx,x,20")
        data = b"a,b,c\n2026-11-01,5,1500\n"
        for mapping in ({"run_date": "a", "distance": "b", "duration": "b"},
                        {"run_date": "a", "distance": "missing", "duration": "c"},
                        {"run_date": "a", "distance": "b"}):
            with self.assertRaises(ValueError):
                parse_mapped_csv(data, mapping)

    def test_invalid_values_are_staged_for_correction_not_logged(self):
        rows = parse_mapped_csv(b"run_date,distance_km,duration\nbad-date,bad-distance,bad-time\n")
        preview = preview_import(self.store, rows)
        self.assertEqual(preview["invalid"], 1)
        staged = stage_import(self.store, rows, "synthetic.csv")
        self.assertEqual(self.store.list_runs(), [])
        drafts = self.store.list_entities("inbox")
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["payload"]["status"], "pending")
        self.assertEqual(pending_batches(self.store)[0]["pending"], 1)
        self.assertEqual(staged["staged"], 1)

    def test_invalid_row_blocks_entire_commit_and_preserves_queue(self):
        bad = self.draft(raw=RAW | {"total_distance_km": 0}, line=2)
        batch = stage_import(self.store, [self.draft(), bad], "synthetic.json")
        with self.assertRaises(ValueError):
            commit_inbox(self.store, self.selected(batch["batch_id"]), confirmed=True)
        self.assertEqual(self.store.list_runs(), [])
        self.assertTrue(all(e["payload"]["status"] == "pending" for e in self.store.list_entities("inbox")))

    def test_commit_requires_explicit_review_confirmation(self):
        batch = stage_import(self.store, [self.draft()], "synthetic.json")
        with self.assertRaisesRegex(ValueError, "明确确认"):
            commit_inbox(self.store, self.selected(batch["batch_id"]))
        self.assertEqual(self.store.list_runs(), [])

    def test_existing_and_batch_semantic_duplicates_reuse_stable_record(self):
        existing = self.run_row()
        metadata = META | {"route": "不能覆盖已有路线"}
        equivalent = RAW | {"total_distance_km": "5", "total_duration_s": "1500", "cadence_spm": "170"}
        second = RAW | {"total_duration_s": 1600}
        rows = [self.draft(equivalent, metadata), self.draft(second, line=2), self.draft(second, line=3)]
        preview = preview_import(self.store, rows)
        self.assertEqual(preview["existing"], 1)
        self.assertEqual(preview["repeated"], 1)
        batch = stage_import(self.store, rows, "synthetic.json")
        result = commit_inbox(self.store, self.selected(batch["batch_id"]), confirmed=True)
        self.assertEqual(result["added"], 1)
        self.assertEqual(result["reused"], 2)
        self.assertEqual(result["run_uids"].count(existing["uid"]), 1)
        self.assertEqual(self.store.run_for_uid(existing["uid"])["route"], META["route"])
        self.assertEqual(len(self.store.list_runs()), 2)

    def test_correcting_draft_invalidates_stale_commit_revision(self):
        batch = stage_import(self.store, [self.draft()], "synthetic.json")
        selected = self.selected(batch["batch_id"])
        entity = self.store.list_entities("inbox")[0]
        self.store.save_entity("inbox", entity["payload"] | {"note": "本人修订"}, entity["id"], 1)
        with self.assertRaisesRegex(ValueError, "已修改"):
            commit_inbox(self.store, selected, confirmed=True)
        self.assertEqual(self.store.list_runs(), [])
        result = commit_inbox(self.store, self.selected(batch["batch_id"]), confirmed=True)
        self.assertEqual(result["added"], 1)

    def test_committed_draft_cannot_be_replayed_as_new_import(self):
        batch = stage_import(self.store, [self.draft()], "synthetic.json")
        commit_inbox(self.store, self.selected(batch["batch_id"]), confirmed=True)
        entity = self.store.list_entities("inbox")[0]
        with self.assertRaisesRegex(ValueError, "待核对状态"):
            commit_inbox(self.store, {entity["id"]: entity["revision"]}, confirmed=True)
        self.assertEqual(len(self.store.list_runs()), 1)

    def test_ignored_drafts_keep_reason_and_exportable_audit(self):
        batch = stage_import(self.store, [self.draft()], "../private-path/synthetic.json")
        dismiss_inbox(self.store, self.selected(batch["batch_id"]), "合成练习，无需入库")
        self.assertEqual(pending_preview(self.store, batch["batch_id"])["count"], 0)
        data = json.loads(export_inbox(self.store, batch["batch_id"]))
        payload = data["entries"][0]["payload"]
        self.assertEqual(payload["status"], "dismissed")
        self.assertIn("无需入库", payload["note"])
        self.assertNotIn("private-path", payload["source"])

    def test_json_accepts_single_list_and_legacy_history_without_current_date_guess(self):
        inputs = [RAW, [RAW], {"format": "paohou-history-v1", "runs": [META | {"record": RAW}]}]
        for payload in inputs:
            rows = parse_json_records(json.dumps(payload).encode())
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["record"]["total_distance_km"], 5)
        self.assertEqual(parse_json_records(json.dumps(RAW).encode())[0]["metadata"]["run_date"], "")
        self.assertEqual(parse_json_records(json.dumps(RAW).encode(), "2026-11-05")[0]["metadata"]["run_date"], "2026-11-05")

    def test_json_rejects_workspace_wrong_shape_and_over_limit(self):
        for payload in ({"format": "paohou-longterm-v1"}, [RAW, 3], [], [RAW] * 1001):
            with self.assertRaises(ValueError):
                parse_json_records(json.dumps(payload).encode())
        with self.assertRaises(ValueError):
            parse_json_records(b"x" * (5 * 1024 * 1024 + 1))

    def test_reopen_preserves_pending_queue_and_corrected_values(self):
        from longterm_store import LongTermStore
        batch = stage_import(self.store, [self.draft()], "synthetic.json")
        entity = self.store.list_entities("inbox")[0]
        corrected = entity["payload"] | {"record": RAW | {"total_duration_s": 1600}}
        self.store.save_entity("inbox", corrected, entity["id"], entity["revision"])
        reopened = LongTermStore(self.store.path)
        preview = pending_preview(reopened, batch["batch_id"])
        self.assertEqual(preview["rows"][0]["record"]["total_duration_s"], 1600)
        self.assertEqual(preview["rows"][0]["revision"], 2)

    def test_preview_does_not_add_import_entities_or_running_records(self):
        result = preview_import(self.store, [self.draft()])
        self.assertEqual(result["count"], 1)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.store.list_entities("inbox"), [])

    def test_csv_wrong_row_width_is_not_silently_truncated(self):
        with self.assertRaisesRegex(ValueError, "列数"):
            parse_mapped_csv(b"run_date,distance_km,duration\n2026-11-01,5,1500,unexpected\n")

    def test_unknown_csv_columns_can_be_ignored_by_explicit_mapping(self):
        data = b"run_date,distance_km,duration,private_name\n2026-11-01,5,1500,not imported\n"
        rows = parse_mapped_csv(data)
        self.assertNotIn("private_name", json.dumps(rows))
        self.assertNotIn("not imported", json.dumps(rows))
