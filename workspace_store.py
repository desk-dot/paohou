"""Persistent local workspace, sharing the existing runs database without replacing it."""
from contextlib import closing
from datetime import date, datetime, timezone
import hashlib
import json
import math
import uuid

from history_store import HistoryStore


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value, limit=8_000_000):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    if len(text.encode("utf-8")) > limit:
        raise ValueError("保存内容过大，请减少历史记录或报告内容")
    return text


def text_field(value, label, limit=2000, optional=False):
    if not isinstance(value, str) or len(value) > limit or (not optional and not value.strip()):
        raise ValueError(f"{label}不能为空且最多{limit}字")
    return value.strip()


def day_field(value):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValueError("日期应为 YYYY-MM-DD") from None


def validate_goal(goal):
    if not isinstance(goal, dict):
        raise ValueError("目标必须是对象")
    title = text_field(goal.get("title"), "目标名称", 100)
    metric = goal.get("metric")
    if metric not in ("distance_km", "run_count", "active_days", "duration_minutes", "complete_records"):
        raise ValueError("目标类型不受支持")
    target = goal.get("target")
    if isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(target) or not 0 < target <= 100000:
        raise ValueError("目标值应为0到100000之间的有限正数")
    if metric in ("run_count", "active_days", "complete_records") and int(target) != target:
        raise ValueError("次数、天数目标须为整数")
    start, end = day_field(goal.get("start_date")), day_field(goal.get("end_date"))
    if start > end or (date.fromisoformat(end) - date.fromisoformat(start)).days > 730:
        raise ValueError("目标周期应从早到晚且不超过两年")
    purpose = text_field(goal.get("purpose", ""), "训练目的", 32, True)
    return dict(title=title, metric=metric, target=float(target), start_date=start,
                end_date=end, purpose=purpose)


class WorkspaceStore(HistoryStore):
    """All schema additions are additive; old history JSON remains importable."""

    def _connect(self):
        con = super()._connect()
        con.executescript("""
            CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
                run_date TEXT NOT NULL, body TEXT NOT NULL, snapshot TEXT NOT NULL,
                trace TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cases (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL,
                state TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS goals (
                id TEXT PRIMARY KEY, payload TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS observations (
                id TEXT PRIMARY KEY, source_case TEXT NOT NULL, task TEXT NOT NULL,
                due_date TEXT NOT NULL, status TEXT NOT NULL, outcome TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workspace_events (
                id INTEGER PRIMARY KEY, action TEXT NOT NULL, detail TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS reports_date ON reports(run_date DESC);
            CREATE INDEX IF NOT EXISTS cases_status ON cases(status, updated_at DESC);
        """)
        return con

    def _event(self, con, action, detail):
        con.execute("INSERT INTO workspace_events(action,detail,created_at) VALUES(?,?,?)",
                    (action, encode(detail), now()))

    def save_report(self, *, kind, title, run_date, body, snapshot, trace):
        if kind not in ("local", "ai", "comparison", "investigation", "period"):
            raise ValueError("报告类型不受支持")
        title = text_field(title, "报告标题", 200)
        body = text_field(body, "报告内容", 200000)
        day = day_field(run_date)
        snap, log = encode(snapshot), encode(trace)
        digest = hashlib.sha256(encode([kind, title, day, body, snapshot, trace]).encode()).hexdigest()
        with closing(self._connect()) as con, con:
            existing = con.execute("SELECT id FROM reports WHERE digest=?", (digest,)).fetchone()
            if existing:
                return existing["id"]
            ident = uuid.uuid4().hex
            con.execute("INSERT INTO reports VALUES(?,?,?,?,?,?,?,?,?)",
                        (ident, kind, title, day, body, snap, log, digest, now()))
            self._event(con, "save_report", {"id": ident, "kind": kind})
            return ident

    def list_reports(self, query="", kind=None):
        # Search without treating user-entered % and _ as wildcard expressions.
        with closing(self._connect()) as con:
            rows = con.execute("SELECT id,kind,title,run_date,created_at FROM reports ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows if (kind is None or r["kind"] == kind)
                and query.casefold() in (r["title"] + r["run_date"]).casefold()]

    def get_report(self, ident):
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM reports WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise ValueError("报告不存在或已被删除")
        result = dict(row)
        for field in ("snapshot", "trace"):
            result[field] = json.loads(result[field])
        return result

    def delete_report(self, ident):
        with closing(self._connect()) as con, con:
            removed = con.execute("DELETE FROM reports WHERE id=?", (ident,)).rowcount
            if removed:
                self._event(con, "delete_report", {"id": ident})
            return bool(removed)

    def save_case(self, state, ident=None, revision=None):
        from case_storage import persistent_case
        state = persistent_case(state)
        title = text_field(state["goal"], "调查问题", 1000)
        payload = encode(state)
        stamp = now()
        with closing(self._connect()) as con, con:
            if ident is None:
                ident = uuid.uuid4().hex
                con.execute("INSERT INTO cases VALUES(?,?,?,?,?,?,?)",
                            (ident, title, state["status"], payload, 1, stamp, stamp))
                return ident, 1
            if not isinstance(revision, int):
                raise ValueError("缺少调查任务版本，请重新打开任务")
            changed = con.execute("""UPDATE cases SET title=?,status=?,state=?,revision=revision+1,
                                     updated_at=? WHERE id=? AND revision=?""",
                                  (title, state["status"], payload, stamp, ident, revision)).rowcount
            if changed != 1:
                raise ValueError("调查已在另一窗口更新，请重新打开；未覆盖较新记录")
            return ident, revision + 1

    def list_cases(self):
        with closing(self._connect()) as con:
            return [dict(r) for r in con.execute(
                "SELECT id,title,status,revision,created_at,updated_at FROM cases ORDER BY updated_at DESC")]

    def get_case(self, ident):
        from case_storage import restore_case
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM cases WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise ValueError("调查任务不存在")
        return restore_case(json.loads(row["state"])), row["revision"]

    def delete_case(self, ident):
        with closing(self._connect()) as con, con:
            removed = con.execute("DELETE FROM cases WHERE id=?", (ident,)).rowcount
            self._event(con, "delete_case", {"id": ident})
            return bool(removed)

    def save_goal(self, payload, ident=None):
        payload = validate_goal(payload)
        with closing(self._connect()) as con, con:
            if ident is None:
                ident = uuid.uuid4().hex
                con.execute("INSERT INTO goals VALUES(?,?,0,?)", (ident, encode(payload), now()))
            elif con.execute("UPDATE goals SET payload=? WHERE id=?", (encode(payload), ident)).rowcount != 1:
                raise ValueError("目标不存在")
            self._event(con, "save_goal", {"id": ident})
            return ident

    def list_goals(self, include_archived=False):
        with closing(self._connect()) as con:
            rows = con.execute("SELECT * FROM goals ORDER BY created_at DESC").fetchall()
        return [json.loads(r["payload"]) | {"id": r["id"], "archived": bool(r["archived"])}
                for r in rows if include_archived or not r["archived"]]

    def archive_goal(self, ident, archived=True):
        with closing(self._connect()) as con, con:
            if con.execute("UPDATE goals SET archived=? WHERE id=?", (int(archived), ident)).rowcount != 1:
                raise ValueError("目标不存在")

    def add_observation(self, task, due_date, source_case=""):
        task = text_field(task, "观察任务", 3000)
        due_date = day_field(due_date)
        ident, stamp = uuid.uuid4().hex, now()
        with closing(self._connect()) as con, con:
            existing = con.execute("SELECT id FROM observations WHERE source_case=? AND task=? AND due_date=?",
                                   (source_case, task, due_date)).fetchone()
            if existing:
                return existing["id"]
            con.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?)",
                        (ident, source_case, task, due_date, "open", "", stamp, stamp))
            self._event(con, "add_observation", {"id": ident})
        return ident

    def list_observations(self):
        with closing(self._connect()) as con:
            return [dict(r) for r in con.execute("SELECT * FROM observations ORDER BY due_date,id")]

    def update_observation(self, ident, status, outcome=""):
        if status not in ("open", "done", "cancelled"):
            raise ValueError("观察任务状态无效")
        outcome = text_field(outcome, "观察结果", 4000, optional=status != "done")
        with closing(self._connect()) as con, con:
            if con.execute("UPDATE observations SET status=?,outcome=?,updated_at=? WHERE id=?",
                           (status, outcome, now(), ident)).rowcount != 1:
                raise ValueError("观察任务不存在")
            self._event(con, "update_observation", {"id": ident, "status": status})

    def recent_events(self, limit=30):
        with closing(self._connect()) as con:
            return [dict(r) for r in con.execute("SELECT * FROM workspace_events ORDER BY id DESC LIMIT ?",
                                                (max(1, min(int(limit), 200)),))]
