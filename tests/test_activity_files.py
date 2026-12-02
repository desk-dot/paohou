from datetime import datetime, timezone
import json
import math
import unittest
from unittest import mock

from activity_files import (preview_gpx, parse_tracks, parse_time, haversine,
                            gpx_draft, interpolate_splits, EARTH_RADIUS_M)
from import_workbench import stage_import, pending_preview, commit_inbox
from longterm_fixtures import StoreFixture


def gpx(points, segments=None, namespace=True):
    def segment(items):
        nodes = []
        for lat, lon, stamp in items:
            time = f"<time>{stamp}</time>" if stamp else ""
            nodes.append(f'<trkpt lat="{lat}" lon="{lon}">{time}</trkpt>')
        return "<trkseg>" + "".join(nodes) + "</trkseg>"
    ns = ' xmlns="http://www.topografix.com/GPX/1/1"' if namespace else ""
    return (f'<gpx version="1.1"{ns}><trk><name>PRIVATE TRACK NAME</name>' +
            "".join(segment(items) for items in (segments or [points])) + "</trk></gpx>").encode()


POINTS = [(0, 0, "2026-11-01T15:59:00Z"), (0, 0.005, "2026-11-01T16:00:00Z"),
          (0, 0.01, "2026-11-01T16:01:00Z")]


class GPXTests(unittest.TestCase):
    def test_known_equator_distance_and_elapsed(self):
        result = preview_gpx(gpx(POINTS))[0]
        self.assertAlmostEqual(result["distance_km"], EARTH_RADIUS_M * math.pi / 180 * 0.01 / 1000, places=8)
        self.assertEqual(result["elapsed_seconds"], 120)
        self.assertEqual(result["observed_seconds"], 120)
        self.assertEqual(result["point_count"], 3)
        self.assertEqual(result["date"], "2026-11-01")
        self.assertEqual(result["segment_count"], 1)

    def test_user_timezone_selects_date_without_changing_elapsed(self):
        points = [(0, 0, "2026-11-01T23:59:00Z"), (0, 0.01, "2026-11-02T00:00:00Z")]
        utc = preview_gpx(gpx(points), 0)[0]
        beijing = preview_gpx(gpx(points), 8)[0]
        self.assertEqual(utc["date"], "2026-11-01")
        self.assertEqual(beijing["date"], "2026-11-02")
        self.assertEqual(utc["elapsed_seconds"], beijing["elapsed_seconds"])
        for invalid in (True, 15, -13, 8.5):
            with self.assertRaises(ValueError):
                preview_gpx(gpx(points), invalid)

    def test_namespace_free_track_and_offset_timestamps(self):
        points = [(0, 0, "2026-11-01T23:59:00+08:00"), (0, 0.01, "2026-11-02T00:00:00+08:00")]
        result = preview_gpx(gpx(points, namespace=False))[0]
        self.assertEqual(result["date"], "2026-11-01")
        self.assertEqual(result["elapsed_seconds"], 60)
        self.assertEqual(parse_time("2026-11-01T08:00:00+08:00"), datetime(2026, 11, 1, tzinfo=timezone.utc))

    def test_disconnected_segments_do_not_bridge_coordinates(self):
        segments = [POINTS[:2], [(1, 1, "2026-11-01T16:10:00Z"), (1, 1.005, "2026-11-01T16:11:00Z")]]
        result = preview_gpx(gpx([], segments=segments))[0]
        self.assertLess(result["distance_km"], 1.2)
        self.assertEqual(result["elapsed_seconds"], 720)
        self.assertEqual(result["observed_seconds"], 120)
        self.assertEqual(result["splits"], [])
        self.assertTrue(any("不连接" in warning for warning in result["warnings"]))

    def test_large_sampling_gap_is_not_claimed_as_moving_time(self):
        points = [(0, 0, "2026-11-01T00:00:00Z"), (0, 0.01, "2026-11-01T00:10:00Z")]
        result = preview_gpx(gpx(points))[0]
        self.assertEqual(result["gap_count"], 1)
        self.assertEqual(result["gap_seconds"], 600)
        self.assertEqual(result["elapsed_seconds"], 600)
        self.assertEqual(result["observed_seconds"], 0)
        self.assertEqual(result["splits"], [])

    def test_missing_time_preserves_distance_and_leaves_duration_unknown(self):
        points = [POINTS[0], (0, 0.005, None), POINTS[-1]]
        result = preview_gpx(gpx(points))[0]
        self.assertGreater(result["distance_km"], 1)
        self.assertIsNone(result["elapsed_seconds"])
        self.assertIsNone(result["observed_seconds"])
        self.assertEqual(result["missing_time_intervals"], 2)
        self.assertIsNone(gpx_draft(result)["record"]["total_duration_s"])
        self.assertEqual(gpx_draft(result, duration_choice="manual", confirmed_seconds=600)["record"]["total_duration_s"], 600)

    def test_non_increasing_time_with_motion_is_rejected(self):
        for stamp in ("2026-11-01T15:58:00Z", POINTS[0][2]):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                preview_gpx(gpx([POINTS[0], (0, 0.01, stamp)]))

    def test_missing_timezone_and_malformed_time_are_rejected(self):
        for stamp in ("2026-11-01T12:00:00", "tomorrow", "2026-13-01T12:00:00Z"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                preview_gpx(gpx([(0, 0, stamp)]))

    def test_invalid_coordinates_and_root_are_rejected(self):
        for lat, lon in ((91, 0), (0, 181), ("NaN", 0), (0, "inf"), ("bad", 0)):
            with self.subTest(lat=lat, lon=lon), self.assertRaises(ValueError):
                preview_gpx(gpx([(lat, lon, None)]))
        for data in (b"<tcx/>", b"<gpx>", b'<gpx><rte><rtept lat="0" lon="0"/></rte></gpx>'):
            with self.assertRaises(ValueError):
                preview_gpx(data)

    def test_entities_including_utf16_are_blocked(self):
        xml = '<!DOCTYPE gpx [<!ENTITY secret "secret">]><gpx>&secret;</gpx>'
        for encoding in ("utf-8", "utf-16", "utf-32"):
            with self.subTest(encoding=encoding), self.assertRaisesRegex(ValueError, "实体"):
                preview_gpx(xml.encode(encoding))

    def test_point_and_file_limits(self):
        with mock.patch("activity_files.MAX_POINTS", 2):
            with self.assertRaisesRegex(ValueError, "轨迹点"):
                parse_tracks(gpx(POINTS))
        with self.assertRaises(ValueError):
            parse_tracks(b" " * (10 * 1024 * 1024 + 1))
        many = b"<gpx>" + b"<trk><trkseg><trkpt lat='0' lon='0'/></trkseg></trk>" * 21 + b"</gpx>"
        with self.assertRaisesRegex(ValueError, "20"):
            parse_tracks(many)

    def test_dateline_short_arc_and_identical_points(self):
        self.assertLess(haversine({"lat": 0, "lon": 179.999}, {"lat": 0, "lon": -179.999}), 230)
        self.assertEqual(haversine({"lat": 90, "lon": 1}, {"lat": 90, "lon": 1}), 0)

    def test_interpolated_splits_conserve_distance_and_time(self):
        splits = interpolate_splits([(500, 150), (1500, 450), (250, 90)])
        self.assertEqual([r["distance_km"] for r in splits], [1, 1, 0.25])
        self.assertAlmostEqual(sum(r["duration_s"] for r in splits), 690)
        self.assertEqual([r["pace"] for r in splits], ["5:00", "5:00", "6:00"])
        stopped = interpolate_splits([(1000, 300), (0, 60)])
        self.assertEqual(stopped[0]["duration_s"], 360)
        self.assertEqual(stopped[0]["pace"], "6:00")

    def test_manual_duration_cannot_reuse_elapsed_splits(self):
        preview = preview_gpx(gpx(POINTS))[0]
        with self.assertRaisesRegex(ValueError, "混用"):
            gpx_draft(preview, duration_choice="manual", confirmed_seconds=300, include_splits=True)
        for invalid in (True, float("nan"), 0, -1):
            with self.assertRaises(ValueError):
                gpx_draft(preview, duration_choice="manual", confirmed_seconds=invalid)
        draft = gpx_draft(preview, include_splits=True)
        self.assertEqual(len(draft["record"]["splits"]), 2)
        self.assertTrue(any("插值估算" in s for s in draft["record"]["uncertainties"]))


class GPXWorkflowTests(StoreFixture):
    def test_full_offline_import_requires_confirmation_and_persists_no_coordinates(self):
        raw = gpx(POINTS)
        draft = gpx_draft(preview_gpx(raw)[0], include_splits=True)
        result = stage_import(self.store, [draft], "synthetic.gpx", raw)
        self.assertEqual(self.store.list_runs(), [])
        preview = pending_preview(self.store, result["batch_id"])
        selected = {r["entity_id"]: r["revision"] for r in preview["rows"]}
        with self.assertRaises(ValueError):
            commit_inbox(self.store, selected, confirmed=False)
        commit_inbox(self.store, selected, confirmed=True)
        run = self.store.enriched_runs()[0]
        self.assertGreater(run["metrics"]["distance_km"], 1)
        self.assertEqual(run["metrics"]["duration_s"], 120)
        from longterm_backup import export_longterm
        stored = export_longterm(self.store).decode()
        for private in ("PRIVATE TRACK NAME", '"lat"', '"lon"', "15:59:00", "<trkpt"):
            self.assertNotIn(private, stored)
