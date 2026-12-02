"""Deterministic running metrics. No model or network is needed."""
import math
import re


def number(value, label, *, optional=False, allow_zero=False):
    if value is None or value == "":
        if optional:
            return None
        raise ValueError(f"{label}不能为空")
    if isinstance(value, bool):
        raise ValueError(f"{label}必须是数字")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是数字") from None
    if not math.isfinite(value) or value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f"{label}必须是{'非负' if allow_zero else '正'}有限数值")
    return value


def pace_seconds(value):
    """Accept M:SS, M'SS\" or Keep-style M′SS″; numeric seconds also allowed."""
    if isinstance(value, (int, float)):
        return number(value, "配速秒数")
    value = str(value).strip().replace("′", "'").replace("″", '"').replace("’", "'")
    match = re.fullmatch(r"(\d+)[:']([0-5]\d)\"?", value)
    if not match:
        raise ValueError(f"配速 {value!r} 应写为 分:秒，例如 6:05")
    return number(int(match[1]) * 60 + int(match[2]), "配速")


def format_pace(seconds):
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes}:{seconds:02d}"


def validate_record(raw):
    if not isinstance(raw, dict):
        raise ValueError("记录必须是 JSON 对象")
    record = {}
    for key, label, zero in [
        ("total_distance_km", "总距离（km）", False),
        ("total_duration_s", "总用时（秒）", False),
        ("cadence_spm", "全程步频（步/分钟）", False),
        ("step_length_m", "全程单步步幅（米/步）", False),
        ("elevation_gain_m", "累计爬升（米）", True),
    ]:
        record[key] = number(raw.get(key), label, optional=True, allow_zero=zero)
    splits = raw.get("splits", [])
    if not isinstance(splits, list) or len(splits) > 500:
        raise ValueError("splits 必须是列表，最多 500 段")
    record["splits"] = []
    for i, split in enumerate(splits, 1):
        if not isinstance(split, dict):
            raise ValueError(f"第 {i} 段必须是对象")
        row = {
            "distance_km": number(split.get("distance_km"), f"第 {i} 段距离"),
            "pace_s_per_km": pace_seconds(split.get("pace")),
        }
        for key in ("cadence_spm", "step_length_m", "elevation_gain_m"):
            row[key] = number(split.get(key), f"第 {i} 段 {key}", optional=True,
                              allow_zero=key == "elevation_gain_m")
        record["splits"].append(row)
    if not splits and not (record["total_distance_km"] and record["total_duration_s"]):
        raise ValueError("请补充分段距离和配速，或同时提供总距离及总用时")
    uncertainties = raw.get("uncertainties", [])
    if not isinstance(uncertainties, list) or not all(isinstance(x, str) for x in uncertainties):
        raise ValueError("uncertainties 必须是字符串列表")
    record["uncertainties"] = uncertainties
    return record


def calculate_metrics(record):
    """Use reported totals when complete; otherwise use one consistent split scope."""
    splits = record["splits"]
    split_distance = sum(s["distance_km"] for s in splits)
    split_duration = sum(s["distance_km"] * s["pace_s_per_km"] for s in splits)
    warnings = list(record["uncertainties"])
    has_totals = bool(record["total_distance_km"] and record["total_duration_s"])
    distance = record["total_distance_km"] if has_totals else split_distance
    duration = record["total_duration_s"] if has_totals else split_duration
    scope = "已确认全程汇总" if has_totals else "已录入分段（不一定覆盖全程）"
    if not has_totals:
        warnings.append("全程距离或用时缺失：均配速仅按已录入分段估算。")
    if splits and record["total_distance_km"]:
        if abs(split_distance - record["total_distance_km"]) > max(0.02, record["total_distance_km"] * 0.01):
            warnings.append("分段距离之和与全程距离不一致，请检查末段、重复行或漏图；分段走势仅代表已录入部分。")
    if splits and record["total_duration_s"]:
        if abs(split_duration - record["total_duration_s"]) > max(5, record["total_duration_s"] * 0.01):
            warnings.append("分段推算用时与总用时不一致，请检查暂停口径、配速识别或分段完整性。")
    if record["cadence_spm"] is None:
        warnings.append("全程平均步频缺失；不把部分分段步频当作全程平均值。")
    if record["step_length_m"] is None:
        warnings.append("全程平均步幅缺失；不据此判断跑姿。")
    if record["elevation_gain_m"] is None:
        warnings.append("全程累计爬升缺失；海拔、净高差不能替代累计爬升。")
    half_delta = None
    if len(splits) >= 2:
        midpoint = split_distance / 2
        position = first_time = 0.0
        for split in splits:
            overlap = max(0, min(split["distance_km"], midpoint - position))
            first_time += overlap * split["pace_s_per_km"]
            position += split["distance_km"]
        half_delta = ((split_duration - first_time) - first_time) / midpoint
    return {
        "distance_km": distance, "duration_s": duration,
        "average_pace_s_per_km": duration / distance,
        "average_pace": format_pace(duration / distance), "scope": scope,
        "split_distance_km": split_distance, "split_duration_s": split_duration,
        "second_minus_first_half_s_per_km": half_delta,
        "cadence_spm": record["cadence_spm"], "step_length_m": record["step_length_m"],
        "elevation_gain_m": record["elevation_gain_m"], "warnings": warnings,
        "splits": splits,
    }


COMPARE_FIELDS = ("average_pace", "cadence_spm", "step_length_m", "elevation_gain_m")
COMPARE_LABELS = {"average_pace": "均配速", "cadence_spm": "步频",
                  "step_length_m": "步幅", "elevation_gain_m": "爬升"}
_METRIC_KEY = {"average_pace": "average_pace_s_per_km"}


def _compare_tolerances(metrics):
    """Engineering tolerances per field; None when the field is missing."""
    pace = None if metrics["average_pace_s_per_km"] is None else \
        max(5, metrics["duration_s"] * 0.01) / metrics["distance_km"]
    cadence = metrics["cadence_spm"]
    step = metrics["step_length_m"]
    gain = metrics["elevation_gain_m"]
    return {
        "average_pace": pace,
        "cadence_spm": None if cadence is None else max(1, cadence * 0.01),
        "step_length_m": None if step is None else max(0.01, step * 0.01),
        "elevation_gain_m": None if gain is None else max(1, gain * 0.05),
    }


def _clean_number(value):
    value = round(value, 3)
    return int(value) if value == int(value) else value


def compare_runs(raw_runs):
    """Compare 2–20 confirmed run records pairwise using per-run tolerances.

    Verdict is "close" when the absolute difference does not exceed the sum of
    both runs' tolerances, "unknown" when either side is missing, otherwise
    "different". These are engineering tolerances, not sports-science thresholds.
    """
    if not isinstance(raw_runs, (list, tuple)) or not 2 <= len(raw_runs) <= 20:
        raise ValueError("compare_runs 需要 2 到 20 条已确认记录")
    runs = []
    for index, raw in enumerate(raw_runs, 1):
        metrics = calculate_metrics(validate_record(raw))
        runs.append({"metrics": metrics, "summary": {
            "index": index,
            "distance_km": metrics["distance_km"],
            "average_pace": metrics["average_pace"],
            "average_pace_s_per_km": metrics["average_pace_s_per_km"],
            "second_minus_first_half_s_per_km": metrics["second_minus_first_half_s_per_km"],
            "cadence_spm": metrics["cadence_spm"],
            "step_length_m": metrics["step_length_m"],
            "elevation_gain_m": metrics["elevation_gain_m"],
            "scope": metrics["scope"],
            "warnings": list(metrics["warnings"]),
            "tolerances": _compare_tolerances(metrics),
        }})
    comparisons = {field: [] for field in COMPARE_FIELDS}
    notes = ["前后半程差没有定义工程容差，仅返回数值，不参与 close/unknown 判定。",
             "记录未包含路线、天气、训练目的与体感；指标差异不能单独解释变化原因。"]
    for position_a in range(len(runs)):
        for position_b in range(position_a + 1, len(runs)):
            run_a, run_b = runs[position_a], runs[position_b]
            pair = [run_a["summary"]["index"], run_b["summary"]["index"]]
            distance_a = run_a["summary"]["distance_km"]
            distance_b = run_b["summary"]["distance_km"]
            if abs(distance_a - distance_b) > min(distance_a, distance_b) * 0.1:
                notes.append(f"第 {pair[0]} 次与第 {pair[1]} 次距离相差超过较短距离的 10%，"
                             "配速比较需结合训练目的核对。")
            if run_a["metrics"]["scope"] != run_b["metrics"]["scope"]:
                notes.append(f"第 {pair[0]} 次与第 {pair[1]} 次统计口径不同"
                             f"（{run_a['metrics']['scope']} vs {run_b['metrics']['scope']}），"
                             "均配速相关比较仅供参考。")
            for field in COMPARE_FIELDS:
                value_a = run_a["metrics"][_METRIC_KEY.get(field, field)]
                value_b = run_b["metrics"][_METRIC_KEY.get(field, field)]
                tol_a = run_a["summary"]["tolerances"][field]
                tol_b = run_b["summary"]["tolerances"][field]
                if None in (value_a, value_b, tol_a, tol_b):
                    comparisons[field].append({"pair": pair, "delta": None, "verdict": "unknown"})
                    notes.append(f"第 {pair[0]} 次与第 {pair[1]} 次有一方缺少{COMPARE_LABELS[field]}，比较标记为 unknown。")
                else:
                    verdict = "close" if abs(value_a - value_b) <= tol_a + tol_b else "different"
                    comparisons[field].append({"pair": pair,
                                               "delta": _clean_number(abs(value_a - value_b)),
                                               "verdict": verdict})
    for run in runs:
        index = run["summary"]["index"]
        if run["metrics"]["second_minus_first_half_s_per_km"] is None:
            notes.append(f"第 {index} 次分段不足 2 段，前后半程差未计算。")
        if run["summary"]["warnings"]:
            notes.append(f"第 {index} 次有 {len(run['summary']['warnings'])} 条数据警告，比较前请先核对。")
    return {"count": len(runs), "runs": [run["summary"] for run in runs],
            "comparisons": comparisons, "comparability_notes": notes}


def pace_question_card(comparison):
    """Answer one narrow question from a two-run comparison: did recorded pace change?

    This is an evidence card, not a judgement about fitness or why pace changed.
    """
    if comparison["count"] != 2:
        raise ValueError("配速问题卡只接受两条跑步记录")
    previous, current = comparison["runs"]
    before = previous["average_pace_s_per_km"]
    after = current["average_pace_s_per_km"]
    pace = comparison["comparisons"]["average_pace"][0]
    threshold = (previous["tolerances"]["average_pace"]
                 + current["tolerances"]["average_pace"])
    limits = []
    if abs(previous["distance_km"] - current["distance_km"]) > min(
            previous["distance_km"], current["distance_km"]) * 0.1:
        limits.append("两次距离相差超过较短距离的 10%")
    if previous["scope"] != current["scope"]:
        limits.append("两次统计口径不同")
    pace_warning_prefixes = ("全程距离或用时缺失", "分段距离之和与全程距离不一致",
                             "分段推算用时与总用时不一致")
    pace_warnings = [warning for run in (previous, current)
                     for warning in run["warnings"]
                     if warning.startswith(pace_warning_prefixes)]
    if pace_warnings:
        limits.append("至少一条记录有配速相关的数据警告")
    if limits:
        status = "limited"
        answer = "记录可计算配速差，但暂不判定两次是否可比。"
    elif pace["verdict"] == "close":
        status = "within_tolerance"
        answer = "两次记录的均配速差未超过工程容差。"
    else:
        status = "changed"
        answer = "两次记录的均配速差超过工程容差。"
    direction = "快" if after < before else "慢" if after > before else "相同"
    observation = (f"上次 {previous['average_pace']}，本次 {current['average_pace']}；"
                   f"本次记录配速{direction} {abs(after - before):.1f} 秒/km，"
                   f"合并工程容差 {threshold:.1f} 秒/km。")
    return {"question": "这次记录的均配速与上次相比变了吗？", "status": status,
            "answer": answer, "observation": observation, "limits": limits,
            "next_check": "下次同时记录路线、天气、训练目的和主观体感，才能讨论变化可能与什么有关。"}


def local_review(metrics):
    """Transparent fallback: observations, no invented physiology or prescriptions."""
    def display(value, unit):
        return "未提供" if value is None else f"{value:g} {unit}"
    lines = ["# 跑步复盘（本地规则版）", "", f"统计口径：{metrics['scope']}。",
             f"- 距离：{metrics['distance_km']:.2f} km；用时：{metrics['duration_s']:g} 秒。",
             f"- 平均配速：{metrics['average_pace']} /km（用时 ÷ 距离）。",
             f"- 全程步频：{display(metrics['cadence_spm'], '步/分钟')}。",
             f"- 全程单步步幅：{display(metrics['step_length_m'], '米/步')}。",
             f"- 累计爬升：{display(metrics['elevation_gain_m'], '米')}。", "", "## 分段观察"]
    delta = metrics["second_minus_first_half_s_per_km"]
    if delta is None:
        lines.append("分段不足，无法比较前后半程。")
    else:
        lines.append(f"按已录入分段的距离等分，后半程比前半程{'慢' if delta >= 0 else '快'} {abs(delta):.1f} 秒/km。跨分段边界按段内匀速估算。")
    lines.extend(["", "## 下一次如何复盘", "记录本次跑步目的、主观疲劳程度、是否停顿，以及天气和路况；下次在相似条件下比较配速与体感。",
                  "单次记录不能确定变速原因，也不能据此判定体能退步、跑姿问题或伤病。步频和步幅不设统一达标值。",
                  "缺少近期训练量和恢复情况时，不生成具体加量或高强度训练处方。", "", "## 数据待核对"])
    lines.extend(f"- {w}" for w in metrics["warnings"])
    if not metrics["warnings"]:
        lines.append("当前字段未触发一致性提醒；仍需与原图核对。")
    return "\n".join(lines)
