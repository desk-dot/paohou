from longterm_fixtures import StoreFixture, RAW, META, PARTIAL
from run_organizer import (select_runs, duplicate_groups, near_duplicates, quality_queue,
                           preview_bulk_metadata, commit_bulk_metadata, batch_tags,
                           gear_usage, mark_gear_checked, merge_duplicate_runs, change_diff)


class OrganizerTests(StoreFixture):
    def duplicates(self):
        one = self.run_row()
        second_id = self.store.add(RAW | {"total_distance_km": "5"}, **(META | {"route": "另一段背景"}))
        second = next(r for r in self.store.enriched_runs() if r["id"] == second_id)
        return one, second

    def test_search_combines_date_distance_purpose_tags_and_favorite(self):
        a = self.run_row()
        self.run_row("2026-11-02", distance=10)
        self.store.annotate(a["uid"], tags=["操场", "晨跑"], favorite=True, surface="操场")
        filters = {"start": "2026-11-01", "end": "2026-11-01", "max_km": 6, "tags": ["操场", "晨跑"],
                   "favorite_only": True, "surface": "操场", "purpose": "轻松跑"}
        result = select_runs(self.store.enriched_runs(), filters)
        self.assertEqual([r["uid"] for r in result], [a["uid"]])
        self.assertEqual(select_runs(self.store.enriched_runs(), filters | {"tags": ["不存在"]}), [])
        result = select_runs(self.store.enriched_runs(), filters | {"tags": ["晨跑", "其他"], "tag_mode": "any"})
        self.assertEqual(len(result), 1)

    def test_partial_scope_stays_separate_in_saved_search(self):
        self.run_row()
        ident = self.store.add(PARTIAL, **(META | {"run_date": "2026-11-02"}))
        rows = self.store.enriched_runs()
        self.assertEqual(len(select_runs(rows, {"scope": "full"})), 1)
        self.assertEqual(select_runs(rows, {"scope": "partial"})[0]["id"], ident)
        self.assertEqual(len(select_runs(rows, {"scope": "all"})), 2)

    def test_bulk_only_missing_keeps_completed_metadata(self):
        a = self.run_row(route="", weather="")
        b = self.run_row("2026-11-02")
        preview = preview_bulk_metadata(self.store, [a["uid"], b["uid"]], {"route": "补记场地"})
        self.assertEqual(commit_bulk_metadata(self.store, preview), 1)
        result = {r["uid"]: r for r in self.store.enriched_runs()}
        self.assertEqual(result[a["uid"]]["route"], "补记场地")
        self.assertEqual(result[b["uid"]]["route"], META["route"])

    def test_bulk_is_all_or_nothing_when_last_revision_changes(self):
        a, b = self.run_row(), self.run_row("2026-11-02")
        preview = preview_bulk_metadata(self.store, [a["uid"], b["uid"]], {"weather": "新天气"}, False)
        self.store.update(b["id"], RAW, **(META | {"run_date": "2026-11-02", "weather": "另一窗口"}))
        with self.assertRaisesRegex(ValueError, "没有写入"):
            commit_bulk_metadata(self.store, preview)
        self.assertEqual(self.store.run_for_uid(a["uid"])["weather"], META["weather"])

    def test_batch_tags_add_remove_replace_and_preserve_other_annotation(self):
        row = self.run_row()
        self.store.annotate(row["uid"], note="原备注", favorite=True)
        batch_tags(self.store, [row["uid"]], ["A", "B"])
        batch_tags(self.store, [row["uid"]], ["B", "C"])
        self.assertEqual(self.store.enriched_runs()[0]["annotation"]["tags"], ["A", "B", "C"])
        batch_tags(self.store, [row["uid"]], ["B"], "remove")
        batch_tags(self.store, [row["uid"]], ["D"], "replace")
        annotation = self.store.enriched_runs()[0]["annotation"]
        self.assertEqual(annotation["tags"], ["D"])
        self.assertEqual(annotation["note"], "原备注")
        self.assertTrue(annotation["favorite"])

    def test_exact_and_near_duplicates_are_different_queues(self):
        a, b = self.duplicates()
        self.run_row(seconds=1503)
        groups = duplicate_groups(self.store.enriched_runs())
        self.assertEqual(len(groups), 1)
        self.assertEqual(set(groups[0]["uids"]), {a["uid"], b["uid"]})
        near = near_duplicates(self.store.enriched_runs())
        self.assertEqual(len(near), 2)
        self.assertTrue(all(r["action"] == "仅标为相似，不自动合并" for r in near))

    def test_merge_keeps_background_combines_notes_and_relinks_one_session(self):
        a, b = self.duplicates()
        self.store.annotate(a["uid"], tags=["A"], note="第一条说明")
        self.store.annotate(b["uid"], tags=["B"], note="第二条说明", favorite=True)
        session = self.session(status="done", run_uids=[b["uid"]])
        result = merge_duplicate_runs(self.store, a["uid"], [b["uid"]], {a["uid"]: 1, b["uid"]: 1})
        self.assertEqual(result["trashed"], [b["uid"]])
        self.assertEqual(self.store.enriched_runs()[0]["route"], META["route"])
        self.assertEqual(self.store.enriched_runs()[0]["annotation"]["tags"], ["B", "A"])
        self.assertEqual(self.store.get_entity(session["id"])["payload"]["run_uids"], [a["uid"]])
        self.assertEqual(sum(r["deleted"] for r in self.store.run_references(True)), 1)

    def test_merge_rejects_conflicting_plan_ownership_and_changes_nothing(self):
        a, b = self.duplicates()
        self.session(status="done", run_uids=[a["uid"]])
        self.session(stamp="2026-11-02", status="done", run_uids=[b["uid"]])
        with self.assertRaisesRegex(ValueError, "不同计划"):
            merge_duplicate_runs(self.store, a["uid"], [b["uid"]], {a["uid"]: 1, b["uid"]: 1})
        self.assertEqual(len(self.store.list_runs()), 2)

    def test_merge_rejects_different_values_and_stale_versions(self):
        a = self.run_row()
        b = self.run_row(seconds=1600)
        with self.assertRaisesRegex(ValueError, "全部校验数值"):
            merge_duplicate_runs(self.store, a["uid"], [b["uid"]], {a["uid"]: 1, b["uid"]: 1})
        c_id = self.store.add(RAW | {"total_distance_km": "5"}, **META)
        c = self.store.uid_for_run(c_id)
        with self.assertRaisesRegex(ValueError, "发生改变"):
            merge_duplicate_runs(self.store, a["uid"], [c], {a["uid"]: 2, c: 1})
        self.assertEqual(len(self.store.list_runs()), 3)

    def test_gear_counts_only_linked_full_runs_and_checks_user_interval(self):
        gear = self.entity("gear", {"name": "合成鞋", "initial_km": 95, "check_every_km": 100})
        a = self.run_row()
        partial_id = self.store.add(PARTIAL, **(META | {"run_date": "2026-11-02"}))
        self.store.annotate(a["uid"], gear_ids=[gear["id"]])
        self.store.annotate(self.store.uid_for_run(partial_id), gear_ids=[gear["id"]])
        self.run_row("2026-11-03", distance=20)
        usage = gear_usage(self.store, "2026-11-03")[0]
        self.assertEqual(usage["total_km"], 100)
        self.assertEqual(usage["partial_count"], 1)
        self.assertTrue(usage["check_due"])
        mark_gear_checked(self.store, gear["id"], "2026-11-03", "合成检查")
        self.assertFalse(gear_usage(self.store, "2026-11-03")[0]["check_due"])

    def test_gear_warns_dates_and_excludes_future_record(self):
        gear = self.entity("gear", {"name": "合成鞋", "purchase_date": "2026-11-05", "retired_date": "2026-11-20"})
        before, after = self.run_row(), self.run_row("2026-11-25")
        self.store.annotate(before["uid"], gear_ids=[gear["id"]])
        self.store.annotate(after["uid"], gear_ids=[gear["id"]])
        usage = gear_usage(self.store, "2026-11-10")[0]
        self.assertEqual(usage["recorded_km"], 5)
        self.assertEqual(usage["outside_dates"], [before["uid"]])

    def test_quality_queue_lists_missing_fields_without_inventing_values(self):
        row = self.run_row(purpose="未标注", route="", weather="", effort=None)
        issues = quality_queue(self.store.enriched_runs())
        self.assertEqual(issues[0]["uid"], row["uid"])
        self.assertIn("缺少主观用力", issues[0]["issues"])
        self.assertIsNone(self.store.run_for_uid(row["uid"])["effort"])

    def test_change_diff_exposes_nested_numeric_edit(self):
        row = self.run_row()
        self.store.update(row["id"], RAW | {"total_duration_s": 1600}, **META)
        diff = change_diff(self.store.changes("run", row["uid"])[0])
        self.assertIn({"field": "record.total_duration_s", "before": 1500, "after": 1600}, diff)

    def test_bad_filter_or_oversized_tags_never_mutate_records(self):
        row = self.run_row()
        with self.assertRaises(ValueError):
            select_runs(self.store.enriched_runs(), {"min_km": 10, "max_km": 5})
        with self.assertRaises(ValueError):
            batch_tags(self.store, [row["uid"]], [str(i) for i in range(21)])
        self.assertEqual(self.store.list_entities("annotation"), [])
