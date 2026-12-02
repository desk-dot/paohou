"""Offline long-term workflow commands. Mutations require an explicit --commit."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import sys

from activity_files import preview_gpx, gpx_draft, GPX_MIB
from data_import import export_csv
from import_workbench import (parse_mapped_csv, parse_json_records, preview_import, stage_import,
                              pending_preview, commit_inbox, pending_batches)
from longterm_backup import (export_longterm, preview_longterm, import_longterm, create_checkpoint,
                             workspace_health, list_checkpoints)
from longterm_models import validate_entity
from longterm_store import LongTermStore
from personal_insights import (home_summary, annual_summary, experiment_result, review_snapshot,
                               review_markdown, save_weekly_review)
from planning import (preview_repeat, commit_repeat, sessions_between, export_calendar,
                      plan_progress, candidate_runs, complete_session, preview_move_pending, commit_move_pending, agenda)
from run_organizer import (select_runs, quality_queue, duplicate_groups, gear_usage,
                           batch_tags, preview_bulk_metadata, commit_bulk_metadata)
from upload_limits import MIB, WORKSPACE_MIB, CSV_MIB
from workspace_cli import read_limited, write_new


def parser():
    root = argparse.ArgumentParser(description="跑后长期工作流：所有修改先预览，--commit才执行")
    root.add_argument("--db", type=Path, help="指定本机数据库；演示请用独立路径")
    sub = root.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="今日待办与近28天概览")
    status.add_argument("--date", default=date.today().isoformat())
    listing = sub.add_parser("list", help="列出一种长期记录")
    listing.add_argument("kind", choices=["plan", "session", "journal", "gear", "annotation", "collection",
                                         "experiment", "weekly_review", "inbox", "profile"])
    listing.add_argument("--archived", action="store_true")
    entity = sub.add_parser("save", help="从JSON预览或保存一种长期记录")
    entity.add_argument("kind", choices=["plan", "session", "journal", "gear", "collection", "experiment", "profile"])
    entity.add_argument("input", type=Path)
    entity.add_argument("--id")
    entity.add_argument("--revision", type=int)
    entity.add_argument("--commit", action="store_true")
    plan = sub.add_parser("plan", help="查看计划执行证据")
    plan.add_argument("id")
    plan.add_argument("--date", default=date.today().isoformat())
    repeat = sub.add_parser("schedule", help="重复本人填写的每周安排")
    repeat.add_argument("plan_id")
    repeat.add_argument("--title", required=True)
    repeat.add_argument("--weekdays", required=True, help="星期一=0；例如0,2,4")
    repeat.add_argument("--km", type=float)
    repeat.add_argument("--minutes", type=float)
    repeat.add_argument("--purpose", default="未标注")
    repeat.add_argument("--note", default="")
    repeat.add_argument("--commit", action="store_true")
    shift = sub.add_parser("shift", help="整批移动计划内尚未执行安排")
    shift.add_argument("plan_id")
    shift.add_argument("--start", required=True)
    shift.add_argument("--end", required=True)
    shift.add_argument("--days", required=True, type=int)
    shift.add_argument("--commit", action="store_true")
    match = sub.add_parser("match", help="查找安排前后7天的候选日志")
    match.add_argument("session_id")
    complete = sub.add_parser("complete", help="确认完成安排并关联稳定跑步编号")
    complete.add_argument("session_id")
    complete.add_argument("--runs", default="", help="逗号分隔稳定编号；可先用search查询")
    complete.add_argument("--outcome", default="")
    complete.add_argument("--revision", type=int, required=True)
    complete.add_argument("--commit", action="store_true")
    calendar = sub.add_parser("calendar", help="查看日历或导出ICS")
    calendar.add_argument("--start", required=True)
    calendar.add_argument("--end", required=True)
    calendar.add_argument("--output", type=Path)
    imports = sub.add_parser("import", help="预览文件；--commit仅暂存到待核对区")
    imports.add_argument("input", type=Path)
    imports.add_argument("--format", choices=["csv", "json", "gpx"], required=True)
    imports.add_argument("--date", default="", help="JSON缺日期时的默认值")
    imports.add_argument("--mapping", type=Path, help="CSV目标字段到源列名的JSON映射")
    imports.add_argument("--distance-unit", choices=["km", "m"], default="km")
    imports.add_argument("--duration-unit", choices=["clock", "seconds", "minutes"], default="clock")
    imports.add_argument("--step-unit", choices=["m", "cm"], default="m")
    imports.add_argument("--date-format", choices=["ISO", "slash", "day_first"], default="ISO")
    imports.add_argument("--utc-offset", type=int, default=8)
    imports.add_argument("--commit", action="store_true")
    inbox = sub.add_parser("inbox", help="查看批次或确认整批待核对记录")
    inbox.add_argument("--batch")
    inbox.add_argument("--commit", action="store_true", help="表示本人已核对所有所选记录")
    search = sub.add_parser("search", help="组合筛选并可导出全程CSV")
    search.add_argument("--filters", type=Path)
    search.add_argument("--output", type=Path)
    tags = sub.add_parser("tags", help="对稳定跑步编号批量改标签")
    tags.add_argument("--runs", required=True)
    tags.add_argument("--tags", required=True)
    tags.add_argument("--mode", choices=["add", "remove", "replace"], default="add")
    tags.add_argument("--commit", action="store_true")
    bulk = sub.add_parser("bulk", help="整批补记背景")
    bulk.add_argument("--runs", required=True)
    bulk.add_argument("--field", choices=["purpose", "route", "weather", "effort"], required=True)
    bulk.add_argument("--value", required=True)
    bulk.add_argument("--overwrite", action="store_true")
    bulk.add_argument("--commit", action="store_true")
    sub.add_parser("quality", help="缺项与重复候选")
    gear = sub.add_parser("gear", help="装备累计使用")
    gear.add_argument("--date", default=date.today().isoformat())
    study = sub.add_parser("study", help="计算已保存的前后观察问题")
    study.add_argument("id")
    study.add_argument("--date", default=date.today().isoformat())
    review = sub.add_parser("review", help="阶段事实与本人反思")
    review.add_argument("--start", required=True)
    review.add_argument("--end", required=True)
    review.add_argument("--went-well", default="")
    review.add_argument("--obstacles", default="")
    review.add_argument("--next-focus", default="")
    review.add_argument("--finalize", action="store_true")
    review.add_argument("--commit", action="store_true")
    review.add_argument("--output", type=Path)
    annual = sub.add_parser("annual", help="年度档案")
    annual.add_argument("year", type=int)
    annual.add_argument("--output", type=Path)
    backup = sub.add_parser("backup", help="导出包括长期流程及回收站的完整备份")
    backup.add_argument("output", type=Path)
    restore = sub.add_parser("restore", help="完整校验后合并恢复")
    restore.add_argument("input", type=Path)
    restore.add_argument("--commit", action="store_true")
    checkpoint = sub.add_parser("checkpoint", help="列出检查点，或--commit新建检查点")
    checkpoint.add_argument("--commit", action="store_true")
    recycle = sub.add_parser("recycle", help="查看回收站或恢复一条跑步")
    recycle.add_argument("--restore")
    recycle.add_argument("--revision", type=int)
    recycle.add_argument("--commit", action="store_true")
    history = sub.add_parser("history", help="查看稳定跑步编号的修改历史")
    history.add_argument("run_uid")
    revert = sub.add_parser("revert", help="以新版本恢复旧版跑步数据")
    revert.add_argument("run_uid")
    revert.add_argument("--change", required=True, type=int)
    revert.add_argument("--revision", required=True, type=int)
    revert.add_argument("--commit", action="store_true")
    sub.add_parser("health", help="只读完整性和关联检查")
    return root


def load_json(path, limit=CSV_MIB * MIB):
    try:
        return json.loads(read_limited(path, limit).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("输入不是允许大小的有效UTF-8 JSON") from None


def comma_values(value):
    return list(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))


def save_json(path, value):
    data = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    write_new(path, data)
    return {"saved": str(path), "bytes": len(data)}


def import_command(store, args):
    limit = GPX_MIB if args.format == "gpx" else CSV_MIB
    data = read_limited(args.input, limit * MIB)
    if args.format == "csv":
        mapping = load_json(args.mapping) if args.mapping else None
        rows = parse_mapped_csv(data, mapping, distance_unit=args.distance_unit, duration_unit=args.duration_unit,
                                step_unit=args.step_unit, date_format=args.date_format)
    elif args.format == "gpx":
        rows = [gpx_draft(preview) for preview in preview_gpx(data, args.utc_offset)]
    else:
        rows = parse_json_records(data, args.date)
    preview = preview_import(store, rows)
    if not args.commit:
        return preview
    return stage_import(store, rows, args.input.name, data) | {"notice": "仅暂存，尚未入库；请核对后运行inbox --batch ... --commit"}


def dispatch(store, args):
    command = args.command
    # Fail before a database mutation when the requested export already exists.
    output = getattr(args, "output", None)
    if output and output.exists():
        raise ValueError("输出文件已存在，请使用新文件名")
    if command == "status":
        return home_summary(store, args.date)
    if command == "list":
        return store.list_entities(args.kind, args.archived)
    if command == "save":
        payload = validate_entity(args.kind, load_json(args.input))
        if not args.commit:
            return {"kind": args.kind, "id": args.id, "revision": args.revision, "validated": payload, "will_write": False}
        ident, revision = store.save_entity(args.kind, payload, args.id, args.revision)
        return {"id": ident, "revision": revision}
    if command == "plan":
        return plan_progress(store, args.id, args.date)
    if command == "schedule":
        preview = preview_repeat(store, args.plan_id, title=args.title, weekdays=[int(v) for v in comma_values(args.weekdays)],
                                  target_km=args.km, target_minutes=args.minutes, purpose=args.purpose, note=args.note)
        return {"added_ids": commit_repeat(store, preview)} if args.commit else preview
    if command == "shift":
        preview = preview_move_pending(store, args.plan_id, args.start, args.end, args.days)
        if not args.commit:
            return preview
        create_checkpoint(store, "before_bulk_edit")
        return {"updated": commit_move_pending(store, preview)}
    if command == "match":
        return candidate_runs(store, store.get_entity(args.session_id, "session"), 7)
    if command == "complete":
        refs = comma_values(args.runs)
        entity = store.get_entity(args.session_id, "session")
        payload = validate_entity("session", entity["payload"] | {"run_uids": refs, "status": "done", "outcome": args.outcome})
        if not args.commit:
            return {"validated": payload, "expected_revision": args.revision}
        return {"updated": complete_session(store, args.session_id, refs, args.outcome, args.revision)}
    if command == "calendar":
        if args.output:
            data = export_calendar(sessions_between(store, args.start, args.end))
            write_new(args.output, data)
            return {"saved": str(args.output)}
        return agenda(store, args.start, args.end)
    if command == "import":
        return import_command(store, args)
    if command == "inbox":
        if not args.batch:
            if args.commit:
                raise ValueError("入库时必须明确指定--batch，不隐式处理所有批次")
            return pending_batches(store)
        preview = pending_preview(store, args.batch)
        if not args.commit:
            return preview
        create_checkpoint(store, "before_import")
        return commit_inbox(store, {r["entity_id"]: r["revision"] for r in preview["rows"]}, confirmed=True)
    if command == "search":
        rows = select_runs(store.enriched_runs(), load_json(args.filters) if args.filters else {"scope": "all"})
        if args.output:
            write_new(args.output, export_csv(rows))
            return {"saved": str(args.output), "matched": len(rows)}
        return [{"uid": r["uid"], "date": r["run_date"], "purpose": r["purpose"],
                 "distance_km": r["metrics"]["distance_km"], "tags": r["annotation"].get("tags", [])} for r in rows]
    if command == "tags":
        refs, tags = comma_values(args.runs), comma_values(args.tags)
        if not args.commit:
            return {"runs": refs, "tags": tags, "mode": args.mode, "will_write": False}
        create_checkpoint(store, "before_bulk_edit")
        return {"updated": batch_tags(store, refs, tags, args.mode)}
    if command == "bulk":
        value = int(args.value) if args.field == "effort" else args.value
        preview = preview_bulk_metadata(store, comma_values(args.runs), {args.field: value}, not args.overwrite)
        if not args.commit:
            return preview
        create_checkpoint(store, "before_bulk_edit")
        return {"changed": commit_bulk_metadata(store, preview)}
    if command == "quality":
        rows = store.enriched_runs()
        return {"missing": quality_queue(rows), "duplicates": duplicate_groups(rows)}
    if command == "gear":
        return gear_usage(store, args.date)
    if command == "study":
        return experiment_result(store, store.get_entity(args.id, "experiment")["payload"], args.date)
    if command == "review":
        reflections = {"went_well": args.went_well, "obstacles": args.obstacles, "next_focus": args.next_focus}
        payload = {"start_date": args.start, "end_date": args.end, **reflections, "status": "draft",
                   "snapshot": review_snapshot(store, args.start, args.end)}
        if args.commit:
            ident, revision = save_weekly_review(store, args.start, args.end, reflections, finalize=args.finalize)
            payload = store.get_entity(ident)["payload"]
        if args.output:
            write_new(args.output, review_markdown(payload).encode("utf-8"))
            return {"saved": str(args.output), "persisted": args.commit}
        return payload
    if command == "annual":
        result = annual_summary(store, args.year)
        return save_json(args.output, result) if args.output else result
    if command == "backup":
        write_new(args.output, export_longterm(store))
        return {"saved": str(args.output)}
    if command == "restore":
        data = read_limited(args.input, WORKSPACE_MIB * MIB)
        preview = preview_longterm(data)
        if not args.commit:
            return preview
        create_checkpoint(store, "before_restore")
        return import_longterm(store, data)
    if command == "checkpoint":
        return create_checkpoint(store) if args.commit else list_checkpoints(store)
    if command == "recycle":
        if args.restore and args.commit:
            return {"run_id": store.restore_run(args.restore, args.revision)}
        return [r for r in store.run_references(True) if r["deleted"]]
    if command == "history":
        return store.changes("run", args.run_uid)
    if command == "revert":
        if not args.commit:
            return {"run_uid": args.run_uid, "change_id": args.change, "expected_revision": args.revision}
        create_checkpoint(store, "before_bulk_edit")
        store.revert_run(args.run_uid, args.change, args.revision)
        return {"restored_as_new_version": True}
    if command == "health":
        return workspace_health(store)
    raise ValueError("未知命令")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = dispatch(LongTermStore(args.db), args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
