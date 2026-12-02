"""Additive long-term workspace with stable run references and recoverable edits."""
from contextlib import closing, contextmanager
import json
import sqlite3
import uuid

from history_store import _prepare, DuplicateRunError
from workspace_store import WorkspaceStore, encode, now
from longterm_models import validate_entity, uid, KINDS

RUN_COLUMNS = ("run_date", "purpose", "effort", "route", "weather", "record_json", "fingerprint")
META_COLUMNS = ("run_date", "purpose", "effort", "route", "weather")


def run_payload(row):
    return {k: row[k] for k in META_COLUMNS} | {"record": json.loads(row["record_json"])}


class LongTermStore(WorkspaceStore):
    def _connect(self):
        con = super()._connect()
        con.executescript("""
            CREATE TABLE IF NOT EXISTS run_registry (
                uid TEXT PRIMARY KEY, run_id INTEGER UNIQUE,
                revision INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0,
                snapshot TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS longterm_entities (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
                revision INTEGER NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS change_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
                object_id TEXT NOT NULL, revision INTEGER NOT NULL,
                operation TEXT NOT NULL, before_json TEXT, after_json TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS entity_kind ON longterm_entities(kind,archived);
            CREATE INDEX IF NOT EXISTS change_object ON change_history(kind,object_id,id);
            CREATE TABLE IF NOT EXISTS backup_receipts (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL, created_at TEXT NOT NULL
            );
        """)
        return con

    @contextmanager
    def transaction(self):
        with closing(self._connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            self._sync_registry(con)
            yield con

    def _sync_registry(self, con):
        # A user may still run an older package against the same database.
        # Reconcile such edits without replacing the stable identity.
        joined = con.execute("SELECT runs.*,run_registry.uid,run_registry.revision,run_registry.snapshot "
                             "FROM runs JOIN run_registry ON runs.id=run_registry.run_id").fetchall()
        for row in joined:
            current = run_payload(row)
            if encode(current) != row["snapshot"]:
                con.execute("UPDATE run_registry SET snapshot=?,revision=revision+1,updated_at=? WHERE uid=?",
                            (encode(current), now(), row["uid"]))
                self._change(con, "run", row["uid"], row["revision"] + 1, "external_edit",
                             json.loads(row["snapshot"]), current)
        missing = con.execute("SELECT * FROM run_registry WHERE deleted=0 AND run_id NOT IN (SELECT id FROM runs)").fetchall()
        for row in missing:
            con.execute("UPDATE run_registry SET run_id=NULL,deleted=1,revision=revision+1,updated_at=? WHERE uid=?",
                        (now(), row["uid"]))
            self._change(con, "run", row["uid"], row["revision"] + 1, "external_delete", json.loads(row["snapshot"]), None)
        rows = con.execute("SELECT * FROM runs WHERE id NOT IN "
                           "(SELECT run_id FROM run_registry WHERE run_id IS NOT NULL)").fetchall()
        for row in rows:
            ident = uuid.uuid4().hex
            snapshot = run_payload(row)
            con.execute("INSERT INTO run_registry VALUES(?,?,1,0,?,?)",
                        (ident, row["id"], encode(snapshot), now()))
            self._change(con, "run", ident, 1, "register", None, snapshot)

    def _change(self, con, kind, ident, revision, operation, before, after):
        con.execute("""INSERT INTO change_history
            (kind,object_id,revision,operation,before_json,after_json,created_at)
            VALUES(?,?,?,?,?,?,?)""", (kind, ident, revision, operation,
                None if before is None else encode(before), None if after is None else encode(after), now()))

    def run_references(self, include_deleted=False):
        with self.transaction() as con:
            rows = con.execute("SELECT * FROM run_registry ORDER BY updated_at DESC,uid").fetchall()
        return [dict(row) | {"snapshot": json.loads(row["snapshot"])} for row in rows
                if include_deleted or not row["deleted"]]

    def uid_for_run(self, run_id):
        with self.transaction() as con:
            row = con.execute("SELECT uid FROM run_registry WHERE run_id=? AND deleted=0", (run_id,)).fetchone()
            if row is None:
                raise ValueError("跑步不存在或已移入回收站")
            return row["uid"]

    def run_for_uid(self, ident):
        uid(ident)
        registry = next((r for r in self.run_references() if r["uid"] == ident), None)
        if registry is None:
            raise ValueError("关联跑步已删除或不存在")
        return next(row for row in self.list_runs() if row["id"] == registry["run_id"])

    def enriched_runs(self):
        references = {r["run_id"]: r for r in self.run_references()}
        annotations = {e["payload"]["run_uid"]: e["payload"] for e in self.list_entities("annotation")}
        result = []
        for row in self.list_runs():
            ref = references.get(row["id"])
            if ref is None:
                continue
            result.append(row | {"uid": ref["uid"], "revision": ref["revision"],
                                 "annotation": annotations.get(ref["uid"], {})})
        return result

    def _insert_run(self, con, raw, metadata):
        item = _prepare(raw, **metadata)
        try:
            cursor = con.execute(f"INSERT INTO runs ({','.join(RUN_COLUMNS)},created_at) VALUES(?,?,?,?,?,?,?,?)",
                                 [item[key] for key in RUN_COLUMNS] + [now()])
        except sqlite3.IntegrityError:
            raise DuplicateRunError("同一天的这条确认记录已存在") from None
        ident = uuid.uuid4().hex
        snapshot = {key: item[key] for key in META_COLUMNS} | {"record": json.loads(item["record_json"])}
        con.execute("INSERT INTO run_registry VALUES(?,?,1,0,?,?)", (ident, cursor.lastrowid, encode(snapshot), now()))
        self._change(con, "run", ident, 1, "register", None, snapshot)
        return cursor.lastrowid

    def add(self, raw_record, *, run_date, purpose="未标注", effort=None, route="", weather=""):
        metadata = dict(run_date=run_date, purpose=purpose, effort=effort, route=route, weather=weather)
        with self.transaction() as con:
            return self._insert_run(con, raw_record, metadata)

    def update(self, run_id, raw_record, *, run_date, purpose="未标注", effort=None,
               route="", weather="", expected_revision=None):
        item = _prepare(raw_record, run_date=run_date, purpose=purpose, effort=effort, route=route, weather=weather)
        with self.transaction() as con:
            self._update_run(con, run_id, item, expected_revision)

    def _update_run(self, con, run_id, item, expected_revision=None):
        ref = con.execute("SELECT * FROM run_registry WHERE run_id=? AND deleted=0", (run_id,)).fetchone()
        if ref is None:
            raise ValueError("要更新的跑步不存在")
        if expected_revision is not None and expected_revision != ref["revision"]:
            raise ValueError("跑步已被另一窗口修改，请刷新后再编辑")
        try:
            con.execute(f"UPDATE runs SET {','.join(k+'=?' for k in RUN_COLUMNS)} WHERE id=?",
                        [item[k] for k in RUN_COLUMNS] + [run_id])
        except sqlite3.IntegrityError:
            raise DuplicateRunError("修改后的记录与另一条记录重复") from None
        after = {k: item[k] for k in META_COLUMNS} | {"record": json.loads(item["record_json"])}
        revision = ref["revision"] + 1
        con.execute("UPDATE run_registry SET revision=?,snapshot=?,updated_at=? WHERE uid=?",
                    (revision, encode(after), now(), ref["uid"]))
        self._change(con, "run", ref["uid"], revision, "edit", json.loads(ref["snapshot"]), after)

    def delete(self, run_id):
        with self.transaction() as con:
            ref = con.execute("SELECT * FROM run_registry WHERE run_id=? AND deleted=0", (run_id,)).fetchone()
            if ref is None:
                return False
            con.execute("DELETE FROM runs WHERE id=?", (run_id,))
            con.execute("UPDATE run_registry SET run_id=NULL,deleted=1,revision=revision+1,updated_at=? WHERE uid=?",
                        (now(), ref["uid"]))
            self._change(con, "run", ref["uid"], ref["revision"] + 1, "trash", json.loads(ref["snapshot"]), None)
            return True

    def restore_run(self, ident, expected_revision):
        with self.transaction() as con:
            ref = con.execute("SELECT * FROM run_registry WHERE uid=?", (uid(ident),)).fetchone()
            if ref is None or not ref["deleted"]:
                raise ValueError("回收站中没有这条跑步")
            if ref["revision"] != expected_revision:
                raise ValueError("回收站版本已改变，请刷新")
            saved = json.loads(ref["snapshot"])
            item = _prepare(saved["record"], **{k: saved[k] for k in META_COLUMNS})
            try:
                cursor = con.execute(f"INSERT INTO runs ({','.join(RUN_COLUMNS)},created_at) VALUES(?,?,?,?,?,?,?,?)",
                                     [item[k] for k in RUN_COLUMNS] + [now()])
            except sqlite3.IntegrityError:
                raise ValueError("当前日志已有相同记录，未重复恢复") from None
            con.execute("UPDATE run_registry SET run_id=?,deleted=0,revision=revision+1,updated_at=? WHERE uid=?",
                        (cursor.lastrowid, now(), ident))
            self._change(con, "run", ident, ref["revision"] + 1, "restore", None, saved)
            return cursor.lastrowid

    def changes(self, kind=None, ident=None, limit=200):
        limit = max(1, min(int(limit), 1000))
        with closing(self._connect()) as con:
            rows = con.execute("SELECT * FROM change_history WHERE (? IS NULL OR kind=?) "
                               "AND (? IS NULL OR object_id=?) ORDER BY id DESC LIMIT ?",
                               (kind, kind, ident, ident, limit)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            for key in ("before_json", "after_json"):
                item[key] = json.loads(item[key]) if item[key] is not None else None
            result.append(item)
        return result

    def revert_run(self, ident, change_id, expected_revision):
        ref = next((r for r in self.run_references() if r["uid"] == ident), None)
        if ref is None:
            raise ValueError("请先从回收站恢复跑步")
        with closing(self._connect()) as con:
            change = con.execute("SELECT * FROM change_history WHERE id=? AND kind='run' AND object_id=?",
                                 (change_id, ident)).fetchone()
        if change is None or change["after_json"] is None:
            raise ValueError("这个版本没有可恢复的数据")
        snapshot = json.loads(change["after_json"])
        self.update(ref["run_id"], snapshot["record"], **{k: snapshot[k] for k in META_COLUMNS},
                    expected_revision=expected_revision)

    @staticmethod
    def _entity(row):
        return dict(row) | {"payload": json.loads(row["payload"]), "archived": bool(row["archived"])}

    def list_entities(self, kind, include_archived=False):
        if kind not in KINDS:
            raise ValueError("未知记录类型")
        with closing(self._connect()) as con:
            rows = con.execute("SELECT * FROM longterm_entities WHERE kind=? ORDER BY updated_at DESC,id", (kind,)).fetchall()
        return [self._entity(row) for row in rows if include_archived or not row["archived"]]

    def get_entity(self, ident, kind=None):
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM longterm_entities WHERE id=?", (uid(ident),)).fetchone()
        if row is None or kind and row["kind"] != kind:
            raise ValueError("长期记录不存在或类型不匹配")
        return self._entity(row)

    def _references_valid(self, con, kind, payload, ident):
        def require_entity(ref, expected, include_archived=False):
            row = con.execute("SELECT * FROM longterm_entities WHERE id=? AND kind=?",
                              (ref, expected)).fetchone()
            if row is None or row["archived"] and not include_archived:
                raise ValueError(f"关联的{expected}不存在或已归档")
            return json.loads(row["payload"])
        if kind == "session":
            if payload["plan_id"]:
                plan = require_entity(payload["plan_id"], "plan")
                if not plan["start_date"] <= payload["date"] <= plan["end_date"]:
                    raise ValueError("安排日期应在所属计划周期内")
            for ref in payload["run_uids"]:
                if con.execute("SELECT 1 FROM run_registry WHERE uid=? AND deleted=0", (ref,)).fetchone() is None:
                    raise ValueError("关联跑步不存在或已删除")
            others = con.execute("SELECT payload FROM longterm_entities WHERE kind='session' AND archived=0 AND id<>?",
                                 (ident,)).fetchall()
            if any(set(payload["run_uids"]) & set(json.loads(r["payload"])["run_uids"]) for r in others):
                raise ValueError("一条跑步不能重复计入多个安排")
        if kind == "annotation":
            if con.execute("SELECT 1 FROM run_registry WHERE uid=?", (payload["run_uid"],)).fetchone() is None:
                raise ValueError("备注对应的跑步不存在")
            for ref in payload["gear_ids"]:
                require_entity(ref, "gear", include_archived=True)
        if kind in ("profile", "journal", "annotation"):
            field = {"profile": None, "journal": "date", "annotation": "run_uid"}[kind]
            rows = con.execute("SELECT payload FROM longterm_entities WHERE kind=? AND archived=0 AND id<>?",
                               (kind, ident)).fetchall()
            if any(field is None or json.loads(r["payload"])[field] == payload[field] for r in rows):
                raise ValueError("同类记录已存在，请编辑原记录")
        if kind == "plan":
            sessions = con.execute("SELECT payload FROM longterm_entities WHERE kind='session' AND archived=0").fetchall()
            for row in sessions:
                session = json.loads(row["payload"])
                if session["plan_id"] == ident and not payload["start_date"] <= session["date"] <= payload["end_date"]:
                    raise ValueError("新的计划周期会排除已有安排，请先调整安排日期")

    def _save_entity(self, con, kind, payload, ident=None, revision=None):
        payload = validate_entity(kind, payload)
        ident = uid(ident) if ident is not None else uuid.uuid4().hex
        existing = con.execute("SELECT * FROM longterm_entities WHERE id=?", (ident,)).fetchone()
        if existing is not None:
            if existing["kind"] != kind or revision != existing["revision"]:
                raise ValueError("记录已变更或缺少版本，请刷新后再保存")
            if existing["archived"]:
                raise ValueError("请先恢复归档记录")
            if kind == "weekly_review" and json.loads(existing["payload"])["status"] == "final":
                raise ValueError("定稿复盘不可覆盖，请新建复盘保留历史快照")
        elif revision is not None:
            raise ValueError("要修改的记录已不存在")
        self._references_valid(con, kind, payload, ident)
        serialized = encode(payload, limit=2 * 1024 * 1024)
        stamp = now()
        version = existing["revision"] + 1 if existing else 1
        if existing:
            con.execute("UPDATE longterm_entities SET payload=?,revision=?,updated_at=? WHERE id=?",
                        (serialized, version, stamp, ident))
        else:
            con.execute("INSERT INTO longterm_entities VALUES(?,?,?,?,0,?,?)",
                        (ident, kind, serialized, version, stamp, stamp))
        self._change(con, kind, ident, version, "edit" if existing else "create",
                     json.loads(existing["payload"]) if existing else None, payload)
        return ident, version

    def save_entity(self, kind, payload, ident=None, revision=None):
        with self.transaction() as con:
            return self._save_entity(con, kind, payload, ident, revision)

    def save_entities(self, items):
        if not isinstance(items, list) or not 1 <= len(items) <= 1000:
            raise ValueError("批量操作需要1到1000条记录")
        with self.transaction() as con:
            return [self._save_entity(con, **item) for item in items]

    def archive_entity(self, ident, revision, archived=True):
        with self.transaction() as con:
            row = con.execute("SELECT * FROM longterm_entities WHERE id=?", (uid(ident),)).fetchone()
            if row is None or row["revision"] != revision:
                raise ValueError("记录不存在或已更新，请刷新")
            payload = json.loads(row["payload"])
            if not archived:
                self._references_valid(con, row["kind"], payload, ident)
            con.execute("UPDATE longterm_entities SET archived=?,revision=revision+1,updated_at=? WHERE id=?",
                        (int(archived), now(), ident))
            self._change(con, row["kind"], ident, revision + 1, "archive" if archived else "restore",
                         payload, payload)

    def profile(self):
        items = self.list_entities("profile")
        return items[0]["payload"] if items else validate_entity("profile", {})

    def annotate(self, run_uid, expected_revision=None, **changes):
        existing = next((e for e in self.list_entities("annotation") if e["payload"]["run_uid"] == run_uid), None)
        current = existing["revision"] if existing else 0
        if expected_revision is not None and current != expected_revision:
            raise ValueError("标签或备注已在另一窗口修改，请刷新后再保存")
        payload = (existing["payload"] if existing else {"run_uid": run_uid}) | changes
        return self.save_entity("annotation", payload, existing["id"] if existing else None,
                                existing["revision"] if existing else None)
