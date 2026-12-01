from pathlib import Path
import os
import tempfile
import unittest
from unittest import mock
from streamlit.testing.v1 import AppTest

from history_store import HistoryStore

APP = str(Path(__file__).parents[1] / "streamlit_app.py")


class AppTests(unittest.TestCase):
    def test_investigation_pause_resume_and_edit_invalidation(self):
        from test_investigation import FakeClient, call, finish
        client = FakeClient([call("inspect_current"), call("search_history"),
                             call("ask_runner", question="本次有停顿吗？"), finish(["E1", "E2"])])
        with mock.patch("model_client.ModelClient", return_value=client):
            app = AppTest.from_file(APP, default_timeout=20).run()
            app.button(key="demo").click().run()
            self.assertTrue(app.button(key="start_case").disabled)
            next(w for w in app.checkbox if w.key.startswith("confirmed_")).check().run()
            app.checkbox(key="case_consent").check().run()
            app.button(key="start_case").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["investigation"]["status"], "waiting")
            app.text_area(key="case_answer_1").set_value("没有停顿").run()
            app.button(key="resume_case").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["investigation"]["status"], "complete")
            app.text_input(key="case_goal").set_value("新的问题").run()
            self.assertNotIn("investigation", app.session_state)

    def setUp(self):
        self.history_temp = tempfile.TemporaryDirectory()
        self.history_env = mock.patch.dict(os.environ, {"PAOHOU_DATA_DIR": self.history_temp.name})
        self.history_env.start()

    def tearDown(self):
        self.history_env.stop()
        self.history_temp.cleanup()

    def test_demo_confirmation_and_stale_report(self):
        app = AppTest.from_file(APP, default_timeout=20).run()
        self.assertFalse(app.exception)
        app.button(key="demo").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[1].value, "6:12 /km")
        self.assertTrue(app.button(key="local").disabled)
        confirm = next(w for w in app.checkbox if w.key.startswith("confirmed_"))
        confirm.check().run()
        app.button(key="local").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("跑步复盘（本地规则版）" in m.value for m in app.markdown))
        distance = next(w for w in app.text_input if w.key and w.key.startswith("total_distance_km_"))
        distance.set_value("3").run()
        self.assertFalse(app.exception)
        self.assertTrue(app.button(key="local").disabled)
        self.assertFalse(any("跑步复盘（本地规则版）" in m.value for m in app.markdown))

    def test_invalid_distance_shows_error(self):
        app = AppTest.from_file(APP, default_timeout=20).run()
        app.button(key="demo").click().run()
        next(w for w in app.text_input if w.key and w.key.startswith("total_distance_km_")).set_value("NaN").run()
        self.assertTrue(app.error)
        self.assertFalse(app.exception)

    def test_confirmed_run_is_saved_and_survives_app_restart(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"PAOHOU_DATA_DIR": temp}):
            app = AppTest.from_file(APP, default_timeout=20).run()
            app.button(key="demo").click().run()
            next(w for w in app.checkbox if w.key.startswith("confirmed_")).check().run()
            app.button(key="save_history").click().run()
            self.assertFalse(app.exception)
            saved = HistoryStore(Path(temp) / "runs.sqlite3").list_runs()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["metrics"]["average_pace"], "6:12")
            restarted = AppTest.from_file(APP, default_timeout=20).run()
            self.assertFalse(restarted.exception)
            self.assertTrue(any("本机跑步日志（1 条）" in e.label for e in restarted.expander))

    def test_history_baseline_generates_offline_review(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"PAOHOU_DATA_DIR": temp}):
            HistoryStore(Path(temp) / "runs.sqlite3").add(
                {"total_distance_km": 2.5, "total_duration_s": 900},
                run_date="2026-11-01")
            app = AppTest.from_file(APP, default_timeout=20).run()
            app.button(key="demo").click().run()
            next(w for w in app.checkbox if w.key.startswith("confirmed_")).check().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(w.key and w.key.startswith("baseline_") for w in app.selectbox))
            self.assertTrue(any("两次记录的均配速差超过工程容差" in e.value for e in app.markdown))

    def test_three_history_runs_show_trend_without_model(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"PAOHOU_DATA_DIR": temp}):
            store = HistoryStore(Path(temp) / "runs.sqlite3")
            for day, seconds in ((1, 900), (2, 910), (3, 920)):
                store.add({"total_distance_km": 2.5, "total_duration_s": seconds},
                          run_date=f"2026-11-{day:02d}")
            app = AppTest.from_file(APP, default_timeout=20).run()
            app.button(key="demo").click().run()
            next(w for w in app.checkbox if w.key.startswith("confirmed_")).check().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(m.label == "最近 3 条基线的配速中位数" for m in app.metric))

    def test_manual_entry_can_be_saved_without_model(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"PAOHOU_DATA_DIR": temp}):
            app = AppTest.from_file(APP, default_timeout=20).run()
            app.button(key="manual").click().run()
            distance = next(w for w in app.text_input if w.key and w.key.startswith("total_distance_km_"))
            distance.set_value("5").run()
            duration = next(w for w in app.text_input if w.key and w.key.startswith("total_duration_s_"))
            duration.set_value("1500").run()
            self.assertFalse(app.exception)
            next(w for w in app.checkbox if w.key.startswith("confirmed_")).check().run()
            app.button(key="save_history").click().run()
            self.assertEqual(HistoryStore(Path(temp) / "runs.sqlite3").list_runs()[0]
                             ["metrics"]["average_pace"], "5:00")


if __name__ == "__main__":
    unittest.main()
