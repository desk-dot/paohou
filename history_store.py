"""Private, local storage for confirmed runs. No model or network dependency."""
from contextlib import closing
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from analysis_tools import calculate_metrics, validate_record
from upload_limits import RECORD_MIB, check_size


def default_history_path():
    override = os.getenv("PAOHOU_DATA_DIR")
    if override:
        return Path(override) / "runs.sqlite3"
    local = os.getenv("LOCALAPPDATA")
    return (Path(local) / "Paohou" if local else Path.home() / ".paohou") / "runs.sqlite3"


def _prepare(raw_record, *, run_date, purpose="未标注", effort=None, route="", weather=""):
    metrics = calculate_metrics(validate_record(raw_record))
    try:
        day = date.fromisoformat(str(run_date)).isoformat()
    except ValueError:
        raise ValueError("跑步日期应为 YYYY-MM-DD") from None
    purpose = str(purpose).strip() or "未标注"
    route = str(route).strip()
    weather = str(weather).strip()
    if len(purpose) > 32 or len(route) > 100 or len(weather) > 100:
        raise ValueError("训练目的、路线或天气文字过长")
    if effort is not None:
        if isinstance(effort, bool) or not isinstance(effort, int) or not 1 <= effort <= 10:
            raise ValueError("主观用力应为 1–10，或留空")
    try:
        canonical = json.dumps(raw_record, ensure_ascii=False, sort_keys=True, allow_nan=False,
                               separators=(",", ":"))
    except (TypeError, ValueError):
        raise ValueError("跑步记录不能保存为 JSON") from None
    check_size(canonical.encode("utf-8"), RECORD_MIB, "单条跑步记录")
    fingerprint = hashlib.sha256((day + "\0" + canonical).encode("utf-8")).hexdigest()
    return {"run_date": day, "purpose": purpose, "effort": effort, "route": route,
            "weather": weather, "record_json": canonical, "fingerprint": fingerprint,
            "metrics": metrics}


class DuplicateRunError(ValueError):
    pass


class HistoryStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else default_history_path()

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("""CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_date TEXT NOT NULL,
            purpose TEXT NOT NULL,
            effort INTEGER,
            route TEXT NOT NULL,
            weather TEXT NOT NULL,
            record_json TEXT NOT NULL,
            fingerprint TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        )""")
        return connection

    def add(self, raw_record, *, run_date, purpose="未标注", effort=None,
            route="", weather=""):
        item = _prepare(raw_record, run_date=run_date, purpose=purpose, effort=effort,
                        route=route, weather=weather)
        with closing(self._connect()) as connection, connection:
            try:
                cursor = connection.execute("""INSERT INTO runs
                    (run_date, purpose, effort, route, weather, record_json, fingerprint, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (item["run_date"], item["purpose"], item["effort"], item["route"],
                     item["weather"], item["record_json"], item["fingerprint"],
                     datetime.now(timezone.utc).isoformat()))
            except sqlite3.IntegrityError:
                raise DuplicateRunError("同一天的这条确认记录已保存在本机日志中") from None
            return cursor.lastrowid

    def list_runs(self):
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM runs ORDER BY run_date DESC, id DESC").fetchall()
        result = []
        for row in rows:
            raw = json.loads(row["record_json"])
            metrics = calculate_metrics(validate_record(raw))
            result.append({"id": row["id"], "run_date": row["run_date"],
                           "purpose": row["purpose"], "effort": row["effort"],
                           "route": row["route"], "weather": row["weather"],
                           "record": raw, "metrics": metrics})
        return result

    def update(self, run_id, raw_record, *, run_date, purpose="未标注", effort=None,
               route="", weather=""):
        item = _prepare(raw_record, run_date=run_date, purpose=purpose, effort=effort,
                        route=route, weather=weather)
        with closing(self._connect()) as connection, connection:
            try:
                cursor = connection.execute("""UPDATE runs SET
                    run_date = ?, purpose = ?, effort = ?, route = ?, weather = ?,
                    record_json = ?, fingerprint = ? WHERE id = ?""",
                    (item["run_date"], item["purpose"], item["effort"], item["route"],
                     item["weather"], item["record_json"], item["fingerprint"], int(run_id)))
            except sqlite3.IntegrityError:
                raise DuplicateRunError("同一天的这条确认记录已保存在另一条日志中") from None
            if cursor.rowcount != 1:
                raise ValueError("要更新的跑步记录不存在")

    def delete(self, run_id):
        with closing(self._connect()) as connection, connection:
            return connection.execute("DELETE FROM runs WHERE id = ?", (int(run_id),)).rowcount == 1

    def export_json(self):
        runs = [{key: row[key] for key in ("run_date", "purpose", "effort", "route", "weather")}
                | {"record": row["record"]} for row in self.list_runs()]
        return json.dumps({"format": "paohou-history-v1", "runs": runs},
                          ensure_ascii=False, indent=2)

    def import_json(self, text):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise ValueError("历史备份不是有效 JSON") from None
        if not isinstance(data, dict) or data.get("format") != "paohou-history-v1" or \
                not isinstance(data.get("runs"), list) or len(data["runs"]) > 1000:
            raise ValueError("历史备份格式错误或超过 1000 条")
        prepared = []
        for index, item in enumerate(data["runs"], 1):
            if not isinstance(item, dict):
                raise ValueError(f"备份第 {index} 条不是对象")
            try:
                prepared.append(_prepare(item.get("record"), run_date=item.get("run_date"),
                                         purpose=item.get("purpose", "未标注"), effort=item.get("effort"),
                                         route=item.get("route", ""), weather=item.get("weather", "")))
            except ValueError as exc:
                raise ValueError(f"备份第 {index} 条无效：{exc}") from None
        added = 0
        with closing(self._connect()) as connection, connection:
            for item in prepared:
                cursor = connection.execute("""INSERT OR IGNORE INTO runs
                    (run_date, purpose, effort, route, weather, record_json, fingerprint, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (item["run_date"], item["purpose"], item["effort"], item["route"],
                     item["weather"], item["record_json"], item["fingerprint"],
                     datetime.now(timezone.utc).isoformat()))
                added += cursor.rowcount
        return added
