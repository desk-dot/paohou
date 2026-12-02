"""Versioned full-workflow backup with stable references and non-destructive merging."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import uuid

from history_store import _prepare
from longterm_models import KINDS, uid, validate_entity, number, text
from longterm_store import LongTermStore, META_COLUMNS, RUN_COLUMNS, run_payload
from upload_limits import check_size, WORKSPACE_MIB
from workspace_backup import export_workspace, import_workspace, read_backup
from workspace_store import encode, now

FORMAT = "paohou-longterm-v1"
BASE_TABLES = ("reports", "cases", "goals", "observations")


def export_longterm(store):
    registry = store.run_references(include_deleted=True)
    with closing(store._connect()) as con:
        changes = [dict(r) for r in con.execute("SELECT * FROM change_history ORDER BY id")]
    payload = {"format": FORMAT, "exported_at": now(),
               "workspace": json.loads(export_workspace(store)), "registry": registry,
               "entities": [e for kind in KINDS for e in store.list_entities(kind, True)],
               "changes": changes}
    data = encode(payload, limit=WORKSPACE_MIB * 1024 * 1024).encode("utf-8")
    return data


def decode_longterm(data):
    check_size(data, WORKSPACE_MIB, "长期工作台备份")
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("备份不是UTF-8 JSON") from None
    if not isinstance(payload, dict) or payload.get("format") != FORMAT:
        raise ValueError("不是长期工作台备份，请选择对应格式的恢复入口")
    for field, limit in (("registry", 10000), ("entities", 20000), ("changes", 100000)):
        if not isinstance(payload.get(field), list) or len(payload[field]) > limit:
            raise ValueError(f"备份{field}结构错误或条数过多")
    if not isinstance(payload.get("workspace"), dict):
        raise ValueError("备份缺少原工作台内容")
    return payload


def _validate_relations(con):
    registry = {r["uid"]: dict(r) for r in con.execute("SELECT * FROM run_registry")}
    entities = {r["id"]: dict(r) | {"payload": json.loads(r["payload"])}
                for r in con.execute("SELECT * FROM longterm_entities")}
    unique_days, unique_annotations, owners = set(), set(), set()
    profiles = 0
    for entity in entities.values():
        payload, kind = entity["payload"], entity["kind"]
        def linked(ref, expected):
            target = entities.get(ref)
            if target is None or target["kind"] != expected:
                raise ValueError(f"备份关联的{expected}不存在")
            return target["payload"]
        if kind == "session":
            if payload["plan_id"]:
                plan = linked(payload["plan_id"], "plan")
                if not entity["archived"] and not plan["start_date"] <= payload["date"] <= plan["end_date"]:
                    raise ValueError("计划与安排日期冲突")
            for ref in payload["run_uids"]:
                if ref not in registry:
                    raise ValueError("安排引用不存在的跑步")
                if not entity["archived"]:
                    if ref in owners:
                        raise ValueError("同一跑步关联了多个有效安排")
                    owners.add(ref)
        elif kind == "annotation":
            if payload["run_uid"] not in registry:
                raise ValueError("备注引用不存在的跑步")
            for ref in payload["gear_ids"]:
                linked(ref, "gear")
            if not entity["archived"]:
                if payload["run_uid"] in unique_annotations:
                    raise ValueError("同一跑步有多个有效备注")
                unique_annotations.add(payload["run_uid"])
        elif kind == "inbox" and payload["run_uid"] and payload["run_uid"] not in registry:
            raise ValueError("导入流水引用不存在的跑步")
        elif kind == "journal" and not entity["archived"]:
            if payload["date"] in unique_days:
                raise ValueError("同一天有多个有效每日记录")
            unique_days.add(payload["date"])
        elif kind == "profile" and not entity["archived"]:
            profiles += 1
    if profiles > 1:
        raise ValueError("存在多个有效使用偏好")


def _stage_bundle(payload, staging):
    import_workspace(staging, encode(payload["workspace"], limit=WORKSPACE_MIB * 1024 * 1024).encode("utf-8"))
    with closing(staging._connect()) as con, con:
        by_fingerprint = {row["fingerprint"]: row["id"] for row in con.execute("SELECT id,fingerprint FROM runs")}
        used = set()
        for ref in payload["registry"]:
            ident = uid(ref.get("uid"))
            version = number(ref.get("revision"), "跑步版本", 1, 100000000, integer=True)
            if ref.get("deleted") not in (0, 1):
                raise ValueError("回收站状态无效")
            snap = ref.get("snapshot")
            if not isinstance(snap, dict):
                raise ValueError("跑步快照结构错误")
            prepared = _prepare(snap["record"], **{k: snap[k] for k in META_COLUMNS})
            run_id = None if ref["deleted"] else by_fingerprint.get(prepared["fingerprint"])
            if not ref["deleted"] and (run_id is None or run_id in used):
                raise ValueError("有效跑步与稳定编号没有一一对应")
            if run_id is not None:
                actual = con.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                if encode(run_payload(actual)) != encode(snap):
                    raise ValueError("跑步快照与活动数据不一致")
                used.add(run_id)
            con.execute("INSERT INTO run_registry VALUES(?,?,?,?,?,?)",
                        (ident, run_id, version, ref["deleted"], encode(snap), now()))
        if used != set(by_fingerprint.values()):
            raise ValueError("备份中有未登记稳定编号的跑步")
        for entity in payload["entities"]:
            ident = uid(entity.get("id"))
            kind = entity.get("kind")
            clean = validate_entity(kind, entity.get("payload"))
            version = number(entity.get("revision"), "记录版本", 1, 100000000, integer=True)
            if entity.get("archived") not in (True, False, 0, 1):
                raise ValueError("归档标记无效")
            created = text(entity.get("created_at"), "创建时间", 100)
            updated = text(entity.get("updated_at"), "更新时间", 100)
            con.execute("INSERT INTO longterm_entities VALUES(?,?,?,?,?,?,?)",
                        (ident, kind, encode(clean), version, int(entity["archived"]), created, updated))
        _validate_relations(con)
        for change in payload["changes"]:
            kind = change.get("kind")
            if kind not in ("run", *KINDS):
                raise ValueError("修改历史类型无效")
            ident = uid(change.get("object_id"))
            revision = number(change.get("revision"), "历史版本", 1, 100000000, integer=True)
            operation = text(change.get("operation"), "历史操作", 100)
            values = []
            for field in ("before_json", "after_json"):
                value = change.get(field)
                if value is not None:
                    parsed = json.loads(value)
                    if not isinstance(parsed, dict):
                        raise ValueError("修改历史快照应为对象")
                    value = encode(parsed)
                values.append(value)
            con.execute("INSERT INTO change_history(kind,object_id,revision,operation,before_json,after_json,created_at) "
                        "VALUES(?,?,?,?,?,?,?)", (kind, ident, revision, operation, *values, text(change.get("created_at"), "修改时间", 100)))


def preview_longterm(data):
    payload = decode_longterm(data)
    with tempfile.TemporaryDirectory(prefix="paohou-bundle-check-") as folder:
        staging = LongTermStore(Path(folder) / "checked.sqlite3")
        try:
            _stage_bundle(payload, staging)
        except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
            raise ValueError(f"长期备份校验失败：{exc}") from None
    counts = {kind: sum(e["kind"] == kind for e in payload["entities"]) for kind in KINDS}
    return {"format": FORMAT, "exported_at": payload.get("exported_at", "未知"),
            "active_runs": sum(not r["deleted"] for r in payload["registry"]),
            "trashed_runs": sum(bool(r["deleted"]) for r in payload["registry"]), "entities": counts,
            "history_entries": len(payload["changes"]), "sha256": hashlib.sha256(data).hexdigest()}


def _remap(kind, payload, run_map):
    payload = json.loads(encode(payload))
    if kind == "session":
        payload["run_uids"] = list(dict.fromkeys(run_map.get(ref, ref) for ref in payload["run_uids"]))
    if kind in ("annotation", "inbox") and payload.get("run_uid"):
        payload["run_uid"] = run_map.get(payload["run_uid"], payload["run_uid"])
    return payload


def import_longterm(store, data):
    payload = decode_longterm(data)
    with tempfile.TemporaryDirectory(prefix="paohou-bundle-restore-") as folder:
        staging = LongTermStore(Path(folder) / "checked.sqlite3")
        try:
            _stage_bundle(payload, staging)
            return _merge_bundle(store, staging)
        except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
            raise ValueError(f"恢复未完成，整批未写入：{exc}") from None


def _merge_bundle(store, staging):
    counts = {"runs_added": 0, "runs_reused": 0, "entities_added": 0, "kept_local": 0,
              "history_added": 0, "base_added": 0, "conflicts": []}
    with closing(staging._connect()) as source, store.transaction() as target:
        local_registry = {row["uid"]: dict(row) for row in target.execute("SELECT * FROM run_registry")}
        fingerprints = {row["fingerprint"]: row["uid"] for row in target.execute(
            "SELECT runs.fingerprint,run_registry.uid FROM runs JOIN run_registry ON runs.id=run_registry.run_id")}
        run_map = {}
        for ref in source.execute("SELECT * FROM run_registry"):
            ident, snapshot = ref["uid"], json.loads(ref["snapshot"])
            prepared = _prepare(snapshot["record"], **{k: snapshot[k] for k in META_COLUMNS})
            if ident in local_registry:
                run_map[ident] = ident
                counts["kept_local"] += 1
                local = local_registry[ident]
                if local["snapshot"] != ref["snapshot"] or local["deleted"] != ref["deleted"]:
                    counts["conflicts"].append({"kind": "run", "id": ident, "action": "保留本机版本"})
                continue
            if not ref["deleted"] and prepared["fingerprint"] in fingerprints:
                run_map[ident] = fingerprints[prepared["fingerprint"]]
                counts["runs_reused"] += 1
                continue
            run_id = None
            if not ref["deleted"]:
                cursor = target.execute(f"INSERT INTO runs ({','.join(RUN_COLUMNS)},created_at) VALUES(?,?,?,?,?,?,?,?)",
                                        [prepared[k] for k in RUN_COLUMNS] + [now()])
                run_id = cursor.lastrowid
                fingerprints[prepared["fingerprint"]] = ident
                counts["runs_added"] += 1
            target.execute("INSERT INTO run_registry VALUES(?,?,?,?,?,?)",
                           (ident, run_id, ref["revision"], ref["deleted"], ref["snapshot"], ref["updated_at"]))
            run_map[ident] = ident
        for table in BASE_TABLES:
            for row in source.execute(f"SELECT * FROM {table}"):
                existing = target.execute(f"SELECT * FROM {table} WHERE id=?", (row["id"],)).fetchone()
                if existing:
                    counts["kept_local"] += 1
                    if dict(existing) != dict(row):
                        counts["conflicts"].append({"kind": table, "id": row["id"], "action": "保留本机版本"})
                    continue
                columns = list(row.keys())
                counts["base_added"] += target.execute(f"INSERT OR IGNORE INTO {table} ({','.join(columns)}) "
                    f"VALUES({','.join('?' for _ in columns)})", [row[k] for k in columns]).rowcount
        local_entities = [dict(r) | {"decoded": json.loads(r["payload"])} for r in target.execute("SELECT * FROM longterm_entities")]
        known = {r["id"]: r for r in local_entities}
        for row in source.execute("SELECT * FROM longterm_entities ORDER BY created_at,id"):
            incoming = _remap(row["kind"], json.loads(row["payload"]), run_map)
            existing = known.get(row["id"])
            if not existing and not row["archived"]:
                field = {"profile": None, "journal": "date", "annotation": "run_uid"}.get(row["kind"], "__none")
                if field != "__none":
                    existing = next((e for e in local_entities if e["kind"] == row["kind"] and not e["archived"]
                                     and (field is None or e["decoded"][field] == incoming[field])), None)
            if existing:
                counts["kept_local"] += 1
                if existing["decoded"] != incoming:
                    counts["conflicts"].append({"kind": row["kind"], "id": row["id"], "action": "保留本机版本"})
                continue
            target.execute("INSERT INTO longterm_entities VALUES(?,?,?,?,?,?,?)",
                           (row["id"], row["kind"], encode(incoming), row["revision"], row["archived"], row["created_at"], row["updated_at"]))
            added = dict(row) | {"decoded": incoming}
            local_entities.append(added)
            known[row["id"]] = added
            counts["entities_added"] += 1
        _validate_relations(target)
        existing_history = {tuple(row) for row in target.execute(
            "SELECT kind,object_id,revision,operation,before_json,after_json,created_at FROM change_history")}
        for row in source.execute("SELECT * FROM change_history ORDER BY id"):
            # Historical snapshots deliberately retain their original references.
            values = tuple(row[k] for k in ("kind", "object_id", "revision", "operation", "before_json", "after_json", "created_at"))
            if values not in existing_history:
                target.execute("INSERT INTO change_history(kind,object_id,revision,operation,before_json,after_json,created_at) "
                               "VALUES(?,?,?,?,?,?,?)", values)
                existing_history.add(values)
                counts["history_added"] += 1
        store._event(target, "restore_longterm", {k: v for k, v in counts.items() if k != "conflicts"})
    return counts


def checkpoint_directory(store):
    return store.path.resolve().parent / "backups"


def create_checkpoint(store, label="manual"):
    if label not in ("manual", "before_import", "before_merge", "before_bulk_edit", "before_restore"):
        raise ValueError("备份标签无效")
    data = export_longterm(store)
    folder = checkpoint_directory(store)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"paohou-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{label}-{uuid.uuid4().hex[:6]}.json"
    target = folder / name
    with target.open("xb") as handle:
        handle.write(data)
    digest = hashlib.sha256(data).hexdigest()
    with closing(store._connect()) as con, con:
        con.execute("INSERT INTO backup_receipts VALUES(?,?,?,?,?)", (uuid.uuid4().hex, name, digest, len(data), now()))
    return {"filename": name, "path": str(target), "sha256": digest, "bytes": len(data)}


def list_checkpoints(store):
    with closing(store._connect()) as con:
        rows = [dict(row) for row in con.execute("SELECT * FROM backup_receipts ORDER BY created_at DESC")]
    folder = checkpoint_directory(store)
    return [row | {"exists": (folder / row["filename"]).is_file()} for row in rows]


def read_checkpoint(store, filename):
    if Path(filename).name != filename or not filename.startswith("paohou-"):
        raise ValueError("备份文件名无效")
    receipts = {row["filename"]: row for row in list_checkpoints(store)}
    if filename not in receipts:
        raise ValueError("本机没有这个备份凭据")
    target = checkpoint_directory(store) / filename
    if target.is_symlink() or target.resolve().parent != checkpoint_directory(store).resolve():
        raise ValueError("备份路径不能指向目录外")
    with target.open("rb") as handle:
        data = handle.read(WORKSPACE_MIB * 1024 * 1024 + 1)
    check_size(data, WORKSPACE_MIB, "本机备份")
    if hashlib.sha256(data).hexdigest() != receipts[filename]["sha256"]:
        raise ValueError("备份校验值不一致，文件可能被修改；未恢复")
    return data


def workspace_health(store):
    with closing(store._connect()) as con:
        integrity = [row[0] for row in con.execute("PRAGMA integrity_check")]
        counts = {table: con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in ("runs", "reports", "cases", "longterm_entities", "change_history")}
        try:
            _validate_relations(con)
            relations = "ok"
        except ValueError as exc:
            relations = str(exc)
    return {"integrity": integrity, "relations": relations, "counts": counts,
            "database_bytes": store.path.stat().st_size, "backup_count": len(list_checkpoints(store)),
            "note": "本机检查，不上传数据库；完整性通过不证明录入数据本身准确。"}
