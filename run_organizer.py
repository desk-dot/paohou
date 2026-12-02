"""Search, annotate, audit and consolidate user-confirmed running records."""
from collections import Counter, defaultdict
import hashlib
import json

from analysis_tools import validate_record
from history_store import _prepare
from longterm_models import validate_filter, unique_strings, day
from longterm_store import META_COLUMNS
from training_analytics import FULL_SCOPE, overview
from workspace_store import encode, now


def select_runs(rows, filters):
    filters = validate_filter(filters)
    result = []
    for row in rows:
        annotation = row.get("annotation", {})
        full = row["metrics"]["scope"] == FULL_SCOPE
        if filters["scope"] == "full" and not full or filters["scope"] == "partial" and full:
            continue
        if filters["start"] and row["run_date"] < filters["start"] or filters["end"] and row["run_date"] > filters["end"]:
            continue
        distance = row["metrics"]["distance_km"]
        if filters["min_km"] is not None and distance < filters["min_km"]:
            continue
        if filters["max_km"] is not None and distance > filters["max_km"]:
            continue
        if filters["purpose"] and row["purpose"] != filters["purpose"]:
            continue
        if filters["route"] and filters["route"].casefold() not in row["route"].casefold():
            continue
        if filters["surface"] and annotation.get("surface", "未知") != filters["surface"]:
            continue
        if filters["favorite_only"] and not annotation.get("favorite"):
            continue
        desired, actual = set(filters["tags"]), set(annotation.get("tags", []))
        if desired and (not desired <= actual if filters["tag_mode"] == "all" else not desired & actual):
            continue
        result.append(row)
    return sorted(result, key=lambda r: (r["run_date"], r["id"]), reverse=True)


def search_summary(rows, filters):
    selected = select_runs(rows, filters)
    return {"filters": validate_filter(filters), "matched_uids": [r["uid"] for r in selected],
            "summary": overview(selected), "tags": dict(Counter(t for r in selected for t in r.get("annotation", {}).get("tags", [])))}


def canonical_record(raw):
    normalized = validate_record(raw)
    normalized.pop("uncertainties", None)
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def duplicate_groups(rows):
    exact = defaultdict(list)
    for row in rows:
        key = row["run_date"] + "\0" + canonical_record(row["record"])
        exact[key].append(row)
    return [{"uids": [r["uid"] for r in group], "date": group[0]["run_date"],
             "distance_km": group[0]["metrics"]["distance_km"],
             "metadata": [{"uid": r["uid"], **{k: r[k] for k in META_COLUMNS}} for r in group],
             "warning": "同日期与校验后数值一致仍可能是两次跑步，请本人核对再合并。"}
            for group in exact.values() if len(group) > 1]


def near_duplicates(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["run_date"]].append(row)
    result = []
    for stamp, candidates in groups.items():
        for index, left in enumerate(candidates):
            for right in candidates[index + 1:]:
                a, b = left["metrics"], right["metrics"]
                if a["scope"] != b["scope"] or canonical_record(left["record"]) == canonical_record(right["record"]):
                    continue
                if abs(a["distance_km"] - b["distance_km"]) <= min(a["distance_km"], b["distance_km"]) * 0.01 \
                        and abs(a["duration_s"] - b["duration_s"]) <= 5:
                    result.append({"date": stamp, "left": left["uid"], "right": right["uid"],
                                   "distance_difference": a["distance_km"] - b["distance_km"],
                                   "duration_difference": a["duration_s"] - b["duration_s"],
                                   "action": "仅标为相似，不自动合并"})
    return result[:200]


def quality_queue(rows):
    result = []
    for row in rows:
        issues = []
        if row["purpose"] == "未标注":
            issues.append("未标注训练目的")
        for field, label in (("route", "路线"), ("weather", "天气"), ("effort", "主观用力")):
            if row[field] in (None, ""):
                issues.append("缺少" + label)
        if row["metrics"]["scope"] != FULL_SCOPE:
            issues.append("只有部分分段，不计全程跑量")
        issues.extend(row["metrics"].get("warnings", []))
        if issues:
            result.append({"uid": row["uid"], "date": row["run_date"], "distance_km": row["metrics"]["distance_km"],
                           "issues": list(dict.fromkeys(issues)), "issue_count": len(set(issues))})
    return sorted(result, key=lambda r: (-r["issue_count"], r["date"], r["uid"]))


def preview_bulk_metadata(store, run_uids, changes, only_missing=True):
    if not set(changes) <= {"purpose", "route", "weather", "effort"} or not changes:
        raise ValueError("批量修改只允许训练目的、路线、天气与主观用力")
    if not isinstance(run_uids, list) or not 1 <= len(run_uids) <= 500:
        raise ValueError("请选择1到500条记录")
    mapping = {r["uid"]: r for r in store.enriched_runs()}
    preview = []
    for ref in dict.fromkeys(run_uids):
        if ref not in mapping:
            raise ValueError("所选跑步已不存在")
        row = mapping[ref]
        metadata = {k: row[k] for k in META_COLUMNS}
        for field, value in changes.items():
            missing = metadata[field] in (None, "", "未标注")
            if not only_missing or missing:
                metadata[field] = value
        _prepare(row["record"], **metadata)
        preview.append({"uid": ref, "run_id": row["id"], "revision": row["revision"],
                        "before": {k: row[k] for k in META_COLUMNS}, "after": metadata})
    return preview


def commit_bulk_metadata(store, preview):
    if not isinstance(preview, list) or not 1 <= len(preview) <= 500:
        raise ValueError("批量修改预览为空或过大")
    with store.transaction() as con:
        changed = 0
        for row in preview:
            ref = con.execute("SELECT * FROM run_registry WHERE uid=? AND deleted=0", (row["uid"],)).fetchone()
            if ref is None or ref["revision"] != row["revision"]:
                raise ValueError("记录在预览后发生变化，本批次没有写入")
            snapshot = json.loads(ref["snapshot"])
            if row["after"] == row["before"]:
                continue
            item = _prepare(snapshot["record"], **row["after"])
            store._update_run(con, ref["run_id"], item, row["revision"])
            changed += 1
        return changed


def batch_tags(store, run_uids, tags, mode="add"):
    if mode not in ("add", "remove", "replace"):
        raise ValueError("标签操作只能为添加、删除或替换")
    tags = unique_strings(tags, "标签")
    active = {r["uid"] for r in store.enriched_runs()}
    if not run_uids or not set(run_uids) <= active:
        raise ValueError("请选择存在的跑步")
    annotations = {e["payload"]["run_uid"]: e for e in store.list_entities("annotation")}
    items = []
    for ref in dict.fromkeys(run_uids):
        old = annotations.get(ref)
        payload = old["payload"].copy() if old else {"run_uid": ref}
        current = payload.get("tags", [])
        updated = list(dict.fromkeys(current + tags)) if mode == "add" else [t for t in current if t not in tags]
        payload["tags"] = tags if mode == "replace" else updated
        items.append({"kind": "annotation", "payload": payload, "ident": old["id"] if old else None,
                      "revision": old["revision"] if old else None})
    return store.save_entities(items)


def gear_usage(store, as_of):
    as_of = day(as_of)
    rows = [r for r in store.enriched_runs() if r["run_date"] <= as_of]
    result = []
    for entity in store.list_entities("gear", include_archived=True):
        payload = entity["payload"]
        linked = [r for r in rows if entity["id"] in r.get("annotation", {}).get("gear_ids", [])]
        stats = overview(linked)
        total = payload["initial_km"] + stats["distance_km"]
        since_check = max(0, total - payload["last_checked_km"])
        due = payload["check_every_km"] is not None and since_check >= payload["check_every_km"]
        outside = [r["uid"] for r in linked if payload["purchase_date"] and r["run_date"] < payload["purchase_date"]
                   or payload["retired_date"] and r["run_date"] > payload["retired_date"]]
        result.append({"id": entity["id"], "name": payload["name"], "category": payload["category"],
                       "retired": bool(payload["retired_date"]), "archived": entity["archived"],
                       "initial_km": payload["initial_km"], "recorded_km": stats["distance_km"], "total_km": total,
                       "run_count": len(linked), "partial_count": stats["partial_count"],
                       "last_date": max((r["run_date"] for r in linked), default=None),
                       "since_check_km": since_check, "check_due": due, "outside_dates": outside,
                       "limit": "公里数来自本人关联；检查间隔由本人设置，不是鞋寿命或健康判断。"})
    return result


def mark_gear_checked(store, ident, as_of, note=""):
    entity = store.get_entity(ident, "gear")
    usage = next(item for item in gear_usage(store, as_of) if item["id"] == ident)
    payload = entity["payload"] | {"last_checked_km": usage["total_km"]}
    if note:
        payload["note"] = (payload["note"] + f"\n{as_of}检查：{note}").strip()
    return store.save_entity("gear", payload, ident, entity["revision"])


def merge_duplicate_runs(store, keep_uid, remove_uids, revisions):
    chosen = set(remove_uids)
    if not chosen or keep_uid in chosen or len(chosen) > 100:
        raise ValueError("请保留一条并选择1到100条重复记录")
    mapping = {r["uid"]: r for r in store.enriched_runs()}
    if not {keep_uid, *chosen} <= mapping.keys():
        raise ValueError("待合并记录已不存在")
    keep = mapping[keep_uid]
    for ref in chosen:
        row = mapping[ref]
        if row["run_date"] != keep["run_date"] or canonical_record(row["record"]) != canonical_record(keep["record"]):
            raise ValueError("只能合并同日期且全部校验数值相同的记录；相似记录须逐条核对")
    sessions = store.list_entities("session")
    owners = [s for s in sessions if set(s["payload"]["run_uids"]) & {keep_uid, *chosen}]
    if len(owners) > 1:
        raise ValueError("这些记录属于不同计划安排，请先解除重复关联再合并")
    with store.transaction() as con:
        for ref in {keep_uid, *chosen}:
            row = con.execute("SELECT revision,deleted FROM run_registry WHERE uid=?", (ref,)).fetchone()
            if row is None or row["deleted"] or revisions.get(ref) != row["revision"]:
                raise ValueError("预览之后记录发生改变，未合并")
        for entity in owners:
            payload = entity["payload"].copy()
            payload["run_uids"] = list(dict.fromkeys(keep_uid if ref in chosen else ref for ref in payload["run_uids"]))
            store._save_entity(con, "session", payload, entity["id"], entity["revision"])
        annotations = store.list_entities("annotation")
        selected = [e for e in annotations if e["payload"]["run_uid"] in {keep_uid, *chosen}]
        kept_annotation = next((e for e in selected if e["payload"]["run_uid"] == keep_uid), None)
        if selected:
            combined = (kept_annotation["payload"].copy() if kept_annotation else {"run_uid": keep_uid})
            combined["tags"] = list(dict.fromkeys(t for e in selected for t in e["payload"]["tags"]))
            combined["gear_ids"] = list(dict.fromkeys(g for e in selected for g in e["payload"]["gear_ids"]))
            combined["note"] = "\n".join(dict.fromkeys(e["payload"]["note"] for e in selected if e["payload"]["note"]))
            combined["favorite"] = any(e["payload"]["favorite"] for e in selected)
            store._save_entity(con, "annotation", combined, kept_annotation["id"] if kept_annotation else None,
                               kept_annotation["revision"] if kept_annotation else None)
        for ref in chosen:
            row = mapping[ref]
            con.execute("DELETE FROM runs WHERE id=?", (row["id"],))
            con.execute("UPDATE run_registry SET run_id=NULL,deleted=1,revision=revision+1,updated_at=? WHERE uid=?",
                        (now(), ref))
            snapshot = {k: row[k] for k in META_COLUMNS} | {"record": row["record"]}
            store._change(con, "run", ref, row["revision"] + 1, "merge_into:" + keep_uid, snapshot, None)
        return {"kept": keep_uid, "trashed": sorted(chosen), "note": "被合并记录在回收站保留；旧报告快照未重写。"}


def change_diff(change):
    before, after = change.get("before_json") or {}, change.get("after_json") or {}
    rows = []
    def walk(a, b, prefix):
        for key in sorted(set(a) | set(b)):
            old, new = a.get(key), b.get(key)
            label = f"{prefix}.{key}" if prefix else key
            if isinstance(old, dict) and isinstance(new, dict):
                walk(old, new, label)
            elif old != new:
                rows.append({"field": label, "before": old, "after": new})
    walk(before, after, "")
    return rows
