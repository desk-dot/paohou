"""Offline workspace administration. No model, Streamlit, API key or network required."""
import argparse
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys

from data_import import preview_csv, commit_csv
from training_analytics import overview, period_report
from workspace_backup import export_workspace, preview_backup, import_workspace
from workspace_store import WorkspaceStore
from upload_limits import CSV_MIB, WORKSPACE_MIB, MIB


def parser():
    root = argparse.ArgumentParser(description="跑后离线工作台：统计、导入与备份")
    root.add_argument("--db", type=Path, help="自定义SQLite位置；默认使用本机跑步日志")
    commands = root.add_subparsers(dest="command", required=True)
    summary = commands.add_parser("summary", help="输出全程记录统计")
    summary.add_argument("--start")
    summary.add_argument("--end")
    commands.add_parser("list", help="列出日期、目的、距离和配速")
    imports = commands.add_parser("import-csv", help="预览CSV；加--commit才写入")
    imports.add_argument("input", type=Path)
    imports.add_argument("--commit", action="store_true")
    backup = commands.add_parser("backup", help="备份整个工作台，不覆盖已有文件")
    backup.add_argument("output", type=Path)
    restore = commands.add_parser("restore", help="预览备份；加--commit才合并")
    restore.add_argument("input", type=Path)
    restore.add_argument("--commit", action="store_true")
    report = commands.add_parser("report", help="离线阶段报告，输出到终端或新文件")
    report.add_argument("--end", default=date.today().isoformat())
    report.add_argument("--days", type=int, default=28)
    report.add_argument("--output", type=Path)
    return root


def write_new(path, data):
    # Exclusive creation also protects against a check/write race and DB path collisions.
    with path.open("xb") as output:
        output.write(data)


def read_limited(path, limit):
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("输入文件超过允许大小")
    return data


def main(argv=None):
    args = parser().parse_args(argv)
    store = WorkspaceStore(args.db)
    try:
        if args.command == "summary":
            result = overview(store.list_runs(), args.start, args.end)
        elif args.command == "list":
            result = [{"id": r["id"], "date": r["run_date"], "purpose": r["purpose"],
                       "distance_km": r["metrics"]["distance_km"], "pace": r["metrics"]["average_pace"],
                       "scope": r["metrics"]["scope"]} for r in store.list_runs()]
        elif args.command == "import-csv":
            data = read_limited(args.input, CSV_MIB * MIB)
            result = {"added": commit_csv(store, data)} if args.commit else preview_csv(data)
        elif args.command == "backup":
            if args.output.resolve() == store.path.resolve():
                raise ValueError("备份输出不能与数据库同路径")
            data = export_workspace(store)
            write_new(args.output, data)
            result = {"saved": str(args.output), "bytes": len(data)}
        elif args.command == "restore":
            data = read_limited(args.input, WORKSPACE_MIB * MIB)
            result = import_workspace(store, data) if args.commit else preview_backup(data)
        else:
            text = period_report(store.list_runs(), args.end, args.days)
            if args.output:
                write_new(args.output, text.encode("utf-8"))
                result = {"saved": str(args.output)}
            else:
                print(text)
                return 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
