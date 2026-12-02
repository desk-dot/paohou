"""Freeze authorized long-term evidence before a model investigation starts."""
from datetime import date, timedelta
import copy

from longterm_models import day
from personal_insights import experiment_result, journal_summary
from planning import plan_progress, agenda
from run_organizer import gear_usage

TOOL_DESCRIPTIONS = {
    "inspect_schedule": "查看本次日期前28天到后14天的本人安排、执行状态和实际记录摘要。",
    "inspect_plan_execution": "核对本人计划的到期完成情况、实际跑量和未关联数据；不催促补跑。",
    "inspect_journal": "仅在本人已授权时读取近28天每日记录摘要，缺失不按0，不生成恢复分数。",
    "inspect_equipment": "仅在本人已授权时读取装备累计使用和自定检查间隔，不判断装备寿命。",
    "inspect_observation_study": "查看本人设置的前后观察问题、有效样本、指标差和限制，不能作因果归因。",
    "inspect_review_followup": "查看此前定稿周复盘中的下期观察重点，核对跟进。",
}


def freeze_longterm(store, as_of):
    if not hasattr(store, "profile"):
        return {}
    as_of = day(as_of)
    start = (date.fromisoformat(as_of) - timedelta(days=27)).isoformat()
    end = (date.fromisoformat(as_of) + timedelta(days=14)).isoformat()
    profile = store.profile()
    plans = []
    for entity in store.list_entities("plan"):
        if entity["payload"]["start_date"] > as_of or entity["payload"]["status"] == "completed":
            continue
        result = plan_progress(store, entity["id"], as_of)
        sessions = result.pop("sessions")
        result["sessions"] = sessions[-30:]
        result["sessions_omitted"] = max(0, len(sessions) - 30)
        plans.append(result)
        if len(plans) == 10:
            break
    studies = []
    for entity in store.list_entities("experiment"):
        if entity["payload"]["baseline_start"] > as_of:
            continue
        result = experiment_result(store, entity["payload"], as_of)
        for side in ("left", "right"):
            result[side]["used_uids"] = result[side]["used_uids"][-30:]
            result[side]["missing_uids"] = result[side]["missing_uids"][-30:]
        studies.append(result)
        if len(studies) == 10:
            break
    followups = [{"start_date": e["payload"]["start_date"], "end_date": e["payload"]["end_date"],
                  "next_focus": e["payload"]["next_focus"]}
                 for e in store.list_entities("weekly_review") if e["payload"]["status"] == "final"
                 and e["payload"]["end_date"] < as_of][:10]
    schedule = agenda(store, start, end)
    for row in schedule:
        row.pop("journal", None)
    result = {"as_of": as_of, "focus": profile["focus"], "plans": plans, "schedule": schedule,
              "studies": studies, "followups": followups,
              "journal_authorized": profile["journal_in_agent"], "gear_authorized": profile["gear_in_agent"],
              "note": "仅为开始调查时的快照；已截断大列表，不覆盖后续编辑，不具备写入权限。"}
    if profile["journal_in_agent"]:
        result["journal"] = journal_summary(store, start, as_of)
    if profile["gear_in_agent"]:
        result["equipment"] = gear_usage(store, as_of)[:30]
    return result


def execute_longterm(case, name):
    snapshot = case.get("longterm", {})
    if not snapshot:
        return {"available": False, "note": "此调查创建时没有长期工作台快照，可创建新调查读取当前数据。"}
    keys = {"inspect_schedule": "schedule", "inspect_plan_execution": "plans", "inspect_journal": "journal",
            "inspect_equipment": "equipment", "inspect_observation_study": "studies", "inspect_review_followup": "followups"}
    if name not in keys:
        raise ValueError("未知长期调查工具")
    if name == "inspect_journal" and not snapshot.get("journal_authorized"):
        return {"authorized": False, "note": "本人未授权使用每日记录，不能据此推测睡眠或精力。"}
    if name == "inspect_equipment" and not snapshot.get("gear_authorized"):
        return {"authorized": False, "note": "本人未授权使用装备摘要。"}
    return {"as_of": snapshot["as_of"], "data": copy.deepcopy(snapshot.get(keys[name], [])),
            "note": snapshot["note"]}
