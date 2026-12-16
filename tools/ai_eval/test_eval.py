import inspect
import unittest
from unittest.mock import patch

import aiohttp
from pydantic import SecretStr

from natrium.config import Settings
from natrium.services import diary_ai

from . import _baseline
from .__main__ import measure
from .fixtures import make_cases
from .provider import Provider


class OfflineEvaluationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cases = {case.name: case for case in make_cases()}
        self.settings = Settings.model_construct(openai_api_key=SecretStr("offline-test"))

    async def measure_case(self, name, policy):
        analyzer = diary_ai if policy == "after" else _baseline
        result = await measure(analyzer.analyze, self.settings, self.cases[name], policy)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["paid_calls"], 0)
        self.assertGreater(result["request_body_bytes"], 0)
        return result

    async def test_first_photo_reports_missing_second_dish(self):
        row = await self.measure_case("different_dishes", "before")
        self.assertEqual(row["missing"], 1)
        self.assertEqual(row["photos_sent"], 1)
        self.assertEqual(row["photos_withheld_by_policy"], 1)

    async def test_split_baseline_reports_duplicate_views(self):
        row = await self.measure_case("one_plate_three_views", "before_split")
        self.assertEqual(row["duplicates"], 2)
        self.assertEqual(row["provider_calls"]["responses"], 3)
        self.assertEqual(row["photos_sent"], 3)

    async def test_label_and_multimodal_single_request(self):
        label = await self.measure_case("label", "before")
        self.assertTrue(label["label_matches"])
        row = await self.measure_case("text_and_voice", "before")
        self.assertEqual(row["missing"], 0)
        self.assertGreater(row["voice_bytes_sent"], 0)
        self.assertEqual(row["provider_calls"], {"responses": 1, "audio/transcriptions": 1})

    async def test_album_contract(self):
        if "photos" not in inspect.signature(diary_ai.analyze).parameters:
            self.skipTest("Current analyzer still uses the legacy contract")
        for case_name in ("one_plate_three_views", "different_dishes", "album_text_voice"):
            with self.subTest(case=case_name):
                row = await self.measure_case(case_name, "after")
                self.assertEqual(row["missing"], 0)
                self.assertEqual(row["duplicates"], 0)
                self.assertEqual(row["photos_sent"], len(self.cases[case_name].photos))
                self.assertEqual(row["provider_calls"]["responses"], 1)

    async def test_unknown_http_endpoint_fails_closed(self):
        with patch.object(aiohttp.ClientSession, "_request", Provider().request):
            async with aiohttp.ClientSession() as client:
                with self.assertRaisesRegex(AssertionError, "Unexpected HTTP request"):
                    await client.get("https://example.invalid")
