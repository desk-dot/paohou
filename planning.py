"""User-authored schedules, execution matching and calendar interchange."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import csv
import io

from longterm_models import date_range, day, number, validate_session, text
from training_analytics import FULL_SCOPE, overview


def sessions_between(store, start, end, plan_id=None):
    start, end = date_range(start, end)
    result = []
    for entity in store.list_entities("session"):
        payload = entity["payload"]
        if start <= payload["date"] <= end and (plan_id is None or payload["plan_id"] == plan_id):
            result.append(entity)
    return sorted(result, key=lambda e: (e["payload"]["date"], e["payload"]["title"], e["id"]))


def preview_repeat(store, plan_id, *, title, weekdays, target_km=None, target_minutes=None,
                   purpose="未标注", note=""):
    plan = store.get_entity(plan_id, "plan")
    if plan["archived"] or plan["payload"]["status"] != "active":
        raise ValueError("请在进行中的计划下添加安排")
    if not isinstance(weekdays, list) or not weekdays or any(type(v) is not int or not 0 <= v <= 6 for v in weekdays):
        raise ValueError("至少选择一个星期，范围为0到6")
    existing = store.list_entities("session")
    occupied = {(e["payload"]["date"], e["payload"]["title"], e["payload"]["plan_id"])
                for e in existing}
    start = date.fromisoformat(plan["payload"]["start_date"])
    end = date.fromisoformat(plan["payload"]["end_date"])
    candidates = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() in weekdays:
            payload = validate_session({"title": title, "date": cursor.isoformat(), "plan_id": plan_id,
                "purpose": purpose, "target_km": target_km, "target_minutes": target_minutes, "note": note})
            duplicate = (payload["date"], payload["title"], plan_id) in occupied
            candidates.append({"payload": payload, "duplicate": duplicate})
        cursor += timedelta(days=1)
    return {"plan_id": plan_id, "plan_revision": plan["revision"], "rows": candidates,
            "new_count": sum(not row["duplicate"] for row in candidates),
            "notice": "只重复你填写的安排，不自动增加距离、强度或频率。"}


def commit_repeat(store, preview):
    plan = store.get_entity(preview["plan_id"], "plan")
    if plan["revision"] != preview["plan_revision"] or plan["archived"]:
        raise ValueError("预览之后计划发生变化，请重新预览")
    with store.transaction() as con:
        current = con.execute("SELECT revision,archived,payload FROM longterm_entities WHERE id=?", (plan["id"],)).fetchone()
        import json
        if current["revision"] != preview["plan_revision"] or current["archived"] or json.loads(current["payload"])["status"] != "active":
            raise ValueError("预览之后计划发生变化，请重新预览")
        existing = con.execute("SELECT payload FROM longterm_entities WHERE kind='session' AND archived=0").fetchall()
        occupied = {(p["date"], p["title"], p["plan_id"]) for p in (json.loads(r["payload"]) for r in existing)}
        added = []
        for row in preview["rows"]:
            payload = validate_session(row["payload"])
            if payload["plan_id"] != plan["id"]:
                raise ValueError("预览的计划编号不一致")
            key = (payload["date"], payload["title"], payload["plan_id"])
            if key in occupied:
                continue
            added.append(store._save_entity(con, "session", payload)[0])
            occupied.add(key)
        return added


def move_session(store, ident, new_date, revision, reason=""):
    entity = store.get_entity(ident, "session")
    if entity["payload"]["status"] != "planned":
        raise ValueError("只允许移动尚未执行的安排")
    payload = entity["payload"] | {"date": day(new_date), "outcome": text(reason, "改期说明", 4000, True)}
    return store.save_entity("session", payload, ident, revision)


def move_pending(store, plan_id, start, end, days, revisions):
    number(days, "移动天数", -365, 365, integer=True)
    chosen = [e for e in sessions_between(store, start, end, plan_id) if e["payload"]["status"] == "planned"]
    if not chosen:
        raise ValueError("所选区间没有待执行安排")
    items = []
    for entity in chosen:
        if revisions.get(entity["id"]) != entity["revision"]:
            raise ValueError("安排已修改，请重新预览批量改期")
        shifted = date.fromisoformat(entity["payload"]["date"]) + timedelta(days=days)
        items.append({"kind": "session", "payload": entity["payload"] | {"date": shifted.isoformat()},
                      "ident": entity["id"], "revision": entity["revision"]})
    return store.save_entities(items)


def preview_move_pending(store, plan_id, start, end, days):
    days = number(days, "移动天数", -365, 365, integer=True)
    if days == 0:
        raise ValueError("移动天数不能为0")
    plan = store.get_entity(plan_id, "plan")
    if plan["archived"] or plan["payload"]["status"] == "completed":
        raise ValueError("已归档或结束的计划不能批量改期")
    selected = [e for e in sessions_between(store, start, end, plan_id) if e["payload"]["status"] == "planned"]
    if not selected:
        raise ValueError("所选区间没有待执行安排")
    rows = []
    for entity in selected:
        destination = (date.fromisoformat(entity["payload"]["date"]) + timedelta(days=days)).isoformat()
        if not plan["payload"]["start_date"] <= destination <= plan["payload"]["end_date"]:
            raise ValueError("移动后有安排超出计划周期，请先扩展计划或缩小所选日期")
        rows.append({"id": entity["id"], "revision": entity["revision"], "title": entity["payload"]["title"],
                     "from": entity["payload"]["date"], "to": destination})
    return {"plan_id": plan_id, "plan_revision": plan["revision"], "start": start, "end": end,
            "days": days, "rows": rows, "notice": "仅移动待执行安排；已完成、跳过和取消的安排保持原日期。"}


def commit_move_pending(store, preview):
    plan = store.get_entity(preview["plan_id"], "plan")
    if plan["revision"] != preview["plan_revision"] or plan["archived"]:
        raise ValueError("计划已变更，请重新预览改期")
    return move_pending(store, plan["id"], preview["start"], preview["end"], preview["days"],
                        {row["id"]: row["revision"] for row in preview["rows"]})


def candidate_runs(store, session, window=3):
    number(window, "匹配日期窗口", 0, 14, integer=True)
    payload = session["payload"]
    target = date.fromisoformat(payload["date"])
    used = {ref for e in store.list_entities("session") if e["id"] != session["id"]
            for ref in e["payload"]["run_uids"]}
    result = []
    for row in store.enriched_runs():
        offset = (date.fromisoformat(row["run_date"]) - target).days
        if abs(offset) > window or row["uid"] in used:
            continue
        reasons = []
        if offset:
            reasons.append(f"与安排日期相差{offset}天")
        if payload["purpose"] != "未标注" and row["purpose"] != payload["purpose"]:
            reasons.append("训练目的不同或未填写")
        if row["metrics"]["scope"] != FULL_SCOPE:
            reasons.append("部分分段不能计入计划全程距离")
        gap = None
        if payload["target_km"] is not None:
            gap = row["metrics"]["distance_km"] - payload["target_km"]
        result.append({"uid": row["uid"], "run_id": row["id"], "date": row["run_date"],
                       "distance_km": row["metrics"]["distance_km"], "pace": row["metrics"]["average_pace"],
                       "day_offset": offset, "distance_delta": gap, "notes": reasons})
    return sorted(result, key=lambda r: (abs(r["day_offset"]), abs(r["distance_delta"] or 0), r["run_id"]))


def complete_session(store, ident, run_uids, outcome, revision):
    entity = store.get_entity(ident, "session")
    if entity["payload"]["status"] == "cancelled":
        raise ValueError("取消的安排请先恢复为待执行")
    payload = entity["payload"] | {"status": "done", "run_uids": run_uids, "outcome": outcome}
    return store.save_entity("session", payload, ident, revision)


def execution_row(entity, runs, as_of):
    payload = entity["payload"]
    by_uid = {r["uid"]: r for r in runs}
    selected = [by_uid[ref] for ref in payload["run_uids"] if ref in by_uid and by_uid[ref]["run_date"] <= as_of]
    missing = [ref for ref in payload["run_uids"] if ref not in by_uid]
    total = overview(selected)
    has_actual = bool(total["full_run_count"])
    return {"id": entity["id"], "date": payload["date"], "title": payload["title"], "status": payload["status"],
            "target_km": payload["target_km"], "target_minutes": payload["target_minutes"],
            "actual_km": total["distance_km"] if has_actual else None,
            "actual_minutes": total["duration_minutes"] if has_actual else None,
            "distance_delta": total["distance_km"] - payload["target_km"] if has_actual and payload["target_km"] is not None else None,
            "run_count": len(selected), "partial_count": total["partial_count"], "missing_run_uids": missing,
            "overdue": payload["status"] == "planned" and payload["date"] < as_of,
            "outcome": payload["outcome"]}


def plan_progress(store, plan_id, as_of):
    as_of = day(as_of)
    plan = store.get_entity(plan_id, "plan")
    payload = plan["payload"]
    entities = sessions_between(store, payload["start_date"], payload["end_date"], plan_id)
    runs = store.enriched_runs()
    rows = [execution_row(e, runs, as_of) for e in entities]
    due = [r for r in rows if r["date"] <= as_of and r["status"] != "cancelled"]
    counts = Counter(r["status"] for r in due)
    linked = {ref for e in entities for ref in e["payload"]["run_uids"]}
    actual = overview([r for r in runs if r["uid"] in linked and r["run_date"] <= as_of])
    return {"plan": payload, "sessions": rows, "due_count": len(due), "done_count": counts["done"],
            "completion_percent": 100 * counts["done"] / len(due) if due else None,
            "skipped_count": counts["skipped"], "overdue_count": sum(r["overdue"] for r in due),
            "future_count": sum(r["date"] > as_of for r in rows), "actual": actual,
            "planned_due_km": sum(r["target_km"] or 0 for r in due),
            "planned_unknown_distance": sum(r["target_km"] is None for r in due),
            "limit": "完成状态由本人确认；未关联日志的完成不产生虚构跑量。逾期不表示应该补跑。"}


def agenda(store, start, end):
    start, end = date_range(start, end, 90)
    sessions = sessions_between(store, start, end)
    runs = [r for r in store.enriched_runs() if start <= r["run_date"] <= end]
    journals = {e["payload"]["date"]: e["payload"] for e in store.list_entities("journal")}
    rows = []
    cursor, last = date.fromisoformat(start), date.fromisoformat(end)
    while cursor <= last:
        stamp = cursor.isoformat()
        planned = [e for e in sessions if e["payload"]["date"] == stamp]
        actual = [r for r in runs if r["run_date"] == stamp]
        rows.append({"date": stamp, "weekday": cursor.weekday(),
                     "sessions": [e["id"] for e in planned],
                     "titles": [e["payload"]["title"] for e in planned],
                     "statuses": [e["payload"]["status"] for e in planned],
                     "run_uids": [r["uid"] for r in actual], "distance_km": overview(actual)["distance_km"],
                     "journal": journals.get(stamp)})
        cursor += timedelta(days=1)
    return rows


def today_actions(store, as_of):
    as_of = day(as_of)
    actions = []
    for entity in store.list_entities("session"):
        payload = entity["payload"]
        if payload["status"] == "planned" and payload["date"] <= as_of:
            actions.append({"type": "session", "id": entity["id"], "date": payload["date"],
                            "title": payload["title"], "action": "核对执行、改期或记录跳过原因"})
    for observation in store.list_observations():
        if observation["status"] == "open" and observation["due_date"] <= as_of:
            actions.append({"type": "observation", "id": observation["id"], "date": observation["due_date"],
                            "title": observation["task"], "action": "补写观察结果"})
    waiting = [c for c in store.list_cases() if c["status"] in ("waiting", "running")]
    actions.extend({"type": "investigation", "id": c["id"], "date": as_of,
                    "title": c["title"], "action": "回答追问或继续调查"} for c in waiting)
    inbox = [e for e in store.list_entities("inbox") if e["payload"]["status"] == "pending"]
    if inbox:
        actions.append({"type": "inbox", "id": "", "date": as_of,
                        "title": f"{len(inbox)}条待核对导入", "action": "核对后确认入库"})
    return sorted(actions, key=lambda a: (a["date"], a["type"], a["id"]))


def _ical_text(value):
    return str(value).replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def _fold_line(value):
    pieces, line = [], ""
    for character in value:
        if len((line + character).encode("utf-8")) > 75:
            pieces.append(line)
            line = " "
        line += character
    pieces.append(line)
    return "\r\n".join(pieces)


def export_calendar(entities, stamp=None):
    # RFC 5545: all-day DTEND is exclusive; fold at octets without splitting UTF-8.
    stamp = stamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Paohou//Personal schedule//ZH", "CALSCALE:GREGORIAN"]
    for entity in entities:
        payload = validate_session(entity["payload"])
        start = date.fromisoformat(payload["date"])
        details = [payload["note"], f"目的：{payload['purpose']}", f"状态：{payload['status']}"]
        if payload["target_km"] is not None:
            details.append(f"自定距离：{payload['target_km']} km")
        if payload["target_minutes"] is not None:
            details.append(f"自定时间：{payload['target_minutes']}分钟")
        lines.extend(["BEGIN:VEVENT", f"UID:{entity['id']}@paohou.local", f"DTSTAMP:{stamp}",
                      f"SEQUENCE:{entity['revision']}", f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
                      f"DTEND;VALUE=DATE:{start + timedelta(days=1):%Y%m%d}",
                      "SUMMARY:" + _ical_text(payload["title"]),
                      "DESCRIPTION:" + _ical_text("\n".join(details)),
                      "STATUS:" + ("CANCELLED" if payload["status"] == "cancelled" else "CONFIRMED"),
                      "TRANSP:TRANSPARENT", "END:VEVENT"])
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold_line(line) for line in lines) + "\r\n").encode("utf-8")


def export_plan_csv(entities):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["date", "title", "purpose", "target_km", "target_minutes", "status", "note", "outcome"])
    for entity in entities:
        payload = entity["payload"]
        cells = [payload[k] for k in ("date", "title", "purpose", "target_km", "target_minutes", "status", "note", "outcome")]
        writer.writerow(["'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v for v in cells])
    return ("\ufeff" + output.getvalue()).encode("utf-8")
