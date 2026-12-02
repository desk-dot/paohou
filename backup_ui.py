"""Recoverable storage, checksummed checkpoints and explicit privacy preferences."""
from datetime import date
import hashlib
import streamlit as st

from longterm_models import KINDS
from longterm_ui_common import table, success, tags_input, KIND_LABELS
from longterm_backup import (export_longterm, preview_longterm, import_longterm, create_checkpoint,
                             list_checkpoints, read_checkpoint, workspace_health, checkpoint_directory)
from upload_limits import WORKSPACE_MIB


def preferences_page(store):
    st.header("使用偏好")
    entities = store.list_entities("profile")
    entity = entities[0] if entities else None
    profile = store.profile()
    with st.form("profile_form"):
        focus = st.text_area("我希望长期用跑后解决什么问题", value=profile["focus"],
                             placeholder="例如：持续记录每周安排和实际执行，核对同类跑步的差异。")
        week_start = st.selectbox("我的一周从哪天开始", list(range(7)), index=profile["week_start"],
                                  format_func=lambda n: "周" + "一二三四五六日"[n])
        baseline = st.number_input("常用历史窗口（天）", min_value=7, max_value=365, value=profile["baseline_days"])
        purpose = st.text_input("常用训练目的", value=profile["default_purpose"])
        tags = tags_input("常用标签", profile["preferred_tags"], "profile_tags")
        st.write("以下选项决定新调查快照能否包含对应摘要；旧调查沿用创建时快照。")
        journal = st.checkbox("允许新调查使用近28天每日记录统计摘要", value=profile["journal_in_agent"])
        gear = st.checkbox("允许新调查使用装备累计使用摘要", value=profile["gear_in_agent"])
        st.caption("默认不发送这两类摘要；每次调查仍需确认发送。不会自动发送每日记录全文或本机数据库。")
        if st.form_submit_button("保存使用偏好"):
            store.save_entity("profile", {"focus": focus, "week_start": week_start, "baseline_days": baseline,
                "default_purpose": purpose, "preferred_tags": tags, "journal_in_agent": journal, "gear_in_agent": gear},
                entity["id"] if entity else None, entity["revision"] if entity else None)
            success("偏好已保存。新调查将使用这些授权选项。")
    st.subheader("本机数据位置")
    st.code(str(store.path.resolve()), language=None)
    st.caption("复制这个路径用于自己备份或排查；模型密钥不保存在这里。")


def recovery_page(store):
    st.subheader("跑步回收站")
    refs = [r for r in store.run_references(True) if r["deleted"]]
    if refs:
        mapping = {r["uid"]: r for r in refs}
        ident = st.selectbox("要恢复的跑步", list(mapping),
                            format_func=lambda ref: f"{mapping[ref]['snapshot']['run_date']} · {mapping[ref]['snapshot']['purpose']} · {ref[:8]}")
        st.json(mapping[ident]["snapshot"], expanded=False)
        confirm = st.checkbox("确认恢复这条跑步及其稳定关联", key="restore_run_confirm")
        if st.button("恢复所选跑步", disabled=not confirm, key="restore_run"):
            store.restore_run(ident, mapping[ident]["revision"])
            success("跑步已恢复，原有安排和备注仍能通过稳定编号关联。")
    else:
        st.caption("回收站为空。")
    st.subheader("归档记录")
    kind = st.selectbox("归档类型", list(KINDS), format_func=KIND_LABELS.get, key="archived_kind")
    entities = [e for e in store.list_entities(kind, True) if e["archived"]]
    if not entities:
        st.caption("此类型暂无归档。")
        return
    mapping = {e["id"]: e for e in entities}
    ident = st.selectbox("选择归档", list(mapping), format_func=lambda ref: str(mapping[ref]["payload"].get("name") or mapping[ref]["payload"].get("title") or mapping[ref]["payload"].get("date") or ref[:8]))
    if st.button("恢复归档记录", key="restore_entity"):
        store.archive_entity(ident, mapping[ident]["revision"], archived=False)
        success("记录已恢复到日常列表。")


def checkpoints_page(store):
    st.caption("批量修改、重复合并及导入前会保存本机检查点。只有程序运行并执行这些操作时才备份，没有后台定时任务。")
    if st.button("立即保存本机检查点", key="create_checkpoint"):
        receipt = create_checkpoint(store)
        success("已保存检查点：" + receipt["filename"])
    checkpoints = list_checkpoints(store)
    table([{"文件": r["filename"], "时间": r["created_at"], "字节": r["size_bytes"], "仍存在": r["exists"]} for r in checkpoints],
          "本机检查点及文件是否存在")
    st.caption("位置：" + str(checkpoint_directory(store)))
    if not checkpoints:
        return
    mapping = {r["filename"]: r for r in checkpoints if r["exists"]}
    if not mapping:
        st.warning("已登记文件都不在原目录，请检查是否被移动。")
        return
    filename = st.selectbox("选择检查点", list(mapping), key="checkpoint_file")
    if st.button("校验此检查点", key="verify_checkpoint"):
        data = read_checkpoint(store, filename)
        info = preview_longterm(data)
        st.session_state.checkpoint_verified = {"filename": filename, "sha256": info["sha256"]}
        st.success(f"文件校验及关联校验通过，包含{info['active_runs']}条有效跑步。")
    verified = st.session_state.get("checkpoint_verified")
    if verified and verified["filename"] == filename:
        confirm = st.checkbox("确认合并恢复；同编号冲突保留当前版本", key="checkpoint_restore_confirm")
        if st.button("从检查点合并恢复", disabled=not confirm, key="checkpoint_restore"):
            data = read_checkpoint(store, filename)
            create_checkpoint(store, "before_restore")
            result = import_longterm(store, data)
            st.session_state.pop("checkpoint_verified", None)
            success(f"恢复完成：新增跑步{result['runs_added']}条，长期记录{result['entities_added']}条；保留本机冲突{len(result['conflicts'])}项。")


def transfers_page(store):
    st.caption("这里的长期完整备份包含计划、每日记录、装备、待核对区、回收站和修改历史。旧版工作台备份仍可在原导入与备份页使用。")
    if st.button("准备完整备份下载", key="prepare_longterm_export"):
        st.session_state.longterm_export = export_longterm(store)
    if st.session_state.get("longterm_export"):
        st.download_button("下载已准备的完整备份", st.session_state.longterm_export,
                           file_name=f"paohou-longterm-{date.today()}.json", mime="application/json", key="download_longterm")
        st.caption("下载内容是点击准备时的快照；之后有修改请重新准备。含个人记录，请自行保管。")
    uploaded = st.file_uploader("上传长期完整备份", type=["json"], max_upload_size=WORKSPACE_MIB, key="longterm_upload")
    if uploaded is None:
        return
    data = uploaded.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    if st.button("先校验备份与所有关联", key="preview_longterm"):
        st.session_state.longterm_restore_preview = preview_longterm(data)
    preview = st.session_state.get("longterm_restore_preview")
    if preview and preview["sha256"] == digest:
        st.write(f"有效跑步{preview['active_runs']}条；回收站{preview['trashed_runs']}条；修改历史{preview['history_entries']}项。")
        table([{"类型": KIND_LABELS[k], "条数": v} for k, v in preview["entities"].items()], "完整备份各类记录数量")
        confirm = st.checkbox("我确认合并这些数据，同编号冲突保留本机内容；不覆盖较新的数据", key="longterm_restore_confirm")
        if st.button("确认合并恢复完整工作台", disabled=not confirm, key="longterm_restore"):
            create_checkpoint(store, "before_restore")
            result = import_longterm(store, data)
            st.session_state.longterm_restore_result = result
            st.session_state.pop("longterm_restore_preview", None)
            success("合并恢复已完成。")
    if st.session_state.get("longterm_restore_result"):
        result = st.session_state.longterm_restore_result
        st.write(f"新增跑步{result['runs_added']}条，长期记录{result['entities_added']}条，复用跑步{result['runs_reused']}条。")
        table(result["conflicts"], "恢复时保留本机版本的冲突")


def backup_page(store):
    st.header("备份与恢复")
    mode = st.selectbox("数据保护操作", ["完整备份与迁移", "本机检查点", "回收站与归档", "完整性检查"], key="backup_mode")
    if mode == "完整备份与迁移":
        transfers_page(store)
    elif mode == "本机检查点":
        checkpoints_page(store)
    elif mode == "回收站与归档":
        recovery_page(store)
    elif st.button("执行本机完整性检查", key="health_check"):
        result = workspace_health(store)
        if result["integrity"] == ["ok"] and result["relations"] == "ok":
            st.success("数据库结构与长期关联检查通过。")
        else:
            st.warning("检测到需要核对的问题，请先备份并保留本机文件。")
        st.json(result)
