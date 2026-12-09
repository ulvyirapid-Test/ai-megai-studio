import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import access  # noqa: E402
import app as studio  # noqa: E402

PHONE = {"REMOTE_ADDR": "192.168.1.23"}


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = access.FILE
        access.FILE = Path(self.tmp.name) / "access.json"
        access._fails.clear()
        self.c = studio.app.test_client()

    def tearDown(self):
        access.FILE = self.old
        self.tmp.cleanup()

    def phone(self):
        return studio.app.test_client()

    def sign_in(self, client, pw):
        return client.post("/login", data={"password": pw}, environ_base=PHONE)

    def test_this_computer_needs_no_password(self):
        self.assertEqual(self.c.get("/api/access").status_code, 200)
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_no_password_means_no_other_devices(self):
        r = self.c.get("/api/library", environ_base=PHONE)
        self.assertEqual(r.status_code, 403)

    def test_password_is_set_from_this_computer_only(self):
        r = self.c.get("/", environ_base=PHONE)
        self.assertIn("e=nopw", r.headers["Location"])
        self.assertEqual(self.c.post("/api/password", json={"password": "secret123"}, environ_base=PHONE).status_code, 403)
        self.assertEqual(self.c.post("/api/password", json={"password": "123"}).status_code, 400)
        self.assertEqual(self.c.post("/api/password", json={"password": "secret123"}).status_code, 200)
        self.assertTrue(self.c.get("/api/access").get_json()["password"])
        self.assertTrue(access.check("secret123"))

    def test_phone_must_sign_in(self):
        access.set_password("secret123")
        ph = self.phone()
        self.assertEqual(ph.get("/api/library", environ_base=PHONE).status_code, 401)
        r = ph.get("/", environ_base=PHONE)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/login"))
        self.assertEqual(ph.get("/login", environ_base=PHONE).status_code, 200)
        self.assertIn("e=wrong", self.sign_in(ph, "nope").headers["Location"])
        self.assertEqual(ph.get("/api/library", environ_base=PHONE).status_code, 401)
        self.sign_in(ph, "secret123")
        self.assertEqual(ph.get("/api/library", environ_base=PHONE).status_code, 200)
        a = ph.get("/api/access", environ_base=PHONE).get_json()
        self.assertFalse(a["local"])
        self.assertEqual(ph.post("/api/open_output", json={}, environ_base=PHONE).status_code, 403)
        ph.get("/logout", environ_base=PHONE)
        self.assertEqual(ph.get("/api/library", environ_base=PHONE).status_code, 401)

    def test_tunnel_counts_as_other_device(self):
        access.set_password("secret123")
        r = self.c.get("/api/library", headers={"X-Forwarded-For": "100.64.0.7"})
        self.assertEqual(r.status_code, 401)

    def test_new_password_signs_everyone_out(self):
        access.set_password("secret123")
        ph = self.phone()
        self.sign_in(ph, "secret123")
        self.assertEqual(ph.get("/api/library", environ_base=PHONE).status_code, 200)
        access.set_password("another456")
        self.assertEqual(ph.get("/api/library", environ_base=PHONE).status_code, 401)

    def test_too_many_wrong_tries_wait(self):
        access.set_password("secret123")
        ph = self.phone()
        for _ in range(access.MAX_FAILS):
            self.sign_in(ph, "wrong")
        self.assertIn("e=wait", self.sign_in(ph, "secret123").headers["Location"])
        self.assertEqual(ph.get("/api/library", environ_base=PHONE).status_code, 401)

    def test_short_password_refused(self):
        with self.assertRaises(ValueError):
            access.set_password("12345")
        self.assertFalse(access.has_password())


if __name__ == "__main__":
    unittest.main()
