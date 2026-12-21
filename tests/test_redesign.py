"""Tests for the treemap payload, "/" -> Data volume mapping and disclosure, the newer
request guards, history preservation and --demo-disk. Synthetic temp trees only:
the real Data volume, real home folder and real /Volumes are never read."""

import json
import os
import re
import threading
import time
import unittest
from unittest import mock

try:
    from helpers import TempTree, tree_alloc, write
    from test_server import ServerCase
except ImportError:
    from .helpers import TempTree, tree_alloc, write
    from .test_server import ServerCase

from storagetracker import scanner, server

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")


class TreemapPayload(unittest.TestCase):
    def setUp(self):
        self.t = TempTree()
        self.root = os.path.join(self.t.path, "proj")
        r = self.root
        write(os.path.join(r, "app", "node_modules", "a", "index.js"), 50_000)
        write(os.path.join(r, "app", "node_modules", "a", "node_modules", "b", "x.js"), 40_000)
        write(os.path.join(r, "app", "src", "main.ts"), 9_000)
        write(os.path.join(r, "app", "README.md"), 3_000)
        for i in range(20):  # more grandchildren than the nested cap
            write(os.path.join(r, "many", f"d{i:02d}", "f.bin"), 1_000 * (i + 1))
        write(os.path.join(r, "top.txt"), 2_000)

    def tearDown(self):
        self.t.cleanup()

    def test_nested_children_and_leftovers(self):
        res = scanner.scan(self.root)
        rows = scanner.node_children(res.root, nested=5)
        by = {r["name"]: r for r in rows}
        many = by["many"]
        self.assertEqual(len(many["children"]), 5)
        self.assertEqual(many["otherCount"], 15)
        shown = sum(g["size"] for g in many["children"])
        self.assertEqual(shown + many["otherSize"] + many["looseSize"], many["size"])
        sizes = [g["size"] for g in many["children"]]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        # files directly in the scan root come back as one "loose" row
        self.assertTrue(any(r.get("loose") for r in rows))

    def test_without_nesting_rows_have_no_children(self):
        res = scanner.scan(self.root)
        self.assertTrue(all("children" not in r for r in scanner.node_children(res.root)))

    def test_rebuildable_flags_outermost_only(self):
        res = scanner.scan(self.root)
        app = scanner.find_node(res.root, "app")
        rows = {r["name"]: r for r in scanner.node_children(app, nested=8)}
        nm = rows["node_modules"]
        self.assertEqual(nm["rebuildable"], scanner.REBUILDABLE["node_modules"])
        self.assertFalse(nm["inRebuildable"])
        inner = scanner.find_node(res.root, "app/node_modules/a")
        inner_rows = {r["name"]: r for r in scanner.node_children(inner)}
        self.assertIsNone(inner_rows["node_modules"]["rebuildable"])   # nested match not re-tagged
        self.assertTrue(inner_rows["node_modules"]["inRebuildable"])
        self.assertIsNone(rows["src"]["rebuildable"])
        self.assertFalse(rows["src"]["inRebuildable"])

    def test_hidden_children(self):
        res = scanner.scan(self.root)
        many = scanner.find_node(res.root, "many")
        hid = scanner.hidden_children(many, limit=8)
        self.assertEqual(hid["count"], 12)
        shown = sum(r["size"] for r in scanner.node_children(many, limit=8) if not r.get("loose"))
        self.assertEqual(shown + hid["size"], many.size - many.own_files_size())
        self.assertEqual(scanner.hidden_children(many), {"count": 0, "size": 0})


class TreemapApi(ServerCase):
    def test_scan_and_drill_payloads(self):
        root = self.mkhome("tm")
        write(os.path.join(root, "web", "node_modules", "pkg", "i.js"), 30_000)
        write(os.path.join(root, "web", "src", "a.ts"), 4_000)
        write(os.path.join(root, "loose.bin"), 1_000)
        _, job = self.post_json("/api/scans", {"path": root})
        done = self.wait_scan(job["id"])
        r = done["result"]
        self.assertEqual(r["hidden"], {"count": 0, "size": 0})
        self.assertEqual(r["skippedMountsCount"], 0)
        web = next(c for c in r["children"] if c.get("name") == "web")
        self.assertEqual({g["name"] for g in web["children"]}, {"node_modules", "src"})
        self.assertIn("otherSize", web)
        self.assertIn("looseSize", web)
        self.assertNotIn("note", done)  # not the Data volume

        status, view = self.get_json(f"/api/scans/{job['id']}/children?rel=web/node_modules")
        self.assertEqual(status, 200)
        self.assertTrue(view["rebuildable"])
        self.assertTrue(view["inRebuildable"])
        status, view = self.get_json(f"/api/scans/{job['id']}/children?rel=web/node_modules/pkg")
        self.assertIsNone(view["rebuildable"])
        self.assertTrue(view["inRebuildable"])


class RootMapping(ServerCase):
    """'/' maps to the Data volume. DATA_VOLUME points at a synthetic folder here."""

    def setUp(self):
        self.fake_data = self.mkhome("fake-data-volume")
        write(os.path.join(self.fake_data, "Users", "someone", "f.bin"), 12_000)
        p = mock.patch.object(server, "DATA_VOLUME", self.fake_data)
        p.start()
        self.addCleanup(p.stop)

    def test_slash_maps_and_discloses(self):
        status, js = self.post_json("/api/folders", {"path": "/"})
        self.assertIn(status, (200, 201))
        self.assertEqual(js["path"], self.fake_data)
        self.assertEqual(js["mappedFrom"], "/")
        note = js["note"]
        self.assertIn('If you asked for "/"', note)
        self.assertIn("/System/Volumes/Data", note)
        self.assertIn("Full Disk Access", note)
        self.assertIn("lower bound", note)
        self.assertNotIn("You asked for", note)  # never asserts what the user typed

        _, folders = self.get_json("/api/folders")
        entry = next(f for f in folders["folders"] if f["path"] == self.fake_data)
        self.assertEqual(entry["note"], note)

        _, job = self.post_json("/api/scans", {"path": "/"})
        self.assertEqual(job["path"], self.fake_data)
        self.assertEqual(job["note"], note)
        done = self.wait_scan(job["id"])
        self.assertEqual(done["result"]["size"], tree_alloc(self.fake_data))
        self.assertEqual(done["note"], note)
        self.post_json("/api/folders/remove", {"path": self.fake_data})

    def test_entering_data_volume_directly_still_discloses(self):
        status, js = self.post_json("/api/folders", {"path": self.fake_data})
        self.assertIn(status, (200, 201))
        self.assertNotIn("mappedFrom", js)
        self.assertIn('If you asked for "/"', js["note"])
        self.post_json("/api/folders/remove", {"path": self.fake_data})

    def test_no_mapping_when_data_volume_missing(self):
        # Only os.stat("/") happens here; nothing is listed or scanned.
        with mock.patch.object(server, "DATA_VOLUME", os.path.join(self.fake_data, "absent")):
            self.assertEqual(server.normalize_path("/", self.home), "/")

    def test_other_paths_unaffected(self):
        sub = self.mkhome("plain")
        self.assertEqual(server.normalize_path(sub, self.home), os.path.realpath(sub))


class NewGuards(ServerCase):
    def test_null_origin_refused_for_post_allowed_for_get(self):
        status, _ = self.post_json("/api/folders", {"path": self.home}, headers={"Origin": "null"})
        self.assertEqual(status, 403)
        status, _ = self.get_json("/api/folders", headers={"Origin": "null"})
        self.assertEqual(status, 200)

    def test_ipv6_host_forms(self):
        status, _, _ = self.request("GET", "/api/folders", headers={"Host": "[::1]evil.example"})
        self.assertEqual(status, 421)
        status, _, _ = self.request("GET", "/api/folders", headers={"Host": "[::1"})
        self.assertEqual(status, 421)
        status, _, _ = self.request("GET", "/api/folders", headers={"Host": f"[::1]:{self.port}"})
        self.assertEqual(status, 200)

    def test_dotfiles_not_served(self):
        t = TempTree()
        self.addCleanup(t.cleanup)
        write(os.path.join(t.path, ".secret"), data=b"nope")
        write(os.path.join(t.path, ".git", "config"), data=b"nope")
        write(os.path.join(t.path, "ok.txt"), data=b"fine")
        write(os.path.join(t.path, "404.html"), data=b"<p>missing</p>")
        with mock.patch.object(server, "STATIC_DIR", t.path):
            for p in ("/.secret", "/.git/config"):
                status, _, body = self.request("GET", p)
                self.assertEqual(status, 404, p)
                self.assertNotIn(b"nope", body)
            status, _, body = self.request("GET", "/ok.txt")
            self.assertEqual((status, body), (200, b"fine"))

    def test_running_scan_cap(self):
        gate = threading.Event()
        real = scanner.scan

        def slow(path, progress=None, cancel=None):
            gate.wait(10)
            return real(path, progress, cancel)

        dirs = [self.mkhome("cap", f"d{i}") for i in range(server.MAX_RUNNING + 1)]
        with mock.patch.object(scanner, "scan", slow):
            ids = []
            for d in dirs[:-1]:
                status, js = self.post_json("/api/scans", {"path": d})
                self.assertEqual(status, 202)
                ids.append(js["id"])
            status, js = self.post_json("/api/scans", {"path": dirs[-1]})
            self.assertEqual(status, 429)
            self.assertEqual(js["error"]["code"], "too_many_scans")
            # asking again for a folder already scanning reuses that job, even at the cap
            status, js = self.post_json("/api/scans", {"path": dirs[0]})
            self.assertEqual((status, js["id"]), (202, ids[0]))
            gate.set()
            for i in ids:
                self.wait_scan(i)

    def test_finished_jobs_evicted_to_limit(self):
        app = self.srv.app
        for i in range(server.MAX_JOBS_KEPT + 3):
            d = self.mkhome("evict", f"d{i}")
            _, js = self.post_json("/api/scans", {"path": d})
            self.wait_scan(js["id"])
        finished = [j for j in app.jobs.values() if j.status != "running"]
        self.assertLessEqual(len(finished), server.MAX_JOBS_KEPT + 1)


class HistoryKept(ServerCase):
    def test_untrack_keeps_history_and_retrack_restores_it(self):
        d = self.mkhome("kept")
        write(os.path.join(d, "a.bin"), 5_000)
        self.post_json("/api/folders", {"path": d})
        _, js = self.post_json("/api/scans", {"path": d})
        self.wait_scan(js["id"])
        status, _ = self.post_json("/api/folders/remove", {"path": "~/kept"})   # tilde form works
        self.assertEqual(status, 200)
        _, folders = self.get_json("/api/folders")
        self.assertNotIn(d, [f["path"] for f in folders["folders"]])
        with open(os.path.join(self.data, "state.json")) as fh:
            self.assertEqual(len(json.load(fh)["history"][d]), 1)
        self.post_json("/api/folders", {"path": d})
        _, folders = self.get_json("/api/folders")
        entry = next(f for f in folders["folders"] if f["path"] == d)
        self.assertEqual(len(entry["history"]), 1)

    def test_remove_missing_path_404(self):
        status, js = self.post_json("/api/folders/remove", {"path": "~/never-tracked"})
        self.assertEqual(status, 404)
        status, js = self.post_json("/api/folders/remove", {"path": "  "})
        self.assertEqual(status, 400)


class DemoDisk(unittest.TestCase):
    def _serve(self, demo):
        t = TempTree()
        self.addCleanup(t.cleanup)
        vols = os.path.join(t.path, "vols")
        os.makedirs(vols)
        srv = server.create_server(port=0, data_dir=os.path.join(t.path, "data"), home=t.path,
                                   volumes_dir=vols, demo_disk=demo)
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        th.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), th.join(5)))
        return srv.server_address[1]

    def _disk(self, port):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", "/api/disk", headers={"Host": f"127.0.0.1:{port}"})
        r = c.getresponse()
        body = json.loads(r.read())
        c.close()
        return r.status, body

    def test_demo_disk_never_reads_real_volumes(self):
        port = self._serve(True)
        with mock.patch("storagetracker.disk.primary_volume", side_effect=AssertionError("real disk read")), \
             mock.patch("storagetracker.disk.other_volumes", side_effect=AssertionError("real volumes read")):
            status, js = self._disk(port)
        self.assertEqual(status, 200)
        self.assertTrue(js["demo"])
        p = js["primary"]
        self.assertEqual(p["label"], "Demo disk")
        self.assertEqual(p["total"], 1_000_000_000_000)
        self.assertEqual(p["used"] + p["available"], p["total"])
        self.assertTrue(all("demo" in v["label"] for v in js["others"]))

    def test_default_is_not_demo(self):
        port = self._serve(False)
        fake = {"path": "/", "label": "Fake disk", "total": 10, "used": 4, "available": 6,
                "freeIncludingReserved": 6, "usedPercent": 40.0}
        with mock.patch("storagetracker.disk.primary_volume", return_value=fake) as pv, \
             mock.patch("storagetracker.disk.other_volumes", return_value=[]) as ov:
            status, js = self._disk(port)
        self.assertEqual(status, 200)
        pv.assert_called_once()
        ov.assert_called_once()
        self.assertFalse(js.get("demo"))
        self.assertEqual(js["primary"], fake)

    def test_volume_stats_math_synthetic(self):
        from collections import namedtuple
        from storagetracker import disk
        St = namedtuple("St", "f_frsize f_bsize f_blocks f_bavail f_bfree")
        with mock.patch("storagetracker.disk.os.statvfs", return_value=St(4096, 4096, 1000, 250, 300)):
            v = disk.volume_stats("/synthetic")
        self.assertEqual(v["total"], 4096 * 1000)
        self.assertEqual(v["available"], 4096 * 250)
        self.assertEqual(v["used"], 4096 * 750)
        self.assertEqual(v["usedPercent"], 75.0)

    def test_cli_flag(self):
        with mock.patch.object(server, "create_server", side_effect=SystemExit(0)) as cs:
            with self.assertRaises(SystemExit):
                server.main(["--port", "0", "--demo-disk"])
        self.assertTrue(cs.call_args.kwargs["demo_disk"])


class NoRemoteAssets(unittest.TestCase):
    """The page must not load anything from outside 127.0.0.1."""

    def test_static_files_reference_nothing_remote(self):
        remote = re.compile(r"""(?:src|href|url)\s*[=(]\s*["']?\s*(?:https?:)?//""", re.I)
        imports = re.compile(r"@import|<link[^>]+rel=[\"']?preconnect|fonts\.googleapis|cdn\.|unpkg|jsdelivr", re.I)
        fetches = re.compile(r"""fetch\(\s*[`"']https?:""", re.I)
        checked = 0
        for name in os.listdir(STATIC):
            if not name.endswith((".html", ".css", ".js", ".svg")):
                continue
            with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
                text = fh.read()
            checked += 1
            self.assertIsNone(remote.search(text), name)
            self.assertIsNone(imports.search(text), name)
            self.assertIsNone(fetches.search(text), name)
            for url in re.findall(r"https?://[^\s\"'<>)]+", text):
                # The SVG namespace, and the one link the online demo's notice offers to click
                # (a link loads nothing until someone follows it).
                allowed = {"http://www.w3.org/2000/svg"}
                if name == "app.js":
                    allowed.add("https://github.com/salmanfariz-26/storage-tracker#readme")
                self.assertIn(url, allowed, f"{name}: {url}")
        self.assertGreaterEqual(checked, 7)

    def test_csp_blocks_remote_loads(self):
        with open(server.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("default-src 'self'", src)
        self.assertIn("connect-src 'self'", src)
        self.assertNotRegex(src, r"(script|style|font|img)-src[^;\"]*https?:")


if __name__ == "__main__":
    unittest.main()
