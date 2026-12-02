"""Human-authored weekly reflection, longitudinal observation and annual archive views."""
from datetime import date, timedelta
import pandas as pd
import streamlit as st

from longterm_ui_common import table, success, select_entity, day_input, archive_controls, evidence_download, optional_number, tags_input
from personal_insights import experiment_result, annual_summary, review_snapshot, save_weekly_review, review_markdown

METRICS = {"pace": "均配速（秒/km）", "distance": "距离km", "duration": "用时分钟",
           "cadence": "平均步频", "effort": "主观用力"}


def experiment_form(store, entity=None):
    payload = entity["payload"] if entity else {}
    today = date.today()
    prefix = "study_" + (entity["id"] + str(entity["revision"]) if entity else "new")
    with st.form(prefix):
        question = st.text_input("我想长期核对的问题", value=payload.get("question", ""),
                                 placeholder="例如：同一操场轻松跑的配速记录前后差多少？")
        cols = st.columns(2)
        with cols[0]:
            baseline_start = day_input("基线开始", payload.get("baseline_start", (today - timedelta(days=55)).isoformat()), prefix + "_bs")
            baseline_end = day_input("基线结束", payload.get("baseline_end", (today - timedelta(days=28)).isoformat()), prefix + "_be")
        with cols[1]:
            start = day_input("观察开始", payload.get("start_date", (today - timedelta(days=27)).isoformat()), prefix + "_s")
            end = day_input("观察结束", payload.get("end_date", today.isoformat()), prefix + "_e")
        metrics = list(METRICS)
        metric = st.selectbox("要核对的指标", metrics, index=metrics.index(payload.get("metric", "pace")), format_func=METRICS.get)
        minimum = st.number_input("每组至少多少条有效记录才比较", min_value=2, max_value=30, value=payload.get("min_records", 3))
        old = payload.get("filters", {})
        purpose = st.text_input("限定训练目的（可空）", value=old.get("purpose", ""))
        route = st.text_input("限定路线包含文字（可空）", value=old.get("route", ""))
        cols = st.columns(2)
        with cols[0]:
            low = optional_number("观察最短km（可空）", old.get("min_km"), prefix + "_min", 0, 10000)
        with cols[1]:
            high = optional_number("观察最长km（可空）", old.get("max_km"), prefix + "_max", 0, 10000)
        tags = tags_input("观察记录需包含的标签", old.get("tags", []), prefix + "_tags")
        method = st.text_area("下次需要怎样记录和核对", value=payload.get("method", ""))
        reflection = st.text_area("本人阶段总结", value=payload.get("reflection", ""))
        status = st.selectbox("观察状态", ["active", "closed"], index=0 if payload.get("status", "active") == "active" else 1,
                              format_func=lambda s: "进行中" if s == "active" else "已结束")
        if st.form_submit_button("保存观察问题"):
            store.save_entity("experiment", {"question": question, "baseline_start": baseline_start,
                "baseline_end": baseline_end, "start_date": start, "end_date": end,
                "metric": metric, "min_records": minimum, "method": method, "reflection": reflection,
                "status": status, "filters": old | {"purpose": purpose, "route": route, "min_km": low,
                                                   "max_km": high, "tags": tags, "tag_mode": "all"}},
                entity["id"] if entity else None, entity["revision"] if entity else None)
            success("观察问题已保存；结果来自当前日志，不把前后差异当作因果。")


def studies_page(store):
    st.caption("先写问题、日期范围和记录方法，再回看两段记录。不会建议你为实验改变训练强度。")
    with st.expander("建立长期观察"):
        experiment_form(store)
    entity = select_entity("选择观察问题", store.list_entities("experiment"), "selected_study")
    if entity is None:
        return
    with st.expander("编辑问题、方法和本人总结"):
        experiment_form(store, entity)
    as_of = day_input("计算截至日期", date.today().isoformat(), "study_as_of")
    result = experiment_result(store, entity["payload"], as_of)
    st.subheader(entity["payload"]["question"])
    table([{"周期": label, "有效记录": result[side]["distribution"]["n"],
            "缺失或被排除": len(result[side]["missing_uids"]), "中位数": result[side]["distribution"]["median"],
            "最小值": result[side]["distribution"]["min"], "最大值": result[side]["distribution"]["max"]}
           for side, label in (("left", "基线"), ("right", "观察"))], "两段观察的样本数量与指标分布")
    st.caption("指标：" + METRICS[result["metric"]])
    if result["sufficient"]:
        st.metric("观察组中位数 − 基线组中位数", f"{result['median_difference']:.2f}")
    else:
        st.info("有效样本不足，继续保留问题和缺项，暂不下比较结论。")
    for warning in result["warnings"]:
        st.warning(warning)
    st.caption(result["limit"])
    st.write("本人记录方法：" + (entity["payload"]["method"] or "未填写"))
    st.write("本人阶段总结：" + (entity["payload"]["reflection"] or "未填写"))
    with st.expander("核对证据来源与背景构成"):
        st.json(result)
    evidence_download("下载本次计算快照", result, "paohou-observation-study.json", "study_export")
    archive_controls(store, entity, "study_" + entity["id"])


def weekly_page(store):
    st.caption("事实由日志汇总，反思由本人填写。定稿后保持快照，之后修改跑步不会覆盖旧复盘。")
    today = date.today()
    monday = today - timedelta(days=(today.weekday() - store.profile()["week_start"]) % 7)
    options = {e["id"]: e for e in store.list_entities("weekly_review")}
    ident = st.selectbox("新建或回看复盘", [None, *options],
                        format_func=lambda ref: "新建复盘" if ref is None else
                        f"{options[ref]['payload']['start_date']} 至 {options[ref]['payload']['end_date']} · {options[ref]['payload']['status']}",
                        key="weekly_selected")
    entity = options.get(ident)
    if entity and entity["payload"]["status"] == "final":
        payload = entity["payload"]
        st.markdown(review_markdown(payload))
        st.download_button("下载定稿Markdown", review_markdown(payload), file_name="paohou-weekly-review.md", mime="text/markdown")
        evidence_download("下载定稿完整快照", payload, "paohou-weekly-review.json", "weekly_snapshot")
        archive_controls(store, entity, "weekly_" + entity["id"])
        return
    old = entity["payload"] if entity else {}
    prefix = "weekly_" + (entity["id"] + str(entity["revision"]) if entity else "new")
    cols = st.columns(2)
    with cols[0]:
        start = day_input("复盘开始日期", old.get("start_date", monday.isoformat()), prefix + "_start")
    with cols[1]:
        end = day_input("复盘结束日期", old.get("end_date", today.isoformat()), prefix + "_end")
    snapshot = review_snapshot(store, start, end)
    stats = snapshot["summary"]
    st.write(f"本期全程{stats['full_run_count']}次，{stats['distance_km']:.2f}km，部分分段{stats['partial_count']}条。")
    table([{"日期": r["date"], "安排": r["title"], "状态": r["status"], "实际km": r["actual_km"], "本人执行说明": r["outcome"]}
           for r in snapshot["execution"]], "本期计划与执行核对")
    if snapshot["quality"]:
        st.info(f"本期{len(snapshot['quality'])}条跑步仍有缺项或核对提示，可先去数据整理补充。")
    with st.form(prefix):
        went_well = st.text_area("本期顺利之处", value=old.get("went_well", ""))
        obstacles = st.text_area("本期阻碍或计划调整", value=old.get("obstacles", ""))
        next_focus = st.text_area("下期要观察或补记的一件事", value=old.get("next_focus", ""))
        finalize = st.checkbox("我已核对事实和本人总结，保存为不可覆盖的定稿")
        if st.form_submit_button("保存本期复盘"):
            save_weekly_review(store, start, end, {"went_well": went_well, "obstacles": obstacles, "next_focus": next_focus},
                               finalize=finalize, existing=entity)
            success("复盘已定稿并保留快照。" if finalize else "复盘草稿已保存，可跨会话继续。")


def annual_page(store):
    year = st.number_input("回看年份", min_value=1900, max_value=2100, value=date.today().year)
    result = annual_summary(store, year)
    stats = result["summary"]
    cols = st.columns(2)
    cols[0].metric("全年已记录全程距离", f"{stats['distance_km']:.2f} km")
    cols[1].metric("全年已记录全程次数", stats["full_run_count"])
    months = [{"月份": row["period"][:7], "全程km": row["distance_km"], "次数": row["full_run_count"]} for row in result["months"]]
    if months:
        st.bar_chart(pd.DataFrame(months), x="月份", y="全程km", alt="全年各月已记录全程距离")
    table(months, "年度月份汇总")
    st.subheader("已记录的里程碑")
    table([{"项目": row["label"], "数值": str(row["value"]), "日期": row["date"]} for row in result["milestones"]["items"]], "本机记录中的极值")
    st.caption(result["milestones"]["limit"])
    with st.expander("记录连续性与背景构成"):
        table(result["consistency"]["weeks"], "每周记录次数和活动天数")
        st.caption(result["consistency"]["limit"])
        table([{"目的": row["purpose"], "次数": row["full_run_count"], "km": row["distance_km"]} for row in result["purposes"]], "全年训练目的分布")
    evidence_download("下载年度档案JSON", result, f"paohou-{year}.json", "annual_export")


def insights_page(store):
    st.header("观察与周复盘")
    mode = st.selectbox("回看方式", ["周复盘", "长期观察", "年度档案"], key="insights_mode")
    {"周复盘": weekly_page, "长期观察": studies_page, "年度档案": annual_page}[mode](store)
