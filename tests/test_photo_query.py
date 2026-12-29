import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from src.ai import generate_ai_caption, parse_ai_response, photo_query
from src.models import Story
from src.pending import PendingStore, record_to_story


class PhotoQueryTests(unittest.TestCase):
    def setUp(self):
        self.story = Story(
            "New GPUs announced", "https://example.org/a", "A", "", "", 9
        )

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "test"}, clear=True)
    def test_caption_and_query_share_one_request(self):
        caption = "New graphics processors will ship later this year."
        for fields, expected in (
            ({"image_query": " Jensen  Huang "}, "Jensen Huang"),
            ({"image_query": "filetype:bitmap"}, ""),
            ({}, ""),
        ):
            raw = json.dumps(
                dict(approved=True, caption=caption, reason="ok", **fields)
            )
            self.assertEqual(parse_ai_response(raw), (True, caption, "ok"))
            reply = {"choices": [{"message": {"content": f"```json\n{raw}\n```"}}]}
            self.story.image_query = "old query"
            with patch("src.ai.urllib.request.urlopen") as request:
                request.return_value = io.BytesIO(json.dumps(reply).encode())
                result = generate_ai_caption(self.story)
            request.assert_called_once()
            self.assertIn(b"image_query", request.call_args.args[0].data)
            self.assertEqual(result, (caption, "approved", "ok"))
            self.assertEqual(self.story.image_query, expected)
            self.assertEqual(photo_query(self.story), expected or "GPU")

    def test_legacy_fallback_never_forwards_search_syntax(self):
        story = replace(self.story, title="Company reports quarterly results")
        for value in (
            None,
            [],
            "x" * 49,
            "one two three four",
            "robot OR cat",
            "cat -dog",
            "incategory:Art",
            "robot\ncat",
            "business handshake",
            "nsfw",
        ):
            story.image_query = value
            self.assertEqual(photo_query(story), "")
        story.summary = "The company is building two data centres."
        self.assertEqual(photo_query(story), "data center")

    def test_cached_approval_restores_query_for_pending_and_fresh_stories(self):
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pending.json"
            store = PendingStore(path)
            store.upsert_stories([self.story], now, 0)
            fresh = replace(self.story)
            self.story.image_query = "Jensen Huang"
            store.mark_ai_evaluated(self.story, "approved", "ok", "caption", now)
            store.save()
            store = PendingStore(path)
            record = store.pending_records()[0]
            self.assertEqual(record_to_story(record).image_query, "Jensen Huang")
            self.assertEqual(len(store.cached_ai_result(fresh)), 4)
            self.assertEqual(fresh.image_query, "Jensen Huang")
            del record["image_query"]
            self.assertEqual(photo_query(record_to_story(record)), "GPU")
            self.assertIsNotNone(store.cached_ai_result(fresh))
            self.assertEqual(fresh.image_query, "")
