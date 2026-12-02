"""Persistent multi-file import workflow with mapping, correction and explicit confirmation."""
import hashlib
import json
import streamlit as st

from import_workbench import (FIELDS, inspect_csv, parse_mapped_csv, parse_json_records, preview_import,
                              stage_import, pending_batches, pending_preview, commit_inbox, dismiss_inbox, export_inbox)
from longterm_backup import create_checkpoint
from longterm_ui_common import table, success, select_entity
from upload_limits import CSV_MIB, check_size
from activity_files import GPX_MIB, preview_gpx, gpx_draft

FIELD_LABELS = {"run_date": "日期", "distance": "距离", "duration": "用时", "purpose": "目的",
                "effort": "主观用力", "route": "路线", "weather": "天气", "cadence": "平均步频",
                "step_length": "单步步幅", "elevation_gain": "累计爬升"}


def preview_table(preview):
    table([{"行": row.get("line"), "日期": row["metadata"].get("run_date"),
            "距离km": row["record"].get("total_distance_km"), "用时秒": row["record"].get("total_duration_s"),
            "校验": "通过" if row["inspection"]["valid"] else row["inspection"]["error"],
            "已有相同记录": bool(row["inspection"]["duplicate_uid"]), "批内重复": row["duplicate_in_batch"]}
           for row in preview["rows"]], "待导入记录、错误与重复情况")
    st.caption(f"共{preview['count']}条；无效{preview['invalid']}条；已有记录{preview['existing']}条；批内重复{preview['repeated']}条。")


def upload_csv(store):
    uploaded = st.file_uploader("待核对CSV", type=["csv"], max_upload_size=CSV_MIB, key="inbox_csv")
    if uploaded is None:
        return
    data = uploaded.getvalue()
    inspected = inspect_csv(data)
    table(inspected["sample"], "CSV前五行，用于核对列映射和单位")
    digest = hashlib.sha256(data).hexdigest()
    with st.form("mapping_" + digest):
        st.write("把文件列对应到跑后字段；没有的可留空。")
        mapping = {}
        options = ["", *inspected["headers"]]
        columns = st.columns(2)
        for index, field in enumerate(FIELDS):
            with columns[index % 2].container():
                default = inspected["mapping"].get(field, "")
                mapping[field] = st.selectbox(FIELD_LABELS[field] + "对应列", options, index=options.index(default),
                                              format_func=lambda value: value or "未提供", key=digest + "_map_" + field)
        distance_unit = st.selectbox("距离原始单位", ["km", "m"])
        duration_unit = st.selectbox("用时原始格式", ["clock", "seconds", "minutes"],
                                    format_func=lambda value: {"clock": "秒数或分:秒/时:分:秒", "seconds": "秒", "minutes": "分钟（允许小数）"}[value])
        step_unit = st.selectbox("单步步幅原始单位", ["m", "cm"])
        date_format = st.selectbox("日期原始格式", ["ISO", "slash", "day_first"],
                                  format_func=lambda value: {"ISO": "YYYY-MM-DD", "slash": "YYYY/MM/DD", "day_first": "DD/MM/YYYY"}[value])
        if st.form_submit_button("按以上映射预览"):
            rows = parse_mapped_csv(data, mapping, distance_unit=distance_unit, duration_unit=duration_unit,
                                    step_unit=step_unit, date_format=date_format)
            st.session_state.inbox_upload_preview = {"digest": digest, "rows": rows, "source": uploaded.name}
    pending = st.session_state.get("inbox_upload_preview")
    if pending and pending["digest"] == digest:
        preview_table(preview_import(store, pending["rows"]))
        st.caption("这是上次点击预览的映射结果。更改映射后请重新预览；暂存不会写入跑步日志。")
        if st.button("把以上预览加入待核对区", key="stage_csv"):
            result = stage_import(store, pending["rows"], pending["source"], data)
            st.session_state.pop("inbox_upload_preview", None)
            success(f"已暂存{result['staged']}条，关闭页面后仍可继续核对。")


def upload_json(store):
    uploaded = st.file_uploader("单次或批量JSON文件", type=["json"], accept_multiple_files=True,
                                max_upload_size=CSV_MIB, key="inbox_json")
    default_date = st.text_input("文件缺少日期时使用（可留空稍后补）", key="import_default_date")
    if not uploaded:
        return
    if len(uploaded) > 20:
        st.error("一次最多20个文件。")
        return
    check_size(sum(file.size for file in uploaded), 20, "本批文件总大小")
    previews = []
    for file in uploaded:
        rows = parse_json_records(file.getvalue(), default_date)
        previews.append((file, rows))
    if sum(len(rows) for _, rows in previews) > 1000:
        raise ValueError("合计最多1000条记录，请分批导入")
    all_rows = [row for _, rows in previews for row in rows]
    preview_table(preview_import(store, all_rows))
    if st.button("将这些JSON加入待核对区", key="stage_json"):
        # One atomic batch even for multiple source files.
        source = "、".join(file.name for file, _ in previews)[:130]
        data = b"".join(file.getvalue() for file, _ in previews)
        result = stage_import(store, all_rows, source, data)
        success(f"已暂存{result['staged']}条，尚未写入跑步日志。")


def edit_draft(store, entity):
    payload = entity["payload"]
    raw, metadata = payload["record"], payload["metadata"]
    prefix = "draft_" + entity["id"] + str(entity["revision"])
    st.caption("来源：" + payload["source"])
    with st.form(prefix):
        stamp = st.text_input("跑步日期YYYY-MM-DD", value=metadata.get("run_date", ""))
        labels = {"total_distance_km": "总距离km", "total_duration_s": "总用时秒", "cadence_spm": "平均步频",
                  "step_length_m": "单步步幅米", "elevation_gain_m": "累计爬升米"}
        values = {}
        cols = st.columns(2)
        for index, (field, label) in enumerate(labels.items()):
            with cols[index % 2].container():
                value = raw.get(field)
                values[field] = st.text_input(label, value="" if value is None else str(value), key=prefix + field).strip() or None
        purpose = st.text_input("训练目的", value=metadata.get("purpose", "未标注"))
        route = st.text_input("路线", value=metadata.get("route", ""))
        weather = st.text_input("天气", value=metadata.get("weather", ""))
        effort = st.text_input("主观用力1到10（可空）", value="" if metadata.get("effort") is None else str(metadata["effort"]))
        warnings = raw.get("uncertainties", [])
        notes = st.text_area("待核对说明", value="\n".join(str(v) for v in warnings) if isinstance(warnings, list) else str(warnings))
        if raw.get("splits"):
            st.caption("这条记录带有分段，当前保留原分段；若需逐段修改，可在正式入库后载入本次复盘。")
        if st.form_submit_button("保存待核对修订"):
            corrected = raw | values | {"uncertainties": [line for line in notes.splitlines() if line.strip()]}
            changed = payload | {"record": corrected,
                "metadata": {"run_date": stamp, "purpose": purpose, "route": route, "weather": weather,
                             "effort": int(effort) if effort.strip() else None}}
            store.save_entity("inbox", changed, entity["id"], entity["revision"])
            success("修订已暂存，请再次核对校验结果后确认入库。")


def inbox_page(store):
    st.header("导入待核对")
    st.caption("文件 → 单位/列映射 → 暂存 → 人工修订 → 校验与重复核对 → 确认入库。关闭后可继续。")
    source = st.selectbox("当前步骤", ["核对已暂存记录", "导入CSV", "导入JSON", "离线GPX轨迹"], key="inbox_mode")
    if source == "离线GPX轨迹":
        upload_gpx(store)
        return
    if source == "导入CSV":
        upload_csv(store)
        return
    if source == "导入JSON":
        upload_json(store)
        return
    batches = pending_batches(store)
    if not batches:
        st.info("待核对区为空。选择导入CSV或JSON开始；无需模型接口。")
        return
    by_id = {batch["batch_id"]: batch for batch in batches}
    batch_id = st.selectbox("导入批次", list(by_id),
                            format_func=lambda ref: f"{by_id[ref]['created_at'][:10]} · 待核对{by_id[ref]['pending']} / 已入库{by_id[ref]['committed']} · {ref[:6]}")
    preview = pending_preview(store, batch_id)
    preview_table(preview)
    entities = [e for e in store.list_entities("inbox") if e["payload"]["batch_id"] == batch_id and e["payload"]["status"] == "pending"]
    if entities:
        entity = select_entity("选择一条核对或修订", entities, "draft_select",
                               lambda e: f"{e['payload']['metadata']['run_date'] or '缺日期'} · {e['payload']['source']}")
        if entity:
            with st.expander("修订所选记录", expanded=True):
                edit_draft(store, entity)
        mapping = {e["id"]: e for e in entities}
        selected = st.multiselect("本次要处理的记录", list(mapping), default=list(mapping),
                                  format_func=lambda ident: mapping[ident]["payload"]["source"], key="inbox_selected_" + batch_id)
        confirm = st.checkbox("我已核对所选日期、单位和数值，确认入库；重复项复用已有日志", key="inbox_confirm")
        if st.button("确认所选记录入库", disabled=not selected or not confirm, key="inbox_commit"):
            create_checkpoint(store, "before_import")
            result = commit_inbox(store, {ident: mapping[ident]["revision"] for ident in selected}, confirmed=confirm)
            success(f"新增{result['added']}条，复用已有或批内重复{result['reused']}条；未覆盖已有背景。")
        with st.expander("忽略无需入库的记录"):
            reason = st.text_input("忽略原因", key="inbox_dismiss_reason")
            if st.button("将所选记录标为忽略", disabled=not selected or not reason.strip(), key="inbox_dismiss"):
                dismiss_inbox(store, {ident: mapping[ident]["revision"] for ident in selected}, reason)
                success("已保留忽略原因，不影响正式跑步日志。")
    st.download_button("下载本批处理流水", export_inbox(store, batch_id), file_name="paohou-import-audit.json", mime="application/json")


def upload_gpx(store):
    st.caption("从运动应用或运动表自行导出GPX后在本机处理，无需API。只暂存汇总和可选分段，坐标不写入数据库。")
    uploaded = st.file_uploader("上传已记录轨迹GPX", type=["gpx"], max_upload_size=GPX_MIB, key="gpx_upload")
    offset = st.number_input("跑步日期所用UTC偏移小时", min_value=-12, max_value=14, value=8, key="gpx_offset")
    if uploaded is None:
        return
    previews = preview_gpx(uploaded.getvalue(), offset)
    index = st.selectbox("选择文件中的轨迹", range(len(previews)), format_func=lambda i: f"轨迹{i + 1} · {previews[i]['date'] or '缺日期'}")
    preview = previews[index]
    table([{"估算距离km": preview["distance_km"], "总历时秒": preview["elapsed_seconds"],
            "点数": preview["point_count"], "轨迹段数": preview["segment_count"], "长采样间隔数": preview["gap_count"]}],
          "GPX本机解析出的距离和时间口径")
    for warning in preview["warnings"]:
        st.warning(warning)
    choice = st.selectbox("确认用时口径", ["elapsed", "manual"],
                          format_func=lambda c: "含暂停总历时" if c == "elapsed" else "人工填写已确认用时")
    seconds = st.number_input("人工确认用时秒", min_value=1.0, value=930.0, disabled=choice != "manual", key="gpx_seconds")
    splits = st.checkbox("保留估算1km分段（仅单段连续轨迹且使用总历时）", value=False, key="gpx_splits")
    if splits:
        table(preview["splits"], "按轨迹距离插值估算的分段")
    if st.button("将所选轨迹摘要加入待核对区", key="stage_gpx"):
        row = gpx_draft(preview, duration_choice=choice, confirmed_seconds=seconds, include_splits=splits)
        stage_import(store, [row], uploaded.name + "（轨迹估算）", uploaded.getvalue())
        success("GPX汇总已暂存；请核对日期和用时，再确认入库。坐标没有保存。")
