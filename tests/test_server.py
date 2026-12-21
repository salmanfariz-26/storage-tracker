import http.client
import json
import os
import socket
import threading
import time
import unittest
from unittest import mock

try:
    from helpers import TempTree, alloc, tree_alloc, write
except ImportError:
    from .helpers import TempTree, alloc, tree_alloc, write

from storagetracker import scanner, server


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = TempTree()
        base = cls.t.path
        cls.home = os.path.join(base, "home")
        cls.vols = os.path.join(base, "vols")
        cls.data = os.path.join(base, "data")
        os.makedirs(cls.home)
        os.makedirs(cls.vols)
        os.makedirs(os.path.join(cls.vols, "NotAMount"))
        cls.srv = server.create_server(port=0, data_dir=cls.data, home=cls.home, volumes_dir=cls.vols)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.thread.join(5)
        cls.t.cleanup()

    # ----- client helpers ---------------------------------------------------
    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            h = {"Host": f"127.0.0.1:{self.port}"}
            h.update(headers or {})
            data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
            conn.request(method, path, body=data, headers=h)
            resp = conn.getresponse()
            payload = resp.read()
            return resp.status, dict((k.lower(), v) for k, v in resp.getheaders()), payload
        finally:
            conn.close()

    def get_json(self, path, **kw):
        status, headers, payload = self.request("GET", path, **kw)
        return status, json.loads(payload) if payload else None

    def post_json(self, path, body, headers=None):
        h = {"X-Storage-Tracker": "1", "Content-Type": "application/json"}
        h.update(headers or {})
        status, _, payload = self.request("POST", path, body=body, headers=h)
        return status, json.loads(payload) if payload else None

    def wait_scan(self, scan_id, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, js = self.get_json(f"/api/scans/{scan_id}")
            self.assertEqual(status, 200)
            if js["status"] != "running":
                return js
            time.sleep(0.05)
        self.fail("scan did not finish")

    def mkhome(self, *parts):
        p = os.path.join(self.home, *parts)
        os.makedirs(p, exist_ok=True)
        return p


class TestBindingAndStatic(ServerCase):
    def test_binds_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        self.assertNotEqual(self.port, 0)

    def test_refuses_non_loopback_host(self):
        for host in ("0.0.0.0", "", "192.168.1.10", "::"):
            with self.assertRaises(ValueError):
                server.create_server(port=0, data_dir=self.data, home=self.home, volumes_dir=self.vols, host=host)

    def test_static_pages_with_csp(self):
        for path, ctype in (("/", "text/html"), ("/app.js", "javascript"), ("/privacy.html", "text/html"),
                            ("/terms.html", "text/html"), ("/app.css", "text/css")):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn("default-src 'self'", headers.get("content-security-policy", ""), path)
            self.assertIn("frame-ancestors 'none'", headers["content-security-policy"])
            self.assertEqual(headers.get("x-content-type-options"), "nosniff")
            self.assertIn(ctype, headers["content-type"], path)
            self.assertTrue(body)

    def test_unknown_path_404(self):
        status, headers, body = self.request("GET", "/does-not-exist.html")
        self.assertEqual(status, 404)
        self.assertIn("content-security-policy", headers)

    def test_path_traversal_does_not_leak_source(self):
        with open(server.__file__, "rb") as fh:
            marker = b"def make_handler"
            self.assertIn(marker, fh.read())
        for path in ("/../storagetracker/server.py", "/static/../storagetracker/server.py",
                     "/..%2fstoragetracker%2fserver.py", "/%2e%2e/storagetracker/server.py",
                     "/....//storagetracker/server.py", "//etc/passwd", "/../../../../etc/hosts"):
            status, _, body = self.request("GET", path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(marker, body, path)
            self.assertNotIn(b"root:", body, path)

    def test_wrong_host_header_rejected(self):
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1.evil.example", ""):
            status, _, body = self.request("GET", "/api/folders", headers={"Host": host})
            self.assertEqual(status, 421, host)
            self.assertNotIn(self.home.encode(), body)
        status, _, _ = self.request("GET", "/", headers={"Host": "evil.example"})
        self.assertEqual(status, 421)
        # Loopback names are accepted.
        for host in (f"localhost:{self.port}", "127.0.0.1"):
            status, _, _ = self.request("GET", "/api/folders", headers={"Host": host})
            self.assertEqual(status, 200, host)

    def test_head_not_allowed(self):
        status, _, _ = self.request("HEAD", "/")
        self.assertEqual(status, 405)


class TestApiGuards(ServerCase):
    def test_cross_origin_rejected(self):
        for origin in ("http://evil.example", f"http://evil.example:{self.port}", "http://127.0.0.1:1"):
            status, js = self.get_json("/api/folders", headers={"Origin": origin})
            self.assertEqual(status, 403, origin)
            self.assertEqual(js["error"]["code"], "forbidden")
        status, js = self.post_json("/api/folders", {"path": self.home}, headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _ = self.get_json("/api/folders", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        status, _ = self.get_json("/api/folders", headers={"Origin": f"http://127.0.0.1:{self.port}",
                                                           "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(status, 200)

    def test_post_requires_custom_header(self):
        status, _, payload = self.request("POST", "/api/folders", body={"path": self.home},
                                          headers={"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["error"]["code"], "forbidden")

    def test_post_requires_json_content_type(self):
        for ctype in ("text/plain", "application/x-www-form-urlencoded", None):
            h = {"X-Storage-Tracker": "1"}
            if ctype:
                h["Content-Type"] = ctype
            status, _, payload = self.request("POST", "/api/folders", body={"path": self.home}, headers=h)
            self.assertEqual(status, 415, ctype)

    def test_bad_json_400(self):
        h = {"X-Storage-Tracker": "1", "Content-Type": "application/json"}
        status, _, payload = self.request("POST", "/api/folders", raw=b"{nope", headers=h)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(payload)["error"]["code"], "bad_json")
        status, _, payload = self.request("POST", "/api/folders", raw=b"[1,2]", headers=h)
        self.assertEqual(status, 400)

    def test_body_too_large_413(self):
        h = {"X-Storage-Tracker": "1", "Content-Type": "application/json"}
        status, _, _ = self.request("POST", "/api/folders", raw=b" " * (server.MAX_BODY + 1), headers=h)
        self.assertEqual(status, 413)

    def test_unknown_endpoint_404(self):
        status, js = self.get_json("/api/nope")
        self.assertEqual(status, 404)
        self.assertEqual(js["error"]["code"], "not_found")

    def test_post_to_static_405(self):
        status, _, _ = self.request("POST", "/index.html", raw=b"")
        self.assertEqual(status, 405)

    def test_negative_content_length_rejected(self):
        """Negative Content-Length is rejected with 400 instead of blocking."""
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        try:
            s.sendall((f"POST /api/folders HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                       "X-Storage-Tracker: 1\r\nContent-Type: application/json\r\n"
                       "Content-Length: -1\r\n\r\n").encode())
            try:
                data = s.recv(4096)
            except socket.timeout:
                self.fail("server blocked on negative Content-Length (no response within 3s)")
            self.assertTrue(data.startswith(b"HTTP/1.0 400") or data.startswith(b"HTTP/1.1 400"), data[:40])
        finally:
            s.close()


class TestDiskAndFolders(ServerCase):
    def test_disk(self):
        # Synthetic figures only: no real volume statistics are read.
        fake = {"path": "/", "label": "Fake disk", "total": 500, "used": 300, "available": 200,
                "freeIncludingReserved": 210, "usedPercent": 60.0}
        with mock.patch("storagetracker.disk.primary_volume", return_value=fake) as pv, \
             mock.patch("storagetracker.disk.other_volumes", return_value=[]) as ov:
            status, js = self.get_json("/api/disk")
        self.assertEqual(status, 200)
        pv.assert_called_once()
        ov.assert_called_once_with(self.vols)
        self.assertEqual(js["primary"], fake)
        self.assertEqual(js["others"], [])
        self.assertIsInstance(js["at"], float)
        self.assertFalse(js.get("demo"))

    def test_disk_error_reported(self):
        with mock.patch("storagetracker.disk.primary_volume", side_effect=OSError("synthetic failure")), \
             mock.patch("storagetracker.disk.other_volumes", return_value=[]):
            status, js = self.get_json("/api/disk")
        self.assertEqual(status, 500)
        self.assertEqual(js["error"]["code"], "disk_unreadable")

    def test_add_folder_tilde_expansion(self):
        sub = self.mkhome("sub_tilde")
        status, js = self.post_json("/api/folders", {"path": "~/sub_tilde"})
        self.assertEqual(status, 201)
        self.assertEqual(js["path"], os.path.realpath(sub))
        self.assertTrue(js["added"])
        status, js = self.post_json("/api/folders", {"path": "  ~/sub_tilde  "})
        self.assertEqual(status, 200)
        self.assertFalse(js["added"])
        status, js = self.get_json("/api/folders")
        self.assertIn(os.path.realpath(sub), [f["path"] for f in js["folders"]])
        self.assertEqual(js["home"], self.home)

    def test_add_folder_errors(self):
        cases = [
            ({"path": "~/does_not_exist"}, 404, "not_found"),
            ({"path": os.path.join(self.home, "nope", "deeper")}, 404, "not_found"),
            ({"path": write(os.path.join(self.home, "file.txt"), 10)}, 400, "not_a_directory"),
            ({"path": "relative/dir"}, 400, "bad_path"),
            ({"path": "~other/dir"}, 400, "bad_path"),
            ({"path": ""}, 400, "bad_path"),
            ({"path": 42}, 400, "bad_path"),
            ({}, 400, "bad_path"),
            ({"path": "/tmp/\x00x"}, 400, "bad_path"),
        ]
        for body, code, err in cases:
            status, js = self.post_json("/api/folders", body)
            self.assertEqual((status, js["error"]["code"]), (code, err), body)

    def test_remove_folder(self):
        sub = os.path.realpath(self.mkhome("to_remove"))
        self.assertEqual(self.post_json("/api/folders", {"path": sub})[0], 201)
        status, js = self.post_json("/api/folders/remove", {"path": sub})
        self.assertEqual((status, js["removed"]), (200, sub))
        status, js = self.get_json("/api/folders")
        self.assertNotIn(sub, [f["path"] for f in js["folders"]])
        self.assertTrue(os.path.isdir(sub))  # untracking never deletes anything
        status, js = self.post_json("/api/folders/remove", {"path": sub})
        self.assertEqual((status, js["error"]["code"]), (404, "not_tracked"))
        status, js = self.post_json("/api/folders/remove", {"path": None})
        self.assertEqual(status, 400)

    def test_suggestions_only_existing_dirs(self):
        self.mkhome("Downloads")
        self.mkhome(".npm")
        self.mkhome("Library", "Caches")
        write(os.path.join(self.home, ".cargo"), 1)  # a file, not a dir -> not offered
        status, js = self.get_json("/api/folders")
        self.assertEqual(status, 200)
        displays = {s["display"] for s in js["suggestions"]}
        self.assertTrue({"~", "~/Downloads", "~/.npm", "~/Library/Caches"} <= displays)
        self.assertNotIn("~/.cargo", displays)
        self.assertNotIn("~/Library/Developer", displays)
        for s in js["suggestions"]:
            self.assertTrue(s["path"] == self.home or s["path"].startswith(self.home + os.sep), s)
            self.assertTrue(os.path.isdir(s["path"]))


class TestScans(ServerCase):
    def make_project(self, name):
        root = self.mkhome(name)
        write(os.path.join(root, "readme.md"), 3000)
        write(os.path.join(root, "sub", "big.bin"), 300_000)
        write(os.path.join(root, "sub", "inner", "x.txt"), 5000)
        write(os.path.join(root, "web", "node_modules", "lib", "i.js"), 40_000)
        write(os.path.join(root, "web", "node_modules", "lib", "node_modules", "d", "j.js"), 8000)
        os.makedirs(os.path.join(root, "locked"))
        write(os.path.join(root, "locked", "hidden.bin"), 1000)
        self.t.lock(os.path.join(root, "locked"))
        return os.path.realpath(root)

    def test_full_scan_flow(self):
        root = self.make_project("proj")
        status, js = self.post_json("/api/folders", {"path": root})
        self.assertEqual(status, 201)
        status, js = self.post_json("/api/scans", {"path": "~/proj"})
        self.assertEqual(status, 202)
        self.assertEqual(js["path"], root)
        self.assertIn(js["status"], ("running", "done"))
        done = self.wait_scan(js["id"])
        self.assertEqual(done["status"], "done", done)
        r = done["result"]
        self.assertEqual(r["size"], tree_alloc(root))
        if os.name == "nt":  # Windows ignores the Unix lock, so the "locked" file is read too
            self.assertEqual((r["files"], r["deniedCount"]), (6, 0))
        else:
            self.assertEqual(r["files"], 5)
            self.assertEqual(r["deniedCount"], 1)
            self.assertEqual(r["denied"], ["locked"])
        names = {c["name"] for c in r["children"]}
        self.assertEqual(names, {"sub", "web", "locked", None})
        self.assertEqual([x["path"] for x in r["rebuildable"]], ["web/node_modules"])
        self.assertEqual(r["rebuildableTotal"], r["rebuildable"][0]["size"])
        self.assertEqual(r["topFiles"][0], {"size": alloc(os.path.join(root, "sub", "big.bin")), "path": "sub/big.bin"})
        exts = {e["ext"]: e for e in r["extensions"]}
        self.assertEqual(exts[".js"]["count"], 2)
        self.assertEqual(exts[".bin"]["count"], 2 if os.name == "nt" else 1)  # "locked" is readable on Windows
        self.assertEqual(sum(e["size"] for e in r["extensions"]) + r["extensionsOther"], r["size"])
        self.assertEqual(r["skippedMounts"], [])

        # Drilldown.
        status, js = self.get_json(f"/api/scans/{done['id']}/children?rel=sub")
        self.assertEqual(status, 200)
        self.assertEqual(js["rel"], "sub")
        self.assertEqual(js["files"], 2)
        self.assertEqual(js["dirs"], 1)
        self.assertEqual({c["name"] for c in js["children"]}, {"inner", None})
        status, js = self.get_json(f"/api/scans/{done['id']}/children?rel=sub/inner")
        self.assertEqual((status, js["children"][0]["loose"]), (200, True))
        status, js = self.get_json(f"/api/scans/{done['id']}/children")
        self.assertEqual((status, js["size"]), (200, r["size"]))
        status, js = self.get_json(f"/api/scans/{done['id']}/children?rel=locked")
        self.assertEqual((status, js["denied"]), (200, os.name != "nt"))  # unlocked on Windows
        status, js = self.get_json(f"/api/scans/{done['id']}/children?rel=nope")
        self.assertEqual((status, js["error"]["code"]), (404, "no_such_folder"))
        status, js = self.get_json(f"/api/scans/{done['id']}/children?rel=../..")
        self.assertEqual(status, 404)

        # History recorded for a tracked folder (recorded just after status flips to done).
        deadline = time.time() + 5
        hist = []
        while time.time() < deadline:
            folders = {f["path"]: f for f in self.srv.app.store.folders()}
            hist = folders[root]["history"]
            if hist:
                break
            time.sleep(0.05)
        self.assertEqual(len(hist), 1)
        self.assertEqual((hist[0]["size"], hist[0]["files"], hist[0]["denied"]), (r["size"], *((6, 0) if os.name == "nt" else (5, 1))))
        status, js = self.get_json("/api/folders")
        api_hist = {f["path"]: f["history"] for f in js["folders"]}[root]
        self.assertEqual(len(api_hist), 1)

    def test_untracked_scan_records_no_history(self):
        root = os.path.realpath(self.mkhome("untracked"))
        write(os.path.join(root, "f"), 10)
        status, js = self.post_json("/api/scans", {"path": root})
        self.assertEqual(self.wait_scan(js["id"])["status"], "done")
        time.sleep(0.2)
        self.assertNotIn(root, self.srv.app.store._state["history"])

    def test_scan_unknown_ids_and_bad_paths(self):
        status, js = self.get_json("/api/scans/deadbeef0000")
        self.assertEqual((status, js["error"]["code"]), (404, "no_such_scan"))
        status, js = self.get_json("/api/scans/deadbeef0000/children?rel=")
        self.assertEqual(status, 404)
        status, js = self.post_json("/api/scans/deadbeef0000/cancel", {})
        self.assertEqual(status, 404)
        status, js = self.post_json("/api/scans", {"path": "~/missing"})
        self.assertEqual(status, 404)
        status, js = self.post_json("/api/scans", {"path": "rel"})
        self.assertEqual(status, 400)

    @unittest.skipIf(os.name == "nt", "Windows ignores Unix permission bits, so a folder can't be locked this way")
    def test_scan_of_unreadable_root_reports_permission_error(self):
        root = self.mkhome("noperm")
        self.t.lock(root)
        status, js = self.post_json("/api/scans", {"path": root})
        self.assertEqual(status, 202)
        done = self.wait_scan(js["id"])
        self.assertEqual(done["status"], "error")
        self.assertEqual(done["error"]["code"], "permission_denied")

    def test_cancel_endpoint(self):
        root = os.path.realpath(self.mkhome("tocancel"))
        write(os.path.join(root, "f"), 10)
        started = threading.Event()
        real_scan = scanner.scan

        def slow_scan(path, progress=None, cancel=None):
            started.set()
            cancel.wait(10)  # behave like a long scan until cancelled
            return real_scan(path, progress, cancel)

        with mock.patch.object(scanner, "scan", slow_scan):
            status, js = self.post_json("/api/scans", {"path": root})
            self.assertEqual(status, 202)
            self.assertTrue(started.wait(5))
            # A second request for the same running path reuses the job.
            status2, js2 = self.post_json("/api/scans", {"path": root})
            self.assertEqual(js2["id"], js["id"])
            # Cancel needs the custom header like every POST.
            status, _, _ = self.request("POST", f"/api/scans/{js['id']}/cancel", body={},
                                        headers={"Content-Type": "application/json"})
            self.assertEqual(status, 403)
            status, c = self.post_json(f"/api/scans/{js['id']}/cancel", {})
            self.assertEqual((status, c["status"]), (200, "cancelling"))
            done = self.wait_scan(js["id"])
        self.assertEqual(done["status"], "cancelled")
        self.assertNotIn("result", done)
        status, js3 = self.get_json(f"/api/scans/{js['id']}/children?rel=")
        self.assertEqual((status, js3["error"]["code"]), (409, "not_ready"))
        status, c = self.post_json(f"/api/scans/{js['id']}/cancel", {})
        self.assertEqual((status, c["status"]), (200, "cancelled"))


if __name__ == "__main__":
    unittest.main()
