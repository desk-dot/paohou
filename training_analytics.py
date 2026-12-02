"""Descriptive statistics, not prescriptions. Totals and partial splits never mix."""
from collections import defaultdict
from datetime import date, timedelta
from statistics import median

from analysis_tools import calculate_metrics, validate_record, format_pace
from workspace_store import validate_goal, day_field


FULL_SCOPE = "已确认全程汇总"


def filter_runs(history, start=None, end=None, purpose="", route="", full_only=False):
    start = day_field(start) if start else "0001-01-01"
    end = day_field(end) if end else "9999-12-31"
    if start > end:
        raise ValueError("起始日期不能晚于结束日期")
    result = []
    for item in history:
        if not start <= item["run_date"] <= end:
            continue
        if purpose and item["purpose"] != purpose or route and item["route"] != route:
            continue
        metrics = calculate_metrics(validate_record(item["record"]))
        if full_only and metrics["scope"] != FULL_SCOPE:
            continue
        result.append(dict(item, metrics=metrics))
    return sorted(result, key=lambda x: (x["run_date"], x["id"]))


def complete_context(row):
    return bool(row.get("purpose") and row["purpose"] != "未标注" and row.get("route")
                and row.get("weather") and row.get("effort") is not None)


def overview(history, start=None, end=None, purpose="", route=""):
    rows = filter_runs(history, start, end, purpose, route)
    full = [r for r in rows if r["metrics"]["scope"] == FULL_SCOPE]
    partial = [r for r in rows if r["metrics"]["scope"] != FULL_SCOPE]
    distance = sum(r["metrics"]["distance_km"] for r in full)
    duration = sum(r["metrics"]["duration_s"] for r in full)
    days = sorted({r["run_date"] for r in full})
    return {"record_count": len(rows), "full_run_count": len(full), "partial_count": len(partial),
            "active_days": len(days), "distance_km": distance, "duration_minutes": duration / 60,
            "weighted_pace": format_pace(duration / distance) if distance else None,
            "complete_records": sum(complete_context(r) for r in full),
            "first_date": days[0] if days else None, "last_date": days[-1] if days else None,
            "partial_distance_km": sum(r["metrics"]["distance_km"] for r in partial),
            "limit": "距离和用时合计仅使用全程记录；汇总均配速=总用时/总距离，不是单次配速的算术平均。"}


def period_series(history, start, end, frequency="week"):
    if frequency not in ("week", "month"):
        raise ValueError("周期只能为 week 或 month")
    start_day, end_day = date.fromisoformat(day_field(start)), date.fromisoformat(day_field(end))
    if start_day > end_day or (end_day - start_day).days > 3650:
        raise ValueError("统计区间应从早到晚且不超过十年")
    def bucket(day):
        return (day - timedelta(days=day.weekday())) if frequency == "week" else day.replace(day=1)
    buckets = {}
    cursor = start_day
    while cursor <= end_day:
        buckets.setdefault(bucket(cursor).isoformat(), [])
        cursor += timedelta(days=1)
    for row in filter_runs(history, start, end):
        buckets[bucket(date.fromisoformat(row["run_date"])).isoformat()].append(row)
    return [{"period": key, **overview(rows)} for key, rows in sorted(buckets.items())]


def calendar_days(history, start, end):
    start_day, end_day = date.fromisoformat(day_field(start)), date.fromisoformat(day_field(end))
    if start_day > end_day or (end_day - start_day).days > 730:
        raise ValueError("日历区间应从早到晚且不超过两年")
    groups = defaultdict(list)
    for row in filter_runs(history, start, end):
        groups[row["run_date"]].append(row)
    result = []
    cursor = start_day
    while cursor <= end_day:
        summary = overview(groups[cursor.isoformat()])
        result.append({"date": cursor.isoformat(), "weekday": cursor.weekday(),
                       "distance_km": summary["distance_km"], "count": summary["full_run_count"],
                       "partial_count": summary["partial_count"]})
        cursor += timedelta(days=1)
    return result


def period_comparison(history, end, days=28):
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("周期长度应为1到365天")
    last = date.fromisoformat(day_field(end))
    first = last - timedelta(days=days - 1)
    prior_end = first - timedelta(days=1)
    prior_start = prior_end - timedelta(days=days - 1)
    current = overview(history, first.isoformat(), last.isoformat())
    previous = overview(history, prior_start.isoformat(), prior_end.isoformat())
    fields = ("distance_km", "duration_minutes", "full_run_count", "active_days")
    differences = {key: {"current": current[key], "previous": previous[key],
                        "delta": current[key] - previous[key],
                        "percent": 100 * (current[key] - previous[key]) / previous[key] if previous[key] else None}
                   for key in fields}
    return {"current_period": [first.isoformat(), last.isoformat()],
            "previous_period": [prior_start.isoformat(), prior_end.isoformat()],
            "differences": differences, "current": current, "previous": previous,
            "limit": "未录入不等于未跑步；两期记录量变化不表示训练效果或安全加量范围。"}


def data_quality(history):
    fields = {"purpose": "训练目的", "route": "路线", "weather": "天气", "effort": "主观用力"}
    missing = {k: 0 for k in fields}
    issues = []
    for row in filter_runs(history):
        absent = [k for k in fields if row.get(k) in (None, "", "未标注")]
        for key in absent:
            missing[key] += 1
        if absent or row["metrics"]["scope"] != FULL_SCOPE or row["record"].get("uncertainties"):
            issues.append({"id": row["id"], "date": row["run_date"],
                           "missing": [fields[k] for k in absent], "scope": row["metrics"]["scope"],
                           "uncertainties": row["record"].get("uncertainties", [])})
    return {"total": len(history), "missing": missing, "issues": issues,
            "complete_context": sum(complete_context(r) for r in history),
            "limit": "完整度只评价背景字段是否填写，不证明数据准确，也不是健康评分。"}


def route_summary(history):
    groups = defaultdict(list)
    for row in filter_runs(history, full_only=True):
        groups[(row["route"] or "未标注", row["purpose"])].append(row)
    result = []
    for (route, purpose), rows in sorted(groups.items()):
        distances = [r["metrics"]["distance_km"] for r in rows]
        result.append({"route": route, "purpose": purpose, "count": len(rows),
                       "distance_km": sum(distances), "min_distance": min(distances),
                       "max_distance": max(distances), "last_date": rows[-1]["run_date"],
                       "context_complete": sum(complete_context(r) for r in rows)})
    return result


def split_profile(raw):
    metrics = calculate_metrics(validate_record(raw))
    splits = metrics["splits"]
    if not splits:
        return {"available": False, "reason": "没有已确认分段，不能分析分段变化。"}
    distance = sum(s["distance_km"] for s in splits)
    mean = sum(s["distance_km"] * s["pace_s_per_km"] for s in splits) / distance
    variance = sum(s["distance_km"] * (s["pace_s_per_km"] - mean) ** 2 for s in splits) / distance
    return {"available": True, "split_count": len(splits), "covered_km": distance,
            "weighted_mean_seconds": mean, "weighted_std_seconds": variance ** 0.5,
            "second_minus_first_half": metrics["second_minus_first_half_s_per_km"],
            "fastest_segment": min(range(len(splits)), key=lambda i: splits[i]["pace_s_per_km"]) + 1,
            "slowest_segment": max(range(len(splits)), key=lambda i: splits[i]["pace_s_per_km"]) + 1,
            "warnings": metrics["warnings"],
            "limit": "仅描述已录入分段，按距离加权；快慢段长可能不同，不能推断训练是否合理。"}


def matched_cohort(raw, metadata, history):
    from history_review import comparable_history
    rows = comparable_history(raw, run_date=metadata["run_date"], purpose=metadata["purpose"], history=history)["runs"]
    current = calculate_metrics(validate_record(raw))["average_pace_s_per_km"]
    values = [r["metrics"]["average_pace_s_per_km"] for r in rows[:20]]
    result = {"count": len(values), "run_ids": [r["id"] for r in rows[:20]],
              "current_seconds": current, "median_seconds": None, "deviation_seconds": None,
              "range_seconds": None, "median_absolute_deviation": None}
    if len(values) >= 3:
        center = median(values)
        result.update(median_seconds=center, deviation_seconds=current - center,
                      range_seconds=[min(values), max(values)],
                      median_absolute_deviation=median(abs(v - center) for v in values))
    result["limit"] = "至少3条可比记录才描述分布；最多最近20条。差异不等于异常、疲劳或体能变化。"
    return result


def goal_progress(goal, history, as_of):
    goal = validate_goal(goal)
    today = day_field(as_of)
    if today < goal["start_date"]:
        stats = overview([])
    else:
        stats = overview(history, goal["start_date"], min(today, goal["end_date"]), goal["purpose"])
    key = "full_run_count" if goal["metric"] == "run_count" else goal["metric"]
    value = stats[key]
    ratio = value / goal["target"]
    if today < goal["start_date"]:
        state = "未开始"
    elif ratio >= 1:
        state = "已达到"
    elif today > goal["end_date"]:
        state = "周期已结束"
    else:
        state = "进行中"
    return {"title": goal["title"], "metric": goal["metric"], "actual": value,
            "target": goal["target"], "ratio": ratio, "remaining": max(0, goal["target"] - value),
            "status": state, "period": [goal["start_date"], goal["end_date"]],
            "limit": "目标由用户设定，统计只用已录入全程记录；不为赶目标推荐补跑或加量。"}


def period_report(history, end, days=28):
    report = period_comparison(history, end, days)
    a, b = report["current_period"]
    rows = filter_runs(history, a, b)
    quality = data_quality(rows)
    summary = report["current"]
    lines = ["# 跑后 · 阶段复盘（离线统计）", "", f"区间：{a} 至 {b}", "",
             f"已录入全程跑步 {summary['full_run_count']} 次，活动 {summary['active_days']} 天。",
             f"全程距离合计 {summary['distance_km']:.2f} km，用时 {summary['duration_minutes']:.1f} 分钟。",
             f"另有 {summary['partial_count']} 条部分分段记录，不计入全程合计。", "",
             "## 与前一等长周期的记录差异", "", "| 指标 | 本期 | 上期 | 差值 |", "| --- | ---: | ---: | ---: |"]
    labels = {"distance_km": "距离（km）", "duration_minutes": "用时（分钟）",
              "full_run_count": "全程记录次数", "active_days": "活动天数"}
    for key, item in report["differences"].items():
        lines.append(f"| {labels[key]} | {item['current']:.1f} | {item['previous']:.1f} | {item['delta']:+.1f} |")
    lines += ["", "## 下次值得补记", "",
              f"目的、路线、天气、体感均已填写的记录为 {quality['complete_context']}/{quality['total']} 条。",
              "先补齐缺失背景，再选择相近距离、同目的的记录比较。", "", summary["limit"], report["limit"]]
    return "\n".join(lines)
