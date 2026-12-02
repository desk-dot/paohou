import hashlib
import io
import json
import os
from datetime import date
from pathlib import Path
import sqlite3

import pandas as pd
from PIL import Image, UnidentifiedImageError
import streamlit as st

from agent import compare_review, review_run
from investigation import start_case, run_case, export_case, case_markdown
from analysis_tools import calculate_metrics, compare_runs, local_review, pace_question_card, validate_record
from history_review import comparable_history, context_notes, offline_comparison_report, recent_pace
from history_store import DuplicateRunError, HistoryStore
from workspace_store import WorkspaceStore
from longterm_store import LongTermStore
from longterm_ui import SCREENS, render_longterm
from workspace_service import ensure_run, archive_review, new_investigation, advance_investigation
from workspace_ui import PAGES, render_workspace
from model_client import ModelClient, ModelError, extract_record
from model_setup import connection_settings
from upload_limits import (RECORD_MIB, HISTORY_MIB, IMAGE_MIB, IMAGE_BATCH_MIB,
                           check_size, check_images)

st.set_page_config(page_title="跑后 · Keep 跑步复盘", page_icon=":material/directions_run:", layout="wide")
for key, default in {"record": None, "version": 0, "report": None, "source": "",
                     "loaded_metadata": {}, "current_history_id": None}.items():
    st.session_state.setdefault(key, default)

history_store = LongTermStore()
try:
    history_rows = history_store.list_runs()
except (OSError, sqlite3.Error, ValueError) as exc:
    st.error(f"无法读取本机跑步日志：{exc}")
    history_rows = []

st.title("跑后 · 跑步复盘工作台")
if os.environ.get("PAOHOU_DEMO") == "1":
    st.info("当前是独立的合成演示工作台。数据全部为人工构造，不是真实训练证据；正常使用请关闭后双击 start-paohou.cmd。")
st.caption("记录跑步 · 长期追踪 · 带证据复盘 · 把观察带到下一次")

with st.sidebar:
    st.subheader("模型连接")
    base_url, api_key, vision_model, review_model = connection_settings()
    st.caption("清空会话不会删除已保存的跑步和报告；数据路径见导入与备份。")
    if st.button("清空本次会话", key="clear"):
        st.session_state.clear()
        st.rerun()


def load_record(record, source, *, metadata=None, history_id=None):
    st.session_state.record = record
    st.session_state.version += 1
    st.session_state.report = None
    st.session_state.source = source
    st.session_state.loaded_metadata = metadata or {}
    st.session_state.current_history_id = history_id


if st.session_state.get("navigate_to"):
    st.session_state.workspace_page = st.session_state.pop("navigate_to")
page = st.sidebar.selectbox("工作台", PAGES + list(SCREENS), key="workspace_page")
if page in SCREENS:
    render_longterm(page, history_store)
    st.stop()
if page != "本次复盘":
    render_workspace(page, history_store, (base_url, api_key, review_model))
    st.stop()


st.subheader("1 · 导入一次跑步")
confirmed_json = st.file_uploader("已有确认数据 JSON（无需截图或模型）", type=["json"], key="current_json",
                                  max_upload_size=RECORD_MIB, help="单条记录最多1 MiB。")
uploads = st.file_uploader("上传同一次跑步的总览、分段配速及步频/步幅截图", type=["png", "jpg", "jpeg", "webp"],
                           accept_multiple_files=True, max_upload_size=IMAGE_MIB,
                           help="最多6张，单张10 MiB、合计20 MiB。可同时提供总览与曲线图。")
st.caption("截图最多6张，单张10 MiB、合计20 MiB。曲线可提取定性观察；精确均值需图片上的明确汇总数字。")
upload_signature = hashlib.sha256(b"".join(f.getvalue() for f in uploads)).hexdigest()
if st.session_state.get("upload_signature") != upload_signature:
    st.session_state.upload_signature = upload_signature
    st.session_state.record = None
    st.session_state.report = None
    st.session_state.version += 1
if uploads:
    with st.expander("查看已上传截图"):
        for uploaded in uploads[:6]:
            try:
                st.image(uploaded.getvalue(), caption=uploaded.name, width="stretch", alt="待识别的 Keep 跑步记录截图")
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                st.warning("有一张文件无法作为图片预览，请移除后重新上传。")
consent = st.checkbox("允许将这些截图发送至上方填写的模型服务商进行识别", key=f"consent_{upload_signature}")
with st.container(horizontal=True):
    recognize = st.button("识别截图", type="primary", disabled=not uploads or not consent, key="recognize")
    demo = st.button("体验示例数据", key="demo")
    manual = st.button("手动录入", key="manual")
    load_json = st.button("载入确认 JSON", disabled=confirmed_json is None, key="load_json")
if demo:
    load_record(json.loads((Path(__file__).parent / "examples/demo.json").read_text(encoding="utf-8")), "人工构造示例 · 非真实跑步记录")
if manual:
    load_record({"splits": [], "uncertainties": []}, "手动录入")
if load_json and confirmed_json is not None:
    try:
        check_size(confirmed_json.size, RECORD_MIB, "单条确认数据")
        imported = json.loads(confirmed_json.getvalue().decode("utf-8-sig"))
        validate_record(imported)
        load_record(imported, "导入已确认 JSON · 请再次核对")
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        st.error(f"无法载入确认数据：{exc}")
if recognize and consent and uploads:
    try:
        client = ModelClient(base_url, api_key, vision_model)
        images = []
        check_images([(f.getvalue(), "") for f in uploads])
        for uploaded in uploads:
            data = uploaded.getvalue()
            with Image.open(io.BytesIO(data)) as img:
                mime = Image.MIME.get(img.format)
                img.verify()
            images.append((data, mime))
        with st.spinner("正在提取截图中的数据，请稍候…"):
            load_record(extract_record(client, images), "Keep 截图识别 · 请逐项核对")
    except ModelError as exc:
        st.error(str(exc))
    except ValueError as exc:
        st.error(str(exc))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        st.error("图片文件无法解码或尺寸过大。请重新截图或另存为PNG/JPEG后再上传；也可以手动录入。")

with st.expander(f"本机跑步日志（{len(history_rows)} 条）"):
    st.caption("记录仅保存在这台电脑，可加载、删除或导出备份。")
    if history_rows:
        st.dataframe(pd.DataFrame([{
            "日期": row["run_date"], "训练目的": row["purpose"],
            "距离（km）": round(row["metrics"]["distance_km"], 2),
            "均配速": row["metrics"]["average_pace"], "用力程度": row["effort"]
        } for row in history_rows]), hide_index=True, alt="本机已保存跑步的日期、目的、距离和配速")
        selected_id = st.selectbox(
            "选择历史记录", [row["id"] for row in history_rows],
            format_func=lambda run_id: next(
                f"{row['run_date']} · {row['purpose']} · {row['metrics']['distance_km']:.2f} km · {row['metrics']['average_pace']}/km"
                for row in history_rows if row["id"] == run_id), key="history_selection")
        selected_history = next(row for row in history_rows if row["id"] == selected_id)
        if st.button("载入为本次跑步", key="load_history"):
            load_record(selected_history["record"], "本机日志 · 请再次核对",
                        metadata=selected_history, history_id=selected_id)
        delete_confirmed = st.checkbox("确认删除选中记录", key="delete_history_confirm")
        if st.button("删除选中记录", disabled=not delete_confirmed, key="delete_history"):
            try:
                history_store.delete(selected_id)
                st.session_state.history_message = "已删除选中记录。"
                st.rerun()
            except (OSError, sqlite3.Error) as exc:
                st.error(f"删除失败：{exc}")
        st.download_button("下载全部历史备份 JSON", history_store.export_json(),
                           file_name="paohou-history.json", mime="application/json")
    backup_upload = st.file_uploader("导入跑后历史备份 JSON", type=["json"], key="history_backup", max_upload_size=HISTORY_MIB)
    if st.button("导入历史备份", disabled=backup_upload is None, key="import_history"):
        try:
            check_size(backup_upload.size, HISTORY_MIB, "历史备份")
            added = history_store.import_json(backup_upload.getvalue().decode("utf-8-sig"))
            st.session_state.history_message = f"导入完成，新增 {added} 条记录。"
            st.rerun()
        except (UnicodeDecodeError, ValueError, OSError, sqlite3.Error) as exc:
            st.error(f"导入失败：{exc}")
    if st.session_state.get("history_message"):
        st.success(st.session_state.history_message)
        st.session_state.history_message = None

if st.session_state.record is None:
    st.info("可手动录入、载入确认 JSON 或本机历史，也可使用合成示例；本地功能无需模型。")
    st.stop()

st.subheader("2 · 对照原图确认数据")
st.caption(st.session_state.source)
raw = st.session_state.record
if isinstance(raw.get("chart_observations"), list) and raw["chart_observations"]:
    with st.expander("曲线识别观察：请对照原图核对", expanded=True):
        for item in raw["chart_observations"]:
            if isinstance(item, dict):
                st.write(f"图{item.get('image', '?')}：{item.get('trend', '缺少趋势描述')}")
                st.caption(str(item.get("limitations", "来源待核对")))
        st.info("这些观察已放入下方核对说明，可修改或删除。它们不会被当作精确的步频、配速或心率数值。")
version = st.session_state.version
labels = {
    "total_distance_km": "总距离（km）", "total_duration_s": "总用时（秒）",
    "cadence_spm": "全程平均步频（步/分钟）", "step_length_m": "全程平均单步步幅（米/步）",
    "elevation_gain_m": "累计爬升（米）",
}
edited = {}
input_columns = st.columns(2)
for index, (key, label) in enumerate(labels.items()):
    with input_columns[index % 2].container():
        value = raw.get(key)
        edited[key] = st.text_input(label, value="" if value is None else str(value), key=f"{key}_{version}").strip() or None
st.caption("空白表示未知。用时填写秒，例如 31 分钟填 1860；步幅如显示 95 cm，应填 0.95。")
split_labels = {"distance_km": "本段距离（km）", "pace": "配速（分:秒/km）", "cadence_spm": "步频（步/分钟）", "step_length_m": "单步步幅（米/步）", "elevation_gain_m": "本段爬升（米）"}
rows = [{label: "" if row.get(key) is None else str(row[key]) for key, label in split_labels.items()}
        for row in raw.get("splits", []) if isinstance(row, dict)]
frame = pd.DataFrame(rows, columns=list(split_labels.values()), dtype=str)
table = st.data_editor(frame, num_rows="dynamic", hide_index=True, key=f"splits_{version}", alt="可核对和修改的逐段跑步数据")
st.caption("窄屏可在分段表内左右滑动查看全部列；全程汇总字段可在上方单独修改。")
edited["splits"] = []
for row in table.to_dict("records"):
    clean = {key: None if pd.isna(row[label]) or str(row[label]).strip() == "" else str(row[label]).strip()
             for key, label in split_labels.items()}
    if any(v is not None for v in clean.values()):
        edited["splits"].append(clean)
uncertainties = raw.get("uncertainties", [])
if not isinstance(uncertainties, list):
    uncertainties = [str(uncertainties)]
notes = st.text_area("识别疑点与核对说明（确认解决后可修改）", value="\n".join(str(x) for x in uncertainties), key=f"notes_{version}")
edited["uncertainties"] = [x for x in notes.splitlines() if x.strip()]
context = st.text_area("补充背景（可选）", placeholder="本次跑步目的、体感、近期训练量、天气或停顿情况", key=f"context_{version}")
st.subheader("本次跑步背景")
st.caption("背景保存在本机日志中；启动调查 Agent 后，背景和检索到的历史摘要会发送到你配置的模型服务。")
loaded_metadata = st.session_state.loaded_metadata
date_default = date.fromisoformat(loaded_metadata["run_date"]) if loaded_metadata.get("run_date") else date.today()
run_day = st.date_input("跑步日期", value=date_default, key=f"run_date_{version}")
purpose_options = ["未标注", "轻松跑", "节奏跑", "间歇训练", "长距离", "恢复跑", "比赛", "其他"]
purpose_default = loaded_metadata.get("purpose", history_store.profile()["default_purpose"])
purpose = st.selectbox("训练目的", purpose_options,
                       index=purpose_options.index(purpose_default) if purpose_default in purpose_options else 0,
                       key=f"purpose_{version}")
effort_options = [None] + list(range(1, 11))
effort_default = loaded_metadata.get("effort")
effort = st.selectbox("主观用力（1–10，可留空）", effort_options,
                      index=effort_options.index(effort_default) if effort_default in effort_options else 0,
                      format_func=lambda value: "未填写" if value is None else str(value),
                      key=f"effort_{version}")
with st.container(horizontal=True):
    route = st.text_input("路线或场地（可选）", value=loaded_metadata.get("route", ""), key=f"route_{version}")
    weather = st.text_input("天气（可选）", value=loaded_metadata.get("weather", ""), key=f"weather_{version}")
metadata = {"run_date": run_day.isoformat(), "purpose": purpose, "effort": effort,
            "route": route, "weather": weather}
signature = hashlib.sha256(json.dumps([edited, context, metadata, base_url, review_model], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
try:
    record = validate_record(edited)
    metrics = calculate_metrics(record)
except ValueError as exc:
    st.error(str(exc))
    st.stop()
with st.container(horizontal=True):
    st.metric("统计距离", f"{metrics['distance_km']:.2f} km")
    st.metric("平均配速", metrics["average_pace"] + " /km")
    st.metric("统计用时", f"{metrics['duration_s'] / 60:.1f} 分钟")
st.caption("统计口径：" + metrics["scope"])
for warning in metrics["warnings"]:
    st.warning(warning)
if record["splits"]:
    chart = pd.DataFrame([{"分段": i, "配速（秒/km，越低越快）": s["pace_s_per_km"]} for i, s in enumerate(record["splits"], 1)])
    st.line_chart(chart, x="分段", y="配速（秒/km，越低越快）", alt="各分段配速，数值越低表示速度越快")

confirmed = st.checkbox("我已对照原图核对数据，并了解以上缺失或不一致提示", key=f"confirmed_{signature}_{version}")
st.subheader("3 · 保存并生成复盘")
st.caption("确认后点击生成复盘或开始调查，会自动保存本次跑步；成功生成的报告自动进入报告中心。")
if confirmed:
    save_label = "更新本机跑步日志" if st.session_state.current_history_id is not None else "保存到本机跑步日志"
    if st.button(save_label, key="save_history"):
        try:
            if st.session_state.current_history_id is None:
                st.session_state.current_history_id = history_store.add(edited, **metadata)
                st.session_state.history_message = "已保存本次跑步到本机日志。"
            else:
                history_store.update(st.session_state.current_history_id, edited, **metadata)
                st.session_state.history_message = "已更新本机日志中的这次跑步。"
            st.rerun()
        except DuplicateRunError as exc:
            st.info(str(exc))
        except (ValueError, OSError, sqlite3.Error) as exc:
            st.error(f"保存失败：{exc}")
    st.download_button("下载本次确认数据 JSON", json.dumps(edited, ensure_ascii=False, indent=2),
                       file_name="confirmed-run.json", mime="application/json")
st.caption("AI 复盘会将确认后的数据与补充背景发送给模型服务商。本地规则复盘不访问网络。")
with st.container(horizontal=True):
    local = st.button("生成本地复盘", disabled=not confirmed, key="local")
    online = st.button("生成 AI 复盘", type="primary", disabled=not confirmed, key="online")
if local and confirmed:
    try:
        text = local_review(metrics)
        trace = [{"step": "local_analysis", "result": metrics}]
        run_id, report_id = archive_review(history_store, raw=edited, metadata=metadata,
                                           text=text, trace=trace, kind="local",
                                           run_id=st.session_state.current_history_id)
        st.session_state.current_history_id = run_id
        st.session_state.report = {"signature": signature, "text": text, "trace": trace}
        st.success("本次跑步和复盘报告已自动保存。")
    except (ValueError, OSError, sqlite3.Error) as exc:
        st.error(f"保存失败：{exc}")
if online and confirmed:
    try:
        st.session_state.current_history_id = ensure_run(history_store, edited, metadata, st.session_state.current_history_id)
        with st.spinner("正在调用分析工具并生成复盘…"):
            text, trace = review_run(ModelClient(base_url, api_key, review_model), edited, context)
        archive_review(history_store, raw=edited, metadata=metadata, text=text, trace=trace,
                       kind="ai", run_id=st.session_state.current_history_id, model=review_model)
        st.session_state.report = {"signature": signature, "text": "# AI 跑步复盘（请结合体感判断）\n\n" + text, "trace": trace}
        st.success("跑步和AI报告已保存到本机。")
    except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
        st.error(str(exc))
        st.session_state.report = None
result = st.session_state.report
if result and result["signature"] == signature and confirmed:
    st.markdown(result["text"])
    st.download_button("下载复盘 Markdown", result["text"], file_name="running-review.md", mime="text/markdown")
    with st.expander("查看分析执行记录"):
        st.json(result["trace"])
        st.download_button("下载执行记录", json.dumps(result["trace"], ensure_ascii=False, indent=2), file_name="agent-trace.json", mime="application/json")

st.subheader("4 · 对照本机历史")
st.caption("自动筛选距离相差不超过较短距离 10%、统计口径一致的历史记录；若有相同训练目的，优先从中选基线。路线、天气与体感仍需你判断。")
selection = {"runs": [], "purpose_matched": False, "distance_scope_matches": 0}
if confirmed:
    selection = comparable_history(edited, run_date=metadata["run_date"], purpose=purpose,
                                   history=history_rows,
                                   exclude_id=st.session_state.current_history_id)
    if selection["runs"]:
        baseline_rows = {row["id"]: row for row in selection["runs"]}
        baseline_id = st.selectbox(
            "选择历史基线（默认最近一次）", list(baseline_rows),
            format_func=lambda run_id: (
                f"{baseline_rows[run_id]['run_date']} · {baseline_rows[run_id]['purpose']} · "
                f"{baseline_rows[run_id]['metrics']['distance_km']:.2f} km · "
                f"{baseline_rows[run_id]['metrics']['average_pace']}/km"),
            key=f"baseline_{signature}")
        baseline = baseline_rows[baseline_id]
        if not selection["purpose_matched"]:
            st.info("没有匹配训练目的的历史记录；基线仅按距离和统计口径筛选。")
        trend = recent_pace(edited, selection["runs"])
        if len(trend["series"]) >= 3:
            trend_frame = pd.DataFrame([{"记录": row["label"], "均配速（秒/km）": row["pace_s_per_km"]}
                                        for row in trend["series"]])
            st.line_chart(trend_frame, x="记录", y="均配速（秒/km）",
                          alt="最近可比历史与本次的均配速走势，数值越低越快")
        if trend["prior_three_median"] is not None:
            st.metric("最近 3 条基线的配速中位数", f"{trend['prior_three_median']:.1f} 秒/km",
                      delta=f"本次相差 {trend['current_minus_median']:+.1f} 秒/km",
                      delta_color="inverse")
        else:
            st.caption("同类历史不足 3 条，暂不计算近期中位数。")
    else:
        st.info("本机尚无可比历史。先保存几次已确认跑步，或在下方手动上传上一条 JSON。")

previous_upload = st.file_uploader("手动上传上一条 confirmed-run.json（优先于自动基线）",
                                   type=["json"], key="previous_run", max_upload_size=RECORD_MIB)
previous_raw = None
baseline_for_report = None
trend_for_report = None
if confirmed:
    if previous_upload:
        try:
            check_size(previous_upload.size, RECORD_MIB, "上次记录")
            previous_raw = json.loads(previous_upload.getvalue().decode("utf-8-sig"))
            validate_record(previous_raw)
            baseline_for_report = {"run_date": "手动上传", "purpose": "未标注", "record": previous_raw}
            trend_for_report = recent_pace(edited, [])
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            st.error(f"无法比较上次记录：{exc}")
            previous_raw = None
    elif selection["runs"]:
        previous_raw = baseline["record"]
        baseline_for_report = baseline
        trend_for_report = trend

if previous_raw is not None and confirmed:
    try:
        comparison = compare_runs([previous_raw, edited])
    except ValueError as exc:
        st.error(f"无法比较上次记录：{exc}")
    else:
        card = pace_question_card(comparison)
        with st.container(border=True):
            st.markdown(f"**{card['question']}**")
            st.write(card["answer"])
            st.caption(card["observation"])
            for limit in card["limits"]:
                st.warning(limit)
            st.info(card["next_check"])
        for note in context_notes(metadata, baseline_for_report):
            st.caption(note)
        offline_text = offline_comparison_report(
            card, current_metadata=metadata, baseline=baseline_for_report,
            trend=trend_for_report, purpose_matched=selection["purpose_matched"]
            if not previous_upload else False)
        st.download_button("下载离线历史复盘 Markdown", offline_text,
                           file_name="paohou-history-review.md", mime="text/markdown")
        with st.expander("核对其他指标和比较限制"):
            st.json(comparison["comparisons"])
            for note in comparison["comparability_notes"]:
                st.info(note)
        compare_signature = hashlib.sha256(json.dumps(
            [previous_raw, edited, context, metadata, base_url, review_model],
            ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if st.button("生成 AI 两次比较", key="compare_ai"):
            try:
                with st.spinner("正在调用比较工具并解释结果…"):
                    text, trace = compare_review(
                        ModelClient(base_url, api_key, review_model), previous_raw, edited, context)
                st.session_state.compare_report = {"signature": compare_signature,
                                                   "text": text, "trace": trace}
                archive_review(history_store, raw=edited, metadata=metadata, text=text, trace=trace,
                               kind="comparison", run_id=st.session_state.current_history_id, model=review_model)
                st.success("比较报告已归档到报告中心。")
            except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
                st.error(str(exc))
                st.session_state.compare_report = None
        compare_result = st.session_state.get("compare_report")
        if compare_result and compare_result["signature"] == compare_signature:
            st.markdown(compare_result["text"])
            with st.expander("查看比较工具执行记录"):
                st.json(compare_result["trace"])
            st.download_button("下载两次比较 Markdown", compare_result["text"],
                               file_name="two-run-comparison.md", mime="text/markdown")

st.subheader("5 · 让 Agent 调查一个问题")
st.caption("Agent 自行选择历史检索、逐次比较与趋势工具；必要时向你追问，回答后继续调查。")
goal = st.text_input("你希望调查什么？", value="这次跑步与近期同类记录相比有什么变化？下次应记录什么来进一步核对？", key="case_goal")
case_consent = st.checkbox("允许调查 Agent 发送本次数据、历史、计划和观察摘要；每日记录/装备依使用偏好授权", key="case_consent")
case_signature = hashlib.sha256(json.dumps([signature, goal], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
if st.session_state.get("case_signature") != case_signature:
    st.session_state.pop("investigation", None)
    st.session_state.case_signature = case_signature
if st.button("开始自主调查", key="start_case", disabled=not confirmed or not case_consent or not goal.strip()) and confirmed and case_consent:
    try:
        client = ModelClient(base_url, api_key, review_model)
        case, ident, revision, run_id = new_investigation(
            history_store, edited, metadata, goal, context, st.session_state.current_history_id,
            model=review_model, service=base_url)
        st.session_state.current_history_id = run_id
        st.session_state.case_id = ident
        st.session_state.case_revision = revision
        st.session_state.investigation = case
        with st.spinner("Agent 正在选择工具并核对证据；需要补充时会暂停…"):
            st.session_state.case_revision = advance_investigation(history_store, client, case, ident, revision)
        st.success("调查进度已自动保存，可在“调查任务”页面继续或查看。")
    except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
        st.error(str(exc))
case = st.session_state.get("investigation")
if case and confirmed and case_consent:
    if case["status"] == "waiting":
        st.info("Agent 需要你补充：" + case["question"])
        answer = st.text_area("补充回答（不知道也可以）", key=f"case_answer_{case['questions']}")
        if st.button("回答并继续调查", key="resume_case", disabled=not answer.strip()):
            try:
                with st.spinner("Agent 正在结合你的补充继续核对…"):
                    st.session_state.case_revision = advance_investigation(
                        history_store, ModelClient(base_url, api_key, review_model), case,
                        st.session_state.case_id, st.session_state.case_revision, answer)
                st.rerun()
            except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
                st.error(str(exc))
    elif case["status"] == "failed":
        st.error(case["error"])
        st.caption("已有工具证据仍可下载；可缩小问题后重新开始，或使用上方离线复盘。")
    elif case["status"] == "complete":
        report = case["report"]
        st.markdown(report["summary"])
        st.info("尚不能确定：" + report["unknowns"])
        st.success("下次观察任务：" + report["next_observation"])
        st.download_button("下载调查报告及证据", case_markdown(case), file_name="paohou-investigation.md", mime="text/markdown")
    st.caption(f"调查状态：{case['status']} · 模型轮数 {case['rounds']}/10 · 工具调用 {case['calls']}/18")
    with st.expander("核对 Agent 实际做了什么", expanded=case["status"] == "failed"):
        for event in case["trace"]:
            st.write(f"{event.get('evidence_id', '')} {event['step']} · {event.get('status', '')}")
            st.json(event)
    st.download_button("下载调查执行记录", json.dumps(export_case(case), ensure_ascii=False, indent=2),
                       file_name="paohou-investigation-trace.json", mime="application/json")
