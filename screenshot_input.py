"""Interpret extraction envelopes; curve descriptions stay separate from exact metrics."""
import json

FIELDS = ("total_distance_km", "total_duration_s", "cadence_spm", "step_length_m", "elevation_gain_m")
LABELS = {"cadence": "步频", "pace": "配速", "heart_rate": "心率", "elevation": "海拔", "other": "其他"}


def parse_extraction(message):
    content = message.get("content")
    if not isinstance(content, str):
        raise ValueError("模型没有返回文本数据")
    value = content.strip()
    if value.startswith("```"):
        if "\n" not in value:
            raise ValueError("模型返回了空代码块")
        value = value.split("\n", 1)[1].rsplit("```", 1)[0]
    result = json.loads(value)
    if not isinstance(result, dict) or not isinstance(result.get("splits", []), list):
        raise ValueError("模型数据结构不符合要求")
    warnings = result.get("uncertainties", [])
    if not isinstance(warnings, list) or any(not isinstance(x, str) for x in warnings):
        raise ValueError("识别疑点应为文字列表")
    warnings = warnings[:30]
    observations = result.get("chart_observations", [])
    if not isinstance(observations, list) or len(observations) > 12:
        raise ValueError("曲线观察格式不正确")
    cleaned = []
    for item in observations:
        if not isinstance(item, dict) or type(item.get("image")) is not int or not 1 <= item["image"] <= 6:
            raise ValueError("曲线观察缺少有效图片编号")
        metric = item.get("metric")
        if metric not in LABELS:
            raise ValueError("曲线类型不支持")
        trend, limit = item.get("trend"), item.get("limitations")
        if not all(isinstance(v, str) and 0 < len(v) <= 500 for v in (trend, limit)):
            raise ValueError("曲线观察需要趋势描述和限制说明")
        cleaned.append({"image": item["image"], "metric": metric, "trend": trend, "limitations": limit})
        warnings.append(f"图{item['image']}·{LABELS[metric]}曲线（视觉描述，待本人核对）：{trend}；限制：{limit}")
    evidence = result.get("field_evidence", {})
    if not isinstance(evidence, dict):
        raise ValueError("数值来源应为对象")
    # Curves cannot supply exact aggregate fields. Printed aggregate labels can.
    for field in FIELDS:
        source = evidence.get(field)
        valid_source = (isinstance(source, dict) and source.get("basis") == "printed_summary"
                        and type(source.get("image")) is int and 1 <= source["image"] <= 6
                        and isinstance(source.get("text"), str) and bool(source["text"].strip()))
        if (source is not None or cleaned) and not valid_source:
            if result.get(field) is not None:
                result[field] = None
                warnings.append(f"{field}没有明确汇总文字依据，已留空；请人工补充。")
    result["uncertainties"] = warnings
    result["chart_observations"] = cleaned
    return result
