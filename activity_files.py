"""Offline GPX track summaries. Coordinates are used in memory and never staged."""
from datetime import datetime, timedelta, timezone
import math
import xml.etree.ElementTree as ET

from analysis_tools import format_pace
from upload_limits import check_size

GPX_MIB = 10
MAX_POINTS = 100000
EARTH_RADIUS_M = 6371008.8


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def child_text(element, name):
    child = next((node for node in element if local_name(node.tag) == name), None)
    return child.text.strip() if child is not None and child.text else None


def finite_coordinate(value, low, high, label):
    try:
        number = float(value)
    except (ValueError, TypeError):
        raise ValueError(f"GPX {label}不是数字") from None
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f"GPX {label}超出合法范围")
    return number


def parse_time(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("GPX时间格式无效") from None
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("GPX时间缺少时区，不能猜测本地时间")
    return stamp.astimezone(timezone.utc)


def haversine(a, b):
    lat1, lat2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat = lat2 - lat1
    dlon = math.radians(b["lon"] - a["lon"])
    value = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1, max(0, value))))


def parse_tracks(data):
    check_size(data, GPX_MIB, "GPX文件")
    # Block declarations before parsing, including UTF-16/32 encodings.
    probe = data.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in probe or b"<!ENTITY" in probe:
        raise ValueError("不接受含DTD或实体声明的GPX文件")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("GPX不是有效XML") from None
    if local_name(root.tag) != "gpx":
        raise ValueError("文件根元素不是GPX")
    tracks, total = [], 0
    for track in root:
        if local_name(track.tag) != "trk":
            continue
        segments = []
        for segment in track:
            if local_name(segment.tag) != "trkseg":
                continue
            points = []
            for point in segment:
                if local_name(point.tag) != "trkpt":
                    continue
                total += 1
                if total > MAX_POINTS:
                    raise ValueError("GPX轨迹点超过100000，请先分割活动文件")
                points.append({"lat": finite_coordinate(point.get("lat"), -90, 90, "纬度"),
                               "lon": finite_coordinate(point.get("lon"), -180, 180, "经度"),
                               "time": parse_time(child_text(point, "time"))})
            if points:
                segments.append(points)
        if segments:
            tracks.append(segments)
    if not tracks:
        raise ValueError("GPX没有已记录轨迹；路线规划rte和独立路标wpt不能当作一次实际跑步")
    if len(tracks) > 20:
        raise ValueError("单个文件最多20条轨迹，请分批")
    return tracks


def interpolate_splits(intervals, size_km=1.0):
    if not 0.1 <= size_km <= 10:
        raise ValueError("分段长度应在0.1到10km之间")
    target_m = size_km * 1000
    distance, seconds, result = 0.0, 0.0, []
    for meters, elapsed in intervals:
        if meters <= 0:
            seconds += elapsed
            continue
        remaining_m, remaining_s = meters, elapsed
        while remaining_m > 1e-8:
            take = min(target_m - distance, remaining_m)
            used_s = remaining_s * take / remaining_m
            distance += take
            seconds += used_s
            remaining_m -= take
            remaining_s -= used_s
            if distance >= target_m - 1e-8:
                result.append({"distance_km": distance / 1000, "duration_s": seconds,
                               "pace": format_pace(seconds / (distance / 1000))})
                distance, seconds = 0.0, 0.0
    if distance > 0.1:
        result.append({"distance_km": distance / 1000, "duration_s": seconds,
                       "pace": format_pace(seconds / (distance / 1000))})
    elif seconds and result:
        result[-1]["duration_s"] += seconds
        result[-1]["pace"] = format_pace(result[-1]["duration_s"] / result[-1]["distance_km"])
    return result


def summarize_track(segments, utc_offset=8):
    if type(utc_offset) is not int or not -12 <= utc_offset <= 14:
        raise ValueError("日期时区偏移应为-12到14的整数小时")
    meters, observed, gaps, missing, intervals = 0.0, 0.0, [], 0, []
    timestamps = []
    previous_time = None
    for points in segments:
        for point in points:
            if point["time"] is not None:
                if previous_time is not None and point["time"] < previous_time:
                    raise ValueError("GPX时间倒退，请核对是否拼接了不同活动")
                previous_time = point["time"]
                timestamps.append(point["time"])
        for a, b in zip(points, points[1:]):
            distance = haversine(a, b)
            meters += distance
            if a["time"] is None or b["time"] is None:
                missing += 1
                continue
            elapsed = (b["time"] - a["time"]).total_seconds()
            if elapsed < 0 or elapsed == 0 and distance > 0.1:
                raise ValueError("GPX相邻移动点的时间未递增，不能计算配速")
            if elapsed > 120:
                gaps.append(elapsed)
            else:
                observed += elapsed
            intervals.append((distance, elapsed))
    elapsed = (timestamps[-1] - timestamps[0]).total_seconds() if len(timestamps) >= 2 else None
    complete_time = sum(len(points) for points in segments) == len(timestamps)
    if not complete_time:
        elapsed = None
    local_day = timestamps[0].astimezone(timezone(timedelta(hours=utc_offset))).date().isoformat() if timestamps else ""
    warnings = ["距离由轨迹点球面距离估算，不是Keep或设备原始汇总；GPS漂移和采样稀疏会影响结果。",
                "没有保存坐标、轨迹名称或精确时间；日期按本人所选时区转换。"]
    if len(segments) > 1:
        warnings.append("轨迹有多个段，段间不连接直线；总历时可能包含暂停和段间间隔。")
    if gaps:
        warnings.append(f"有{len(gaps)}个相邻采样间隔超过120秒，不能把这些间隔推断为跑步或休息。")
    if not complete_time:
        warnings.append("部分轨迹点缺时间，总用时留空，请人工填写已确认用时。")
    eligible = complete_time and len(segments) == 1 and not gaps and elapsed is not None and elapsed > 0
    splits = interpolate_splits(intervals) if eligible else []
    return {"distance_km": meters / 1000, "elapsed_seconds": elapsed, "observed_seconds": observed if complete_time else None,
            "gap_count": len(gaps), "gap_seconds": sum(gaps), "missing_time_intervals": missing,
            "point_count": sum(len(points) for points in segments), "segment_count": len(segments),
            "date": local_day, "utc_offset": utc_offset, "splits": splits,
            "split_method": "按相邻采样点内匀速进行距离插值，仅在单段且时间连续时提供", "warnings": warnings}


def preview_gpx(data, utc_offset=8):
    return [summarize_track(segments, utc_offset) for segments in parse_tracks(data)]


def gpx_draft(preview, *, duration_choice="elapsed", confirmed_seconds=None, include_splits=False):
    if duration_choice not in ("elapsed", "manual"):
        raise ValueError("用时仅可选择含暂停总历时或人工确认值")
    duration = preview["elapsed_seconds"] if duration_choice == "elapsed" else confirmed_seconds
    if duration is not None and (isinstance(duration, bool) or not isinstance(duration, (int, float))
                                 or not math.isfinite(duration) or duration <= 0):
        raise ValueError("确认用时应为正数秒")
    warnings = list(preview["warnings"])
    warnings.append("输入来源：GPX轨迹估算。用时口径：" + ("含暂停总历时" if duration_choice == "elapsed" else "本人确认的用时"))
    splits = []
    if include_splits:
        if duration_choice != "elapsed" or not preview["splits"]:
            raise ValueError("改用人工用时或轨迹不连续时不能混用插值分段")
        splits = [{"distance_km": row["distance_km"], "pace": row["pace"]} for row in preview["splits"]]
        warnings.append("1km分段是轨迹插值估算，配速显示有秒级舍入误差，不是原始公里圈。")
    raw = {"total_distance_km": preview["distance_km"], "total_duration_s": duration,
           "splits": splits, "uncertainties": warnings}
    return {"line": 1, "record": raw, "metadata": {"run_date": preview["date"], "purpose": "未标注",
             "effort": None, "route": "", "weather": ""}, "issues": []}
