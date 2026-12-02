from datetime import date
import os
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest
from import_workbench import stage_import
from longterm_fixtures import StoreFixture, RAW, META
from longterm_ui import SCREENS
from personal_insights import save_weekly_review

APP = str(Path(__file__).parents[1] / "streamlit_app.py")


class LongTermAppTests(StoreFixture):
    def test_batch_reschedule_preview_confirmation_and_saved_date(self):
        plan = self.plan()
        session = self.session(plan, "2026-11-10", target_km=4)
        app = self.app("计划与日历")
        self.widget(app, "date_input", "改期区间开始").set_value(date(2026, 11, 10))
        self.widget(app, "date_input", "改期区间结束").set_value(date(2026, 11, 10))
        self.click(app, "预览批量改期")
        self.assertTrue(app.button(key="shift_commit").disabled)
        self.assertEqual(self.store.get_entity(session["id"])["payload"]["date"], "2026-11-10")
        app.checkbox(key="shift_confirm").check().run()
        app.button(key="shift_commit").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.store.get_entity(session["id"])["payload"]["date"], "2026-11-11")
        self.assertEqual(self.store.get_entity(session["id"])["payload"]["target_km"], 4)

    def test_study_filters_persist_in_created_observation(self):
        app = self.app("观察与周复盘")
        app.selectbox(key="insights_mode").set_value("长期观察").run()
        self.widget(app, "text_input", "我想长期核对的问题").set_value("同距离合成观察")
        self.widget(app, "text_input", "观察最短km（可空）").set_value("4.9")
        self.widget(app, "text_input", "观察最长km（可空）").set_value("5.1")
        self.widget(app, "text_input", "观察记录需包含的标签").set_value("合成,操场")
        self.click(app, "保存观察问题")
        filters = self.store.list_entities("experiment")[0]["payload"]["filters"]
        self.assertEqual(filters["min_km"], 4.9)
        self.assertEqual(filters["max_km"], 5.1)
        self.assertEqual(filters["tags"], ["合成", "操场"])

    def test_demo_banner_is_visible_and_home_navigation_works(self):
        with mock.patch.dict(os.environ, {"PAOHOU_DEMO": "1"}):
            app = self.app("今日工作台")
            self.assertTrue(any("独立的合成演示" in item.value for item in app.info))
            app.button(key="home_inbox").click().run()
            self.assertEqual(app.selectbox(key="workspace_page").value, "导入待核对")
            self.assertFalse(app.exception)

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"PAOHOU_DATA_DIR": str(self.folder)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def app(self, page):
        app = AppTest.from_file(APP, default_timeout=40).run()
        app.selectbox(key="workspace_page").set_value(page).run()
        self.assertFalse(app.exception)
        return app

    def widget(self, app, category, label):
        return next(w for w in getattr(app, category) if w.label == label)

    def click(self, app, label):
        self.widget(app, "button", label).click().run()
        self.assertFalse(app.exception)
        return app

    def test_all_new_empty_pages_render_without_model_configuration(self):
        app = self.app("今日工作台")
        for page in SCREENS:
            with self.subTest(page=page):
                app.selectbox(key="workspace_page").set_value(page).run()
                self.assertFalse(app.exception)
                self.assertFalse(app.error)

    def test_empty_submodes_and_upload_limits(self):
        app = self.app("计划与日历")
        for mode in ("日历", "执行核对"):
            app.selectbox(key="planning_mode").set_value(mode).run()
            self.assertFalse(app.exception)
        app.selectbox(key="workspace_page").set_value("导入待核对").run()
        for mode, limit in (("导入CSV", 5), ("导入JSON", 5), ("离线GPX轨迹", 10)):
            app.selectbox(key="inbox_mode").set_value(mode).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.get("file_uploader")[0].proto.max_upload_size_mb, limit)
        app.selectbox(key="workspace_page").set_value("数据整理").run()
        for mode in ("缺项补记", "重复核对", "修改历史"):
            app.selectbox(key="organizer_mode").set_value(mode).run()
            self.assertFalse(app.exception)

    def test_create_plan_repeat_preview_commit_and_restart(self):
        app = self.app("计划与日历")
        self.widget(app, "text_input", "计划名称").set_value("合成页面计划")
        self.click(app, "保存计划")
        self.assertEqual(len(self.store.list_entities("plan")), 1)
        self.widget(app, "multiselect", "星期").set_value([0, 2])
        self.click(app, "预览重复安排")
        self.assertEqual(self.store.list_entities("session"), [])
        app.button(key="commit_repeat").click().run()
        self.assertFalse(app.exception)
        self.assertGreater(len(self.store.list_entities("session")), 0)
        restarted = self.app("计划与日历")
        self.assertTrue(any("合成页面计划" in option for option in restarted.selectbox(key="selected_plan").options))
        self.assertTrue(restarted.get("download_button"))

    def test_session_completion_requires_confirmation_and_updates_plan(self):
        stamp = date.today().isoformat()
        run = self.run_row(stamp)
        self.session(stamp=stamp)
        app = self.app("计划与日历")
        app.selectbox(key="planning_mode").set_value("执行核对").run()
        self.assertTrue(app.button(key="complete_session").disabled)
        self.widget(app, "multiselect", "本人确认这些日志对应这次安排").set_value([run["uid"]])
        app.checkbox(key="execution_confirm").check()
        app.run()
        app.button(key="complete_session").click().run()
        self.assertFalse(app.exception)
        entity = self.store.list_entities("session")[0]
        self.assertEqual(entity["payload"]["run_uids"], [run["uid"]])
        self.assertEqual(entity["payload"]["status"], "done")

    def test_daily_record_form_persists_unknowns_and_updates_same_day(self):
        app = self.app("每日记录")
        self.widget(app, "text_area", "当天背景和感受").set_value("合成：今天时间有限")
        self.widget(app, "selectbox", "自评精力").set_value(4)
        self.click(app, "保存每日记录")
        entries = self.store.list_entities("journal")
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0]["payload"]["sleep_hours"])
        self.assertEqual(entries[0]["payload"]["energy"], 4)
        self.widget(app, "text_area", "当天背景和感受").set_value("合成：补记")
        self.click(app, "保存每日记录")
        self.assertEqual(len(self.store.list_entities("journal")), 1)
        self.assertEqual(self.store.list_entities("journal")[0]["revision"], 2)
        app.button(key="journal_align").click().run()
        self.assertFalse(app.exception)

    def test_gear_creation_annotation_and_usage_workflow(self):
        run = self.run_row(date.today().isoformat())
        app = self.app("装备管理")
        self.widget(app, "text_input", "装备名称").set_value("合成跑鞋")
        self.click(app, "保存装备")
        gear = self.store.list_entities("gear")[0]
        app.selectbox(key="workspace_page").set_value("数据整理").run()
        self.widget(app, "multiselect", "使用的装备").set_value([gear["id"]])
        self.widget(app, "text_input", "跑步标签").set_value("合成,操场")
        self.widget(app, "checkbox", "收藏这次跑步").check()
        self.click(app, "保存标签与备注")
        annotation = self.store.enriched_runs()[0]["annotation"]
        self.assertEqual(annotation["gear_ids"], [gear["id"]])
        self.assertTrue(annotation["favorite"])
        self.assertEqual(annotation["tags"], ["合成", "操场"])
        app.selectbox(key="workspace_page").set_value("装备管理").run()
        app.text_input(key="gear_check_note").set_value("合成检查").run()
        app.button(key="gear_checked").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.store.get_entity(gear["id"])["payload"]["last_checked_km"], 5)

    def test_saved_collection_is_dynamic_and_filter_controls_restore(self):
        self.run_row()
        app = self.app("数据整理")
        self.widget(app, "text_input", "训练目的精确匹配（可空）").set_value("轻松跑").run()
        self.widget(app, "text_input", "把当前筛选保存为").set_value("我的轻松跑")
        self.click(app, "保存筛选收藏集")
        collection = self.store.list_entities("collection")[0]
        app.selectbox(key="organizer_collection").set_value(collection["id"]).run()
        self.assertEqual(self.widget(app, "text_input", "训练目的精确匹配（可空）").value, "轻松跑")
        self.run_row("2026-11-02")
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(any("匹配2条" in text.value for text in app.markdown))

    def test_inbox_invalid_draft_correct_confirm_and_reopen(self):
        batch = stage_import(self.store, [{"record": RAW | {"total_distance_km": 0}, "metadata": META, "line": 1}], "synthetic.json")
        app = self.app("导入待核对")
        self.assertTrue(app.button(key="inbox_commit").disabled)
        self.widget(app, "text_input", "总距离km").set_value("5")
        self.click(app, "保存待核对修订")
        self.assertEqual(self.store.list_runs(), [])
        app.checkbox(key="inbox_confirm").check().run()
        app.button(key="inbox_commit").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(self.store.list_entities("inbox")[0]["payload"]["status"], "committed")
        restarted = self.app("导入待核对")
        self.assertFalse(restarted.exception)
        self.assertTrue(restarted.get("download_button"))

    def test_weekly_draft_then_finalize_and_view_immutable_report(self):
        self.run_row(date.today().isoformat())
        app = self.app("观察与周复盘")
        self.widget(app, "text_area", "本期顺利之处").set_value("合成：记录完整")
        self.click(app, "保存本期复盘")
        draft = self.store.list_entities("weekly_review")[0]
        app.selectbox(key="weekly_selected").set_value(draft["id"]).run()
        self.widget(app, "text_area", "下期要观察或补记的一件事").set_value("合成：补记路线")
        self.widget(app, "checkbox", "我已核对事实和本人总结，保存为不可覆盖的定稿").check()
        self.click(app, "保存本期复盘")
        self.assertEqual(self.store.get_entity(draft["id"])["payload"]["status"], "final")
        self.assertTrue(any("合成：补记路线" in text.value for text in app.markdown))
        self.assertFalse(any(w.label == "保存本期复盘" for w in app.button))

    def test_study_creation_and_annual_archive_render_with_samples(self):
        self.run_row()
        self.run_row("2026-11-20", seconds=1600)
        app = self.app("观察与周复盘")
        app.selectbox(key="insights_mode").set_value("长期观察").run()
        self.widget(app, "text_input", "我想长期核对的问题").set_value("合成：同类跑步的配速差")
        self.click(app, "保存观察问题")
        self.assertEqual(len(self.store.list_entities("experiment")), 1)
        self.assertTrue(any("不足" in w.value for w in app.info))
        app.selectbox(key="insights_mode").set_value("年度档案").run()
        self.assertFalse(app.exception)
        self.assertTrue(app.get("download_button"))

    def test_checkpoint_verify_and_integrity_buttons(self):
        self.run_row()
        app = self.app("备份与恢复")
        app.button(key="prepare_longterm_export").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.get("download_button"))
        app.selectbox(key="backup_mode").set_value("本机检查点").run()
        app.button(key="create_checkpoint").click().run()
        app.button(key="verify_checkpoint").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("校验通过" in w.value for w in app.success))
        self.assertTrue(app.button(key="checkpoint_restore").disabled)
        app.selectbox(key="backup_mode").set_value("完整性检查").run()
        app.button(key="health_check").click().run()
        self.assertTrue(any("检查通过" in w.value for w in app.success))

    def test_recycle_restore_retains_stable_identity(self):
        run = self.run_row()
        self.store.delete(run["id"])
        app = self.app("备份与恢复")
        app.selectbox(key="backup_mode").set_value("回收站与归档").run()
        self.assertTrue(app.button(key="restore_run").disabled)
        app.checkbox(key="restore_run_confirm").check().run()
        app.button(key="restore_run").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.store.enriched_runs()[0]["uid"], run["uid"])

    def test_preferences_opt_in_survives_restart(self):
        app = self.app("使用偏好")
        self.widget(app, "text_area", "我希望长期用跑后解决什么问题").set_value("合成：跟进自己的计划")
        self.widget(app, "number_input", "常用历史窗口（天）").set_value(14)
        consent = self.widget(app, "checkbox", "允许新调查使用近28天每日记录统计摘要")
        self.assertFalse(consent.value)
        consent.check()
        self.click(app, "保存使用偏好")
        restarted = self.app("使用偏好")
        self.assertTrue(self.widget(restarted, "checkbox", "允许新调查使用近28天每日记录统计摘要").value)
        self.assertFalse(self.store.profile()["gear_in_agent"])
        self.assertEqual(self.store.profile()["baseline_days"], 14)

    def test_invalid_plan_reports_error_without_persisting(self):
        app = self.app("计划与日历")
        self.click(app, "保存计划")
        self.assertTrue(app.error)
        self.assertEqual(self.store.list_entities("plan"), [])
