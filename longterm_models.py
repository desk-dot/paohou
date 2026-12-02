"""Validated local planning and organization records; no generated training prescription."""
from datetime import date
import math
import re

KINDS = ("profile", "plan", "session", "journal", "gear", "annotation", "collection",
         "experiment", "weekly_review", "inbox")
PURPOSES = ("未标注", "轻松跑", "节奏跑", "间歇训练", "长距离", "恢复跑", "比赛", "其他")
SESSION_STATES = ("planned", "done", "skipped", "cancelled")
SURFACES = ("未知", "操场", "公路", "跑步机", "越野", "混合")


def object_value(value, label="内容"):
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须是对象")
    return value


def text(value, label, maximum=2000, optional=False):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError(f"{label}应为不超过{maximum}字的文字")
    result = value.strip()
    if not optional and not result:
        raise ValueError(f"请填写{label}")
    return result


def day(value, label="日期", optional=False):
    if optional and value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label}应为YYYY-MM-DD")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{label}应为有效的YYYY-MM-DD") from None


def number(value, label, low, high, optional=False, integer=False):
    if optional and value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label}应为有限数字")
    if not low <= value <= high or integer and int(value) != value:
        raise ValueError(f"{label}应在{low}到{high}之间" + ("，且为整数" if integer else ""))
    return int(value) if integer else float(value)


def choice(value, choices, label):
    if value not in choices:
        raise ValueError(f"{label}不在允许范围")
    return value


def boolean(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label}应为是或否")
    return value


def uid(value, label="编号", optional=False):
    if optional and value == "":
        return ""
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        raise ValueError(f"{label}格式错误")
    return value


def unique_strings(value, label, maximum=20, item_length=40):
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError(f"{label}最多{maximum}项")
    result = []
    for item in value:
        item = text(item, label, item_length)
        if item not in result:
            result.append(item)
    return result


def references(value, label, maximum=100):
    return [uid(item, label) for item in unique_strings(value, label, maximum, 32)]


def date_range(start, end, maximum=730):
    start, end = day(start, "开始日期"), day(end, "结束日期")
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    if not 0 <= days <= maximum:
        raise ValueError(f"日期范围应从早到晚，且不超过{maximum}天")
    return start, end


def validate_profile(data):
    return {"focus": text(data.get("focus", ""), "使用目标", 1000, True),
            "week_start": number(data.get("week_start", 0), "周起始", 0, 6, integer=True),
            "baseline_days": number(data.get("baseline_days", 28), "历史窗口", 7, 365, integer=True),
            "default_purpose": text(data.get("default_purpose", "未标注"), "默认目的", 32),
            "preferred_tags": unique_strings(data.get("preferred_tags", []), "常用标签"),
            "journal_in_agent": boolean(data.get("journal_in_agent", False), "授权调查使用每日记录"),
            "gear_in_agent": boolean(data.get("gear_in_agent", False), "授权调查使用装备摘要")}


def validate_plan(data):
    start, end = date_range(data.get("start_date"), data.get("end_date"))
    return {"name": text(data.get("name"), "计划名称", 120),
            "start_date": start, "end_date": end,
            "intent": text(data.get("intent", ""), "计划目的", 2000, True),
            "status": choice(data.get("status", "active"), ("active", "paused", "completed"), "计划状态")}


def validate_session(data):
    result = {"title": text(data.get("title"), "安排标题", 120),
              "date": day(data.get("date")),
              "plan_id": uid(data.get("plan_id", ""), "计划编号", True),
              "purpose": text(data.get("purpose", "未标注"), "目的", 32),
              "target_km": number(data.get("target_km"), "预期距离", 0.01, 300, True),
              "target_minutes": number(data.get("target_minutes"), "预期分钟", 1, 1440, True),
              "status": choice(data.get("status", "planned"), SESSION_STATES, "安排状态"),
              "run_uids": references(data.get("run_uids", []), "关联跑步", 20),
              "note": text(data.get("note", ""), "安排说明", 4000, True),
              "outcome": text(data.get("outcome", ""), "执行记录", 4000, True)}
    if result["status"] == "done" and not result["run_uids"] and not result["outcome"]:
        raise ValueError("完成安排时请关联实际跑步，或填写执行记录")
    if result["status"] in ("skipped", "cancelled") and not result["outcome"]:
        raise ValueError("跳过或取消时请记录原因")
    if result["run_uids"] and result["status"] != "done":
        raise ValueError("有关联实际跑步的安排须标为完成")
    return result


def validate_journal(data):
    return {"date": day(data.get("date")),
            "sleep_hours": number(data.get("sleep_hours"), "自记睡眠小时", 0, 24, True),
            "energy": number(data.get("energy"), "自评精力", 1, 5, True, True),
            "available_minutes": number(data.get("available_minutes"), "可支配分钟", 0, 1440, True, True),
            "note": text(data.get("note", ""), "每日记录", 4000, True),
            "tags": unique_strings(data.get("tags", []), "每日标签")}


def validate_gear(data):
    bought = day(data.get("purchase_date", ""), "购入日期", True)
    retired = day(data.get("retired_date", ""), "停用日期", True)
    if bought and retired and bought > retired:
        raise ValueError("停用日期不能早于购入日期")
    return {"name": text(data.get("name"), "装备名称", 100),
            "category": choice(data.get("category", "shoe"), ("shoe", "watch", "other"), "装备类型"),
            "purchase_date": bought, "retired_date": retired,
            "initial_km": number(data.get("initial_km", 0), "录入前累计公里", 0, 100000),
            "check_every_km": number(data.get("check_every_km"), "自行设置检查间隔", 1, 100000, True),
            "last_checked_km": number(data.get("last_checked_km", 0), "上次检查累计公里", 0, 100000),
            "note": text(data.get("note", ""), "装备说明", 3000, True)}


def validate_annotation(data):
    return {"run_uid": uid(data.get("run_uid"), "跑步编号"),
            "tags": unique_strings(data.get("tags", []), "跑步标签"),
            "gear_ids": references(data.get("gear_ids", []), "装备编号", 10),
            "surface": choice(data.get("surface", "未知"), SURFACES, "场地类型"),
            "favorite": boolean(data.get("favorite", False), "收藏"),
            "note": text(data.get("note", ""), "跑后备注", 5000, True)}


def validate_filter(data):
    data = object_value(data, "筛选条件")
    start, end = day(data.get("start", ""), optional=True), day(data.get("end", ""), optional=True)
    if start and end and start > end:
        raise ValueError("筛选开始日期不能晚于结束日期")
    low = number(data.get("min_km"), "最短距离", 0, 10000, True)
    high = number(data.get("max_km"), "最长距离", 0, 10000, True)
    if low is not None and high is not None and low > high:
        raise ValueError("最短距离不能大于最长距离")
    return {"start": start, "end": end, "min_km": low, "max_km": high,
            "purpose": text(data.get("purpose", ""), "筛选目的", 32, True),
            "route": text(data.get("route", ""), "筛选路线", 100, True),
            "tags": unique_strings(data.get("tags", []), "筛选标签"),
            "tag_mode": choice(data.get("tag_mode", "all"), ("all", "any"), "标签匹配"),
            "surface": choice(data.get("surface", ""), ("", *SURFACES), "场地筛选"),
            "favorite_only": boolean(data.get("favorite_only", False), "仅收藏"),
            "scope": choice(data.get("scope", "full"), ("full", "partial", "all"), "统计口径")}


def validate_collection(data):
    return {"name": text(data.get("name"), "收藏集名称", 100),
            "filters": validate_filter(data.get("filters", {})),
            "note": text(data.get("note", ""), "收藏集说明", 2000, True)}


def validate_experiment(data):
    start, end = date_range(data.get("start_date"), data.get("end_date"))
    before_start, before_end = date_range(data.get("baseline_start"), data.get("baseline_end"))
    if before_end >= start:
        raise ValueError("基线周期必须在观察周期之前，不能重叠")
    return {"question": text(data.get("question"), "观察问题", 1000),
            "baseline_start": before_start, "baseline_end": before_end,
            "start_date": start, "end_date": end,
            "filters": validate_filter(data.get("filters", {})),
            "metric": choice(data.get("metric", "pace"), ("pace", "distance", "duration", "cadence", "effort"), "观察指标"),
            "min_records": number(data.get("min_records", 3), "最少记录数", 2, 30, integer=True),
            "method": text(data.get("method", ""), "记录方法", 3000, True),
            "status": choice(data.get("status", "active"), ("active", "closed"), "观察状态"),
            "reflection": text(data.get("reflection", ""), "本人总结", 5000, True)}


def validate_weekly_review(data):
    start, end = date_range(data.get("start_date"), data.get("end_date"), 30)
    return {"start_date": start, "end_date": end,
            "went_well": text(data.get("went_well", ""), "本期顺利之处", 4000, True),
            "obstacles": text(data.get("obstacles", ""), "本期阻碍", 4000, True),
            "next_focus": text(data.get("next_focus", ""), "下期观察重点", 4000, True),
            "status": choice(data.get("status", "draft"), ("draft", "final"), "复盘状态"),
            "snapshot": object_value(data.get("snapshot", {}), "复盘快照")}


def validate_inbox(data):
    from history_store import _prepare
    metadata = object_value(data.get("metadata", {}), "导入背景")
    raw = object_value(data.get("record", {}), "待核对记录")
    # Drafts may contain invalid running values, but must be bounded JSON-like objects.
    result = {"batch_id": uid(data.get("batch_id"), "导入批次"),
              "source": text(data.get("source"), "导入来源", 200),
              "record": raw, "metadata": {k: metadata.get(k, default) for k, default in
                  (("run_date", ""), ("purpose", "未标注"), ("effort", None), ("route", ""), ("weather", ""))},
              "status": choice(data.get("status", "pending"), ("pending", "committed", "dismissed"), "待核对状态"),
              "run_uid": uid(data.get("run_uid", ""), "已导入编号", True),
              "note": text(data.get("note", ""), "导入说明", 2000, True)}
    if result["status"] == "committed":
        uid(result["run_uid"], "已导入编号")
        _prepare(raw, **result["metadata"])
    return result


VALIDATORS = {"profile": validate_profile, "plan": validate_plan, "session": validate_session,
              "journal": validate_journal, "gear": validate_gear, "annotation": validate_annotation,
              "collection": validate_collection, "experiment": validate_experiment,
              "weekly_review": validate_weekly_review, "inbox": validate_inbox}


def validate_entity(kind, payload):
    if kind not in VALIDATORS:
        raise ValueError("不支持的长期记录类型")
    return VALIDATORS[kind](object_value(payload))
