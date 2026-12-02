"""Daily notes, equipment and reviewable batch organization screens."""
from datetime import date
import json
import streamlit as st

from data_import import export_csv
from longterm_models import SURFACES
from longterm_ui_common import (table, success, select_entity, tags_input, optional_number,
                                day_input, archive_controls, evidence_download)
from longterm_backup import create_checkpoint
from personal_insights import journal_summary, journal_alignment
from run_organizer import (select_runs, search_summary, quality_queue, duplicate_groups, near_duplicates,
                           preview_bulk_metadata, commit_bulk_metadata, batch_tags, gear_usage,
                           mark_gear_checked, merge_duplicate_runs, change_diff)


def journal_page(store):
    st.header("每日记录")
    st.caption("补记时间、精力与背景，给以后复盘留下线索。留空表示未知，不生成健康或恢复评分。")
    stamp = day_input("记录日期", date.today().isoformat(), "journal_date")
    existing = next((e for e in store.list_entities("journal") if e["payload"]["date"] == stamp), None)
    payload = existing["payload"] if existing else {}
    prefix = "journal_" + stamp + str(existing["revision"] if existing else 0)
    with st.form(prefix):
        cols = st.columns(2)
        with cols[0]:
            sleep = optional_number("自记睡眠小时", payload.get("sleep_hours"), prefix + "_sleep", 0, 24)
            energy = st.selectbox("自评精力", [None, 1, 2, 3, 4, 5], index=payload.get("energy") or 0,
                                 format_func=lambda n: "未填写" if n is None else f"{n} / 5")
        with cols[1]:
            available = optional_number("今天可支配分钟", payload.get("available_minutes"), prefix + "_available", 0, 1440, True)
            tags = tags_input("当天标签", payload.get("tags", []), prefix + "_tags")
        note = st.text_area("当天背景和感受", value=payload.get("note", ""), height=120)
        if st.form_submit_button("保存每日记录"):
            store.save_entity("journal", {"date": stamp, "sleep_hours": sleep, "energy": energy,
                "available_minutes": available, "note": note, "tags": tags}, existing["id"] if existing else None,
                existing["revision"] if existing else None)
            success("每日记录已保存。是否允许Agent使用摘要，可在使用偏好中选择。")
    if existing:
        archive_controls(store, existing, prefix)
    st.subheader("回看一段时间")
    start = day_input("回看起始", date.today().replace(day=1).isoformat(), "journal_summary_start")
    end = day_input("回看结束", date.today().isoformat(), "journal_summary_end")
    summary = journal_summary(store, start, end)
    st.write(f"已填写 {summary['recorded_days']} / {summary['calendar_days']} 天")
    table([{"指标": name, "有效天数": summary[field]["n"], "中位数": summary[field]["median"]}
           for field, name in (("sleep_hours", "自记睡眠小时"), ("energy", "自评精力"), ("available_minutes", "可支配分钟"))],
          "每日记录的缺失情况和描述性统计")
    st.caption(summary["limit"])
    with st.expander("自记背景与跑步记录按日期对照"):
        if st.button("计算本期对照", key="journal_align"):
            result = journal_alignment(store, start, end)
            table([{"组别": result[side + "_label"], "有效跑步": result[side]["distribution"]["n"],
                    "配速中位数秒/km": result[side]["distribution"]["median"]} for side in ("left", "right")],
                  "自评精力分组下的已记录配速")
            for warning in result["warnings"]:
                st.warning(warning)
            st.caption(result["limit"])
            evidence_download("下载这次对照证据", result, "journal-alignment.json", "journal_alignment_export")


def gear_form(store, entity=None):
    payload = entity["payload"] if entity else {}
    prefix = "gear_" + (entity["id"] + str(entity["revision"]) if entity else "new")
    with st.form(prefix):
        name = st.text_input("装备名称", value=payload.get("name", ""))
        categories = ["shoe", "watch", "other"]
        category = st.selectbox("装备类型", categories, index=categories.index(payload.get("category", "shoe")),
                                format_func=lambda c: {"shoe": "跑鞋", "watch": "运动表", "other": "其他"}[c])
        purchase = st.text_input("购入日期（可空，YYYY-MM-DD）", value=payload.get("purchase_date", ""))
        retired = st.text_input("停用日期（可空，YYYY-MM-DD）", value=payload.get("retired_date", ""))
        initial = st.number_input("录入前已有公里数", min_value=0.0, max_value=100000.0, value=float(payload.get("initial_km", 0)))
        interval = optional_number("自行设置检查间隔km（可空）", payload.get("check_every_km"), prefix + "_interval", 1, 100000)
        note = st.text_area("装备备注", value=payload.get("note", ""))
        if st.form_submit_button("保存装备"):
            store.save_entity("gear", {"name": name, "category": category, "purchase_date": purchase,
                "retired_date": retired, "initial_km": initial, "check_every_km": interval,
                "last_checked_km": payload.get("last_checked_km", 0), "note": note},
                entity["id"] if entity else None, entity["revision"] if entity else None)
            success("装备已保存；到数据整理页把实际跑步与装备关联。")


def gear_page(store):
    st.header("装备管理")
    st.caption("记录跑鞋等装备的使用公里数和自己的检查节点，不设通用报废阈值。")
    with st.expander("添加装备"):
        gear_form(store)
    usage = gear_usage(store, date.today().isoformat())
    table([{"装备": g["name"], "已停用": g["retired"], "已关联次数": g["run_count"],
            "已记录km": g["recorded_km"], "含录入前累计km": g["total_km"], "达到自定检查点": g["check_due"]}
           for g in usage if not g["archived"]], "装备累计使用与自定检查提醒")
    entity = select_entity("选择装备", store.list_entities("gear"), "selected_gear")
    if entity is None:
        return
    item = next(row for row in usage if row["id"] == entity["id"])
    st.caption(item["limit"])
    if item["outside_dates"]:
        st.warning(f"有{len(item['outside_dates'])}条关联跑步在购入/停用区间外，请核对日期或关联。")
    with st.expander("编辑装备"):
        gear_form(store, entity)
    note = st.text_input("本次检查记录", key="gear_check_note")
    if st.button("记录我已检查此装备", key="gear_checked"):
        mark_gear_checked(store, entity["id"], date.today().isoformat(), note)
        success("检查节点已记录。")
    archive_controls(store, entity, "equipment_" + entity["id"])


def filter_controls(store, key="organize", defaults=None):
    defaults = defaults or {}
    rows = store.enriched_runs()
    with st.expander("筛选记录", expanded=True):
        cols = st.columns(2)
        with cols[0]:
            start = st.text_input("起始日期（可空）", value=defaults.get("start", ""), key=key + "_start")
            low = optional_number("最短km（可空）", defaults.get("min_km"), key + "_min", 0, 10000)
            purpose = st.text_input("训练目的精确匹配（可空）", value=defaults.get("purpose", ""), key=key + "_purpose")
        with cols[1]:
            end = st.text_input("结束日期（可空）", value=defaults.get("end", ""), key=key + "_end")
            high = optional_number("最长km（可空）", defaults.get("max_km"), key + "_max", 0, 10000)
            route = st.text_input("路线包含文字（可空）", value=defaults.get("route", ""), key=key + "_route")
        tags = tags_input("筛选标签", defaults.get("tags", []), key + "_tags")
        mode = st.selectbox("标签匹配方式", ["all", "any"], index=0 if defaults.get("tag_mode", "all") == "all" else 1,
                            format_func=lambda value: "包含全部" if value == "all" else "包含任一", key=key + "_tag_mode")
        favorite = st.checkbox("只看收藏", value=defaults.get("favorite_only", False), key=key + "_favorite")
        scopes = ["all", "full", "partial"]
        scope = st.selectbox("统计口径筛选", scopes, index=scopes.index(defaults.get("scope", "all")),
                             format_func=lambda s: {"all": "全部（统计时仍分开）", "full": "仅全程", "partial": "仅部分分段"}[s], key=key + "_scope")
        surfaces = ["", *SURFACES]
        surface = st.selectbox("场地筛选", surfaces, index=surfaces.index(defaults.get("surface", "")),
                               format_func=lambda s: s or "全部场地", key=key + "_surface")
    filters = {"start": start, "end": end, "min_km": low, "max_km": high, "purpose": purpose, "route": route,
               "tags": tags, "tag_mode": mode, "favorite_only": favorite, "scope": scope, "surface": surface}
    return select_runs(rows, filters), filters


def annotate_form(store, row):
    payload = row.get("annotation", {})
    existing = next((e for e in store.list_entities("annotation") if e["payload"]["run_uid"] == row["uid"]), None)
    revision = existing["revision"] if existing else 0
    prefix = "annotation_" + row["uid"] + str(revision)
    gear = {e["id"]: e for e in store.list_entities("gear", True)}
    if store.profile()["preferred_tags"]:
        st.caption("常用标签：" + "、".join(store.profile()["preferred_tags"]))
    with st.form(prefix):
        tags = tags_input("跑步标签", payload.get("tags", []), prefix + "_tags")
        selected_gear = st.multiselect("使用的装备", list(gear), default=[g for g in payload.get("gear_ids", []) if g in gear],
                                      format_func=lambda ident: gear[ident]["payload"]["name"] + ("（已归档）" if gear[ident]["archived"] else ""))
        surface = st.selectbox("实际场地类型", SURFACES, index=SURFACES.index(payload.get("surface", "未知")))
        favorite = st.checkbox("收藏这次跑步", value=payload.get("favorite", False))
        note = st.text_area("跑后备注", value=payload.get("note", ""))
        if st.form_submit_button("保存标签与备注"):
            store.annotate(row["uid"], expected_revision=revision, tags=tags, gear_ids=selected_gear,
                           surface=surface, favorite=favorite, note=note)
            success("标签、装备关联和备注已保存。")


def organizer_page(store):
    st.header("数据整理")
    mode = st.selectbox("整理任务", ["筛选与标签", "缺项补记", "重复核对", "修改历史"], key="organizer_mode")
    if mode == "重复核对":
        duplicates_page(store)
        return
    if mode == "修改历史":
        history_page(store)
        return
    if mode == "缺项补记":
        issues = quality_queue(store.enriched_runs())
        table([{"日期": r["date"], "编号": r["uid"][:8], "问题": "；".join(r["issues"])} for r in issues], "需要人工补记的数据缺项")
    collections = store.list_entities("collection")
    mapping = {e["id"]: e for e in collections}
    collection_id = st.selectbox("使用已保存筛选", [None, *mapping], format_func=lambda ident: "自定义筛选" if ident is None else mapping[ident]["payload"]["name"], key="organizer_collection")
    defaults = mapping[collection_id]["payload"]["filters"] if collection_id else {}
    rows, filters = filter_controls(store, "organize_" + str(collection_id), defaults)
    summary = search_summary(store.enriched_runs(), filters)
    st.write(f"匹配{len(rows)}条；其中全程累计{summary['summary']['distance_km']:.2f}km。")
    table([{"日期": r["run_date"], "目的": r["purpose"], "路线": r["route"], "距离km": r["metrics"]["distance_km"],
            "标签": "、".join(r["annotation"].get("tags", [])), "收藏": r["annotation"].get("favorite", False)} for r in rows], "筛选后的跑步记录")
    st.download_button("导出筛选结果CSV（仅全程）", export_csv(rows), file_name="paohou-filtered.csv", mime="text/csv")
    with st.form("save_collection_form"):
        name = st.text_input("把当前筛选保存为", placeholder="例如：操场轻松跑")
        if st.form_submit_button("保存筛选收藏集"):
            store.save_entity("collection", {"name": name, "filters": filters})
            success("筛选已保存；以后自动反映新入库记录。")
    if not rows:
        return
    run_map = {r["uid"]: r for r in rows}
    chosen = st.selectbox("选择一条编辑标签与装备", list(run_map),
                          format_func=lambda ref: f"{run_map[ref]['run_date']} · {run_map[ref]['metrics']['distance_km']}km · #{run_map[ref]['id']}")
    annotate_form(store, run_map[chosen])
    with st.expander("批量补记或调整标签"):
        bulk_editor(store, run_map)


def bulk_editor(store, run_map):
    selected = st.multiselect("选择本批记录", list(run_map),
                             format_func=lambda ref: f"{run_map[ref]['run_date']} · #{run_map[ref]['id']}", key="bulk_records")
    operation = st.selectbox("本批操作", ["补记背景", "调整标签"], key="bulk_operation")
    if operation == "调整标签":
        tags = tags_input("批量标签", [], "bulk_tags")
        mode = st.selectbox("标签操作", ["add", "remove", "replace"], format_func=lambda s: {"add": "添加", "remove": "移除", "replace": "替换全部"}[s])
        confirm = st.checkbox("确认所选记录和标签变更", key="bulk_tags_confirm")
        if st.button("应用标签变更", disabled=not confirm or not selected, key="bulk_tags_commit"):
            create_checkpoint(store, "before_bulk_edit")
            batch_tags(store, selected, tags, mode)
            success("批量标签已更新，修改前备份已保存。")
        return
    with st.form("bulk_metadata_form"):
        field = st.selectbox("要补记的字段", ["purpose", "route", "weather", "effort"],
                             format_func=lambda s: {"purpose": "训练目的", "route": "路线", "weather": "天气", "effort": "主观用力"}[s])
        value = st.text_input("要填写的内容")
        missing_only = st.checkbox("只填原本缺失的值", value=True)
        if st.form_submit_button("预览背景修改"):
            if field == "effort":
                value = int(value) if value.strip() else None
            st.session_state.bulk_preview = preview_bulk_metadata(store, selected, {field: value}, missing_only)
    preview = st.session_state.get("bulk_preview")
    if preview:
        table([{"日期": r["before"]["run_date"], "修改前": json.dumps(r["before"], ensure_ascii=False),
                "修改后": json.dumps(r["after"], ensure_ascii=False)} for r in preview], "整批修改前后的预览")
        confirm = st.checkbox("按以上预览执行；已填写字段是否覆盖以预览为准", key="bulk_metadata_confirm")
        if st.button("确认批量保存", disabled=not confirm, key="bulk_metadata_commit"):
            create_checkpoint(store, "before_bulk_edit")
            count = commit_bulk_metadata(store, preview)
            st.session_state.pop("bulk_preview", None)
            success(f"更新{count}条背景；修改前备份与逐条版本均保留。")


def duplicates_page(store):
    rows = store.enriched_runs()
    groups = duplicate_groups(rows)
    st.caption("只把同一天、校验数值一致的记录列为可合并候选；你仍需确认是否是同一次跑步。")
    if groups:
        index = st.selectbox("重复候选组", range(len(groups)), format_func=lambda i: f"{groups[i]['date']} · {groups[i]['distance_km']}km · {len(groups[i]['uids'])}条")
        group = groups[index]
        table(group["metadata"], "重复候选的背景差异")
        keep = st.selectbox("保留哪条记录的数值和背景", group["uids"])
        st.warning(group["warning"])
        confirm = st.checkbox("我确认这些是重复导入的同一次跑步", key="merge_confirm")
        if st.button("合并此组并保留回收站副本", disabled=not confirm, key="merge_duplicates"):
            create_checkpoint(store, "before_merge")
            revisions = {r["uid"]: r["revision"] for r in rows}
            result = merge_duplicate_runs(store, keep, [ref for ref in group["uids"] if ref != keep], revisions)
            success(result["note"])
    else:
        st.success("没有同日期、同数值的重复候选。")
    with st.expander("相近但不能自动合并的记录"):
        table(near_duplicates(rows), "同日距离差不超过1%、用时差不超过5秒的记录候选")
        st.caption("阈值只是查找线索，不证明重复；请到档案逐条查看。")


def history_page(store):
    rows = store.enriched_runs()
    if not rows:
        st.info("还没有跑步记录；删除的记录可在备份与恢复页查看。")
        return
    mapping = {r["uid"]: r for r in rows}
    ident = st.selectbox("查看哪次跑步的修改历史", list(mapping),
                        format_func=lambda ref: f"{mapping[ref]['run_date']} · #{mapping[ref]['id']}")
    changes = store.changes("run", ident)
    table([{k: change[k] for k in ("id", "revision", "operation", "created_at")} for change in changes], "跑步各次修改的版本")
    if not changes:
        return
    selected = st.selectbox("查看版本差异", [change["id"] for change in changes])
    change = next(row for row in changes if row["id"] == selected)
    table(change_diff(change), "选中版本的字段修改前后对比")
    confirm = st.checkbox("确认把这次跑步数值恢复到该版本；旧报告保持原快照", key="run_revert_confirm")
    if st.button("恢复到所选版本", disabled=not confirm or change["after_json"] is None, key="run_revert"):
        create_checkpoint(store, "before_bulk_edit")
        store.revert_run(ident, selected, mapping[ident]["revision"])
        success("已作为一个新版本恢复，原修改历史仍保留。")
