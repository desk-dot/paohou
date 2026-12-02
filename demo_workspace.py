"""Create a synthetic, isolated end-to-end workspace without touching personal logs."""
import argparse
from datetime import date, timedelta
import json
import os
from pathlib import Path
import tempfile

from import_workbench import stage_import
from longterm_store import LongTermStore
from personal_insights import save_weekly_review
from planning import preview_repeat, commit_repeat, complete_session, candidate_runs
from workspace_service import offline_review

DEMO_FOCUS = "合成演示工作台：核对计划执行、记录背景并跟进下次观察；所有数值均为人工构造。"


def populate_demo(store, as_of):
    as_of = date.fromisoformat(as_of)
    beginning = as_of - timedelta(days=55)
    end = as_of + timedelta(days=14)
    iso = lambda stamp: stamp.isoformat()
    store.save_entity("profile", {"focus": DEMO_FOCUS, "preferred_tags": ["合成演示", "操场"],
                                  "default_purpose": "轻松跑"})
    gear_a, _ = store.save_entity("gear", {"name": "合成跑鞋A", "initial_km": 80, "check_every_km": 100})
    gear_b, _ = store.save_entity("gear", {"name": "合成跑鞋B", "initial_km": 10, "check_every_km": 150})
    plan_id, _ = store.save_entity("plan", {"name": "合成：自己的每周安排", "start_date": iso(beginning),
        "end_date": iso(end), "intent": "演示先安排、再录入、核对执行、写周复盘的完整流程；不是训练建议。"})
    preview = preview_repeat(store, plan_id, title="合成：跑步与复盘", weekdays=[1, 3, 6],
                             target_km=5, purpose="轻松跑", note="人工合成的固定安排，不代表推荐跑量")
    commit_repeat(store, preview)
    current = beginning
    index = 0
    while current <= as_of:
        if current.weekday() in (1, 3, 6):
            # One missed plan demonstrates that an absent log is not a diagnosis.
            if index != 5:
                distance = 5 if index % 4 else 3
                pace = 350 + (index % 5) * 5
                raw = {"total_distance_km": distance, "total_duration_s": distance * pace,
                       "cadence_spm": 166 + index % 5, "step_length_m": 0.98 + index % 3 * 0.01,
                       "splits": [{"distance_km": 1, "pace": f"{pace // 60}:{pace % 60:02d}"} for _ in range(distance)],
                       "uncertainties": ["人工合成演示记录，不是真实跑步，也不证明训练效果。"]}
                metadata = {"run_date": iso(current), "purpose": "轻松跑", "route": "合成操场",
                            "weather": "合成晴" if index % 3 else "", "effort": None if index % 5 == 0 else 3}
                if index in (0, 23):
                    run_id = offline_review(store, raw, metadata)["run_id"]
                else:
                    run_id = store.add(raw, **metadata)
                ref = store.uid_for_run(run_id)
                store.annotate(ref, tags=["合成演示", "操场"], gear_ids=[gear_a if index % 2 else gear_b],
                               surface="操场", favorite=index % 7 == 0, note="合成背景：课后记录")
                session = next(e for e in store.list_entities("session") if e["payload"]["date"] == iso(current))
                complete_session(store, session["id"], [ref], "合成：已核对本次日志", session["revision"])
            index += 1
        if (current - beginning).days % 2 == 0:
            store.save_entity("journal", {"date": iso(current), "sleep_hours": 7 + index % 3 / 2,
                "energy": 2 + index % 4, "available_minutes": 30, "tags": ["合成演示"], "note": "合成背景，不是真人日记"})
        current += timedelta(days=1)
    store.save_entity("collection", {"name": "合成：同操场约5km", "filters":
        {"route": "合成操场", "min_km": 4.9, "max_km": 5.1, "tags": ["合成演示"]}})
    store.save_entity("experiment", {"question": "合成：同操场约5km记录的前后配速中位数差多少？",
        "baseline_start": iso(beginning), "baseline_end": iso(as_of - timedelta(days=28)),
        "start_date": iso(as_of - timedelta(days=27)), "end_date": iso(as_of),
        "filters": {"min_km": 4.9, "max_km": 5.1, "route": "合成操场"}, "min_records": 3,
        "method": "核对同目的与相近距离，补记天气和体感；不作因果解释。"})
    save_weekly_review(store, iso(as_of - timedelta(days=13)), iso(as_of - timedelta(days=7)),
        {"went_well": "合成：保存了日志和执行关联", "obstacles": "合成：部分记录缺少天气与体感",
         "next_focus": "合成：下一次补记天气与主观用力"}, finalize=True)
    save_weekly_review(store, iso(as_of - timedelta(days=6)), iso(as_of),
        {"went_well": "合成草稿：继续核对本周执行", "next_focus": "请体验编辑草稿后定稿"})
    store.save_goal({"title": "合成：本期完整记录目标", "metric": "complete_records", "target": 10,
                     "start_date": iso(as_of - timedelta(days=27)), "end_date": iso(as_of)})
    store.add_observation("合成：补记下一次跑步的天气和体感", iso(as_of + timedelta(days=1)))
    stage_import(store, [{"line": 1, "record": {"total_distance_km": 0, "total_duration_s": 930},
        "metadata": {"run_date": iso(as_of), "purpose": "轻松跑", "route": "合成操场", "weather": "", "effort": None}}],
        "合成待核对示例：请把距离修订为2.5km")
    deleted = store.add({"total_distance_km": 1, "total_duration_s": 360},
                        run_date=iso(beginning - timedelta(days=1)), purpose="合成回收站示例")
    store.delete(deleted)
    return {"runs": len(store.list_runs()), "sessions": len(store.list_entities("session")),
            "journals": len(store.list_entities("journal")), "as_of": iso(as_of)}


def create_demo(path, as_of=None):
    path = Path(path).resolve()
    if path.exists():
        raise ValueError("演示数据库已存在，保留原内容；请选择一个新的文件名")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="paohou-demo-build-", dir=path.parent) as folder:
        source = Path(folder) / "runs.sqlite3"
        summary = populate_demo(LongTermStore(source), as_of or date.today().isoformat())
        # Atomic exclusive publication on the same volume; never replace an existing file.
        os.link(source, path)
    return summary | {"database": str(path), "synthetic": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description="在指定新数据库创建合成完整流程，已有文件不会覆盖")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--date", default=date.today().isoformat())
    args = parser.parse_args(argv)
    try:
        print(json.dumps(create_demo(args.db, args.date), ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        print(f"演示创建失败：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
