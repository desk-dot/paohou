"""Longitudinal descriptive evidence with explicit sampling and missing-data limits."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import mean, median, pstdev

from analysis_tools import format_pace
from longterm_models import date_range, day, validate_experiment
from planning import sessions_between, execution_row, today_actions
from run_organizer import select_runs, quality_queue, gear_usage
from training_analytics import overview, FULL_SCOPE, period_series


def distribution(values):
    values = sorted(values)
    if not values:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None, "std": None, "p25": None, "p75": None}
    def percentile(fraction):
        position = (len(values) - 1) * fraction
        left = int(position)
        right = min(left + 1, len(values) - 1)
        return values[left] + (values[right] - values[left]) * (position - left)
    return {"n": len(values), "mean": mean(values), "median": median(values), "min": values[0], "max": values[-1],
            "std": pstdev(values) if len(values) > 1 else 0, "p25": percentile(0.25), "p75": percentile(0.75)}


def metric_value(row, metric):
    if row["metrics"]["scope"] != FULL_SCOPE:
        return None
    if metric == "pace":
        return row["metrics"]["duration_s"] / row["metrics"]["distance_km"]
    if metric == "distance":
        return row["metrics"]["distance_km"]
    if metric == "duration":
        return row["metrics"]["duration_s"] / 60
    if metric == "cadence":
        value = row["record"].get("cadence_spm")
        return float(value) if value not in (None, "") else None
    if metric == "effort":
        return row["effort"]
    raise ValueError("未知观察指标")


def sample_evidence(rows, metric):
    selected = [(row, metric_value(row, metric)) for row in rows]
    valid = [(row, value) for row, value in selected if value is not None]
    distances = [row["metrics"]["distance_km"] for row, _ in valid]
    return {"distribution": distribution([value for _, value in valid]),
            "used_uids": [row["uid"] for row, _ in valid],
            "missing_uids": [row["uid"] for row, value in selected if value is None],
            "dates": sorted({row["run_date"] for row, _ in valid}),
            "purposes": dict(Counter(row["purpose"] for row, _ in valid)),
            "routes": dict(Counter(row["route"] or "未填写" for row, _ in valid)),
            "distance_range": [min(distances), max(distances)] if distances else None,
            "summary": overview(rows)}


def compare_samples(left, right, metric, minimum=3):
    a, b = sample_evidence(left, metric), sample_evidence(right, metric)
    sufficient = min(a["distribution"]["n"], b["distribution"]["n"]) >= minimum
    delta = b["distribution"]["median"] - a["distribution"]["median"] if sufficient else None
    warnings = []
    if not sufficient:
        warnings.append(f"任一组有效记录不足{minimum}条，不计算比较结论")
    if set(a["purposes"]) != set(b["purposes"]):
        warnings.append("两组训练目的构成不同")
    if set(a["routes"]) != set(b["routes"]):
        warnings.append("两组路线构成不同或未填写")
    if a["distance_range"] and b["distance_range"]:
        low = min(a["distance_range"][0], b["distance_range"][0])
        high = max(a["distance_range"][1], b["distance_range"][1])
        if high > low * 1.1:
            warnings.append("距离范围超过10%，配速差可能来自不同距离构成")
    if a["missing_uids"] or b["missing_uids"]:
        warnings.append("缺少指标或仅部分分段的记录已排除")
    return {"metric": metric, "left": a, "right": b, "sufficient": sufficient,
            "median_difference": delta, "warnings": warnings,
            "limit": "这是本人记录的描述性前后对照，没有随机分组或控制条件，不能作因果结论。"}


def experiment_result(store, payload, as_of=None):
    payload = validate_experiment(payload)
    as_of = day(as_of or date.today().isoformat())
    rows = store.enriched_runs()
    common = payload["filters"] | {"start": "", "end": "", "scope": "full"}
    before = select_runs(rows, common | {"start": payload["baseline_start"], "end": min(payload["baseline_end"], as_of)}) \
        if as_of >= payload["baseline_start"] else []
    after = select_runs(rows, common | {"start": payload["start_date"], "end": min(payload["end_date"], as_of)}) \
        if as_of >= payload["start_date"] else []
    result = compare_samples(before, after, payload["metric"], payload["min_records"])
    result.update(question=payload["question"], as_of=as_of, observation_ended=as_of >= payload["end_date"],
                  baseline_days=(date.fromisoformat(payload["baseline_end"]) - date.fromisoformat(payload["baseline_start"])).days + 1,
                  observation_days=(date.fromisoformat(payload["end_date"]) - date.fromisoformat(payload["start_date"])).days + 1,
                  filters=common, method=payload["method"])
    if result["baseline_days"] != result["observation_days"]:
        result["warnings"].append("两段日期长度不同，不能直接把跑量合计变化当作频率变化")
    return result


def journal_summary(store, start, end):
    start, end = date_range(start, end)
    entries = [e["payload"] for e in store.list_entities("journal") if start <= e["payload"]["date"] <= end]
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    return {"start": start, "end": end, "recorded_days": len(entries), "calendar_days": days,
            "coverage_percent": 100 * len(entries) / days,
            "sleep_hours": distribution([e["sleep_hours"] for e in entries if e["sleep_hours"] is not None]),
            "energy": distribution([e["energy"] for e in entries if e["energy"] is not None]),
            "available_minutes": distribution([e["available_minutes"] for e in entries if e["available_minutes"] is not None]),
            "tags": dict(Counter(t for entry in entries for t in entry["tags"])),
            "limit": "数据来自本人自记，未填写不视为0；不构造恢复分数或健康诊断。"}


def journal_alignment(store, start, end, filters=None):
    start, end = date_range(start, end)
    rows = select_runs(store.enriched_runs(), (filters or {}) | {"start": start, "end": end, "scope": "full"})
    journals = {e["payload"]["date"]: e["payload"] for e in store.list_entities("journal")}
    low, high, unmatched = [], [], []
    for row in rows:
        energy = journals.get(row["run_date"], {}).get("energy")
        if energy is not None and energy <= 2:
            low.append(row)
        elif energy is not None and energy >= 4:
            high.append(row)
        else:
            unmatched.append(row["uid"])
    comparison = compare_samples(low, high, "pace", minimum=3)
    comparison.update(left_label="自评精力1–2", right_label="自评精力4–5", unmatched_uids=unmatched,
                      note="当天自评与当天记录按日期关联，多次跑步共享当天自评；中间值和缺失不分组。")
    return comparison


def consistency(rows, start, end, week_start=0):
    start, end = date_range(start, end, 3660)
    full = select_runs(rows, {"start": start, "end": end, "scope": "full"})
    days = sorted({date.fromisoformat(row["run_date"]) for row in full})
    gaps = [(b - a).days - 1 for a, b in zip(days, days[1:])]
    weeks = defaultdict(list)
    cursor, final = date.fromisoformat(start), date.fromisoformat(end)
    while cursor <= final:
        week = cursor - timedelta(days=(cursor.weekday() - week_start) % 7)
        weeks.setdefault(week.isoformat(), [])
        cursor += timedelta(days=1)
    for row in full:
        stamp = date.fromisoformat(row["run_date"])
        week = stamp - timedelta(days=(stamp.weekday() - week_start) % 7)
        weeks[week.isoformat()].append(row)
    buckets = [{"week": stamp, "days_recorded": len({r["run_date"] for r in items}),
                "distance_km": sum(r["metrics"]["distance_km"] for r in items), "runs": len(items)}
               for stamp, items in sorted(weeks.items())]
    return {"recorded_days": len(days), "weeks": buckets,
            "weeks_with_records": sum(bool(row["runs"]) for row in buckets),
            "inter_record_gaps": distribution(gaps),
            "largest_observed_gap": max(gaps) if gaps else None,
            "limit": "只统计已录入记录的间隔，不把空白日判断成休息或漏跑，不鼓励追求连续天数。"}


def personal_milestones(rows, as_of):
    as_of = day(as_of)
    rows = select_runs(rows, {"end": as_of, "scope": "full"})
    if not rows:
        return {"count": 0, "items": [], "limit": "尚无全程记录"}
    items = []
    for key, label, func in (("distance", "已记录最长单次距离", lambda r: r["metrics"]["distance_km"]),
                             ("duration", "已记录最长单次用时（分钟）", lambda r: r["metrics"]["duration_s"] / 60)):
        best = max(rows, key=func)
        items.append({"metric": key, "label": label, "value": func(best), "uid": best["uid"], "date": best["run_date"]})
    by_distance = defaultdict(list)
    for row in rows:
        distance = row["metrics"]["distance_km"]
        for target in (1, 2.5, 3, 5, 10, 21.1, 42.2):
            if abs(distance - target) <= target * 0.01:
                by_distance[target].append(row)
                break
    for distance, members in sorted(by_distance.items()):
        best = min(members, key=lambda r: metric_value(r, "pace"))
        items.append({"metric": "pace", "label": f"约{distance}km记录中的最快均配速", "distance_bucket": distance,
                      "value": format_pace(metric_value(best, "pace")), "uid": best["uid"], "date": best["run_date"],
                      "candidate_count": len(members)})
    return {"count": len(rows), "items": items,
            "limit": "仅是已保存记录中的极值，距离分组允许±1%；路线与条件未控制，不等同认证个人最好成绩。"}


def annual_summary(store, year):
    if type(year) is not int or not 1900 <= year <= 2100:
        raise ValueError("年份应为1900到2100的整数")
    start, end = f"{year}-01-01", f"{year}-12-31"
    rows = select_runs(store.enriched_runs(), {"start": start, "end": end, "scope": "all"})
    purposes = defaultdict(list)
    routes = defaultdict(list)
    for row in rows:
        purposes[row["purpose"]].append(row)
        routes[row["route"] or "未填写"].append(row)
    return {"year": year, "summary": overview(rows), "months": period_series(rows, start, end, "month"),
            "purposes": [{"purpose": label, **overview(items)} for label, items in sorted(purposes.items())],
            "routes": [{"route": label, **overview(items)} for label, items in sorted(routes.items())],
            "consistency": consistency(rows, start, end, store.profile()["week_start"]),
            "milestones": personal_milestones(rows, end), "journal": journal_summary(store, start, end),
            "quality_issues": len(quality_queue(rows)), "run_uids": [r["uid"] for r in rows]}


def review_snapshot(store, start, end):
    start, end = date_range(start, end, 30)
    rows = select_runs(store.enriched_runs(), {"start": start, "end": end, "scope": "all"})
    all_rows = store.enriched_runs()
    sessions = sessions_between(store, start, end)
    execution = [execution_row(entity, all_rows, end) for entity in sessions]
    observations = [o for o in store.list_observations() if start <= o["due_date"] <= end]
    quality = quality_queue(rows)
    return {"start_date": start, "end_date": end, "summary": overview(rows),
            "runs": [{k: row[k] for k in ("uid", "run_date", "purpose", "route", "effort", "metrics")} for row in rows],
            "execution": execution, "observations": observations, "journal": journal_summary(store, start, end),
            "quality": quality, "limit": "快照只代表生成时已保存的数据；随后修改日志不会重写已定稿复盘。"}


def save_weekly_review(store, start, end, reflections, *, finalize=False, existing=None):
    payload = {"start_date": start, "end_date": end, **reflections,
               "snapshot": review_snapshot(store, start, end), "status": "final" if finalize else "draft"}
    if finalize and not payload.get("next_focus", "").strip():
        raise ValueError("定稿前请写下下期要观察或补记的一件事")
    if existing and existing["payload"]["status"] == "final":
        raise ValueError("定稿快照不能覆盖，请创建新的复盘")
    return store.save_entity("weekly_review", payload, existing["id"] if existing else None,
                            existing["revision"] if existing else None)


def review_markdown(payload):
    snap = payload["snapshot"]
    stats = snap.get("summary", {})
    lines = [f"# 跑后阶段复盘：{payload['start_date']} 至 {payload['end_date']}", "",
             f"状态：{'已定稿' if payload['status'] == 'final' else '草稿'}；来源：本机记录与本人填写。", "",
             f"全程记录 {stats.get('full_run_count', 0)} 次，{stats.get('distance_km', 0):.2f} km，"
             f"{stats.get('duration_minutes', 0):.1f} 分钟；均配速 {stats.get('weighted_pace') or '未知'} /km。",
             f"部分分段 {stats.get('partial_count', 0)} 条单独保留。", "", "## 计划执行"]
    for item in snap.get("execution", []):
        actual = "未关联全程数据" if item["actual_km"] is None else f"实际{item['actual_km']:.2f}km"
        lines.append(f"- {item['date']} {item['title']}：{item['status']}，{actual}；{item['outcome']}")
    if not snap.get("execution"):
        lines.append("本期没有保存计划安排。")
    for field, label in (("went_well", "本期顺利之处"), ("obstacles", "本期阻碍"), ("next_focus", "下期观察重点")):
        lines.extend(["", "## " + label, payload.get(field) or "未填写"])
    lines.extend(["", "## 数据缺项", f"有{len(snap.get('quality', []))}条记录需要补记或核对。",
                  snap.get("limit", "只描述记录，不推断健康或训练效果。")])
    return "\n".join(lines)


def home_summary(store, as_of):
    as_of = day(as_of)
    window = store.profile()["baseline_days"]
    start = (date.fromisoformat(as_of) - timedelta(days=window - 1)).isoformat()
    rows = store.enriched_runs()
    selected = select_runs(rows, {"start": start, "end": as_of, "scope": "all"})
    return {"as_of": as_of, "window_days": window, "recent": overview(selected), "actions": today_actions(store, as_of),
            "quality_count": len(quality_queue(rows)), "gear_checks": [g for g in gear_usage(store, as_of) if g["check_due"]],
            "open_experiments": sum(e["payload"]["status"] == "active" for e in store.list_entities("experiment")),
            "journal": journal_summary(store, start, as_of),
            "profile": store.profile(), "recent_runs": selected[:5]}
