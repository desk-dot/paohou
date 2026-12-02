"""Route long-term screens while retaining the original single-run workspace."""
import sqlite3
import streamlit as st

from backup_ui import backup_page, preferences_page
from import_ui import inbox_page
from insights_ui import insights_page
from organizer_ui import journal_page, gear_page, organizer_page
from planning_ui import home_page, plans_page
from longterm_ui_common import show_notice

SCREENS = {"今日工作台": home_page, "计划与日历": plans_page, "每日记录": journal_page,
           "装备管理": gear_page, "数据整理": organizer_page, "导入待核对": inbox_page,
           "观察与周复盘": insights_page, "备份与恢复": backup_page, "使用偏好": preferences_page}


def render_longterm(page, store):
    show_notice()
    try:
        SCREENS[page](store)
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        st.error(f"操作未完成：{exc}")
