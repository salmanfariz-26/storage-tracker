"""Hosted (public online demo) mode. Synthetic temp folders only; disk telemetry mocked."""

import http.client
import json
import os
import threading
import time
import unittest
from unittest import mock

try:
    from helpers import TempTree, write
except ImportError:
    from .helpers import TempTree, write

from storagetracker import hosted, server

SITE = "storage-tracker-demo.example.com"


class HostedCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = TempTree()
        base = cls.t.path
        cls.home = hosted.build_demo_home(base)
        # A private file next to the demo folder: the demo must never reach it.
        cls.secret_dir = os.path.join(base, "server-private")
        write(os.path.join(cls.secret_dir, "keys.txt"), 100)
        cls.srv = server.create_server(port=0, data_dir=os.path.join(base, "data"), home=cls.home,
                                       volumes_dir=os.path.join(base, "vols"), hosted_mode=True)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.thread.join(5)
        cls.t.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            h = {"Host": SITE}
            h.update(headers or {})
            conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
            resp = conn.getresponse()
            payload = resp.read()
            return resp.status, dict((k.lower(), v) for k, v in resp.getheaders()), payload
        finally:
            conn.close()

    def post(self, path, body, headers=None):
        h = {"X-Storage-Tracker": "1", "Content-Type": "application/json", "Origin": f"https://{SITE}"}
        h.update(headers or {})
        status, _, payload = self.request("POST", path, body, h)
        return status, json.loads(payload)

    def get(self, path):
        status, _, payload = self.request("GET", path)
        return status, json.loads(payload)

    def test_demo_home_has_every_kind_of_file(self):
        status, js = self.post("/api/scans", {"path": self.home})
        self.assertEqual(status, 202)
        deadline = time.time() + 20
        while js["status"] == "running" and time.time() < deadline:
            time.sleep(0.05)
            js = self.get(f"/api/scans/{js['id']}")[1]
        kinds = {k["id"] for k in js["result"]["kinds"]}
        for want in ("photos", "screenshots", "video", "documents", "archives", "audio",
                     "python", "java", "code", "dev", "appdata"):
            self.assertIn(want, kinds)
        self.assertGreater(js["result"]["size"], 100 * hosted.MB)

    def test_paths_outside_the_demo_are_refused(self):
        for bad in ("/", "/etc", self.secret_dir, os.path.dirname(self.home), self.home + "/../server-private"):
            for endpoint in ("/api/scans", "/api/folders"):
                status, js = self.post(endpoint, {"path": bad})
                self.assertEqual((status, js["error"]["code"]), (403, "outside_demo"), (endpoint, bad))
        # "~" is the demo home, and folders inside it are allowed.
        status, js = self.post("/api/folders", {"path": "~/Pictures"})
        self.assertIn(status, (200, 201))
        self.assertEqual(js["path"], os.path.join(self.home, "Pictures"))

    def test_symlink_out_of_the_demo_is_refused(self):
        link = os.path.join(self.home, "escape")
        os.symlink(self.secret_dir, link)
        try:
            status, js = self.post("/api/scans", {"path": link})
            self.assertEqual((status, js["error"]["code"]), (403, "outside_demo"))
        finally:
            os.unlink(link)

    def test_browse_cannot_leave_the_demo(self):
        status, _, _ = self.request("GET", "/api/browse?path=" + self.secret_dir)
        self.assertEqual(status, 403)

    def test_never_reports_the_servers_real_disk(self):
        with mock.patch("storagetracker.disk.primary_volume", side_effect=AssertionError("real disk read")), \
             mock.patch("storagetracker.disk.other_volumes", side_effect=AssertionError("real disk read")):
            status, js = self.get("/api/disk")
        self.assertEqual(status, 200)
        self.assertTrue(js["demo"])

    def test_other_websites_cannot_call_the_api(self):
        status, js = self.post("/api/folders", {"path": "~/Movies"}, {"Origin": "https://evil.example"})
        self.assertEqual((status, js["error"]["code"]), (403, "forbidden"))
        status, js = self.post("/api/folders", {"path": "~/Movies"}, {"Sec-Fetch-Site": "cross-site"})
        self.assertEqual((status, js["error"]["code"]), (403, "forbidden"))

    def test_page_says_it_is_a_demo_and_sends_hsts(self):
        status, js = self.get("/api/folders")
        self.assertTrue(js["hosted"])
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("max-age", headers.get("strict-transport-security", ""))

    def test_demo_folder_cannot_be_untracked(self):
        self.post("/api/folders", {"path": "~"})
        status, js = self.post("/api/folders/remove", {"path": "~"})
        self.assertEqual((status, js["error"]["code"]), (403, "demo_folder"))

    def test_tracked_folders_are_capped(self):
        with mock.patch.object(server, "HOSTED_MAX_FOLDERS", 0):
            status, js = self.post("/api/folders", {"path": "~/Music"})
        self.assertEqual((status, js["error"]["code"]), (400, "too_many_folders"))


class LaptopModeStaysLocked(unittest.TestCase):
    def test_only_the_hosted_demo_may_listen_publicly(self):
        with _Tmp() as base:
            with self.assertRaises(ValueError):
                server.create_server(port=0, data_dir=os.path.join(base, "d"), home=base, host="0.0.0.0")
            with self.assertRaises(ValueError):  # hosted mode must be given its demo folder
                server.create_server(port=0, data_dir=os.path.join(base, "d"), host="0.0.0.0", hosted_mode=True)

    def test_laptop_mode_has_no_demo_notice(self):
        app = server.App(data_dir=os.path.join(_tmpdir(self), "d"), home=_tmpdir(self))
        self.assertFalse(app.hosted)
        self.assertIsNone(app.confine)


class _Tmp:
    def __enter__(self):
        self.t = TempTree()
        return self.t.path

    def __exit__(self, *exc):
        self.t.cleanup()


def _tmpdir(case):
    t = TempTree()
    case.addCleanup(t.cleanup)
    return t.path


if __name__ == "__main__":
    unittest.main()
