import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from streamlit.testing.v1 import AppTest
from workspace_store import WorkspaceStore
from workspace_service import new_investigation, advance_investigation
from test_investigation import FakeClient, call, finish
from test_workspace import RAW, META

APP = str(Path(__file__).parents[1] / "streamlit_app.py")


class WorkspaceAppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = mock.patch.dict(os.environ, {"PAOHOU_DATA_DIR": self.temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = WorkspaceStore(Path(self.temp.name) / "runs.sqlite3")

    def app(self):
        return AppTest.from_file(APP, default_timeout=30).run()

    def test_empty_workspace_pages_render_without_current_run(self):
        app = self.app()
        for page in ["训练总览", "跑步档案", "报告中心", "调查任务", "目标与观察", "导入与备份", "本次复盘"]:
            app.selectbox(key="workspace_page").set_value(page).run()
            self.assertFalse(app.exception, page)

    def test_generate_auto_saves_and_report_visible_after_restart(self):
        app = self.app()
        app.button(key="demo").click().run()
        next(w for w in app.checkbox if w.key.startswith("confirmed_")).check().run()
        app.button(key="local").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(len(self.store.list_reports()), 1)
        restarted = self.app()
        restarted.selectbox(key="workspace_page").set_value("报告中心").run()
        self.assertFalse(restarted.exception)
        self.assertTrue(any("本地规则版" in m.value for m in restarted.markdown))

    def test_library_load_returns_to_editor_and_keeps_id(self):
        ident = self.store.add(RAW, **META)
        app = self.app()
        app.selectbox(key="workspace_page").set_value("跑步档案").run()
        app.button(key="library_load").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="workspace_page").value, "本次复盘")
        self.assertEqual(app.session_state["current_history_id"], ident)

    def test_task_resumes_from_archive_and_accepts_observation(self):
        case, ident, revision, _ = new_investigation(self.store, RAW, META, "分析近期跑步", "")
        advance_investigation(self.store, FakeClient([call("inspect_current"), call("search_history"),
                                                     call("ask_runner", question="是否停顿？")]), case, ident, revision)
        app = self.app()
        app.selectbox(key="workspace_page").set_value("调查任务").run()
        self.assertFalse(app.exception)
        self.assertTrue(app.button(key="task_resume").disabled)
        next(w for w in app.text_area if w.key.startswith("task_answer_")).set_value("没有").run()
        app.checkbox(key=f"task_consent_{ident}").check().run()
        with mock.patch("workspace_ui.ModelClient", return_value=FakeClient([finish(["E1", "E2"])])):
            app.button(key="task_resume").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.store.get_case(ident)[0]["status"], "complete")
        app.button(key="accept_observation").click().run()
        self.assertEqual(len(self.store.list_observations()), 1)
        self.assertFalse(app.exception)

    def test_goal_creation_and_stage_report_workflow(self):
        self.store.add(RAW, **META)
        app = self.app()
        app.selectbox(key="workspace_page").set_value("目标与观察").run()
        next(w for w in app.text_input if w.label == "目标名称").set_value("本月记录目标")
        next(w for w in app.button if w.label == "创建目标").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(self.store.list_goals()), 1)
        app.selectbox(key="workspace_page").set_value("训练总览").run()
        app.button(key="save_period").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(self.store.list_reports(kind="period")), 1)

    def test_upload_widgets_show_actual_limits(self):
        app = self.app()
        sizes = {w.proto.label: w.proto.max_upload_size_mb for w in app.get("file_uploader")}
        self.assertEqual(sizes["已有确认数据 JSON（无需截图或模型）"], 1)
        self.assertEqual(sizes["导入跑后历史备份 JSON"], 5)
        self.assertEqual(sizes["上传同一次跑步的总览、分段配速及步频/步幅截图"], 10)
        app.selectbox(key="workspace_page").set_value("导入与备份").run()
        sizes = {w.proto.label: w.proto.max_upload_size_mb for w in app.get("file_uploader")}
        self.assertEqual(sizes["选择CSV"], 5)
        self.assertEqual(sizes["恢复工作台备份"], 30)

    def test_graph_only_can_be_completed_manually_then_saved(self):
        from screenshot_input import parse_extraction
        import json
        app = self.app()
        app.session_state["record"] = parse_extraction({"content": json.dumps({"splits": [],
            "chart_observations": [{"image": 1, "metric": "cadence", "trend": "中段波动",
                                    "limitations": "无清晰平均值"}]})})
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(any("无清晰平均值" in m.value for m in app.caption))
        next(w for w in app.text_input if w.key and w.key.startswith("total_distance_km_")).set_value("2.5")
        next(w for w in app.text_input if w.key and w.key.startswith("total_duration_s_")).set_value("930")
        app.run()
        next(w for w in app.checkbox if w.key.startswith("confirmed_")).check().run()
        app.button(key="local").click().run()
        self.assertFalse(app.exception)
        saved = self.store.list_runs()[0]
        self.assertEqual(saved["metrics"]["average_pace"], "6:12")
        self.assertTrue(any("中段波动" in note for note in saved["record"]["uncertainties"]))

    def test_connection_test_runs_only_on_click_and_displays_failure(self):
        from model_client import ModelError
        with mock.patch("model_setup.ModelClient") as client:
            app = self.app()
            client.assert_not_called()
            client.return_value.chat.side_effect = ModelError("HTTP 401：请重新填写密钥")
            app.button(key="test_model_connection").click().run()
            self.assertEqual(client.return_value.chat.call_count, 1)
            self.assertFalse(app.exception)
            self.assertTrue(any("重新填写密钥" in m.value for m in app.error))


if __name__ == "__main__":
    unittest.main()
