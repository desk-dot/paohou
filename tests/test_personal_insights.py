from longterm_fixtures import StoreFixture, PARTIAL, META
from personal_insights import (distribution, compare_samples, sample_evidence, experiment_result,
                               journal_summary, journal_alignment, consistency, personal_milestones,
                               annual_summary, review_snapshot, save_weekly_review, review_markdown, home_summary)


STUDY = {"question": "合成同距离记录是否变化", "baseline_start": "2026-11-01",
         "baseline_end": "2026-11-07", "start_date": "2026-11-08", "end_date": "2026-11-14",
         "filters": {"min_km": 4.9, "max_km": 5.1, "purpose": "轻松跑"}, "min_records": 3}


class PersonalInsightsTests(StoreFixture):
    def samples(self):
        before = [self.run_row(f"2026-11-{day:02d}", seconds) for day, seconds in ((1, 1500), (3, 1550), (5, 1600))]
        after = [self.run_row(f"2026-11-{day:02d}", seconds) for day, seconds in ((8, 1600), (10, 1650), (12, 1700))]
        return before, after

    def test_distribution_empty_singleton_and_interpolated_quartiles(self):
        self.assertIsNone(distribution([])["mean"])
        self.assertEqual(distribution([7])["std"], 0)
        result = distribution([4, 1, 3, 2])
        self.assertEqual(result["median"], 2.5)
        self.assertEqual(result["p25"], 1.75)
        self.assertEqual(result["p75"], 3.25)
        self.assertEqual(result["n"], 4)

    def test_comparison_uses_medians_and_reproducible_record_ids(self):
        before, after = self.samples()
        result = compare_samples(before, after, "pace", 3)
        self.assertTrue(result["sufficient"])
        self.assertEqual(result["median_difference"], 20)
        self.assertEqual(result["left"]["used_uids"], [r["uid"] for r in before])
        self.assertIn("不能作因果", result["limit"])

    def test_insufficient_data_has_no_difference(self):
        row = self.run_row()
        result = compare_samples([row], [row], "pace")
        self.assertFalse(result["sufficient"])
        self.assertIsNone(result["median_difference"])
        self.assertTrue(result["warnings"])

    def test_partial_and_missing_metrics_are_explicitly_excluded(self):
        run = self.run_row()
        self.store.add(PARTIAL, **(META | {"run_date": "2026-11-02"}))
        rows = self.store.enriched_runs()
        result = sample_evidence(rows, "effort")
        self.assertEqual(result["distribution"]["n"], 1)
        self.assertEqual(result["used_uids"], [run["uid"]])
        self.assertEqual(len(result["missing_uids"]), 1)
        no_effort = self.run_row("2026-11-03", effort=None)
        self.assertEqual(sample_evidence([no_effort], "effort")["distribution"]["n"], 0)

    def test_different_distances_routes_and_purposes_warn(self):
        a = self.run_row()
        b = self.run_row("2026-11-02", distance=10, purpose="比赛", route="另一合成路线")
        result = compare_samples([a], [b], "pace", 1)
        self.assertEqual(len(result["warnings"]), 3)

    def test_experiment_excludes_future_and_respects_distance_filter(self):
        self.samples()
        self.run_row("2026-11-11", 3000, distance=10)
        result = experiment_result(self.store, STUDY, "2026-11-10")
        self.assertEqual(result["left"]["distribution"]["n"], 3)
        self.assertEqual(result["right"]["distribution"]["n"], 2)
        self.assertFalse(result["sufficient"])
        self.assertFalse(result["observation_ended"])
        final = experiment_result(self.store, STUDY, "2026-11-14")
        self.assertEqual(final["median_difference"], 20)
        self.assertTrue(final["observation_ended"])

    def test_before_baseline_returns_empty_and_overlap_is_rejected(self):
        self.samples()
        result = experiment_result(self.store, STUDY, "2026-10-31")
        self.assertEqual(result["left"]["distribution"]["n"], 0)
        self.assertEqual(result["right"]["distribution"]["n"], 0)
        with self.assertRaisesRegex(ValueError, "不能重叠"):
            experiment_result(self.store, STUDY | {"baseline_end": "2026-11-08"})

    def test_unequal_periods_warn_and_closed_study_recomputes_current_records(self):
        before, after = self.samples()
        payload = STUDY | {"end_date": "2026-11-20", "status": "closed"}
        first = experiment_result(self.store, payload, "2026-11-20")
        self.assertTrue(any("日期长度不同" in note for note in first["warnings"]))
        self.store.delete(after[0]["id"])
        second = experiment_result(self.store, payload, "2026-11-20")
        self.assertEqual(second["right"]["distribution"]["n"], 2)
        self.assertIsNone(second["median_difference"])

    def test_journal_coverage_does_not_replace_missing_values_with_zero(self):
        self.entity("journal", {"date": "2026-11-01", "sleep_hours": 7, "energy": 4, "tags": ["合成"]})
        self.entity("journal", {"date": "2026-11-02", "available_minutes": 0})
        result = journal_summary(self.store, "2026-11-01", "2026-11-04")
        self.assertEqual(result["coverage_percent"], 50)
        self.assertEqual(result["sleep_hours"]["n"], 1)
        self.assertEqual(result["sleep_hours"]["mean"], 7)
        self.assertEqual(result["available_minutes"]["mean"], 0)
        self.assertEqual(result["tags"], {"合成": 1})

    def test_journal_alignment_excludes_middle_and_unknown_energy(self):
        before, after = self.samples()
        for row in before:
            self.entity("journal", {"date": row["run_date"], "energy": 2})
        for row in after:
            self.entity("journal", {"date": row["run_date"], "energy": 4})
        middle = self.run_row("2026-11-13")
        self.entity("journal", {"date": "2026-11-13", "energy": 3})
        unknown = self.run_row("2026-11-14")
        result = journal_alignment(self.store, "2026-11-01", "2026-11-14")
        self.assertTrue(result["sufficient"])
        self.assertEqual(set(result["unmatched_uids"]), {middle["uid"], unknown["uid"]})
        self.assertEqual(result["median_difference"], 20)

    def test_consistency_counts_days_not_runs_and_keeps_empty_weeks(self):
        self.run_row("2026-11-02")
        self.run_row("2026-11-02", 1600)
        self.run_row("2026-11-05")
        result = consistency(self.store.enriched_runs(), "2026-11-02", "2026-11-22")
        self.assertEqual(result["recorded_days"], 2)
        self.assertEqual(len(result["weeks"]), 3)
        self.assertEqual(result["weeks_with_records"], 1)
        self.assertEqual(result["largest_observed_gap"], 2)
        self.assertEqual(result["weeks"][-1]["distance_km"], 0)

    def test_milestones_exclude_future_and_qualify_distance_buckets(self):
        a = self.run_row(distance=5.04)
        self.run_row("2026-12-01", distance=10, seconds=1000)
        result = personal_milestones(self.store.enriched_runs(), "2026-11-30")
        self.assertEqual(result["count"], 1)
        self.assertTrue(all(item["uid"] == a["uid"] for item in result["items"]))
        self.assertEqual(next(i for i in result["items"] if i["metric"] == "pace")["distance_bucket"], 5)
        self.assertIn("不等同", result["limit"])

    def test_annual_summary_has_twelve_months_and_separate_partial_count(self):
        self.run_row()
        self.run_row("2025-11-01")
        self.store.add(PARTIAL, **(META | {"run_date": "2026-11-02"}))
        result = annual_summary(self.store, 2026)
        self.assertEqual(result["summary"]["full_run_count"], 1)
        self.assertEqual(result["summary"]["partial_count"], 1)
        self.assertEqual(result["summary"]["distance_km"], 5)
        self.assertEqual(len(result["months"]), 12)
        self.assertEqual(len(result["run_uids"]), 2)
        for year in (True, 1800, 2101, "2026"):
            with self.assertRaises(ValueError):
                annual_summary(self.store, year)

    def test_weekly_snapshot_keeps_facts_after_run_edit_and_delete(self):
        run = self.run_row()
        self.session(status="done", run_uids=[run["uid"]])
        ident, revision = save_weekly_review(self.store, "2026-11-01", "2026-11-07",
            {"went_well": "已记下实际执行", "next_focus": "下周补记路线"}, finalize=True)
        original = self.store.get_entity(ident)
        self.store.delete(run["id"])
        self.assertEqual(self.store.get_entity(ident), original)
        self.assertEqual(original["payload"]["snapshot"]["summary"]["distance_km"], 5)
        self.assertIn("下周补记路线", review_markdown(original["payload"]))
        with self.assertRaisesRegex(ValueError, "定稿"):
            save_weekly_review(self.store, "2026-11-01", "2026-11-07", {}, existing=original)

    def test_draft_refreshes_current_data_but_final_needs_followup(self):
        ident, _ = save_weekly_review(self.store, "2026-11-01", "2026-11-07", {})
        self.run_row()
        old = self.store.get_entity(ident)
        _, revision = save_weekly_review(self.store, "2026-11-01", "2026-11-07", {}, existing=old)
        self.assertEqual(revision, 2)
        self.assertEqual(self.store.get_entity(ident)["payload"]["snapshot"]["summary"]["distance_km"], 5)
        with self.assertRaisesRegex(ValueError, "观察"):
            save_weekly_review(self.store, "2026-11-01", "2026-11-07", {}, finalize=True)
        with self.assertRaises(ValueError):
            review_snapshot(self.store, "2026-11-01", "2026-12-31")

    def test_home_preferences_control_window_and_include_pending_work(self):
        self.run_row("2026-11-01")
        self.run_row("2026-11-29")
        self.entity("profile", {"baseline_days": 7, "focus": "坚持核对记录"})
        self.session(stamp="2026-11-30")
        result = home_summary(self.store, "2026-11-30")
        self.assertEqual(result["window_days"], 7)
        self.assertEqual(result["recent"]["full_run_count"], 1)
        self.assertEqual(result["profile"]["focus"], "坚持核对记录")
        self.assertTrue(result["actions"])
