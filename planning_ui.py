"""Today and calendar views for self-authored plans and explicit execution matching."""
from datetime import date, timedelta
import streamlit as st

from longterm_models import PURPOSES, SESSION_STATES
from longterm_ui_common import (table, success, go, select_entity, optional_number, day_input,
                                archive_controls, SESSION_LABELS, evidence_download)
from planning import (preview_repeat, commit_repeat, plan_progress, sessions_between, agenda,
                      candidate_runs, complete_session, preview_move_pending, commit_move_pending, export_calendar, export_plan_csv)
from personal_insights import home_summary


def home_page(store):
    st.header("今日工作台")
    st.caption("先看待核对事项，再安排下一步。这里不把逾期解释成必须补跑。")
    as_of = day_input("查看日期", date.today().isoformat(), "home_as_of")
    info = home_summary(store, as_of)
    cols = st.columns(2)
    cols[0].metric(f"近{info['window_days']}天全程跑量", f"{info['recent']['distance_km']:.2f} km")
    cols[1].metric(f"近{info['window_days']}天已记录次数", info["recent"]["full_run_count"])
    cols[0].metric("待核对事项", len(info["actions"]))
    cols[1].metric("需要补记的跑步", info["quality_count"])
    if info["profile"]["focus"]:
        st.info("我的使用目标：" + info["profile"]["focus"])
    st.subheader("待办与跟进")
    action_rows = [{"日期": a["date"], "事项": a["title"], "下一步": a["action"]} for a in info["actions"]]
    table(action_rows, "需要本人核对的计划、观察与调查")
    with st.container(horizontal=True):
        if st.button("录入这次跑步", key="home_add"):
            go("本次复盘")
        if st.button("核对计划执行", key="home_plan"):
            go("计划与日历")
        if st.button("处理待核对导入", key="home_inbox"):
            go("导入待核对")
        if st.button("回看周复盘", key="home_review"):
            go("观察与周复盘")
    if info["gear_checks"]:
        st.subheader("自行设置的装备检查")
        table([{"装备": g["name"], "累计km": g["total_km"], "距上次检查km": g["since_check_km"]}
               for g in info["gear_checks"]], "达到本人自定检查间隔的装备")
        st.caption("这是你设置的检查提醒，不代表装备必须更换。")
    st.subheader("最近记录")
    table([{"日期": r["run_date"], "目的": r["purpose"], "距离km": r["metrics"]["distance_km"],
            "配速": r["metrics"]["average_pace"]} for r in info["recent_runs"]], "最近保存的跑步")
    st.caption(f"近{info['window_days']}天每日记录覆盖 {info['journal']['recorded_days']} 天；缺少自记信息时保持未知。")


def plan_form(store, entity=None):
    payload = entity["payload"] if entity else {}
    prefix = "plan_edit_" + (entity["id"] + str(entity["revision"]) if entity else "new")
    with st.form(prefix):
        name = st.text_input("计划名称", value=payload.get("name", ""))
        cols = st.columns(2)
        with cols[0]:
            start = day_input("开始日期", payload.get("start_date"), prefix + "_start")
        with cols[1]:
            end = day_input("结束日期", payload.get("end_date", (date.today() + timedelta(days=27)).isoformat()), prefix + "_end")
        intent = st.text_area("我为什么制定这个计划", value=payload.get("intent", ""))
        statuses = ["active", "paused", "completed"]
        status = st.selectbox("计划状态", statuses, index=statuses.index(payload.get("status", "active")),
                             format_func=lambda s: {"active": "进行中", "paused": "暂停", "completed": "已结束"}[s])
        if st.form_submit_button("保存计划"):
            store.save_entity("plan", {"name": name, "start_date": start, "end_date": end, "intent": intent, "status": status},
                              entity["id"] if entity else None, entity["revision"] if entity else None)
            success("计划已保存。距离和频率由你自行填写。")


def session_form(store, plan_id="", entity=None):
    payload = entity["payload"] if entity else {}
    prefix = "session_" + (entity["id"] + str(entity["revision"]) if entity else plan_id or "new")
    with st.form(prefix):
        title = st.text_input("安排标题", value=payload.get("title", ""))
        stamp = day_input("安排日期", payload.get("date"), prefix + "_date")
        purpose = st.selectbox("安排目的", PURPOSES,
                              index=PURPOSES.index(payload.get("purpose", "未标注")) if payload.get("purpose", "未标注") in PURPOSES else 0)
        cols = st.columns(2)
        with cols[0]:
            km = optional_number("自定距离km（可空）", payload.get("target_km"), prefix + "_km", 0.01, 300)
        with cols[1]:
            minutes = optional_number("自定分钟（可空）", payload.get("target_minutes"), prefix + "_minutes", 1, 1440)
        note = st.text_area("安排说明", value=payload.get("note", ""))
        status = st.selectbox("执行状态", SESSION_STATES,
                             index=SESSION_STATES.index(payload.get("status", "planned")), format_func=SESSION_LABELS.get)
        outcome = st.text_area("执行记录或改期、跳过原因", value=payload.get("outcome", ""))
        if st.form_submit_button("保存安排"):
            links = payload.get("run_uids", []) if status == "done" else []
            store.save_entity("session", {"title": title, "date": stamp, "plan_id": payload.get("plan_id", plan_id),
                "purpose": purpose, "target_km": km, "target_minutes": minutes, "note": note,
                "status": status, "outcome": outcome, "run_uids": links}, entity["id"] if entity else None,
                entity["revision"] if entity else None)
            success("安排已保存。")


def plans_page(store):
    st.header("计划与日历")
    st.caption("按自己的时间与意图安排跑步，完成后关联真实日志。系统不自动推荐加量或强度。")
    mode = st.selectbox("查看内容", ["计划", "日历", "执行核对"], key="planning_mode")
    if mode == "日历":
        calendar_page(store)
        return
    if mode == "执行核对":
        execution_page(store)
        return
    with st.expander("创建自己的计划"):
        plan_form(store)
    plan = select_entity("选择计划", store.list_entities("plan"), "selected_plan")
    if plan is None:
        return
    payload = plan["payload"]
    st.write(f"{payload['start_date']} 至 {payload['end_date']} · {payload['intent']}")
    with st.expander("编辑计划周期和目的"):
        plan_form(store, plan)
    as_of = day_input("执行统计截至", date.today().isoformat(), "plan_progress_asof")
    progress = plan_progress(store, plan["id"], as_of)
    cols = st.columns(2)
    cols[0].metric("到期安排完成", f"{progress['done_count']} / {progress['due_count']}")
    cols[1].metric("关联全程跑量", f"{progress['actual']['distance_km']:.2f} km")
    st.caption(progress["limit"])
    table([{"日期": r["date"], "安排": r["title"], "状态": SESSION_LABELS[r["status"]],
            "自定km": r["target_km"], "已关联km": r["actual_km"], "仍需核对": r["overdue"]}
           for r in progress["sessions"]], "计划的安排与实际完成")
    with st.expander("添加单次安排"):
        session_form(store, plan["id"])
    with st.expander("重复本人填写的每周安排"):
        with st.form("repeat_form_" + plan["id"]):
            title = st.text_input("每周安排标题", "跑步记录与复盘")
            weekdays = st.multiselect("星期", list(range(7)), format_func=lambda n: "周" + "一二三四五六日"[n])
            purpose = st.selectbox("重复安排目的", PURPOSES)
            km = optional_number("每次自定km", None, "repeat_km", 0.01, 300)
            minutes = optional_number("每次自定分钟", None, "repeat_minutes", 1, 1440)
            note = st.text_area("重复安排说明")
            if st.form_submit_button("预览重复安排"):
                st.session_state.repeat_preview = preview_repeat(store, plan["id"], title=title, weekdays=weekdays,
                    target_km=km, target_minutes=minutes, purpose=purpose, note=note)
        preview = st.session_state.get("repeat_preview")
        if preview and preview["plan_id"] == plan["id"]:
            table([{"日期": r["payload"]["date"], "标题": r["payload"]["title"], "已有同名安排": r["duplicate"]}
                   for r in preview["rows"]], "重复安排的预览")
            st.caption(preview["notice"])
            if st.button(f"确认添加{preview['new_count']}次安排", key="commit_repeat"):
                added = commit_repeat(store, preview)
                st.session_state.pop("repeat_preview", None)
                success(f"已添加{len(added)}次安排；已有同名同日安排已跳过。")
    entities = sessions_between(store, payload["start_date"], payload["end_date"], plan["id"])
    with st.expander("批量移动尚未执行的安排"):
        shift_form(store, plan)
    st.download_button("导出到日历（ICS）", export_calendar(entities), file_name="paohou-plan.ics", mime="text/calendar")
    st.download_button("导出计划表CSV", export_plan_csv(entities), file_name="paohou-plan.csv", mime="text/csv")
    evidence_download("下载执行核对数据", progress, "plan-execution.json", "plan_evidence")
    archive_controls(store, plan, "plan_" + plan["id"])


def shift_form(store, plan):
    with st.form("shift_form_" + plan["id"]):
        start = day_input("改期区间开始", plan["payload"]["start_date"], "shift_start_" + plan["id"])
        end = day_input("改期区间结束", plan["payload"]["end_date"], "shift_end_" + plan["id"])
        days = st.number_input("移动天数（正数延后，负数提前）", min_value=-365, max_value=365, value=1, key="shift_days")
        if st.form_submit_button("预览批量改期"):
            st.session_state.shift_preview = preview_move_pending(store, plan["id"], start, end, days)
    preview = st.session_state.get("shift_preview")
    if preview and preview["plan_id"] == plan["id"]:
        table([{"安排": row["title"], "原日期": row["from"], "新日期": row["to"]} for row in preview["rows"]],
              "批量改期前后日期")
        st.caption(preview["notice"])
        confirm = st.checkbox("确认按以上预览改期，不改变距离和强度", key="shift_confirm")
        if st.button("确认批量改期", key="shift_commit", disabled=not confirm):
            from longterm_backup import create_checkpoint
            create_checkpoint(store, "before_bulk_edit")
            updated = commit_move_pending(store, preview)
            st.session_state.pop("shift_preview", None)
            success(f"已移动{len(updated)}次待执行安排，原日期保留在修改历史中。")


def calendar_page(store):
    cols = st.columns(2)
    with cols[0]:
        start = day_input("日历起始", date.today().replace(day=1).isoformat(), "calendar_start")
    with cols[1]:
        end = day_input("日历结束", (date.today() + timedelta(days=30)).isoformat(), "calendar_end")
    rows = agenda(store, start, end)
    table([{"日期": r["date"], "星期": "一二三四五六日"[r["weekday"]], "安排": "；".join(r["titles"]),
            "状态": "；".join(SESSION_LABELS[s] for s in r["statuses"]), "已记录km": r["distance_km"],
            "已写每日记录": r["journal"] is not None} for r in rows], "安排、实际跑步与每日记录日历")
    with st.expander("新增不属于计划的单次安排"):
        session_form(store)
    st.download_button("导出这段日历", export_calendar(sessions_between(store, start, end)),
                       file_name="paohou-calendar.ics", mime="text/calendar")


def execution_page(store):
    sessions = store.list_entities("session")
    status_filter = st.selectbox("按状态筛选", ["all", *SESSION_STATES], format_func=lambda s: SESSION_LABELS.get(s, "全部"))
    visible = [e for e in sessions if status_filter == "all" or e["payload"]["status"] == status_filter]
    entity = select_entity("选择要核对的安排", visible, "execution_session",
                           lambda e: f"{e['payload']['date']} · {e['payload']['title']} · {SESSION_LABELS[e['payload']['status']]}")
    if entity is None:
        return
    with st.expander("改期、跳过或修改安排"):
        session_form(store, entity=entity)
    matches = candidate_runs(store, entity, window=7)
    table([{"日期": r["date"], "距离km": r["distance_km"], "配速": r["pace"], "说明": "；".join(r["notes"])}
           for r in matches], "安排前后七天内尚未分配给其他安排的跑步")
    mapping = {r["uid"]: r for r in matches}
    selected = st.multiselect("本人确认这些日志对应这次安排", list(mapping),
                             default=[ref for ref in entity["payload"]["run_uids"] if ref in mapping],
                             format_func=lambda ref: f"{mapping[ref]['date']} · {mapping[ref]['distance_km']}km · #{mapping[ref]['run_id']}",
                             key="execution_links_" + entity["id"] + str(entity["revision"]))
    outcome = st.text_area("本次实际执行说明", value=entity["payload"]["outcome"],
                           key="execution_outcome_" + entity["id"] + str(entity["revision"]))
    confirm = st.checkbox("我已核对对应关系；仅日期接近不能证明是同一次安排", key="execution_confirm")
    if st.button("确认完成并关联", disabled=not confirm, key="complete_session"):
        complete_session(store, entity["id"], selected, outcome, entity["revision"])
        success("已关联实际执行，计划统计已更新。")
    archive_controls(store, entity, "session_" + entity["id"])
