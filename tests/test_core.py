"""Offline unit tests for the pure parts of core.py.  Run:  python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import core  # noqa: E402


class TextTests(unittest.TestCase):
    def test_split_text_keeps_all_words_and_limit(self):
        text = " ".join(f"Sentence number {i} is here." for i in range(200))
        chunks = core.split_text(text, limit=300)
        self.assertTrue(all(len(c) <= 300 for c in chunks))
        self.assertEqual(" ".join(chunks).split(), text.split())

    def test_split_text_khmer_and_no_spaces(self):
        km = "សួស្តីពិភពលោក។" * 100
        chunks = core.split_text(km, limit=200)
        self.assertTrue(all(len(c) <= 200 for c in chunks))
        self.assertEqual("".join(chunks).replace(" ", ""), km)

    def test_split_text_empty(self):
        self.assertEqual(core.split_text("   "), [])

    def test_srt(self):
        self.assertEqual(core.srt_time(3723.456), "01:02:03,456")
        srt = core.make_srt([(0, 1.5, "Hi"), (1.5, 3, "There")])
        self.assertEqual(srt, "1\n00:00:00,000 --> 00:00:01,500\nHi\n\n2\n00:00:01,500 --> 00:00:03,000\nThere\n\n")

    def test_ass_time(self):
        self.assertEqual(core.ass_time(61.25), "0:01:01.25")


class KhmerCaptionTests(unittest.TestCase):
    def test_never_breaks_after_coeng(self):
        text = "ក្មេងស្រីម្នាក់ដើរចូលទៅក្នុងព្រៃដ៏ស្រស់ស្អាតនៅពេលព្រឹកព្រលឹម"
        lines = core.wrap_caption(text, 12)
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(lines), text)
        for ln in lines[1:]:
            self.assertFalse(ln[0] in "ាិីឹឺុូួើឿៀេែៃោៅំះៈ៉៊់៌៍៎៏័្")  # line never starts with a sign
        for ln in lines[:-1]:
            self.assertNotEqual(ln[-1], "្")

    SENTENCE = "សុភាដកដង្ហើមជ្រៅ រួចរត់ម្ដងទៀត—ខ្លែងហោះខ្ពស់លើមេឃ! នាងញញឹម ហើយកាន់ដៃតាជាមួយនឹងខ្សែខ្លែង។"

    def test_khmer_breaks_between_words(self):
        # a real AI-writer sentence: no break inside មួយ, ខ្ពស់, ម្ដង, ញញឹម
        for width in (20, 26, 33):
            lines = core.wrap_caption(self.SENTENCE, width)
            for word in ("មួយ", "ខ្ពស់", "ម្ដង", "ញញឹម"):
                for a, b in zip(lines, lines[1:]):
                    for k in range(1, len(word)):
                        self.assertFalse(a.endswith(word[:k]) and b.startswith(word[k:]),
                                         f"{word} split at width {width}: {lines}")

    def test_long_caption_shrinks_to_three_lines(self):
        with tempfile.TemporaryDirectory() as d:
            body = core.caption_ass(self.SENTENCE, 3, Path(d) / "a.ass", (720, 1280)).read_text(encoding="utf-8-sig")
        self.assertLessEqual(body.strip().splitlines()[-1].count("\\N"), 2)

    def test_english_wrap(self):
        lines = core.wrap_caption("the quick brown fox jumps over the lazy dog", 15)
        self.assertTrue(all(len(l) <= 15 for l in lines))
        self.assertEqual(" ".join(lines), "the quick brown fox jumps over the lazy dog")

    def test_caption_ass_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = core.caption_ass("សួស្តី {test}", 3.2, Path(d) / "a.ass", (720, 1280))
            body = p.read_text(encoding="utf-8-sig")
            self.assertIn("Khmer UI", body)
            self.assertIn("PlayResY: 1280", body)
            self.assertIn("0:00:03.20", body)
            self.assertNotIn("{test}", body)  # braces would be read as ASS override codes


class MovieTests(unittest.TestCase):
    def test_split_scenes(self):
        self.assertEqual(core.split_scenes("One.\nTwo.\n\n"), ["One.", "Two."])
        self.assertEqual(core.split_scenes("One. Two! Three?"), ["One.", "Two!", "Three?"])
        self.assertEqual(core.split_scenes("មួយ។ ពីរ។"), ["មួយ។", "ពីរ។"])
        self.assertEqual(core.split_scenes(""), [])

    def test_build_prompt(self):
        p = core.build_prompt("A robot in a city", "Anime", "a red robot")
        self.assertIn("A robot in a city", p)
        self.assertIn("Main character: a red robot", p)
        self.assertTrue(p.endswith("No text, no watermark."))

    def test_fit_image_every_aspect(self):
        img = Image.new("RGB", (1024, 768))
        for size in core.ASPECTS.values():
            self.assertEqual(core.fit_image(img, size).size, size)

    def test_xfade_graph_offsets(self):
        graph, v, a = core.xfade_graph([4.0, 5.0, 6.0], "fade", t=0.5)
        self.assertIn("offset=3.500", graph)
        self.assertIn("offset=8.000", graph)  # 4 + 5 - 0.5 - 0.5
        self.assertEqual((v, a), ("[v2]", "[a2]"))
        self.assertEqual(graph.count("acrossfade"), 2)

    def test_xfade_short_clip(self):
        graph, _, _ = core.xfade_graph([0.9, 3.0], "fade", t=0.5)
        self.assertIn("duration=0.300", graph)  # never longer than a third of the shortest clip

    def test_camera_moves(self):
        for m in core.CAMERA_MOVES:
            self.assertIn("zoompan", core.camera_filter(m, 4, (720, 1280)))
            self.assertIn("s=720x1280", core.camera_filter(m, 4, (720, 1280)))

    def test_own_picture_is_fitted(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "photo.png"
            Image.new("RGBA", (600, 900), (255, 0, 0, 128)).save(src)  # portrait PNG with alpha
            out, is_video = core.use_own_visual(src, Path(d) / "v00", (1280, 720))
            self.assertFalse(is_video)
            self.assertEqual(out.suffix, ".jpg")
            with Image.open(out) as im:
                self.assertEqual((im.size, im.mode), ((1280, 720), "RGB"))

    def test_own_video_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "clip.mp4"
            core.run([core.FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1",
                      "-pix_fmt", "yuv420p", str(src)])
            out, is_video = core.use_own_visual(src, Path(d) / "v01", (720, 1280))
            self.assertTrue(is_video)
            self.assertAlmostEqual(core.media_duration(out), 1.0, places=1)

    def test_own_file_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            for name, data in (("notes.txt", b"hi"), ("broken.jpg", b"not a picture")):
                bad = Path(d) / name
                bad.write_bytes(data)
                with self.assertRaises(core.UserError):
                    core.use_own_visual(bad, Path(d) / "v02", (1280, 720))

    def test_project_ids_are_checked(self):
        for bad in ("", "../x", "20261208_130107_565d/../..", "C:/Windows"):
            with self.assertRaises(core.UserError):
                core.load_project(bad)
        with self.assertRaises(core.UserError):  # well-formed but gone (cleaned up)
            core.load_project("19990101_000000_abcd")

    def test_transitions(self):
        self.assertIsNone(core.TRANSITIONS["none"])
        self.assertEqual(core.TRANSITIONS["dip to black"], "fadeblack")


class StoryTests(unittest.TestCase):
    def test_check_story_ok(self):
        s = core._check_story({"title": " T ", "character": "c",
                               "scenes": [{"narration": "a", "image_prompt": "b"},
                                          {"narration": " ", "image_prompt": "x"}]}, 3)
        self.assertEqual(s["title"], "T")
        self.assertEqual(len(s["scenes"]), 1)

    def test_check_story_bad(self):
        with self.assertRaises(core.UserError):
            core._check_story({"scenes": [{"text": "a"}]}, 3)
        with self.assertRaises(core.UserError):
            core._check_story({"scenes": []}, 3)

    def test_foreign_script_removed(self):
        s = core._check_story({"scenes": [{"narration": "សុភាក៏ลองរត់ទៅមុខ។", "image_prompt": "x"}]}, 2, "Khmer")
        self.assertEqual(s["scenes"][0]["narration"], "សុភាក៏រត់ទៅមុខ។")

    def test_empty_idea(self):
        with self.assertRaises(core.UserError):
            core.write_story("  ")

    def test_schema_matches_prompt(self):
        self.assertEqual(set(core.STORY_SCHEMA["required"]), {"title", "character", "scenes"})


class RecordingTests(unittest.TestCase):
    def test_browser_recording_becomes_mp3(self):
        with tempfile.TemporaryDirectory() as d:
            webm = Path(d) / "20261208_000000_abcd_recording-1.webm"  # what a browser sends
            core.run([core.FFMPEG, "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=3",
                      "-c:a", "libopus", str(webm)])
            mp3 = core._as_mp3(webm)
            self.assertEqual(mp3.suffix, ".mp3")
            self.assertFalse(webm.exists())
            self.assertAlmostEqual(core.media_duration(mp3), 3.0, delta=0.2)

    def test_mp3_is_left_alone_and_junk_refused(self):
        with tempfile.TemporaryDirectory() as d:
            mp3 = Path(d) / "a.mp3"
            mp3.write_bytes(b"x")
            self.assertEqual(core._as_mp3(mp3), mp3)
            junk = Path(d) / "20261208_000000_abcd_notes.webm"
            junk.write_bytes(b"not audio")
            with self.assertRaises(core.UserError):
                core._as_mp3(junk)

    def test_scene_narration_is_trimmed(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "narration-1.webm"   # 1 s silence, 2 s voice, 1 s silence
            core.run([core.FFMPEG, "-y", "-f", "lavfi", "-i",
                      "aevalsrc='if(between(t,1,3),0.5*sin(2*PI*220*t),0)':d=4", "-c:a", "libopus", str(src)])
            dest = Path(d) / "scene_01.mp3"
            dest.write_bytes(b"old")
            core.use_own_voice(src, dest)
            self.assertAlmostEqual(core.media_duration(dest), 2.0, delta=0.4)
            self.assertFalse(list(Path(d).glob("*_new*")))

    def test_silent_or_junk_narration_refused(self):
        with tempfile.TemporaryDirectory() as d:
            quiet = Path(d) / "quiet.webm"
            core.run([core.FFMPEG, "-y", "-f", "lavfi", "-i", "anullsrc=d=3", "-c:a", "libopus", str(quiet)])
            junk = Path(d) / "junk.webm"
            junk.write_bytes(b"not audio")
            dest = Path(d) / "scene_01.mp3"
            dest.write_bytes(b"old")
            for bad in (quiet, junk):
                with self.assertRaises(core.UserError):
                    core.use_own_voice(bad, dest)
            self.assertEqual(dest.read_bytes(), b"old")   # the scene keeps its narration


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = core.OUT
        core.OUT = Path(self.tmp.name)
        for s in core.LIBRARY_DIRS:
            (core.OUT / s).mkdir()

    def tearDown(self):
        core.OUT = self.old
        self.tmp.cleanup()

    def test_list_and_delete(self):
        f = core.OUT / "downloads" / "My list" / "a.mp4"
        f.parent.mkdir()
        f.write_bytes(b"x")
        (core.OUT / "voice" / "b.mp3").write_bytes(b"yy")
        items = core.list_library()
        self.assertEqual({i["path"] for i in items}, {"downloads/My list/a.mp4", "voice/b.mp3"})
        core.delete_output("downloads/My list/a.mp4")
        self.assertFalse(f.parent.exists())  # empty playlist folder removed
        self.assertTrue((core.OUT / "downloads").exists())  # library folder kept

    def test_delete_refuses_outside(self):
        (core.OUT / "settings.json").write_text("{}")
        for bad in ("../x", "settings.json", "downloads", "downloads/../settings.json", "C:/Windows/win.ini"):
            with self.assertRaises(core.UserError, msg=bad):
                core.delete_output(bad)
        self.assertTrue((core.OUT / "settings.json").exists())


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = core.SETTINGS_FILE
        core.SETTINGS_FILE = Path(self.tmp.name) / "settings.json"

    def tearDown(self):
        core.SETTINGS_FILE = self.old
        self.tmp.cleanup()

    def test_empty_keeps_key_and_clear(self):
        core.save_settings({"elevenlabs_key": "abc"})
        core.save_settings({"elevenlabs_key": "", "replicate_token": "r"})
        s = core.load_settings()
        self.assertEqual((s["elevenlabs_key"], s["replicate_token"]), ("abc", "r"))
        core.save_settings({"clear": True})
        self.assertFalse(any(core.load_settings().get(k) for k in core.SETTING_KEYS))


class OnlineMemoryTests(unittest.TestCase):
    def test_online_ffmpeg_is_limited_and_output_stays_last(self):
        from unittest import mock
        seen = {}

        def fake(cmd, **kw):
            seen["cmd"] = cmd
            return mock.Mock(returncode=0)
        with mock.patch.object(core, "ONLINE", True), mock.patch.object(core.subprocess, "run", fake):
            core.run([core.FFMPEG, "-y", "-i", "a.mp4", "b.mp4"])
        self.assertEqual(seen["cmd"][-1], "b.mp4")
        self.assertIn("-threads", seen["cmd"])
        with mock.patch.object(core, "ONLINE", False), mock.patch.object(core.subprocess, "run", fake):
            core.run([core.FFMPEG, "-y", "-i", "a.mp4", "b.mp4"])
        self.assertNotIn("-threads", seen["cmd"])


class VoiceForTextTests(unittest.TestCase):
    def setUp(self):
        self._v = core._VOICES
        core._VOICES = [{"id": "zu-ZA-ThembaNeural", "gender": "Male", "locale": "zu-ZA"},
                        {"id": "en-US-AriaNeural", "gender": "Female", "locale": "en-US"}]

    def tearDown(self):
        core._VOICES = self._v

    def test_khmer_text_gets_a_khmer_voice(self):
        self.assertEqual(core.voice_for_text("សួស្តី ពិភពលោក", "zu-ZA-ThembaNeural"), "km-KH-PisethNeural")
        self.assertEqual(core.voice_for_text("សួស្តី", "en-US-AriaNeural"), "km-KH-SreymomNeural")

    def test_other_text_keeps_its_voice(self):
        self.assertEqual(core.voice_for_text("Hello world", "en-US-AriaNeural"), "en-US-AriaNeural")
        self.assertEqual(core.voice_for_text("សួស្តី", "km-KH-SreymomNeural"), "km-KH-SreymomNeural")


if __name__ == "__main__":
    unittest.main()
