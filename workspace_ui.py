"""Long-term workspace screens; model access occurs only on explicit user actions."""
from datetime import date, timedelta
import json
import sqlite3

import pandas as pd
import streamlit as st

from data_import import preview_csv, commit_csv, csv_template, export_csv
from investigation import case_markdown, export_case
from model_client import ModelClient, ModelError
from training_analytics import (overview, filter_runs, period_series, calendar_days,
                                period_comparison, data_quality, route_summary, goal_progress)
from workspace_backup import export_workspace, preview_backup, import_workspace
from workspace_service import archive_period, advance_investigation, cancel_investigation
from upload_limits import CSV_MIB, WORKSPACE_MIB

PAGES = ["本次复盘", "训练总览", "跑步档案", "报告中心", "调查任务", "目标与观察", "导入与备份"]
METRICS = {"distance_km": "累计距离（km）", "run_count": "跑步次数", "active_days": "活动天数",
           "duration_minutes": "累计用时（分钟）", "complete_records": "背景完整的记录数"}
KINDS = {"local": "离线复盘", "ai": "AI复盘", "comparison": "历史比较",
         "investigation": "Agent调查", "period": "阶段复盘"}
STATUSES = {"waiting": "等待回答", "running": "可继续", "complete": "已完成", "failed": "未完成", "cancelled": "已取消"}


def frame(records, **kwargs):
    if records:
        st.dataframe(pd.DataFrame(records), hide_index=True, **kwargs)


def flash():
    message = st.session_state.pop("workspace_notice", None)
    if message:
        st.success(message)


def notice(message):
    st.session_state.workspace_notice = message
    st.rerun()


def render_workspace(page, store, config):
    flash()
    try:
        {"训练总览": dashboard, "跑步档案": library, "报告中心": reports,
         "调查任务": tasks, "目标与观察": goals, "导入与备份": transfers}[page](store, config)
    except (ValueError, OSError, sqlite3.Error) as exc:
        st.error(f"未完成操作：{exc}")


def dashboard(store, config):
    st.header("训练总览")
    st.caption("查看已录入记录的周/月变化。部分分段记录单独统计，不计入全程跑量。")
    today = date.today()
    with st.container(horizontal=True):
        start = st.date_input("统计起始", today - timedelta(days=27), key="dash_start")
        end = st.date_input("统计结束", today, key="dash_end")
        frequency = st.selectbox("统计粒度", ["week", "month"], format_func=lambda x: "周" if x == "week" else "月")
    history = store.list_runs()
    purposes = [""] + sorted({r["purpose"] for r in history})
    purpose = st.selectbox("训练目的筛选", purposes, format_func=lambda x: x or "全部目的", key="dash_purpose")
    rows = filter_runs(history, start, end, purpose)
    summary = overview(rows)
    metric_columns = st.columns(2)
    metric_columns[0].metric("全程跑量", f"{summary['distance_km']:.2f} km")
    metric_columns[1].metric("记录次数", summary["full_run_count"])
    metric_columns[0].metric("活动天数", summary["active_days"])
    metric_columns[1].metric("累计用时", f"{summary['duration_minutes']:.0f} 分钟")
    if summary["partial_count"]:
        st.info(f"另有 {summary['partial_count']} 条部分分段记录，已与全程合计分开。")
    if not rows:
        st.info("这个区间还没有记录。可以先手动录入，或到“导入与备份”导入CSV与旧日志。")
    else:
        series = period_series(rows, start.isoformat(), end.isoformat(), frequency)
        chart = pd.DataFrame([{"周期起始": r["period"], "距离（km）": r["distance_km"]} for r in series])
        st.bar_chart(chart, x="周期起始", y="距离（km）", alt="全程跑步按周或月汇总的已录入距离")
        with st.expander("查看每日记录"):
            if (end - start).days <= 730:
                frame(calendar_days(rows, start.isoformat(), end.isoformat()))
            else:
                st.info("每日明细最多显示两年，请缩小日期范围。")
        st.caption(summary["limit"])
    days = st.selectbox("阶段对比长度", [7, 28, 90], format_func=lambda n: f"{n}天", key="period_days")
    compare = period_comparison(filter_runs(history, purpose=purpose), end.isoformat(), days)
    st.subheader(f"最近{days}天与前一等长周期")
    frame([{"指标": METRICS.get(k, k), "本期": round(v["current"], 2), "上期": round(v["previous"], 2),
            "变化": round(v["delta"], 2), "变化比例（%）": None if v["percent"] is None else round(v["percent"], 1)}
           for k, v in compare["differences"].items()])
    st.caption(compare["limit"])
    if purpose:
        st.caption("图表按所选目的筛选；阶段报告会保存全部目的的同期记录。")
    if st.button("生成并保存阶段报告", key="save_period"):
        archive_period(store, end.isoformat(), days)
        notice("阶段报告已保存，可到报告中心查看和下载。")
    st.subheader("记录完整度")
    quality = data_quality(rows)
    st.write(f"背景完整 {quality['complete_context']} / {quality['total']} 条")
    frame([{"缺失字段": k, "条数": v} for k, v in quality["missing"].items()])
    st.caption(quality["limit"])
    with st.expander("路线与训练目的分布"):
        frame(route_summary(rows))


def library(store, config):
    st.header("跑步档案")
    rows = store.list_runs()
    query = st.text_input("搜索日期、目的或路线", key="run_search")
    visible = [r for r in rows if query.casefold() in
               (r["run_date"] + r["purpose"] + r["route"]).casefold()]
    frame([{"编号": r["id"], "日期": r["run_date"], "目的": r["purpose"], "路线": r["route"],
            "距离（km）": r["metrics"]["distance_km"], "配速": r["metrics"]["average_pace"],
            "口径": r["metrics"]["scope"]} for r in visible])
    if not visible:
        st.info("没有匹配的记录。")
        return
    mapping = {r["id"]: r for r in visible}
    ident = st.selectbox("查看或编辑记录", list(mapping),
                        format_func=lambda x: f"{mapping[x]['run_date']} · {mapping[x]['purpose']} · #{x}", key="library_run")
    row = mapping[ident]
    st.json(row["record"], expanded=False)
    with st.form(f"edit_background_{ident}"):
        st.subheader("补记背景")
        day = st.date_input("跑步日期", date.fromisoformat(row["run_date"]))
        purpose = st.text_input("训练目的", row["purpose"])
        route = st.text_input("路线", row["route"])
        weather = st.text_input("天气", row["weather"])
        effort = st.selectbox("主观用力", [None] + list(range(1, 11)), index=row["effort"] or 0,
                              format_func=lambda x: "未填写" if x is None else str(x))
        if st.form_submit_button("保存背景修改"):
            store.update(ident, row["record"], run_date=day.isoformat(), purpose=purpose,
                         route=route, weather=weather, effort=effort)
            notice("背景已更新。已归档报告保留生成时的快照，需重新生成才能反映新背景。")
    if st.button("载入本次复盘以修改数值", key="library_load"):
        st.session_state.record = row["record"]
        st.session_state.loaded_metadata = row
        st.session_state.current_history_id = ident
        st.session_state.version += 1
        st.session_state.report = None
        st.session_state.source = "本机日志 · 请重新核对数值"
        st.session_state.navigate_to = "本次复盘"
        st.rerun()
    st.download_button("导出这次跑步JSON", json.dumps(row["record"], ensure_ascii=False, indent=2),
                       file_name=f"run-{row['run_date']}.json", mime="application/json")
    with st.expander("删除这条跑步"):
        confirmed = st.checkbox("确认删除；已归档的报告和调查快照仍保留", key=f"delete_run_{ident}")
        if st.button("删除记录", disabled=not confirmed, key="library_delete") and confirmed:
            store.delete(ident)
            notice("记录已删除。若要清理报告或调查，请到相应页面删除。")


def reports(store, config):
    st.header("报告中心")
    st.caption("生成的报告自动归档在本机。修改跑步记录不会改写旧报告，它保留当时的输入和证据。")
    query = st.text_input("搜索标题或日期", key="report_search")
    kind = st.selectbox("报告类型", [None] + list(KINDS), format_func=lambda x: KINDS.get(x, "全部"))
    rows = store.list_reports(query, kind)
    if not rows:
        st.info("暂无报告。确认跑步后生成复盘，或在训练总览生成阶段报告。")
        return
    mapping = {r["id"]: r for r in rows}
    ident = st.selectbox("选择报告", list(mapping), format_func=lambda x: mapping[x]["title"], key="report_id")
    report = store.get_report(ident)
    st.caption(f"类型：{KINDS[report['kind']]} · 生成时间：{report['created_at']}")
    st.markdown(report["body"])
    with st.expander("生成时的数据与证据"):
        st.json(report["snapshot"])
        st.json(report["trace"])
    st.download_button("下载报告 Markdown", report["body"], file_name=f"paohou-{ident[:8]}.md", mime="text/markdown")
    st.download_button("下载报告完整证据 JSON", json.dumps(report, ensure_ascii=False, indent=2),
                       file_name=f"paohou-{ident[:8]}.json", mime="application/json")
    confirm = st.checkbox("确认删除当前报告", key=f"delete_report_{ident}")
    if st.button("删除报告", disabled=not confirm, key="report_delete") and confirm:
        store.delete_report(ident)
        notice("报告已删除。")


def tasks(store, config):
    st.header("调查任务")
    st.caption("任务会自动保存。关闭页面后可在这里回答追问或继续中断的调查；每个任务使用启动时的历史快照。")
    items = store.list_cases()
    if not items:
        st.info("还没有调查任务，请先在本次复盘页确认数据并开始自主调查。")
        return
    mapping = {r["id"]: r for r in items}
    ident = st.selectbox("选择调查", list(mapping),
                        format_func=lambda x: f"[{STATUSES[mapping[x]['status']]}] {mapping[x]['title']}", key="task_select")
    case, revision = store.get_case(ident)
    st.subheader(case["goal"])
    st.caption(f"{STATUSES[case['status']]} · 已用 {case['rounds']}/10 轮 · {case['calls']}/18 次工具")
    if case["status"] in ("waiting", "running"):
        if case.get("service_url") and case["service_url"] != config[0]:
            st.info("当前模型服务地址与创建任务时不同；继续后将使用侧栏的新地址。")
        if case["status"] == "waiting":
            st.info(case["question"])
            answer = st.text_area("补充回答", key=f"task_answer_{ident}_{revision}")
        else:
            st.info("上次未完成全部步骤，可以沿用已保存证据和剩余预算继续。")
            answer = None
        consent = st.checkbox("允许向当前配置的模型服务发送这项调查的快照、证据和回答", key=f"task_consent_{ident}")
        can_resume = consent and (case["status"] != "waiting" or bool(answer.strip()))
        if st.button("继续这项调查", key="task_resume", disabled=not can_resume) and can_resume:
            try:
                client = ModelClient(*config)
                with st.spinner("Agent 正在继续调查…"):
                    advance_investigation(store, client, case, ident, revision, answer)
                notice("调查进度已保存。")
            except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
                st.error(str(exc))
    if case["status"] == "complete":
        st.markdown(case["report"]["summary"])
        st.info(case["report"]["unknowns"])
        st.success("下次观察：" + case["report"]["next_observation"])
        due = st.date_input("计划观察日期", date.today() + timedelta(days=7), key=f"observation_due_{ident}")
        if st.button("把建议加入观察清单", key="accept_observation"):
            store.add_observation(case["report"]["next_observation"], due.isoformat(), ident)
            notice("已加入观察清单。下次记录结果后，后续调查可以读取你的反馈。")
        st.download_button("下载调查报告", case_markdown(case), file_name="investigation.md", mime="text/markdown")
    elif case["status"] == "failed":
        st.error(case.get("error", "调查未完成"))
        st.caption("保留已获得证据。请在本次复盘页缩小问题后创建新任务。")
    with st.expander("查看实际工具执行记录"):
        st.json(case["trace"])
    st.download_button("下载调查证据", json.dumps(export_case(case), ensure_ascii=False, indent=2),
                       file_name="investigation-evidence.json", mime="application/json")
    with st.expander("任务管理"):
        if case["status"] in ("running", "waiting", "failed") and st.button("取消这项任务", key="cancel_task"):
            cancel_investigation(store, ident, revision)
            notice("任务已取消，记录仍保留。")
        confirm = st.checkbox("确认删除该调查存档", key=f"confirm_task_delete_{ident}")
        if st.button("删除调查", disabled=not confirm, key="delete_task") and confirm:
            store.delete_case(ident)
            notice("调查已删除，已生成的报告可在报告中心单独管理。")


def goals(store, config):
    st.header("目标与观察")
    st.caption("目标由你自行设定；这里只统计进度，不为赶目标推荐补跑或加量。")
    rows = store.list_runs()
    with st.expander("新增个人目标"):
        with st.form("new_goal"):
            title = st.text_input("目标名称", placeholder="例如：本月完整记录每次跑步")
            metric = st.selectbox("衡量指标", list(METRICS), format_func=METRICS.get)
            target = st.number_input("目标值", min_value=1.0, max_value=100000.0, value=10.0)
            start = st.date_input("开始日期", date.today().replace(day=1))
            end = st.date_input("结束日期", date.today() + timedelta(days=28))
            purpose = st.text_input("仅统计某训练目的（留空为全部）")
            if st.form_submit_button("创建目标"):
                store.save_goal(dict(title=title, metric=metric, target=target, start_date=start.isoformat(),
                                     end_date=end.isoformat(), purpose=purpose))
                notice("目标已保存。")
    show_archived = st.checkbox("显示已归档目标", key="show_archived_goals")
    for goal in store.list_goals(show_archived):
        progress = goal_progress(goal, rows, date.today().isoformat())
        with st.container(border=True):
            st.subheader(goal["title"])
            st.write(f"{progress['status']} · {METRICS[goal['metric']]}：{progress['actual']:.1f} / {progress['target']:g}")
            st.progress(min(1.0, progress["ratio"]))
            st.caption(f"{goal['start_date']} 至 {goal['end_date']} · 目的：{goal['purpose'] or '全部'}")
            with st.expander("调整目标"):
                with st.form(f"edit_goal_{goal['id']}"):
                    revised_title = st.text_input("名称", goal["title"])
                    revised_target = st.number_input("目标数值", min_value=1.0, max_value=100000.0,
                                                     value=max(1.0, goal["target"]))
                    revised_start = st.date_input("起始日期", date.fromisoformat(goal["start_date"]))
                    revised_end = st.date_input("截止日期", date.fromisoformat(goal["end_date"]))
                    if st.form_submit_button("保存目标调整"):
                        store.save_goal(goal | {"title": revised_title, "target": revised_target,
                                                "start_date": revised_start.isoformat(),
                                                "end_date": revised_end.isoformat()}, goal["id"])
                        notice("目标已更新，进度会按新周期和目标值重新计算。")
            if st.button("恢复目标" if goal["archived"] else "归档目标", key=f"archive_goal_{goal['id']}"):
                store.archive_goal(goal["id"], not goal["archived"])
                notice("目标状态已更新。")
    st.subheader("下次观察清单")
    st.caption("可从调查任务接受 Agent 建议，也可手动新增；完成后写下实际观察，后续 Agent 可据此核对。")
    with st.expander("手动添加观察任务"):
        with st.form("new_observation"):
            text = st.text_area("要观察什么")
            due = st.date_input("计划日期", date.today() + timedelta(days=7))
            if st.form_submit_button("加入清单"):
                store.add_observation(text, due.isoformat())
                notice("观察任务已保存。")
    observations = store.list_observations()
    if not observations:
        st.info("暂无观察任务。")
    for item in observations:
        label = {"open": "待观察", "done": "已记录结果", "cancelled": "已取消"}[item["status"]]
        overdue = item["status"] == "open" and item["due_date"] < date.today().isoformat()
        with st.expander(f"[{label}] {item['due_date']} · {item['task'][:50]}"):
            st.write(item["task"])
            if overdue:
                st.info("计划日期已过，可以补记结果，也可以取消；不要求为完成任务额外跑步。")
            with st.form(f"observation_{item['id']}"):
                status = st.selectbox("状态", ["open", "done", "cancelled"],
                                      index=["open", "done", "cancelled"].index(item["status"]),
                                      format_func=lambda x: {"open": "待观察", "done": "已完成", "cancelled": "取消"}[x])
                outcome = st.text_area("实际观察结果", value=item["outcome"])
                if st.form_submit_button("保存观察反馈"):
                    store.update_observation(item["id"], status, outcome)
                    notice("观察反馈已保存。")


def transfers(store, config):
    st.header("导入与备份")
    st.subheader("批量导入CSV")
    st.caption("用时支持秒数、分:秒或时:分:秒。先预览并核对，有错误时整批不写入。模板含一条合成示例。")
    st.download_button("下载CSV模板", csv_template(), file_name="paohou-template.csv", mime="text/csv")
    upload = st.file_uploader("选择CSV", type=["csv"], key="csv_upload", max_upload_size=CSV_MIB,
                              help="CSV最多5 MiB；预览不会写入日志。")
    if upload:
        preview = preview_csv(upload.getvalue())
        st.write(f"共{preview['total']}条，错误{len(preview['errors'])}条，文件内重复{preview['duplicates']}条。")
        frame([{"行": r["line"], **{k: v for k, v in r["item"].items() if k != "record"},
                "距离": r["item"]["record"]["total_distance_km"], "配速": r["pace"]} for r in preview["rows"]])
        frame(preview["errors"])
        confirm = st.checkbox("我已核对导入记录，确认保存到本机", key="csv_confirm")
        if st.button("确认批量导入", disabled=not confirm or bool(preview["errors"]), key="csv_commit") and confirm:
            added = commit_csv(store, upload.getvalue())
            notice(f"导入完成，新增{added}条；已有重复项跳过。")
    st.download_button("导出全程记录CSV", export_csv(store.list_runs()), file_name="paohou-runs.csv", mime="text/csv")
    st.caption("CSV只导出全程汇总字段；分段及全部元数据请使用JSON备份。文本以公式符号开头时导出会加单引号保护。")
    st.subheader("整个工作台备份")
    st.caption("包含跑步、报告、调查快照、目标、观察清单；不包含API Key或截图。请自行妥善保存个人数据。")
    st.download_button("下载整个工作台备份", export_workspace(store), file_name="paohou-workspace.json", mime="application/json")
    backup = st.file_uploader("恢复工作台备份", type=["json"], key="workspace_backup", max_upload_size=WORKSPACE_MIB,
                              help="完整工作台备份最多30 MiB；与仅含跑步记录的旧历史备份不同。")
    if backup:
        preview = preview_backup(backup.getvalue())
        st.json(preview)
        confirm = st.checkbox("确认合并备份：保留现有内容，同编号的任务和目标不覆盖", key="restore_confirm")
        if st.button("校验并恢复备份", disabled=not confirm, key="restore_workspace") and confirm:
            counts = import_workspace(store, backup.getvalue())
            notice("恢复完成，新增：" + "，".join(f"{k} {v}" for k, v in counts.items()))
    with st.expander("本机数据位置与最近操作"):
        st.code(str(store.path), language="text")
        frame(store.recent_events())
