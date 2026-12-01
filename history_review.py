"""Choose a transparent history baseline and describe recent recorded pace."""
from statistics import median

from analysis_tools import calculate_metrics, validate_record


def comparable_history(current_record, *, run_date, purpose, history, exclude_id=None):
    current = calculate_metrics(validate_record(current_record))
    eligible = []
    for item in history:
        if item["id"] == exclude_id or item["run_date"] > str(run_date):
            continue
        if item["record"] == current_record and item["run_date"] == str(run_date):
            continue
        other = item["metrics"]
        if other["scope"] != current["scope"]:
            continue
        if abs(other["distance_km"] - current["distance_km"]) > \
                min(other["distance_km"], current["distance_km"]) * 0.1:
            continue
        eligible.append(item)
    eligible.sort(key=lambda row: (row["run_date"], row["id"]), reverse=True)
    same_purpose = [row for row in eligible if purpose != "未标注" and row["purpose"] == purpose]
    chosen = same_purpose if same_purpose else eligible
    return {"runs": chosen, "purpose_matched": bool(same_purpose),
            "distance_scope_matches": len(eligible)}


def recent_pace(current_record, comparable_runs):
    current = calculate_metrics(validate_record(current_record))
    recent = comparable_runs[:5]
    series = [{"label": row["run_date"], "pace_s_per_km": row["metrics"]["average_pace_s_per_km"]}
              for row in reversed(recent)]
    series.append({"label": "本次", "pace_s_per_km": current["average_pace_s_per_km"]})
    prior = [row["metrics"]["average_pace_s_per_km"] for row in comparable_runs[:3]]
    prior_median = median(prior) if len(prior) == 3 else None
    return {"series": series, "prior_three_median": prior_median,
            "current_minus_median": None if prior_median is None else
            current["average_pace_s_per_km"] - prior_median}


def context_notes(current_metadata, baseline):
    notes = []
    if current_metadata["purpose"] != "未标注" and baseline.get("purpose", "未标注") != "未标注" \
            and current_metadata["purpose"] != baseline["purpose"]:
        notes.append("两次训练目的不同，数值变化不能当作同类训练的进退。")
    if current_metadata["route"] and baseline.get("route") and \
            current_metadata["route"] != baseline["route"]:
        notes.append("两次路线或场地标注不同。")
    if current_metadata["weather"] and baseline.get("weather") and \
            current_metadata["weather"] != baseline["weather"]:
        notes.append("两次天气标注不同。")
    if current_metadata["effort"] is not None and baseline.get("effort") is not None:
        notes.append(f"主观用力：上次 {baseline['effort']}/10，本次 {current_metadata['effort']}/10；"
                     "这是本人感受记录，不用于推断原因。")
    if not all((current_metadata["route"], current_metadata["weather"],
                current_metadata["effort"] is not None, baseline.get("route"),
                baseline.get("weather"), baseline.get("effort") is not None)):
        notes.append("路线、天气或主观用力有缺项，无法核对两次条件是否相近。")
    if not notes:
        notes.append("已填写的背景标注相同，但仍不能证明两次实际训练条件相同。")
    return notes


def offline_comparison_report(card, *, current_metadata, baseline, trend, purpose_matched):
    lines = ["# 跑后 · 历史配速复盘", "",
             f"本次日期：{current_metadata['run_date']}；基线日期：{baseline['run_date']}。",
             f"训练目的：上次 {baseline['purpose']}，本次 {current_metadata['purpose']}。",
             "", f"## {card['question']}", "", card["answer"], card["observation"]]
    if not purpose_matched:
        lines.append("训练目的未匹配或未标注：仅按距离和统计口径选择基线。")
    for limit in card["limits"]:
        lines.append(f"- 可比性限制：{limit}。")
    lines.extend(["", "## 背景核对", ""])
    lines.extend(f"- {note}" for note in context_notes(current_metadata, baseline))
    lines.extend(["", "## 近期记录", ""])
    if trend["prior_three_median"] is None:
        lines.append("同类历史不足 3 条，暂不计算近期中位数。")
    else:
        direction = "慢" if trend["current_minus_median"] > 0 else "快" if trend["current_minus_median"] < 0 else "相同"
        lines.append(f"本次比最近 3 条基线的配速中位数{direction} "
                     f"{abs(trend['current_minus_median']):.1f} 秒/km。")
    lines.extend(["", "| 记录 | 均配速（秒/km） |", "| --- | ---: |"])
    lines.extend(f"| {row['label']} | {row['pace_s_per_km']:.1f} |" for row in trend["series"])
    lines.extend(["", "## 下次补记", "", card["next_check"],
                  "", "工程容差和趋势只描述记录差异，不能推断体能变化或原因。"])
    return "\n".join(lines) + "\n"
