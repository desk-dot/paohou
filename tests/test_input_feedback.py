import io
import json
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

from model_client import ModelClient, ModelError
from screenshot_input import parse_extraction
from upload_limits import check_size, check_images, MIB


class ScreenshotTests(unittest.TestCase):
    def parse(self, **fields):
        return parse_extraction({"content": json.dumps(fields)})

    def chart(self):
        return [{"image": 1, "metric": "cadence", "trend": "中段波动", "limitations": "没有明确均值"}]

    def test_curve_observations_survive_without_usable_totals(self):
        result = self.parse(splits=[], chart_observations=self.chart())
        self.assertEqual(len(result["chart_observations"]), 1)
        self.assertIn("待本人核对", result["uncertainties"][0])

    def test_curve_estimates_and_missing_sources_are_not_exact_metrics(self):
        result = self.parse(cadence_spm=170, total_duration_s=900, total_distance_km=3,
                            chart_observations=self.chart(), field_evidence={
                                "total_distance_km": {"basis": "printed_summary", "image": 1, "text": "3km"},
                                "total_duration_s": {"basis": "curve_estimate"}})
        self.assertIsNone(result["cadence_spm"])
        self.assertIsNone(result["total_duration_s"])
        self.assertEqual(result["total_distance_km"], 3)

    def test_printed_summary_on_chart_can_be_edited(self):
        result = self.parse(cadence_spm=170, chart_observations=self.chart(), field_evidence={
            "cadence_spm": {"basis": "printed_summary", "image": 1, "text": "平均步频170"}})
        self.assertEqual(result["cadence_spm"], 170)

    def test_bad_observations_fail_with_clear_error(self):
        for chart in ({}, [{"image": 0}], [{"image": 1, "metric": "cadence", "trend": 3}]):
            with self.assertRaises(ValueError):
                self.parse(chart_observations=chart)


class InputLimitTests(unittest.TestCase):
    def test_exact_limit_accepted_and_one_byte_over_rejected(self):
        for limit in (1, 5, 10, 20, 30):
            check_size(limit * MIB, limit, "输入")
            with self.assertRaisesRegex(ValueError, "MiB"):
                check_size(limit * MIB + 1, limit, "输入")

    def test_image_count_single_and_batch_limits(self):
        class SizedImage:
            def __init__(self, size):
                self.size = size
            def __len__(self):
                return self.size
        image = (SizedImage(10 * MIB), "image/png")
        check_images([image, image])
        for batch in ([], [(b"a", "image/png")] * 7, [image] * 3,
                      [(SizedImage(10 * MIB + 1), "image/png")]):
            with self.assertRaises(ValueError):
                check_images(batch)


class ModelFailureTests(unittest.TestCase):
    def test_http_errors_give_actions_without_server_body_or_key(self):
        client = ModelClient("https://example.invalid/v1", "secret-test-key", "test")
        for status, expected in ((401, "密钥"), (402, "额度"), (403, "权限"), (404, "模型ID"),
                                 (429, "稍后"), (500, "本机")):
            failure = HTTPError(client.base_url, status, "private-server-text", {}, io.BytesIO(b"private-body"))
            with mock.patch("model_client.build_opener") as opener:
                opener.return_value.open.side_effect = failure
                with self.assertRaises(ModelError) as caught:
                    client.chat([])
            self.assertIn(expected, str(caught.exception))
            for sensitive in ("secret-test-key", "private-body", "private-server-text"):
                self.assertNotIn(sensitive, str(caught.exception))

    def test_timeout_and_network_failure_offer_offline_path(self):
        for error in (TimeoutError(), URLError("private-proxy-details")):
            with mock.patch("model_client.build_opener") as opener:
                opener.return_value.open.side_effect = error
                with self.assertRaisesRegex(ModelError, "本地复盘"):
                    ModelClient("https://example.invalid/v1", "fake-key", "test").chat([])

    def test_full_endpoint_rejected_before_request(self):
        with self.assertRaisesRegex(ModelError, "Base URL"):
            ModelClient("https://example.invalid/v1/chat/completions", "fake-key", "test")
