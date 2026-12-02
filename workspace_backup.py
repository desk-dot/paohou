"""Portable JSON workspace backups, validated in isolation before an atomic merge."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import json
import tempfile
import sqlite3

from workspace_store import WorkspaceStore, encode, now
from upload_limits import MIB, WORKSPACE_MIB, check_size

TABLES = ("runs", "reports", "cases", "goals", "observations")
FORMAT = "paohou-workspace-v1"


def export_workspace(store):
    payload = {"format": FORMAT, "exported_at": now(), "runs": json.loads(store.export_json())["runs"]}
    with closing(store._connect()) as con:
        for name in TABLES[1:]:
            payload[name] = [dict(row) for row in con.execute(f"SELECT * FROM {name}")]
    return encode(payload, limit=WORKSPACE_MIB * MIB).encode("utf-8")


def read_backup(data):
    check_size(data, WORKSPACE_MIB, "工作台备份")
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("备份不是有效UTF-8 JSON") from None
    if not isinstance(payload, dict) or payload.get("format") != FORMAT:
        raise ValueError("工作台备份版本不受支持")
    for table in TABLES:
        if not isinstance(payload.get(table), list) or len(payload[table]) > 10000:
            raise ValueError(f"备份 {table} 格式错误或超过10000条")
    return payload


def preview_backup(data):
    payload = read_backup(data)
    # Full validation is deferred to commit; preview does not mutate the real workspace.
    return {"format": payload["format"], "exported_at": payload.get("exported_at", "未知"),
            "counts": {name: len(payload[name]) for name in TABLES}}


def _identity(row):
    ident = row.get("id")
    if not isinstance(ident, str) or len(ident) != 32 or any(c not in "0123456789abcdef" for c in ident):
        raise ValueError("备份对象编号格式错误")
    return ident


def _timestamp(row, key):
    value = row.get(key)
    if not isinstance(value, str) or len(value) > 100:
        raise ValueError("备份时间格式错误")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("备份时间格式错误") from None
    if stamp.tzinfo is None:
        raise ValueError("备份时间必须保留时区")
    return value


def import_workspace(store, data):
    payload = read_backup(data)
    with tempfile.TemporaryDirectory(prefix="paohou-restore-") as folder:
        staging = WorkspaceStore(Path(folder) / "checked.sqlite3")
        try:
            for offset in range(0, len(payload["runs"]), 1000):
                staging.import_json(json.dumps({"format": "paohou-history-v1",
                                               "runs": payload["runs"][offset:offset + 1000]}, ensure_ascii=False))
            # Reuse normal write validators; arbitrary SQL/schema never comes from the backup.
            for row in payload["reports"]:
                ident = _identity(row)
                new_id = staging.save_report(kind=row["kind"], title=row["title"], run_date=row["run_date"],
                                    body=row["body"], snapshot=json.loads(row["snapshot"]), trace=json.loads(row["trace"]))
                with closing(staging._connect()) as con, con:
                    con.execute("UPDATE reports SET id=?,created_at=? WHERE id=?",
                                (ident, _timestamp(row, "created_at"), new_id))
            for row in payload["cases"]:
                ident = _identity(row)
                new_id, _ = staging.save_case(json.loads(row["state"]))
                with closing(staging._connect()) as con, con:
                    revision = row.get("revision")
                    if type(revision) is not int or not 1 <= revision <= 100000000:
                        raise ValueError("调查版本无效")
                    con.execute("UPDATE cases SET id=?,revision=?,created_at=?,updated_at=? WHERE id=?",
                                (ident, revision, _timestamp(row, "created_at"), _timestamp(row, "updated_at"), new_id))
            for row in payload["goals"]:
                ident = _identity(row)
                if row["archived"] not in (0, 1):
                    raise ValueError("目标归档状态无效")
                new_id = staging.save_goal(json.loads(row["payload"]))
                with closing(staging._connect()) as con, con:
                    con.execute("UPDATE goals SET id=?,archived=?,created_at=? WHERE id=?",
                                (ident, row["archived"], _timestamp(row, "created_at"), new_id))
            for row in payload["observations"]:
                ident = _identity(row)
                if not isinstance(row["source_case"], str) or len(row["source_case"]) > 32:
                    raise ValueError("观察任务来源格式错误")
                new_id = staging.add_observation(row["task"], row["due_date"], row["source_case"])
                staging.update_observation(new_id, row["status"], row["outcome"])
                with closing(staging._connect()) as con, con:
                    con.execute("UPDATE observations SET id=?,created_at=?,updated_at=? WHERE id=?",
                                (ident, _timestamp(row, "created_at"), _timestamp(row, "updated_at"), new_id))
        except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
            raise ValueError(f"备份校验失败，没有写入工作台：{exc}") from None
        counts = {}
        with closing(staging._connect()) as source, closing(store._connect()) as target, target:
            for table in TABLES:
                rows = source.execute(f"SELECT * FROM {table}").fetchall()
                count = 0
                for row in rows:
                    columns = [k for k in row.keys() if not (table == "runs" and k == "id")]
                    placeholders = ",".join("?" for _ in columns)
                    count += target.execute(f"INSERT OR IGNORE INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                                            [row[k] for k in columns]).rowcount
                counts[table] = count
            store._event(target, "restore_workspace", counts)
        return counts
