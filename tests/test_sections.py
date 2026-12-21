"""Tests for file kinds (categories + scanner kinds), user sections (definitions,
measuring, the folder picker) and their HTTP routes.

Synthetic temp trees only: the real home folder, /Volumes and the Data volume are
never listed, scanned or browsed. /api/disk is never called."""

import os
import threading
import time
import unittest
from unittest import mock
from urllib.parse import quote

try:
    from helpers import TempTree, alloc, write
    from test_server import ServerCase
except ImportError:
    from .helpers import TempTree, alloc, write
    from .test_server import ServerCase

from storagetracker import categories, scanner, sections, server
from storagetracker.scanner import Cancelled


def snapshot(root):
    """Every entry below root with identity, size and mtime: used to prove that
    section operations create, rename and delete nothing."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            out.append((os.path.relpath(p, root), st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino))
    return sorted(out)


def item(path, type_="folder", only=None, recursive=True):
    return {"path": path, "type": type_, "only": only or [], "recursive": recursive if type_ == "folder" else False}


class TempCase(unittest.TestCase):
    def setUp(self):
        self.t = TempTree()
        self.root = self.t.path

    def tearDown(self):
        self.t.cleanup()

    def p(self, *parts):
        return os.path.join(self.root, *parts)


# ============================================================================ categories

class TestClassify(unittest.TestCase):
    def test_extension_mapping(self):
        cases = {
            "a.jpg": "photos", "IMG.JPG": "photos", "Shot.HeIc": "photos", "raw.CR3": "photos",
            "clip.mov": "video", "x.MP4": "video",
            "song.mp3": "audio", "memo.m4a": "audio",
            "r.pdf": "documents", "notes.TXT": "documents",
            "x.zip": "archives", "x.tar.gz": "archives", "setup.dmg": "archives",
            "disk.vmdk": "vms", "Docker.raw": "vms", "docker.RAW": "vms",
            "main.py": "python", "nb.ipynb": "python", "App.java": "java", "lib.jar": "java", "package.json": "code", "app.js": "code",
            "README": "other", "Makefile": "other", ".bashrc": "other", ".DS_Store": "other",
            "file.": "other", "x.unknownext": "other", "...": "other",
        }
        for name, want in cases.items():
            self.assertEqual(categories.classify(name), want, name)

    def test_context_overrides_extension(self):
        self.assertEqual(categories.classify("logo.jpg", "dev"), "dev")
        self.assertEqual(categories.classify("blob", "photos"), "photos")
        self.assertEqual(categories.classify("Docker.raw", "apps"), "apps")

    def test_package_kind(self):
        self.assertEqual(categories.package_kind("Photos Library.photoslibrary"), "photos")
        self.assertEqual(categories.package_kind("Foo.app"), "apps")
        self.assertEqual(categories.package_kind("FOO.APP"), "apps")
        self.assertIsNone(categories.package_kind(".app"))
        self.assertIsNone(categories.package_kind(".photoslibrary"))
        self.assertEqual(categories.package_kind("X.sparsebundle"), "vms")
        self.assertIsNone(categories.package_kind("Pictures"))
        self.assertIsNone(categories.package_kind("myapp"))

    def test_public_list_complete(self):
        lst = categories.public_list()
        self.assertEqual([c["id"] for c in lst], categories.IDS)
        for c in lst:
            self.assertTrue(c["label"] and c["description"])


# ============================================================================ scanner kinds

class TestScannerKinds(TempCase):
    def build(self):
        r = self.root
        f = {}
        f["top"] = write(self.p("top.txt"), 2_000)
        f["song"] = write(self.p("song.mp3"), 6_000)
        f["a"] = write(self.p("Pics", "a.jpg"), 20_000)
        f["b"] = write(self.p("Pics", "b.PNG"), 30_000)
        f["clip"] = write(self.p("Video", "clip.mov"), 50_000)
        f["pdf"] = write(self.p("Docs", "r.pdf"), 7_000)
        f["tgz"] = write(self.p("Arch", "x.tar.gz"), 9_000)
        f["py"] = write(self.p("Code", "main.py"), 3_000)
        f["java"] = write(self.p("Code", "Main.java"), 2_000)
        f["readme"] = write(self.p("Misc", "README"), 1_000)
        f["hidden"] = write(self.p("Misc", ".hidden"), 500)
        f["nmjpg"] = write(self.p("web", "node_modules", "pkg", "logo.jpg"), 11_000)
        f["nmjs"] = write(self.p("web", "node_modules", "pkg", "index.js"), 4_000)
        f["blob"] = write(self.p("Lib.photoslibrary", "database", "blob"), 12_000)
        os.symlink(f["a"], self.p("link"))
        f["link"] = self.p("link")
        self.assertTrue(os.path.isdir(r))
        return f

    def test_kinds_classification_and_totals(self):
        f = self.build()
        res = scanner.scan(self.root)
        a = {k: alloc(v) for k, v in f.items()}
        want = {
            "photos": [a["a"] + a["b"] + a["blob"], 3],
            "video": [a["clip"], 1],
            "audio": [a["song"], 1],
            "documents": [a["top"] + a["pdf"], 2],
            "archives": [a["tgz"], 1],
            "python": [a["py"], 1],
            "java": [a["java"], 1],
            "dev": [a["nmjpg"] + a["nmjs"], 2],
            "other": [a["readme"] + a["hidden"] + a["link"], 2],  # symlink: bytes only
        }
        self.assertEqual(res.kinds, want)
        self.assertEqual(sum(v[0] for v in res.kinds.values()), res.root.size)
        self.assertEqual(sum(v[1] for v in res.kinds.values()), res.root.files)

    def test_app_data_kind_inside_library_folders(self):
        f = {
            "blob": write(self.p("Library", "Caches", "com.example", "Cache.db-wal"), 8_000),
            "noext": write(self.p("Library", "Containers", "data", "store"), 6_000),
            "pic": write(self.p("Library", "Wallpaper.jpg"), 4_000),
            "loose": write(self.p("Projects", "notes"), 2_000),
        }
        a = {k: alloc(v) for k, v in f.items()}
        res = scanner.scan(self.root)
        self.assertEqual(res.kinds["appdata"], [a["blob"] + a["noext"], 2])
        self.assertEqual(res.kinds["photos"], [a["pic"], 1])  # a photo stays a photo
        self.assertEqual(res.kinds["other"], [a["loose"], 1])  # outside Library: still Other
        self.assertEqual(sum(v[0] for v in res.kinds.values()), res.root.size)
        # Scanning the Library folder itself gives the same answer.
        lib = scanner.scan(self.p("Library"))
        self.assertEqual(lib.kinds["appdata"], [a["blob"] + a["noext"], 2])

    def test_kind_where_top_level(self):
        f = self.build()
        res = scanner.scan(self.root)
        a = {k: alloc(v) for k, v in f.items()}
        self.assertEqual(res.kind_where["photos"], {"Pics": a["a"] + a["b"], "Lib.photoslibrary": a["blob"]})
        self.assertEqual(res.kind_where["documents"], {"": a["top"], "Docs": a["pdf"]})
        self.assertEqual(res.kind_where["audio"], {"": a["song"]})
        self.assertEqual(res.kind_where["dev"], {"web": a["nmjpg"] + a["nmjs"]})
        self.assertEqual(res.kind_where["other"], {"Misc": a["readme"] + a["hidden"], "": a["link"]})
        for cid, where in res.kind_where.items():
            self.assertEqual(sum(where.values()), res.kinds[cid][0], cid)

    def test_kind_top_ordering(self):
        f = self.build()
        res = scanner.scan(self.root)
        photos = res.kind_top["photos"]
        self.assertEqual([p for _, p in photos], ["Pics/b.PNG", "Pics/a.jpg", "Lib.photoslibrary/database/blob"])
        self.assertEqual([s for s, _ in photos], sorted((s for s, _ in photos), reverse=True))
        self.assertEqual(photos[0][0], alloc(f["b"]))
        self.assertNotIn("link", [p for _, p in res.kind_top.get("other", [])])  # symlinks aren't files

    def test_kind_top_capped(self):
        for i in range(scanner.KIND_TOP_FILES + 2):
            write(self.p("many", f"p{i:02d}.jpg"), 5_000 * (i + 1))
        res = scanner.scan(self.root)
        top = res.kind_top["photos"]
        self.assertEqual(len(top), scanner.KIND_TOP_FILES)
        self.assertEqual(res.kinds["photos"][1], scanner.KIND_TOP_FILES + 2)
        self.assertEqual(top[0][1], f"many/p{scanner.KIND_TOP_FILES + 1:02d}.jpg")
        names = {p for _, p in top}
        self.assertNotIn("many/p00.jpg", names)
        self.assertNotIn("many/p01.jpg", names)
        self.assertEqual([s for s, _ in top], sorted((s for s, _ in top), reverse=True))

    def test_hard_link_counted_once_in_kinds(self):
        f = write(self.p("a", "big.jpg"), 300_000)
        os.makedirs(self.p("b"))
        os.link(f, self.p("b", "same.jpg"))
        write(self.p("c.txt"), 1_000)
        res = scanner.scan(self.root)
        self.assertEqual(res.kinds["photos"][0], alloc(f))
        self.assertEqual(res.kinds["photos"][1], 1)
        self.assertEqual(sum(v[0] for v in res.kinds.values()), res.root.size)

    def test_hard_link_kind_file_counts_match_root_files(self):
        f = write(self.p("a", "big.jpg"), 300_000)
        os.makedirs(self.p("b"))
        os.link(f, self.p("b", "same.jpg"))
        res = scanner.scan(self.root)
        self.assertEqual(res.root.files, 1)  # one file under two names is one file
        self.assertEqual(sum(v[1] for v in res.kinds.values()), res.root.files,
                         "kind file counts don't add up to the scan's file count when hard links exist")


# ============================================================================ clean_definition

class TestCleanDefinition(TempCase):
    def setUp(self):
        super().setUp()
        self.home = self.p("home")
        self.outside = self.p("outside")
        os.makedirs(self.p("home", "Pictures"))
        os.makedirs(self.outside)
        self.pic = self.p("home", "Pictures")
        self.f = write(self.p("home", "Pictures", "a.jpg"), 10)
        self.roots = [self.home]

    def clean(self, raw):
        return sections.clean_definition(raw, self.roots, self.home)

    def err(self, raw):
        with self.assertRaises(sections.SectionError) as cm:
            self.clean(raw)
        return cm.exception

    def test_name_rules(self):
        out = self.clean({"name": "  Function \n  photos  ", "items": [{"path": self.pic, "type": "folder"}]})
        self.assertEqual(out["name"], "Function photos")
        long = self.clean({"name": "x" * 500, "items": [{"path": self.pic, "type": "folder"}]})
        self.assertEqual(len(long["name"]), sections.MAX_NAME)
        for bad in (None, "", "   ", 5, ["a"]):
            e = self.err({"name": bad, "items": [{"path": self.pic, "type": "folder"}]})
            self.assertEqual((e.code, e.status), ("bad_name", 400), bad)

    def test_items_required(self):
        for items in (None, [], "x", {}):
            self.assertEqual(self.err({"name": "A", "items": items}).code, "no_items", items)
        self.assertEqual(self.err("nope").code, "bad_section")

    def test_outside_roots_403(self):
        e = self.err({"name": "A", "items": [{"path": self.outside, "type": "folder"}]})
        self.assertEqual((e.code, e.status), ("outside", 403))
        # a sibling whose name merely starts with the root's name is still outside
        os.makedirs(self.home + "2")
        self.assertEqual(self.err({"name": "A", "items": [{"path": self.home + "2", "type": "folder"}]}).code, "outside")
        # ../ escapes and symlinks pointing out are resolved first
        self.assertEqual(self.err({"name": "A", "items": [{"path": self.home + "/../outside", "type": "folder"}]}).code,
                         "outside")
        os.symlink(self.outside, self.p("home", "out_link"))
        self.assertEqual(self.err({"name": "A", "items": [{"path": self.p("home", "out_link"), "type": "folder"}]}).code,
                         "outside")

    def test_bad_items(self):
        cases = [
            {"path": self.pic, "type": "shortcut"},
            {"path": self.pic},
            {"path": "relative/x", "type": "folder"},
            {"path": self.pic + "\x00", "type": "folder"},
            {"path": 5, "type": "folder"},
            "just a string",
            {"path": self.pic, "type": "folder", "only": ["selfies"]},
            {"path": self.pic, "type": "folder", "only": "photos"},
        ]
        for it in cases:
            e = self.err({"name": "A", "items": [it]})
            self.assertEqual((e.code, e.status), ("bad_item", 400), it)

    def test_max_items(self):
        e = self.err({"name": "A", "items": [{"path": self.pic, "type": "folder"}] * (sections.MAX_ITEMS + 1)})
        self.assertEqual(e.code, "too_many_items")
        self.assertIn(str(sections.MAX_ITEMS), e.message)
        ok = self.clean({"name": "A", "items": [{"path": self.pic, "type": "folder"}] * sections.MAX_ITEMS})
        self.assertEqual(len(ok["items"]), 1)  # duplicates collapse

    def test_dedupe_and_recursive(self):
        out = self.clean({"name": "A", "items": [
            {"path": self.pic, "type": "folder"},
            {"path": self.pic + "/", "type": "folder"},
            {"path": self.pic, "type": "folder", "only": ["photos"]},
            {"path": self.pic, "type": "folder", "recursive": False},
            {"path": self.f, "type": "file", "recursive": True},
            {"path": self.f, "type": "file"},
            {"path": self.pic, "type": "folder", "only": ["photos", "photos"]},  # same filter, repeated
        ]})
        self.assertEqual(out["items"], [
            {"path": self.pic, "type": "folder", "only": [], "recursive": True},
            {"path": self.pic, "type": "folder", "only": ["photos"], "recursive": True},
            {"path": self.pic, "type": "folder", "only": [], "recursive": False},
            {"path": self.f, "type": "file", "only": [], "recursive": False},
        ])


# ============================================================================ measure

class TestMeasure(TempCase):
    def measure(self, secs, **kw):
        before = snapshot(self.root)
        res = sections.measure(secs, **kw)
        self.assertEqual(snapshot(self.root), before)
        return res

    def test_folder_and_file_inside_counted_once(self):
        a = write(self.p("W", "a.jpg"), 20_000)
        b = write(self.p("W", "sub", "b.jpg"), 9_000)
        res = self.measure([{"id": "s1", "items": [item(self.p("W")), item(a, "file")]}])
        s = res["sections"][0]
        self.assertEqual(s["size"], alloc(a) + alloc(b))
        self.assertEqual(s["files"], 2)
        self.assertEqual(s["overlapWithin"], alloc(a))
        self.assertEqual(s["items"][0]["size"], alloc(a) + alloc(b))
        self.assertEqual(s["items"][1]["size"], alloc(a))
        self.assertEqual(res["total"], s["size"])
        self.assertEqual(res["shared"], [])

    def test_shared_between_sections(self):
        a = write(self.p("P", "W", "a.jpg"), 20_000)
        b = write(self.p("P", "W", "b.jpg"), 30_000)
        c = write(self.p("P", "B", "c.jpg"), 5_000)
        d = write(self.p("Other", "d.pdf"), 7_000)
        res = self.measure([
            {"id": "wed", "items": [item(self.p("P", "W"))]},
            {"id": "pics", "items": [item(self.p("P"))]},
            {"id": "misc", "items": [item(d, "file")]},
        ])
        by = {s["id"]: s for s in res["sections"]}
        self.assertEqual(by["wed"]["size"], alloc(a) + alloc(b))
        self.assertEqual(by["pics"]["size"], alloc(a) + alloc(b) + alloc(c))
        self.assertEqual(res["shared"], [{"a": "wed", "b": "pics", "size": alloc(a) + alloc(b), "files": 2}])
        self.assertEqual(res["total"], alloc(a) + alloc(b) + alloc(c) + alloc(d))
        self.assertEqual(res["sumOfSections"], sum(s["size"] for s in res["sections"]))
        self.assertLess(res["total"], res["sumOfSections"])

    def test_only_filter_and_recursive(self):
        a = write(self.p("F", "a.jpg"), 20_000)
        write(self.p("F", "n.txt"), 3_000)
        write(self.p("F", "m.mov"), 4_000)
        s1 = write(self.p("F", "sub", "s.jpg"), 8_000)
        blob = write(self.p("F", "Lib.photoslibrary", "blob"), 6_000)  # photos by package
        nm = write(self.p("F", "node_modules", "x.jpg"), 5_000)        # dev, not photos
        res = self.measure([
            {"id": "ph", "items": [item(self.p("F"), only=["photos"])]},
            {"id": "flat", "items": [item(self.p("F"), recursive=False)]},
        ])
        by = {s["id"]: s for s in res["sections"]}
        self.assertEqual(by["ph"]["size"], alloc(a) + alloc(s1) + alloc(blob))
        self.assertEqual(by["ph"]["files"], 3)
        self.assertEqual(by["ph"]["excluded"], 3)  # n.txt, m.mov, node_modules/x.jpg
        self.assertEqual([k["kind"] for k in by["ph"]["kinds"]], ["photos"])
        self.assertEqual(by["flat"]["files"], 3)  # a.jpg, n.txt, m.mov only
        self.assertEqual(by["flat"]["excluded"], 0)
        kinds = {k["kind"]: k for k in by["flat"]["kinds"]}
        self.assertEqual(set(kinds), {"photos", "documents", "video"})
        self.assertEqual(kinds["photos"]["label"], categories.LABELS["photos"])
        sizes = [k["size"] for k in by["flat"]["kinds"]]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        # a file picked inside a package or tool folder takes that folder's kind
        res2 = self.measure([{"id": "x", "items": [item(nm, "file", only=["photos"]), item(blob, "file", only=["photos"])]}])
        s = res2["sections"][0]
        self.assertEqual((s["files"], s["excluded"]), (1, 1))

    def test_missing_items(self):
        a = write(self.p("A", "a.jpg"), 1_000)
        res = self.measure([{"id": "m", "items": [
            item(self.p("gone")), item(self.p("A", "gone.jpg"), "file"), item(a, "file")]}])
        s = res["sections"][0]
        self.assertEqual(s["missing"], 2)
        self.assertEqual([r["missing"] for r in s["items"]], [True, True, False])
        self.assertEqual(s["size"], alloc(a))
        # a picked file that has become a folder, and a picked folder that is now a file
        res = self.measure([{"id": "m", "items": [item(self.p("A"), "file"), item(a, "folder")]}])
        self.assertEqual(res["sections"][0]["missing"], 2)

    @unittest.skipIf(os.name == "nt", "Windows ignores Unix permission bits, so a folder can't be locked this way")
    def test_unreadable_subfolder(self):
        a = write(self.p("D", "a.jpg"), 2_000)
        write(self.p("D", "locked", "secret.jpg"), 9_000)
        self.t.lock(self.p("D", "locked"))
        done = {}
        th = threading.Thread(target=lambda: done.setdefault("r", sections.measure(
            [{"id": "d", "items": [item(self.p("D"))]}])), daemon=True)
        th.start()
        th.join(10)
        self.assertIn("r", done, "measuring didn't finish")
        s = done["r"]["sections"][0]
        self.assertEqual(s["denied"], 1)
        self.assertEqual(s["items"][0]["denied"], 1)
        self.assertEqual(s["size"], alloc(a))

    def test_hard_link_counted_once(self):
        f = write(self.p("H", "x.jpg"), 100_000)
        os.makedirs(self.p("H", "sub"))
        os.link(f, self.p("H", "sub", "y.jpg"))
        res = self.measure([{"id": "h", "items": [item(self.p("H"))]}])
        s = res["sections"][0]
        self.assertEqual((s["size"], s["files"]), (alloc(f), 1))
        self.assertEqual(res["total"], alloc(f))
        # one file under two names isn't "picked twice", and the item row counts it once
        self.assertEqual(s["overlapWithin"], 0)
        self.assertEqual(s["linkedWithin"], alloc(f))
        self.assertEqual((s["items"][0]["size"], s["items"][0]["files"]), (alloc(f), 1))

    def test_picked_twice_and_hard_link_kept_apart(self):
        f = write(self.p("H2", "x.jpg"), 40_000)
        os.link(f, self.p("H2", "y.jpg"))
        res = self.measure([{"id": "h", "items": [item(self.p("H2")), item(f, "file")]}])
        s = res["sections"][0]
        self.assertEqual((s["size"], s["files"]), (alloc(f), 1))
        self.assertEqual(s["linkedWithin"], alloc(f))   # y.jpg is another name for x.jpg
        self.assertEqual(s["overlapWithin"], alloc(f))  # x.jpg was picked again on its own

    def test_cancel_file_only_section(self):
        a = write(self.p("FO", "a.jpg"), 10)
        ev = threading.Event()
        ev.set()
        with self.assertRaises(sections.Cancelled):
            sections.measure([{"id": "f", "items": [item(a, "file")]}], cancel=ev)

    def test_symlinks_not_followed(self):
        a = write(self.p("S", "a.jpg"), 2_000)
        big = write(self.p("elsewhere", "big.jpg"), 200_000)
        write(self.p("elsewhere", "dir", "z.jpg"), 50_000)
        os.symlink(big, self.p("S", "link.jpg"))
        os.symlink(self.p("elsewhere", "dir"), self.p("S", "dirlink"))
        res = self.measure([{"id": "s", "items": [item(self.p("S")), item(self.p("S", "link.jpg"), "file")]}])
        s = res["sections"][0]
        self.assertEqual((s["size"], s["files"]), (alloc(a), 1))
        self.assertTrue(s["items"][1]["missing"])  # a picked shortcut isn't measured

    def test_cancel(self):
        write(self.p("C", "a.jpg"), 10)
        ev = threading.Event()
        ev.set()
        with self.assertRaises(Cancelled):
            sections.measure([{"id": "c", "items": [item(self.p("C"))]}], cancel=ev)


# ============================================================================ browse

class TestBrowse(TempCase):
    def setUp(self):
        super().setUp()
        self.home = self.p("home")
        self.tracked = self.p("tracked")
        P = self.p("home", "Pictures")
        self.files = {
            "b": write(os.path.join(P, "b.jpg"), 30_000),
            "A": write(os.path.join(P, "A.png"), 20_000),
            "n": write(os.path.join(P, "notes.txt"), 2_000),
            "z": write(os.path.join(P, "zz", "inner.jpg"), 1_000),
        }
        os.makedirs(os.path.join(P, "Album"))
        os.makedirs(os.path.join(P, "Lib.photoslibrary"))
        os.makedirs(os.path.join(P, "node_modules"))
        os.symlink(self.files["b"], os.path.join(P, "shortcut.jpg"))
        write(self.p("tracked", "x", "y", "f.bin"), 10)
        os.makedirs(self.p("home", "Projects", "app"))
        self.roots = [self.home, self.tracked, self.p("home", "Projects")]

    def test_listing(self):
        P = self.p("home", "Pictures")
        before = snapshot(self.root)
        r = sections.browse(P, self.roots, self.home)
        self.assertEqual(snapshot(self.root), before)
        names = [e["name"] for e in r["entries"]]
        self.assertEqual(names, ["Album", "Lib.photoslibrary", "node_modules", "zz",
                                 "A.png", "b.jpg", "notes.txt", "shortcut.jpg"])
        by = {e["name"]: e for e in r["entries"]}
        self.assertEqual(by["b.jpg"]["size"], alloc(self.files["b"]))
        self.assertEqual((by["b.jpg"]["kind"], by["b.jpg"]["kindLabel"]), ("photos", categories.LABELS["photos"]))
        self.assertEqual(by["notes.txt"]["kind"], "documents")
        self.assertEqual(by["shortcut.jpg"]["type"], "shortcut")
        self.assertNotIn("size", by["shortcut.jpg"])
        self.assertEqual(by["Lib.photoslibrary"]["package"], categories.LABELS["photos"])
        self.assertEqual(by["node_modules"]["package"], categories.LABELS["dev"])
        self.assertIsNone(by["Album"]["package"])
        self.assertEqual(by["zz"]["type"], "folder")
        self.assertEqual(r["kindsHere"], [
            {"kind": "photos", "label": categories.LABELS["photos"], "files": 2,
             "size": alloc(self.files["b"]) + alloc(self.files["A"])},
            {"kind": "documents", "label": categories.LABELS["documents"], "files": 1, "size": alloc(self.files["n"])},
        ])
        self.assertEqual(r["hiddenCount"], 0)
        self.assertEqual(r["label"], "Home › Pictures")
        self.assertEqual([c["label"] for c in r["crumbs"]], ["Home", "Pictures"])
        self.assertEqual([c["path"] for c in r["crumbs"]], [self.home, P])

    def test_inside_package_uses_package_kind(self):
        write(self.p("home", "Pictures", "Lib.photoslibrary", "blob"), 100)
        r = sections.browse(self.p("home", "Pictures", "Lib.photoslibrary"), self.roots, self.home)
        self.assertEqual(r["entries"][0]["kind"], "photos")

    def test_crumbs_from_nearest_root(self):
        r = sections.browse(self.p("tracked", "x", "y"), self.roots, self.home)
        self.assertEqual([c["path"] for c in r["crumbs"]],
                         [self.tracked, self.p("tracked", "x"), self.p("tracked", "x", "y")])
        self.assertEqual(r["crumbs"][0]["label"], sections.friendly(self.tracked, self.home))
        self.assertEqual([c["label"] for c in r["crumbs"][1:]], ["x", "y"])
        r = sections.browse(self.p("home", "Projects", "app"), self.roots, self.home)
        self.assertEqual([c["label"] for c in r["crumbs"]], ["Home › Projects", "app"])
        r = sections.browse(self.home, self.roots, self.home)
        self.assertEqual(r["crumbs"], [{"path": self.home, "label": "Home"}])

    def test_errors(self):
        os.makedirs(self.p("outside"))
        cases = [
            (self.p("outside"), 403, "outside"),
            (self.p("home", "..", "outside"), 403, "outside"),
            (self.p("home", "nope"), 404, "not_found"),
            (self.files["n"], 400, "not_a_directory"),
        ]
        for path, status, code in cases:
            with self.assertRaises(sections.SectionError) as cm:
                sections.browse(path, self.roots, self.home)
            self.assertEqual((cm.exception.status, cm.exception.code), (status, code), path)

    def test_browse_limit(self):
        with mock.patch.object(sections, "BROWSE_LIMIT", 3):
            r = sections.browse(self.p("home", "Pictures"), self.roots, self.home)
        self.assertEqual(len(r["entries"]), 3)
        self.assertEqual(r["hiddenCount"], 5)
        self.assertEqual([e["name"] for e in r["entries"]], ["Album", "Lib.photoslibrary", "node_modules"])

    def test_places(self):
        os.makedirs(self.p("home", "Documents"))
        write(self.p("home", "Movies"), 10)  # a file, not a folder
        pl = sections.places(self.home, [self.tracked, self.p("home", "Projects"), self.p("gone")])
        self.assertEqual([x["label"] for x in pl][:3], ["Home", "Documents", "Pictures"])
        paths = [x["path"] for x in pl]
        self.assertIn(self.tracked, paths)
        self.assertNotIn(self.p("home", "Projects"), paths)
        self.assertNotIn(self.p("home", "Movies"), paths)
        self.assertNotIn(self.p("gone"), paths)
        self.assertEqual(len(pl), 4)


# ============================================================================ server routes

class SectionServerCase(ServerCase):
    """Fresh server, fake home and empty volumes dir per test class."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        h = cls.home
        cls.f = {
            "a": write(os.path.join(h, "Pictures", "Wedding", "a.jpg"), 20_000),
            "b": write(os.path.join(h, "Pictures", "Wedding", "sub", "b.heic"), 30_000),
            "n": write(os.path.join(h, "Pictures", "Wedding", "notes.txt"), 2_000),
            "c": write(os.path.join(h, "Pictures", "Birthday", "c.jpg"), 9_000),
            "r": write(os.path.join(h, "Documents", "report.pdf"), 7_000),
        }
        write(os.path.join(h, "Movies"), 10)  # a file named like a place: not offered
        cls.outside = os.path.join(cls.t.path, "outside")
        cls.untracked = os.path.join(cls.t.path, "untracked")
        write(os.path.join(cls.outside, "o.jpg"), 4_000)
        os.makedirs(cls.untracked)

    def wait_measure(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, js = self.get_json("/api/sections/measure")
            self.assertEqual(status, 200)
            if js["status"] != "running":
                return js
            time.sleep(0.05)
        self.fail("measuring did not finish")

    def section(self, name, *items, sid=None):
        body = {"name": name, "items": list(items)}
        if sid:
            body["id"] = sid
        return self.post_json("/api/sections", body)


class TestSectionRoutes(SectionServerCase):
    def test_categories(self):
        status, js = self.get_json("/api/categories")
        self.assertEqual(status, 200)
        self.assertEqual([c["id"] for c in js["categories"]], categories.IDS)

    def test_places(self):
        status, js = self.get_json("/api/places")
        self.assertEqual(status, 200)
        labels = [p["label"] for p in js["places"]]
        self.assertEqual(labels, ["Home", "Documents", "Pictures"])
        for p in js["places"]:
            self.assertTrue(p["path"] == self.home or p["path"].startswith(self.home + os.sep), p)
        self.assertEqual(self.post_json("/api/folders", {"path": self.outside})[0], 201)
        try:
            status, js = self.get_json("/api/places")
            self.assertEqual([p["path"] for p in js["places"]][-1], self.outside)
        finally:
            self.post_json("/api/folders/remove", {"path": self.outside})

    def test_browse(self):
        P = os.path.join(self.home, "Pictures")
        status, js = self.get_json("/api/browse?path=" + quote(P))
        self.assertEqual(status, 200)
        self.assertEqual([e["name"] for e in js["entries"]], ["Birthday", "Wedding"])
        self.assertEqual(js["label"], "Home › Pictures")
        status, js = self.get_json("/api/browse?path=" + quote(self.untracked))
        self.assertEqual((status, js["error"]["code"]), (403, "outside"))
        for bad in ("relative/x", "", "~/Pictures"):
            status, js = self.get_json("/api/browse?path=" + quote(bad))
            self.assertEqual((status, js["error"]["code"]), (400, "bad_path"), bad)
        status, js = self.get_json("/api/browse")
        self.assertEqual(status, 400)
        status, js = self.get_json("/api/browse?path=" + quote(os.path.join(self.home, "nope")))
        self.assertEqual(status, 404)

    def test_post_requires_header(self):
        for path, body in (("/api/sections", {"name": "A", "items": [{"path": self.home, "type": "folder"}]}),
                           ("/api/sections/remove", {"id": "x"}), ("/api/sections/restore", {"id": "x"}),
                           ("/api/sections/measure", {})):
            status, _, _ = self.request("POST", path, body=body, headers={"Content-Type": "application/json"})
            self.assertEqual(status, 403, path)
        self.assertEqual(self.srv.app.store.sections(), ([], []))

    def test_section_errors_over_http(self):
        status, js = self.section("A", {"path": self.outside, "type": "folder"})
        self.assertEqual((status, js["error"]["code"]), (403, "outside"))
        status, js = self.section("", {"path": self.home, "type": "folder"})
        self.assertEqual((status, js["error"]["code"]), (400, "bad_name"))
        status, js = self.section("A", {"path": self.home, "type": "folder"}, sid="doesnotexist")
        self.assertEqual((status, js["error"]["code"]), (404, "no_such_section"))
        status, js = self.post_json("/api/sections/remove", {"id": "doesnotexist"})
        self.assertEqual((status, js["error"]["code"]), (404, "no_such_section"))
        status, js = self.post_json("/api/sections/restore", {"id": 5})
        self.assertEqual(status, 404)
        status, js = self.post_json("/api/sections", {"id": 5, "name": "A",
                                                      "items": [{"path": self.home, "type": "folder"}]})
        self.assertEqual((status, js["error"]["code"]), (400, "bad_section"))


class TestNoSections(SectionServerCase):
    def test_measure_needs_sections(self):
        status, js = self.get_json("/api/sections/measure")
        self.assertEqual((status, js["error"]["code"]), (404, "not_measured"))
        status, js = self.post_json("/api/sections/measure", {})
        self.assertEqual((status, js["error"]["code"]), (400, "no_sections"))
        status, js = self.get_json("/api/sections")
        self.assertEqual(js, {"sections": [], "removed": [], "measure": None})


class TestSectionLifecycle(SectionServerCase):
    def test_full_flow(self):
        before = snapshot(self.t.path)
        a = {k: alloc(v) for k, v in self.f.items()}
        W = os.path.join(self.home, "Pictures", "Wedding")
        P = os.path.join(self.home, "Pictures")

        status, wed = self.section("Wedding", {"path": W, "type": "folder"})
        self.assertEqual(status, 201)
        self.assertEqual(wed["items"][0]["label"], "Home › Pictures › Wedding")
        self.assertEqual(wed["items"][0]["name"], "Wedding")
        status, pics = self.section("All photos", {"path": P, "type": "folder", "only": ["photos"]},
                                    {"path": self.f["r"], "type": "file"})
        self.assertEqual(status, 201)
        self.assertNotEqual(wed["id"], pics["id"])

        status, js = self.get_json("/api/sections")
        self.assertEqual(status, 200)
        self.assertEqual([s["name"] for s in js["sections"]], ["Wedding", "All photos"])
        self.assertEqual([i["label"] for i in js["sections"][1]["items"]],
                         ["Home › Pictures", "Home › Documents › report.pdf"])

        # update by id
        status, upd = self.section("Function photos", {"path": W, "type": "folder"}, sid=wed["id"])
        self.assertEqual((status, upd["id"], upd["name"]), (200, wed["id"], "Function photos"))
        self.assertEqual(len(self.srv.app.store.sections()[0]), 2)

        # measure
        status, job = self.post_json("/api/sections/measure", {})
        self.assertEqual(status, 202)
        self.assertIn(job["status"], ("running", "done"))
        done = self.wait_measure()
        self.assertEqual(done["status"], "done", done)
        r = done["result"]
        by = {s["id"]: s for s in r["sections"]}
        w = a["a"] + a["b"] + a["n"]
        p = a["a"] + a["b"] + a["c"] + a["r"]
        self.assertEqual((by[wed["id"]]["size"], by[wed["id"]]["files"]), (w, 3))
        self.assertEqual((by[pics["id"]]["size"], by[pics["id"]]["files"]), (p, 4))
        self.assertEqual(by[pics["id"]]["excluded"], 1)  # notes.txt
        self.assertEqual(r["shared"], [{"a": wed["id"], "b": pics["id"], "size": a["a"] + a["b"], "files": 2}])
        self.assertEqual(r["total"], w + p - a["a"] - a["b"])
        self.assertEqual(r["sumOfSections"], w + p)

        stored = {s["id"]: s for s in self.srv.app.store.sections()[0]}
        self.assertEqual([(h["size"], h["files"]) for h in stored[wed["id"]]["history"]], [(w, 3)])
        self.assertEqual([(h["size"], h["files"]) for h in stored[pics["id"]]["history"]], [(p, 4)])
        status, js = self.get_json("/api/sections")
        self.assertEqual(js["measure"]["status"], "done")
        self.assertEqual(len(js["sections"][0]["history"]), 1)

        # remove -> listed under removed, files untouched; restore -> back
        status, js = self.post_json("/api/sections/remove", {"id": wed["id"]})
        self.assertEqual((status, js), (200, {"id": wed["id"], "removed": True}))
        status, js = self.get_json("/api/sections")
        self.assertEqual([s["id"] for s in js["sections"]], [pics["id"]])
        self.assertEqual([s["id"] for s in js["removed"]], [wed["id"]])
        self.assertIsInstance(js["removed"][0]["removed"], float)
        for f in self.f.values():
            self.assertTrue(os.path.isfile(f), f)
        status, js = self.post_json("/api/sections/restore", {"id": wed["id"]})
        self.assertEqual((status, js), (200, {"id": wed["id"], "restored": True}))
        status, js = self.get_json("/api/sections")
        self.assertEqual(sorted(s["id"] for s in js["sections"]), sorted([wed["id"], pics["id"]]))
        self.assertEqual(js["removed"], [])
        self.assertIsNone(js["sections"][-1]["removed"])

        # nothing in the synthetic tree was created, renamed or deleted
        # (the app's own state file lives in data/, which is excluded)
        after = snapshot(self.t.path)
        strip = lambda snap: [e for e in snap if not e[0].startswith("data")]
        self.assertEqual(strip(after), strip(before))


class TestSymlinkedHomeLabels(unittest.TestCase):
    """Home given through a symlink (as /tmp -> /private/tmp would be): the picker returns
    resolved paths, and labels for picked items should still read "Home › ..."."""

    def test_labels_with_symlinked_home(self):
        t = TempTree()
        try:
            real = os.path.join(t.path, "realhome")
            write(os.path.join(real, "Pictures", "a.jpg"), 10)
            link = os.path.join(t.path, "homelink")
            os.symlink(real, link)
            vols = os.path.join(t.path, "vols")
            os.makedirs(vols)
            app = server.App(os.path.join(t.path, "data"), link, vols)
            browsed = sections.browse(os.path.join(link, "Pictures"), app.roots(), os.path.realpath(app.home))
            self.assertEqual(browsed["label"], "Home › Pictures")
            clean = sections.clean_definition(
                {"name": "P", "items": [{"path": browsed["path"], "type": "folder"}]},
                app.roots(), os.path.realpath(app.home))
            view = app.section_view({"id": "x", **clean})
            self.assertEqual(view["items"][0]["label"], "Home › Pictures")
        finally:
            t.cleanup()


class TestScanKindsPayload(ServerCase):
    def test_kinds_in_scan_result(self):
        root = os.path.join(self.home, "kinds")
        for i in range(8):
            write(os.path.join(root, f"d{i}", "n.txt"), 4_000 * (i + 1))
        write(os.path.join(root, "loose.txt"), 1_000)
        write(os.path.join(root, "pics", "a.jpg"), 90_000)
        write(os.path.join(root, "pics", "b.png"), 10_000)
        write(os.path.join(root, "arch", "x.zip"), 5_000)
        status, js = self.post_json("/api/scans", {"path": root})
        self.assertEqual(status, 202)
        done = self.wait_scan(js["id"])
        self.assertEqual(done["status"], "done", done)
        r = done["result"]
        kinds = r["kinds"]
        self.assertEqual([k["size"] for k in kinds], sorted((k["size"] for k in kinds), reverse=True))
        self.assertEqual(sum(k["size"] for k in kinds), r["size"])
        self.assertEqual(sum(k["files"] for k in kinds), r["files"])
        by = {k["id"]: k for k in kinds}
        self.assertEqual(set(by), {"documents", "photos", "archives"})
        for cid, k in by.items():
            self.assertEqual(k["label"], categories.LABELS[cid])
            self.assertEqual(k["description"], categories.DESCRIPTIONS[cid])
            self.assertEqual(sum(w["size"] for w in k["where"]) + k["whereOther"], k["size"], cid)
        docs = by["documents"]
        self.assertEqual(docs["files"], 9)
        self.assertEqual(len(docs["where"]), 6)
        ws = [w["size"] for w in docs["where"]]
        self.assertEqual(ws, sorted(ws, reverse=True))
        self.assertEqual(docs["where"][0]["name"], "d7")
        expected_where = {f"d{i}": alloc(os.path.join(root, f"d{i}", "n.txt")) for i in range(8)}
        expected_where[None] = alloc(os.path.join(root, "loose.txt"))
        shown = {w["name"]: w["size"] for w in docs["where"]}
        for name, size in shown.items():
            self.assertEqual(size, expected_where[name], name)
        self.assertEqual(docs["whereOther"], sum(v for n, v in expected_where.items() if n not in shown))
        self.assertEqual(by["photos"]["where"], [{"name": "pics", "size": by["photos"]["size"]}])
        self.assertEqual(by["photos"]["top"][0]["path"], "pics/a.jpg")
        # a loose-files entry is reported as name None
        status, js = self.post_json("/api/scans", {"path": os.path.join(root, "d0")})
        d0 = self.wait_scan(js["id"])["result"]["kinds"]
        self.assertEqual(d0[0]["where"], [{"name": None, "size": d0[0]["size"]}])
        desc = categories.DESCRIPTIONS["archives"].lower()
        for word in ("safe", "remove", "delete", "clean", "junk"):
            self.assertNotIn(word, desc)


if __name__ == "__main__":
    unittest.main()
