"""Small shared controls for the long-term screens."""
from datetime import date
import json
import pandas as pd
import streamlit as st

SESSION_LABELS = {"planned": "待执行", "done": "已完成", "skipped": "已跳过", "cancelled": "已取消"}
KIND_LABELS = {"profile": "使用偏好", "plan": "计划", "session": "安排", "journal": "每日记录", "gear": "装备",
               "annotation": "跑步备注", "collection": "收藏筛选", "experiment": "长期观察", "weekly_review": "周复盘", "inbox": "导入待核对"}


def table(rows, alt="记录列表"):
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", alt=alt)
    else:
        st.caption("暂无记录。")


def success(message):
    st.session_state.longterm_notice = message
    st.rerun()


def show_notice():
    message = st.session_state.pop("longterm_notice", None)
    if message:
        st.success(message)


def go(page):
    st.session_state.navigate_to = page
    st.rerun()


def select_entity(label, entities, key, title=None):
    if not entities:
        st.info("这里还没有可选择的记录。")
        return None
    mapping = {entity["id"]: entity for entity in entities}
    def caption(ident):
        entity = mapping[ident]
        if title:
            return title(entity)
        payload = entity["payload"]
        return str(payload.get("name") or payload.get("title") or payload.get("question") or payload.get("date") or ident[:8])
    ident = st.selectbox(label, list(mapping), key=key, format_func=caption)
    return mapping[ident]


def optional_number(label, value, key, minimum=0.0, maximum=10000.0, integer=False):
    raw = st.text_input(label, value="" if value is None else str(value), key=key,
                        help="留空表示未知，不自动填成0。")
    if not raw.strip():
        return None
    try:
        result = int(raw) if integer else float(raw)
        if not minimum <= result <= maximum:
            raise ValueError()
        return result
    except ValueError:
        st.caption(f"{label}需要{minimum}到{maximum}之间的{'整数' if integer else '数字'}。")
        return raw


def tags_input(label, value, key):
    raw = st.text_input(label, value="，".join(value), key=key, help="用逗号分隔，最多20个标签。")
    return list(dict.fromkeys(v.strip() for v in raw.replace("，", ",").split(",") if v.strip()))


def day_input(label, value, key):
    return st.date_input(label, value=date.fromisoformat(value) if value else date.today(), key=key).isoformat()


def archive_controls(store, entity, prefix):
    with st.expander("归档与修改历史"):
        st.caption("归档后从日常列表隐藏，仍保留关联和历史，可在备份与恢复页找回。")
        confirm = st.checkbox("确认归档此记录", key=prefix + "_archive_confirm")
        if st.button("归档", key=prefix + "_archive", disabled=not confirm):
            store.archive_entity(entity["id"], entity["revision"])
            success("已归档，历史仍保留。")
        changes = store.changes(entity["kind"], entity["id"], 20)
        table([{k: item[k] for k in ("revision", "operation", "created_at")} for item in changes], "记录的修改历史")


def evidence_download(label, value, filename, key):
    st.download_button(label, json.dumps(value, ensure_ascii=False, indent=2), file_name=filename,
                       mime="application/json", key=key)
