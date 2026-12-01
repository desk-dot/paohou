"""Preview-first CSV import with per-row diagnostics and atomic commit."""
import csv
import io
import json

from history_store import _prepare
from upload_limits import CSV_MIB, check_size

COLUMNS = ["run_date", "distance_km", "duration", "purpose", "effort", "route", "weather",
           "cadence_spm", "step_length_m", "elevation_gain_m"]
ALIASES = {"日期": "run_date", "距离(km)": "distance_km", "距离": "distance_km", "用时": "duration",
           "训练目的": "purpose", "体感": "effort", "路线": "route", "天气": "weather",
           "步频": "cadence_spm", "步幅": "step_length_m", "爬升": "elevation_gain_m"}


def duration_seconds(text):
    text = text.strip()
    if ":" not in text:
        return float(text)
    parts = text.split(":")
    if len(parts) not in (2, 3) or any(not p.isdigit() for p in parts):
        raise ValueError("用时应为秒数、分:秒或时:分:秒")
    values = [int(p) for p in parts]
    if any(v >= 60 for v in values[1:]):
        raise ValueError("用时的秒或小时后的分钟必须小于60")
    total = 0
    for value in values:
        total = total * 60 + value
    return total


def decode_csv(data):
    check_size(data, CSV_MIB, "CSV")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            pass
    raise ValueError("无法解码CSV，请另存为UTF-8")


def preview_csv(data):
    text, encoding = decode_csv(data)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise ValueError("CSV缺少表头")
    names = [ALIASES.get(n.strip(), n.strip()) for n in reader.fieldnames]
    if len(names) != len(set(names)):
        raise ValueError("CSV存在重复列名")
    if not {"run_date", "distance_km", "duration"} <= set(names):
        raise ValueError("CSV须含 run_date、distance_km、duration 三列（或对应中文列名）")
    unknown = sorted(set(names) - set(COLUMNS))
    if unknown:
        raise ValueError("无法识别CSV列：" + "、".join(unknown))
    rows, errors, seen = [], [], set()
    for index, source in enumerate(reader, 2):
        if index > 1001:
            raise ValueError("一次最多导入1000条记录")
        try:
            if None in source or any(v is None for v in source.values()):
                raise ValueError("列数与表头不一致")
            row = dict(zip(names, (source[k].strip() for k in reader.fieldnames)))
            raw = {"total_distance_km": float(row["distance_km"]),
                   "total_duration_s": duration_seconds(row["duration"]), "splits": [], "uncertainties": []}
            for key in ("cadence_spm", "step_length_m", "elevation_gain_m"):
                if row.get(key):
                    raw[key] = float(row[key])
            effort = int(row["effort"]) if row.get("effort") else None
            item = {"record": raw, "run_date": row["run_date"], "purpose": row.get("purpose") or "未标注",
                    "effort": effort, "route": row.get("route", ""), "weather": row.get("weather", "")}
            prepared = _prepare(raw, **{k: v for k, v in item.items() if k != "record"})
            duplicate = prepared["fingerprint"] in seen
            seen.add(prepared["fingerprint"])
            rows.append({"line": index, "item": item, "pace": prepared["metrics"]["average_pace"],
                         "duplicate_in_file": duplicate})
        except (ValueError, TypeError, OverflowError) as exc:
            errors.append({"line": index, "error": str(exc)})
    return {"rows": rows, "errors": errors, "encoding": encoding,
            "duplicates": sum(r["duplicate_in_file"] for r in rows), "total": len(rows) + len(errors)}


def commit_csv(store, data):
    preview = preview_csv(data)
    if preview["errors"] or not preview["rows"]:
        raise ValueError("CSV含错误或没有记录，请修正后重新导入；没有写入任何记录")
    payload = {"format": "paohou-history-v1", "runs": [r["item"] for r in preview["rows"]]}
    return store.import_json(json.dumps(payload, ensure_ascii=False))


def csv_template():
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    writer.writerow(["2026-11-01", "5", "30:00", "轻松跑", "3", "操场", "晴", "170", "", "0"])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def export_csv(history):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    for row in history:
        raw = row["record"]
        # CSV schema is for whole runs only. Partial data stays available in JSON backups.
        if raw.get("total_distance_km") is None or raw.get("total_duration_s") is None:
            continue
        values = [row["run_date"], raw["total_distance_km"], raw["total_duration_s"], row["purpose"],
                  row["effort"], row["route"], row["weather"], raw.get("cadence_spm"),
                  raw.get("step_length_m"), raw.get("elevation_gain_m")]
        # Prevent spreadsheet formula execution in text cells.
        safe = ["'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v for v in values]
        writer.writerow(safe)
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")
