import json
import unittest
from investigation import start_case, run_case, export_case
from analysis_tools import calculate_metrics, validate_record
from model_client import ModelError

RAW = {"total_distance_km": 1, "total_duration_s": 311}
META = {"run_date": "2026-11-21", "purpose": "轻松跑", "route": "操场", "weather": "晴", "effort": None}
OLD = {"total_distance_km": 1, "total_duration_s": 300}
HISTORY = [{"id": 7, "run_date": "2026-11-20", "purpose": "轻松跑", "route": "操场", "weather": "晴", "effort": 3,
            "record": OLD, "metrics": calculate_metrics(validate_record(OLD))}]


def call(name, **args):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def finish(ids):
    return call("finish_investigation", summary="记录存在变化，原因未知。", evidence_ids=ids,
                unknowns="缺少本次主观用力，无法归因。", next_observation="下次记录主观用力并核对同目的、同路线的配速。")


class FakeClient:
    model = "simulation-only"
    def __init__(self, responses):
        self.responses = iter(responses)
    def chat(self, messages, tools=None):
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


class InvestigationTests(unittest.TestCase):
    def case(self, history=HISTORY):
        return start_case(RAW, META, history, "为什么这次慢了？")

    def test_adaptive_search_compare_pause_resume_and_grounded_finish(self):
        c = self.case()
        client = FakeClient([call("inspect_current"), call("search_history", same_route=True),
                             call("compare_history", run_id=7), call("ask_runner", question="本次主观用力如何？"),
                             finish(["E1", "E2", "E3"])])
        run_case(client, c)
        self.assertEqual(c["status"], "waiting")
        self.assertEqual(c["evidence"]["E3"]["result"]["comparison"]["comparisons"]["average_pace"][0]["verdict"], "different")
        run_case(client, c, "本次用力4/10")
        self.assertEqual(c["status"], "complete")
        self.assertEqual(c["rounds"], 5)
        self.assertTrue(any(e["step"] == "runner_answer" for e in c["trace"]))

    def test_no_history_finishes_with_explicit_evidence(self):
        c = self.case([])
        run_case(FakeClient([call("inspect_current"), call("search_history"), finish(["E1", "E2"])]), c)
        self.assertEqual(c["status"], "complete")
        self.assertEqual(c["evidence"]["E2"]["result"]["matches"], 0)

    def test_model_can_choose_trend_instead_of_single_comparison(self):
        c = self.case()
        run_case(FakeClient([call("inspect_current"), call("search_history"), call("inspect_trend"), finish(["E1", "E2", "E3"])]), c)
        self.assertEqual(c["status"], "complete")
        self.assertIsNone(c["evidence"]["E3"]["result"]["prior_three_median"])

    def test_unseen_id_and_fabricated_citation_are_rejected(self):
        c = self.case()
        run_case(FakeClient([call("compare_history", run_id=7), call("inspect_current"), call("search_history"),
                            finish(["E1", "E99"]), finish(["E1", "E2"]), call("inspect_trend"), finish(["E1", "E2", "E3"])]), c)
        self.assertEqual(c["status"], "complete")
        self.assertEqual(sum(e.get("status") == "rejected" for e in c["trace"]), 3)

    def test_unknown_tool_and_wrong_types_never_execute(self):
        c = self.case([])
        run_case(FakeClient([call("run_shell", command="ignored"), call("search_history", same_route="false"),
                            call("inspect_current"), call("search_history"), finish(["E1", "E2"])]), c)
        self.assertEqual(c["status"], "complete")
        self.assertEqual(c["trace"][0]["status"], "rejected")
        self.assertEqual(c["trace"][1]["status"], "rejected")

    def test_budget_and_failures_preserve_exportable_trace(self):
        c = self.case()
        run_case(FakeClient([call("inspect_current")] * 10), c)
        self.assertEqual(c["status"], "failed")
        self.assertEqual(c["rounds"], 10)
        self.assertNotIn("messages", export_case(c))
        c = self.case()
        run_case(FakeClient([call("inspect_current"), ModelError("接口超时")]), c)
        self.assertEqual(c["status"], "failed")
        self.assertIn("E1", export_case(c)["evidence"])

    def test_future_and_distance_mismatch_excluded_and_inputs_frozen(self):
        h = [dict(HISTORY[0], run_date="2026-11-22")]
        c = self.case(h)
        h[0]["run_date"] = "2026-11-01"
        run_case(FakeClient([call("inspect_current"), call("search_history"), finish(["E1", "E2"])]), c)
        self.assertEqual(c["evidence"]["E2"]["result"]["matches"], 0)

    def test_plain_answer_cannot_bypass_tools(self):
        c = self.case()
        run_case(FakeClient([{"content": "你变强了"}] * 10), c)
        self.assertEqual(c["status"], "failed")
        self.assertNotIn("report", c)

    def test_malformed_tool_response_fails_without_crashing(self):
        c = self.case()
        run_case(FakeClient([{"tool_calls": [{"id": "bad", "function": None}]}]), c)
        self.assertEqual(c["status"], "failed")
        self.assertEqual(c["trace"][-1]["step"], "failure")
