import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as studio  # noqa: E402
import core  # noqa: E402

H = {"X-Studio": "1"}


class PublicModeTests(unittest.TestCase):
    """Online server: every visitor has their own files, keys and jobs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = studio.PUBLIC, studio.USERS
        studio.PUBLIC, studio.USERS = True, Path(self.tmp.name)
        self.a, self.b = studio.app.test_client(), studio.app.test_client()

    def tearDown(self):
        studio.PUBLIC, studio.USERS = self.old
        self.tmp.cleanup()

    def put_file(self, client, name):
        client.get("/api/library", headers=H)   # creates the visitor's folder
        folders = sorted(Path(self.tmp.name).iterdir(), key=lambda p: p.stat().st_mtime)
        f = folders[-1] / "voice" / name
        f.write_bytes(b"x")
        return f

    def test_open_to_everyone_without_password(self):
        self.assertEqual(self.a.get("/", environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code, 200)

    def test_visitors_do_not_see_each_others_files(self):
        self.put_file(self.a, "a.mp3")
        self.put_file(self.b, "b.mp3")
        names_a = [i["name"] for i in self.a.get("/api/library", headers=H).get_json()]
        names_b = [i["name"] for i in self.b.get("/api/library", headers=H).get_json()]
        self.assertEqual((names_a, names_b), (["a.mp3"], ["b.mp3"]))
        self.assertEqual(self.b.get("/files/voice/a.mp3").status_code, 404)
        self.assertEqual(self.a.get("/files/voice/a.mp3").status_code, 200)
        r = self.b.post("/api/library/delete", json={"path": "voice/a.mp3"}, headers=H)
        self.assertNotEqual(r.status_code, 200)

    def test_keys_come_from_the_visitors_browser(self):
        s = self.a.get("/api/settings", headers={**H, "X-Key-elevenlabs-key": "abc"}).get_json()
        self.assertTrue(s["elevenlabs_key"])
        self.assertFalse(s["anthropic_key"])
        self.assertEqual(s["output"], "")
        self.assertFalse(self.b.get("/api/settings", headers=H).get_json()["elevenlabs_key"])
        r = self.a.post("/api/settings", json={"elevenlabs_key": "x"}, headers=H)
        self.assertEqual(r.status_code, 400)

    def test_post_from_another_site_refused(self):
        self.assertEqual(self.a.post("/api/library/delete", json={"path": "x"}).status_code, 403)

    def test_jobs_belong_to_their_visitor(self):
        jid = self.a.post("/api/tts", json={"text": ""}, headers=H).get_json().get("job")
        if jid:  # empty text may be refused before a job starts
            self.assertEqual(self.b.get(f"/api/job/{jid}").status_code, 404)

    def test_access_says_public(self):
        a = self.a.get("/api/access").get_json()
        self.assertTrue(a["public"])
        self.assertFalse(a["local"])

    def test_story_written_in_the_browser_is_checked(self):
        p = self.a.post("/api/story/prompt", json={"idea": "a puppy", "scenes": 3}, headers=H).get_json()
        self.assertIn("a puppy", p["prompt"])
        self.assertEqual(p["scenes"], 3)
        text = '```json\n{"title": "T", "scenes": [{"narration": "One.", "image_prompt": "dog"}]}\n```'
        s = self.a.post("/api/story/check", json={"text": text, "scenes": 3}, headers=H).get_json()
        self.assertEqual(s["story"]["scenes"][0]["narration"], "One.")
        bad = self.a.post("/api/story/check", json={"text": "not json", "scenes": 3}, headers=H)
        self.assertEqual(bad.status_code, 400)

    def test_old_visitor_folders_are_removed(self):
        self.put_file(self.a, "a.mp3")
        core.prune_users(studio.USERS, -1)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
