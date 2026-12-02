"""Persistent review-first import queue; invalid drafts never enter the running log."""
import csv
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path
import uuid

from data_import import decode_csv, duration_seconds
from history_store import _prepare
from longterm_store import META_COLUMNS
from run_organizer import canonical_record
from upload_limits import check_size, RECORD_MIB, CSV_MIB

FIELDS = ("run_date", "distance", "duration", "purpose", "effort", "route", "weather",
          "cadence", "step_length", "elevation_gain")
ALIASES = {"run_date": "run_date", "日期": "run_date", "distance_km": "distance", "距离": "distance",
           "距离(km)": "distance", "duration": "duration", "用时": "duration", "purpose": "purpose",
           "训练目的": "purpose", "effort": "effort", "体感": "effort", "route": "route", "路线": "route",
           "weather": "weather", "天气": "weather", "cadence_spm": "cadence", "步频": "cadence",
           "step_length_m": "step_length", "步幅": "step_length", "elevation_gain_m": "elevation_gain",
           "爬升": "elevation_gain"}


def inspect_csv(data):
    source, encoding = decode_csv(data)
    reader = csv.reader(io.StringIO(source, newline=""))
    headers = next(reader, None)
    if not headers or len(headers) > 50 or len(set(headers)) != len(headers):
        raise ValueError("CSV表头为空、重复或超过50列")
    headers = [header.strip() for header in headers]
    if any(not header for header in headers) or len(set(headers)) != len(headers):
        raise ValueError("CSV表头不能空白或重名")
    sample = []
    for index, row in enumerate(reader):
        if index >= 5:
            break
        sample.append(dict(zip(headers, row)))
    mapping = {}
    for header in headers:
        target = ALIASES.get(header)
        if target and target not in mapping:
            mapping[target] = header
    return {"headers": headers, "sample": sample, "mapping": mapping, "encoding": encoding}


def parse_date(value, format_name):
    formats = {"ISO": "%Y-%m-%d", "slash": "%Y/%m/%d", "day_first": "%d/%m/%Y"}
    if format_name not in formats:
        raise ValueError("日期格式选项无效")
    return datetime.strptime(value.strip(), formats[format_name]).date().isoformat()


def parse_mapped_csv(data, mapping=None, *, distance_unit="km", duration_unit="seconds", step_unit="m", date_format="ISO"):
    inspected = inspect_csv(data)
    mapping = mapping or inspected["mapping"]
    if not isinstance(mapping, dict) or not set(mapping) <= set(FIELDS):
        raise ValueError("CSV映射包含不支持的字段")
    active = {key: value for key, value in mapping.items() if value}
    if not {"run_date", "distance", "duration"} <= active.keys():
        raise ValueError("请映射日期、距离和用时")
    if not set(active.values()) <= set(inspected["headers"]) or len(set(active.values())) != len(active):
        raise ValueError("映射列不存在或被重复使用")
    if distance_unit not in ("km", "m") or duration_unit not in ("seconds", "minutes", "clock") or step_unit not in ("m", "cm"):
        raise ValueError("单位选项不支持")
    source, _ = decode_csv(data)
    reader = csv.DictReader(io.StringIO(source, newline=""))
    # Normalize header whitespace consistently with the mapping preview.
    _ = reader.fieldnames
    reader.fieldnames = inspected["headers"]
    rows = []
    for index, source_row in enumerate(reader, 2):
        if index > 1001:
            raise ValueError("一批最多1000条记录")
        if None in source_row or any(v is None for v in source_row.values()):
            raise ValueError(f"第{index}行列数与表头不一致，请先修复文件")
        values = {target: source_row[column].strip() for target, column in active.items()}
        raw = {"splits": [], "uncertainties": []}
        metadata = {"run_date": values.get("run_date", ""), "purpose": values.get("purpose") or "未标注",
                    "route": values.get("route", ""), "weather": values.get("weather", ""), "effort": None}
        errors = []
        conversions = {
            "total_distance_km": lambda: float(values["distance"]) / (1000 if distance_unit == "m" else 1),
            "total_duration_s": lambda: duration_seconds(values["duration"]) if duration_unit == "clock"
                else float(values["duration"]) * (60 if duration_unit == "minutes" else 1),
        }
        optional = (("cadence", "cadence_spm", 1), ("step_length", "step_length_m", 100 if step_unit == "cm" else 1),
                    ("elevation_gain", "elevation_gain_m", 1))
        for field, convert in conversions.items():
            try:
                raw[field] = convert()
                if not math.isfinite(raw[field]):
                    raise ValueError("不是有限数字")
            except (ValueError, OverflowError):
                raw[field] = None
                errors.append(f"{field}无法转换，请人工补填")
        for source_field, target, divisor in optional:
            if values.get(source_field):
                try:
                    raw[target] = float(values[source_field]) / divisor
                    if not math.isfinite(raw[target]):
                        raise ValueError("不是有限数字")
                except (ValueError, OverflowError):
                    raw[target] = None
                    errors.append(f"{source_field}无法转换")
        try:
            metadata["run_date"] = parse_date(metadata["run_date"], date_format)
        except ValueError:
            errors.append("日期与所选格式不符")
        if values.get("effort"):
            try:
                metadata["effort"] = int(values["effort"])
            except ValueError:
                errors.append("主观用力不是整数")
        raw["uncertainties"] = errors.copy()
        rows.append({"line": index, "record": raw, "metadata": metadata, "issues": errors})
    if not rows:
        raise ValueError("CSV没有数据行")
    return rows


def parse_json_records(data, default_date=""):
    check_size(data, CSV_MIB, "批量JSON")
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("文件不是有效UTF-8 JSON") from None
    if isinstance(payload, dict) and payload.get("format") == "paohou-history-v1":
        items = payload.get("runs")
    elif isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and ("record" in payload or "total_distance_km" in payload or "splits" in payload):
        items = [payload]
    else:
        raise ValueError("请选择单次记录、记录列表或跑后历史备份；完整工作台备份请到恢复页")
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ValueError("JSON应包含1到1000条跑步")
    result = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第{index}条不是对象")
        raw = item.get("record", item)
        check_size(json.dumps(raw, ensure_ascii=False).encode("utf-8"), RECORD_MIB, "单条记录")
        metadata = {"run_date": item.get("run_date", default_date), "purpose": item.get("purpose", "未标注"),
                    "route": item.get("route", ""), "weather": item.get("weather", ""), "effort": item.get("effort")}
        result.append({"line": index, "record": raw, "metadata": metadata, "issues": []})
    return result


def inspect_draft(row, existing_keys=None):
    try:
        prepared = _prepare(row["record"], **row["metadata"])
        key = row["metadata"]["run_date"] + "\0" + canonical_record(row["record"])
        return {"valid": True, "error": "", "pace": prepared["metrics"]["average_pace"],
                "scope": prepared["metrics"]["scope"], "duplicate_uid": (existing_keys or {}).get(key), "key": key}
    except (ValueError, TypeError, KeyError) as exc:
        return {"valid": False, "error": str(exc), "pace": None, "duplicate_uid": None, "key": None}


def preview_import(store, rows):
    existing = {row["run_date"] + "\0" + canonical_record(row["record"]): row["uid"] for row in store.enriched_runs()}
    seen = set()
    result = []
    for row in rows:
        inspected = inspect_draft(row, existing)
        repeated = inspected["key"] is not None and inspected["key"] in seen
        if inspected["key"]:
            seen.add(inspected["key"])
        result.append(row | {"inspection": inspected, "duplicate_in_batch": repeated})
    return {"rows": result, "count": len(result), "invalid": sum(not r["inspection"]["valid"] for r in result),
            "existing": sum(bool(r["inspection"]["duplicate_uid"]) for r in result),
            "repeated": sum(r["duplicate_in_batch"] for r in result)}


def stage_import(store, rows, source_name, source_data=b""):
    if not 1 <= len(rows) <= 1000:
        raise ValueError("暂存需要1到1000条记录")
    batch = uuid.uuid4().hex
    name = Path(source_name).name[:140] or "手动导入"
    fingerprint = hashlib.sha256(source_data).hexdigest()[:12] if source_data else "manual"
    items = []
    for row in rows:
        source = f"{name} · 第{row.get('line', '?')}行 · {fingerprint}"
        payload = {"batch_id": batch, "source": source, "record": row["record"], "metadata": row["metadata"],
                   "note": "；".join(row.get("issues", []))}
        items.append({"kind": "inbox", "payload": payload})
    saved = store.save_entities(items)
    return {"batch_id": batch, "draft_ids": [item[0] for item in saved], "staged": len(saved)}


def pending_batches(store):
    batches = {}
    for entity in store.list_entities("inbox"):
        payload = entity["payload"]
        batch = batches.setdefault(payload["batch_id"], {"batch_id": payload["batch_id"], "pending": 0,
            "committed": 0, "dismissed": 0, "sources": [], "created_at": entity["created_at"]})
        batch[payload["status"]] += 1
        if len(batch["sources"]) < 3:
            batch["sources"].append(payload["source"])
    return sorted(batches.values(), key=lambda b: b["created_at"], reverse=True)


def pending_preview(store, batch_id=None):
    entities = [e for e in store.list_entities("inbox") if e["payload"]["status"] == "pending"
                and (batch_id is None or e["payload"]["batch_id"] == batch_id)]
    rows = [{"record": e["payload"]["record"], "metadata": e["payload"]["metadata"],
             "line": index, "entity_id": e["id"], "revision": e["revision"], "source": e["payload"]["source"]}
            for index, e in enumerate(entities, 1)]
    return preview_import(store, rows)


def commit_inbox(store, selected, *, confirmed=False):
    if confirmed is not True:
        raise ValueError("请本人核对并明确确认后入库")
    if not isinstance(selected, dict) or not 1 <= len(selected) <= 1000:
        raise ValueError("请选择1到1000条待核对记录")
    with store.transaction() as con:
        drafts = []
        for ident, revision in selected.items():
            row = con.execute("SELECT * FROM longterm_entities WHERE id=? AND kind='inbox' AND archived=0", (ident,)).fetchone()
            if row is None or row["revision"] != revision:
                raise ValueError("待核对记录已修改，请重新预览；本批次未写入")
            payload = json.loads(row["payload"])
            if payload["status"] != "pending":
                raise ValueError("仅待核对状态可入库")
            _prepare(payload["record"], **payload["metadata"])
            drafts.append((ident, revision, payload))
        keys = {}
        for row in con.execute("SELECT uid,snapshot FROM run_registry WHERE deleted=0"):
            snapshot = json.loads(row["snapshot"])
            keys[snapshot["run_date"] + "\0" + canonical_record(snapshot["record"])] = row["uid"]
        added, reused = 0, 0
        refs = []
        for ident, revision, payload in drafts:
            key = payload["metadata"]["run_date"] + "\0" + canonical_record(payload["record"])
            if key in keys:
                ref = keys[key]
                reused += 1
            else:
                run_id = store._insert_run(con, payload["record"], payload["metadata"])
                ref = con.execute("SELECT uid FROM run_registry WHERE run_id=?", (run_id,)).fetchone()["uid"]
                keys[key] = ref
                added += 1
            payload.update(status="committed", run_uid=ref)
            store._save_entity(con, "inbox", payload, ident, revision)
            refs.append(ref)
        return {"added": added, "reused": reused, "run_uids": refs}


def dismiss_inbox(store, selected, reason):
    if not reason.strip():
        raise ValueError("请填写忽略原因，便于以后追溯")
    items = []
    for ident, revision in selected.items():
        entity = store.get_entity(ident, "inbox")
        if entity["payload"]["status"] != "pending":
            raise ValueError("仅待核对记录可忽略")
        payload = entity["payload"] | {"status": "dismissed", "note": reason}
        items.append({"kind": "inbox", "payload": payload, "ident": ident, "revision": revision})
    return store.save_entities(items)


def export_inbox(store, batch_id):
    rows = [e for e in store.list_entities("inbox", True) if e["payload"]["batch_id"] == batch_id]
    return json.dumps({"format": "paohou-import-audit-v1", "batch_id": batch_id,
                       "entries": rows}, ensure_ascii=False, indent=2).encode("utf-8")
