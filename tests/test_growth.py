import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from growth_engine import classify, choose_topic, load_state, save_state, validate_package, refresh_stats, record_upload
from assemble_video import write_scene_captions, assemble_synced_video


class GrowthTests(unittest.TestCase):
    def test_classify_focus_and_block(self):
        self.assertEqual(classify("New Hollywood movie trailer"), "entertainment")
        self.assertEqual(classify("NFL draft football"), "sports")
        self.assertEqual(classify("Nvidia AI chip"), "technology")
        self.assertIsNone(classify("Restaurant closing today"))
        self.assertIsNone(classify("Hollywood actor death"))

    def test_no_repeated_topic(self):
        state = {"uploads": []}
        choices = []
        for _ in range(20):
            row = choose_topic(state, [])
            self.assertIsNotNone(row)
            choices.append(row["topic"])
            state["uploads"].append({**row, "format": "short"})
        self.assertEqual(len(choices), len(set(choices)))
        counts = {n: sum(r["niche"] == n for r in state["uploads"]) for n in ("entertainment", "sports", "technology")}
        self.assertEqual(counts, {"entertainment": 12, "sports": 5, "technology": 3})

    def test_select_relevant_trend(self):
        state = {"uploads": []}
        candidates = [{"topic": "New movie trailer", "niche": "entertainment", "rank": 2, "kind": "trend", "articles": []}]
        self.assertEqual(choose_topic(state, candidates), candidates[0])

    def test_state_roundtrip_and_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            state = load_state(path)
            save_state(state, path)
            self.assertEqual(state, load_state(path))
            path.write_text("{}")
            with self.assertRaises(ValueError):
                load_state(path)

    def test_stats_snapshot(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        state = {"uploads": [
            {"video_id": "old", "published_at": (now - datetime.timedelta(days=3)).isoformat()},
            {"video_id": "new", "published_at": now.isoformat()}]}
        client = Mock()
        client.videos.return_value.list.return_value.execute.return_value = {"items": [
            {"id": "old", "statistics": {"viewCount": "123"}},
            {"id": "new", "statistics": {"viewCount": "45"}}]}
        refresh_stats(state, client, now)
        self.assertEqual(state["uploads"][0]["views"], 123)
        self.assertNotIn("views", state["uploads"][1])
        refresh_stats(state, client, now)
        self.assertTrue(state["uploads"][0]["mature"])

    def test_validate_complete_script(self):
        scenes = [
            {"text": "Why do movies make tiny objects feel so enormous on screen?", "visual_search": "miniature film model"},
            {"text": "The camera can move lower to emphasize the size of an object.", "visual_search": "low angle camera"},
            {"text": "Carefully chosen lighting and background help sell the illusion even more convincingly.", "visual_search": "studio lighting setup"},
            {"text": "The next time you watch a movie, look closely for perspective tricks.", "visual_search": "cinema audience"},
        ]
        p = {"title": "How films make tiny objects look enormous", "description": "Explore how camera perspective helps create movie magic.", "scenes": scenes, "tags": ["movies", "movies"]}
        self.assertEqual(validate_package(p, "short")["tags"], ["movies"])
        scenes[-1]["text"] = "This ending is cut"
        with self.assertRaises(ValueError):
            validate_package(p, "short")
        scenes[-1]["text"] = "This ending is complete."
        p["title"] = "A truncated title:"
        with self.assertRaises(ValueError):
            validate_package(p, "short")

    def test_caption_timing(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "caption.ass")
            write_scene_captions(path, "This is a scene with more than five words.", 4, True)
            content = Path(path).read_text()
            self.assertIn("PlayResY: 1920", content)
            self.assertIn("0:00:04.00", content)
            self.assertEqual(content.count("Dialogue:"), 2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
    def test_render_with_real_ffmpeg_and_mocked_media(self):
        with tempfile.TemporaryDirectory() as d:
            def tone(text, path):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.8", path], check=True)
            def footage(query, path, **kwargs):
                self.assertTrue(kwargs["strict"])
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x280:d=0.8:r=30", "-c:v", "libx264", "-threads", "1", path], check=True)
            with patch.dict(sys.modules, {
                "generate_voiceover": types.SimpleNamespace(generate_voiceover=tone),
                "fetch_visuals": types.SimpleNamespace(fetch_scene_clip=footage),
            }):
                out = os.path.join(d, "result.mp4")
                scenes = [{"text": "A complete example.", "visual_search": "model camera"}]
                assemble_synced_video(scenes, "Title", out, d, "vertical", 5, strict=True)
                data = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", out]))
                v = next(s for s in data["streams"] if s["codec_type"] == "video")
                self.assertEqual((v["width"], v["height"]), (1080, 1920))
                self.assertTrue(any(s["codec_type"] == "audio" for s in data["streams"]))
                with self.assertRaises(RuntimeError):
                    assemble_synced_video(scenes, "Title", out, d, "vertical", 0.1, strict=True)
