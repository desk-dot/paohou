"""Save only visible investigation state; reconstruct messages after restarting."""
import copy
import json

from analysis_tools import calculate_metrics, validate_record
from history_store import _prepare

FIELDS = ("status", "current", "metadata", "history", "goal", "rounds", "calls",
          "questions", "candidates", "seen_ids", "evidence", "trace", "pending_id",
          "question", "report", "error", "context", "goals", "observations",
          "model_name", "service_url", "source_run_id", "longterm")


def persistent_case(case):
    if not isinstance(case, dict):
        raise ValueError("调查存档格式错误")
    if case.get("status") not in ("running", "waiting", "complete", "failed", "cancelled"):
        raise ValueError("调查状态不受支持")
    for key, limit in (("rounds", 10), ("calls", 18), ("questions", 2)):
        if type(case.get(key)) is not int or not 0 <= case[key] <= limit:
            raise ValueError("调查计数不合法")
    if not isinstance(case.get("goal"), str) or not 0 < len(case["goal"]) <= 1000:
        raise ValueError("调查问题不合法")
    validate_record(case["current"])
    _prepare(case["current"], **{k: case["metadata"].get(k) for k in
             ("run_date", "purpose", "route", "weather", "effort")})
    if not isinstance(case.get("history"), list) or len(case["history"]) > 1000:
        raise ValueError("调查历史最多1000条")
    for row in case["history"]:
        validate_record(row["record"])
    for name, expected in (("trace", list), ("evidence", dict), ("seen_ids", list), ("candidates", list)):
        if not isinstance(case.get(name), expected):
            raise ValueError("调查证据结构错误")
    if case["status"] == "waiting" and not all(isinstance(case.get(k), str) and case[k]
                                               for k in ("pending_id", "question")):
        raise ValueError("等待回答的调查缺少问题或工具编号")
    if case["status"] == "complete":
        report = case.get("report")
        if not isinstance(report, dict) or any(not isinstance(report.get(k), str)
             for k in ("summary", "unknowns", "next_observation")):
            raise ValueError("已完成调查缺少报告")
        ids = report.get("evidence_ids")
        if not isinstance(ids, list) or not ids or any(i not in case["evidence"] for i in ids):
            raise ValueError("调查报告引用的证据不存在")
    result = copy.deepcopy({key: case[key] for key in FIELDS if key in case})
    if not isinstance(result.get("longterm", {}), dict):
        raise ValueError("长期调查快照格式错误")
    # Messages may contain provider reasoning fields; persist neither messages nor credentials.
    return result


def restore_case(payload):
    from investigation import SYSTEM
    case = persistent_case(payload)
    # Cached metrics are derived again; they are never trusted from an imported snapshot.
    for row in case["history"]:
        row["metrics"] = calculate_metrics(validate_record(row["record"]))
    initial = {"question": case["goal"], "context": case.get("context", ""),
               "metadata": case["metadata"], "saved_evidence": case["evidence"],
               "visible_progress": case["trace"],
               "notice": "从本机存档恢复，已有证据编号仍有效；继续调查并遵守剩余预算。"}
    case["messages"] = [{"role": "system", "content": SYSTEM},
                        {"role": "user", "content": json.dumps(initial, ensure_ascii=False)}]
    if case["status"] == "waiting":
        case["messages"].append({"role": "assistant", "content": None, "tool_calls": [
            {"id": case["pending_id"], "type": "function", "function": {
                "name": "ask_runner", "arguments": json.dumps({"question": case["question"]}, ensure_ascii=False)}}]})
    return case
