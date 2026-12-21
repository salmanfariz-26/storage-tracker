import os
import sys
import threading
import unittest

try:
    from helpers import TempTree, alloc, make_deep, tree_alloc, write
except ImportError:  # run as tests.test_scanner
    from .helpers import TempTree, alloc, make_deep, tree_alloc, write

from storagetracker import scanner


class ScannerBase(unittest.TestCase):
    def setUp(self):
        self.t = TempTree()
        self.addCleanup(self.t.cleanup)
        self.root = os.path.join(self.t.path, "root")
        os.mkdir(self.root)

    def p(self, *parts):
        return os.path.join(self.root, *parts)


class TestSizesAndCounts(ScannerBase):
    def test_allocated_sizes_roll_up(self):
        write(self.p("a.txt"), 100)
        write(self.p("sub", "b.bin"), 10_000)
        write(self.p("sub", "deeper", "c.log"), 70_000)
        write(self.p("other", "d"), 1)
        write(self.p("empty.dat"), 0)
        r = scanner.scan(self.root)
        self.assertEqual(r.root.size, tree_alloc(self.root))
        sub = scanner.find_node(r.root, "sub")
        expected_sub = alloc(self.p("sub", "b.bin")) + alloc(self.p("sub", "deeper", "c.log"))
        self.assertEqual(sub.size, expected_sub)
        self.assertEqual(scanner.find_node(r.root, "sub/deeper").size, alloc(self.p("sub", "deeper", "c.log")))
        self.assertGreater(r.root.size, 0)
        self.assertEqual(r.root_path, os.path.realpath(self.root))

    def test_file_and_dir_counts(self):
        write(self.p("a"), 1)
        write(self.p("x", "b"), 1)
        write(self.p("x", "y", "c"), 1)
        write(self.p("x", "y", "d"), 1)
        os.makedirs(self.p("z", "empty"))
        r = scanner.scan(self.root)
        self.assertEqual(r.root.files, 4)
        self.assertEqual(r.root.dirs, 4)  # x, x/y, z, z/empty
        x = scanner.find_node(r.root, "x")
        self.assertEqual((x.files, x.dirs), (3, 1))
        self.assertEqual(scanner.find_node(r.root, "z").dirs, 1)
        self.assertEqual(r.errors, 0)
        self.assertEqual(r.denied_count, 0)

    def test_progress_is_updated(self):
        write(self.p("a"), 4096)
        write(self.p("s", "b"), 4096)
        prog = scanner.Progress()
        r = scanner.scan(self.root, progress=prog)
        self.assertEqual(prog.files, 2)
        self.assertEqual(prog.dirs, 1)
        self.assertEqual(prog.bytes, r.root.size)


class TestSymlinks(ScannerBase):
    def test_symlink_to_big_dir_outside_not_followed(self):
        outside = os.path.join(self.t.path, "outside")
        write(os.path.join(outside, "big.bin"), 2_000_000)
        write(self.p("small.txt"), 10)
        os.symlink(outside, self.p("link_out"))
        r = scanner.scan(self.root)
        self.assertLess(r.root.size, 100_000)
        self.assertEqual(r.root.size, tree_alloc(self.root))
        self.assertEqual(r.symlinks, 1)
        self.assertNotIn("link_out", r.root.children)
        self.assertEqual(r.root.files, 1)

    def test_symlink_to_dir_inside_not_descended(self):
        write(self.p("real", "f.bin"), 50_000)
        os.symlink(self.p("real"), self.p("alias"))
        os.symlink(self.p("real", "f.bin"), self.p("filelink"))
        r = scanner.scan(self.root)
        self.assertEqual(set(r.root.children), {"real"})
        self.assertEqual(r.root.files, 1)  # symlinks are not counted as files
        self.assertEqual(r.symlinks, 2)
        self.assertEqual(r.root.size, tree_alloc(self.root))
        self.assertEqual([rel for _, rel in r.top_files], ["real/f.bin"])

    def test_symlink_root_is_resolved(self):
        write(self.p("f"), 10)
        link = os.path.join(self.t.path, "rootlink")
        os.symlink(self.root, link)
        r = scanner.scan(link)
        self.assertEqual(r.root_path, os.path.realpath(self.root))
        self.assertEqual(r.root.files, 1)


@unittest.skipIf(os.name == "nt", "Windows ignores Unix permission bits, so a folder can't be locked this way")
class TestPermissions(ScannerBase):
    def test_denied_subdir_counted_and_scan_finishes(self):
        write(self.p("ok", "a.bin"), 3000)
        write(self.p("locked", "secret.bin"), 100_000)
        write(self.p("z.bin"), 10)
        self.t.lock(self.p("locked"))
        r = scanner.scan(self.root)
        self.assertEqual(r.denied_count, 1)
        self.assertEqual(r.denied, ["locked"])
        locked = scanner.find_node(r.root, "locked")
        self.assertIsNotNone(locked)
        self.assertTrue(locked.denied)
        self.assertEqual(locked.size, 0)
        self.assertEqual(r.root.files, 2)
        self.assertEqual(r.root.size, alloc(self.p("ok", "a.bin")) + alloc(self.p("z.bin")))
        rows = {row["name"]: row for row in scanner.node_children(r.root)}
        self.assertTrue(rows["locked"]["denied"])

    def test_unreadable_root_raises_permission_error(self):
        write(self.p("f"), 10)
        self.t.lock(self.root)
        with self.assertRaises(PermissionError):
            scanner.scan(self.root)

    def test_file_root_raises_not_a_directory(self):
        f = write(self.p("file.txt"), 10)
        with self.assertRaises(NotADirectoryError):
            scanner.scan(f)

    def test_missing_root_raises_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            scanner.scan(self.p("nope"))


class TestRebuildable(ScannerBase):
    def test_outermost_only(self):
        write(self.p("app", "node_modules", "pkg", "index.js"), 5000)
        write(self.p("app", "node_modules", "pkg", "node_modules", "dep", "x.js"), 9000)
        write(self.p("py", ".venv", "lib", "site.py"), 4000)
        write(self.p("py", ".venv", "lib", "__pycache__", "site.pyc"), 4000)
        write(self.p("rs", "target", "debug", "bin"), 20000)
        write(self.p("src", "main.c"), 100)
        os.makedirs(self.p("emptyproj", "node_modules"))  # empty -> not reported
        r = scanner.scan(self.root)
        by_path = {rel: (size, kind) for size, rel, kind in r.rebuildable}
        self.assertEqual(set(by_path), {"app/node_modules", "py/.venv", "rs/target"})
        self.assertEqual(by_path["app/node_modules"][1], scanner.REBUILDABLE["node_modules"])
        self.assertEqual(by_path["py/.venv"][1], scanner.REBUILDABLE[".venv"])
        self.assertEqual(by_path["rs/target"][1], scanner.REBUILDABLE["target"])
        self.assertEqual(by_path["app/node_modules"][0], scanner.find_node(r.root, "app/node_modules").size)
        sizes = [s for s, _, _ in r.rebuildable]
        self.assertEqual(sizes, sorted(sizes, reverse=True))


class TestTopFilesAndExtensions(ScannerBase):
    def test_top_files_order_and_cap(self):
        n = scanner.TOP_FILES + 15
        for i in range(n):
            write(self.p(f"d{i % 3}", f"f{i:03d}.bin"), (i + 1) * 4096)
        r = scanner.scan(self.root)
        self.assertEqual(len(r.top_files), scanner.TOP_FILES)
        sizes = [s for s, _ in r.top_files]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        biggest_rel = f"d{(n - 1) % 3}/f{n - 1:03d}.bin"
        self.assertEqual(r.top_files[0], (alloc(self.p(biggest_rel)), biggest_rel))
        # The smallest kept file is at least as large as any dropped file.
        all_sizes = sorted((alloc(self.p(f"d{i % 3}", f"f{i:03d}.bin")) for i in range(n)), reverse=True)
        self.assertEqual(sizes, all_sizes[: scanner.TOP_FILES])

    def test_extension_buckets(self):
        write(self.p("a.TXT"), 4096)
        write(self.p("b.txt"), 4096)
        write(self.p("Makefile"), 4096)
        write(self.p(".bashrc"), 4096)
        write(self.p("archive.tar.gz"), 4096)
        write(self.p(".config.json"), 4096)
        write(self.p("x.averyveryverylongext"), 4096)
        r = scanner.scan(self.root)
        e = r.extensions
        self.assertEqual(e[".txt"], [alloc(self.p("a.TXT")) + alloc(self.p("b.txt")), 2])
        self.assertEqual(e["(none)"][1], 1)
        self.assertEqual(e["(dotfile)"][1], 1)
        self.assertEqual(e[".gz"][1], 1)
        self.assertEqual(e[".json"][1], 1)
        self.assertEqual(e["(other)"][1], 1)
        self.assertEqual(sum(v[1] for v in e.values()), 7)
        self.assertEqual(sum(v[0] for v in e.values()), r.root.size)

    def test_extension_of_unit(self):
        self.assertEqual(scanner.extension_of("foo"), "(none)")
        self.assertEqual(scanner.extension_of(".zshrc"), "(dotfile)")
        self.assertEqual(scanner.extension_of("a/b/c.PY"), ".py")
        self.assertEqual(scanner.extension_of("x." + "a" * 13), "(other)")


class TestCancelAndDepth(ScannerBase):
    def test_cancel_raises(self):
        for i in range(20):
            write(self.p(f"d{i}", "f"), 1)
        ev = threading.Event()
        ev.set()
        with self.assertRaises(scanner.Cancelled):
            scanner.scan(self.root, cancel=ev)

    def test_cancel_mid_scan(self):
        for i in range(200):
            os.makedirs(self.p(f"d{i}", "e"))
        ev = threading.Event()
        prog = scanner.Progress()
        # Set the event once the scanner has started descending.
        orig_scandir = os.scandir
        calls = {"n": 0}

        def counting_scandir(path):
            calls["n"] += 1
            if calls["n"] == 50:
                ev.set()
            return orig_scandir(path)

        scanner.os.scandir = counting_scandir
        self.addCleanup(setattr, scanner.os, "scandir", orig_scandir)
        with self.assertRaises(scanner.Cancelled):
            scanner.scan(self.root, progress=prog, cancel=ev)
        self.assertLess(calls["n"], 60)

    @unittest.skipIf(os.name == "nt", "PATH_MAX and pathconf are Unix-only")
    def test_deep_tree_within_path_max_low_recursion_limit(self):
        path_max = os.pathconf(self.root, "PC_PATH_MAX")
        depth = (path_max - len(self.root) - len("/leaf.bin") - 8) // 2
        self.assertGreater(depth, 300)
        make_deep(self.root, depth)
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(max(200, len(__import__("inspect").stack()) + 100))
        try:
            r = scanner.scan(self.root)
        finally:
            sys.setrecursionlimit(old)
        self.assertEqual(r.root.dirs, depth)
        self.assertEqual(r.root.files, 1)
        self.assertEqual(r.errors, 0)
        self.assertEqual(r.top_files[0][1].count("/"), depth)

    @unittest.skipIf(os.name == "nt", "builds the tree with Unix dir_fd calls; the walk itself is OS-independent")
    def test_1500_levels_no_recursion_error(self):
        depth = 1500
        make_deep(self.root, depth, leaf_bytes=10)
        r = scanner.scan(self.root)  # must not raise RecursionError
        # Directories beyond PATH_MAX can't be opened by absolute path; they are
        # counted as errors instead of crashing the scan.
        self.assertGreater(r.root.dirs, 300)
        self.assertLessEqual(r.root.dirs, depth)
        if r.root.dirs < depth:
            self.assertGreaterEqual(r.errors, 1)


class TestFindNodeAndChildren(ScannerBase):
    def test_find_node(self):
        write(self.p("a", "b", "c", "f"), 10)
        r = scanner.scan(self.root)
        self.assertIs(scanner.find_node(r.root, ""), r.root)
        self.assertIs(scanner.find_node(r.root, "/"), r.root)
        self.assertEqual(scanner.find_node(r.root, "a/b/c").name, "c")
        self.assertEqual(scanner.find_node(r.root, "a//b/").name, "b")
        self.assertIsNone(scanner.find_node(r.root, "a/x"))
        self.assertIsNone(scanner.find_node(r.root, "../a"))

    def test_node_children_with_loose_row(self):
        write(self.p("big", "f.bin"), 200_000)
        write(self.p("node_modules", "m.js"), 50_000)
        write(self.p("loose1.txt"), 30_000)
        write(self.p("loose2.txt"), 30_000)
        os.makedirs(self.p("emptydir"))
        r = scanner.scan(self.root)
        rows = scanner.node_children(r.root)
        sizes = [row["size"] for row in rows]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        loose = [row for row in rows if row.get("loose")]
        self.assertEqual(len(loose), 1)
        self.assertIsNone(loose[0]["name"])
        self.assertEqual(loose[0]["files"], 2)
        self.assertEqual(loose[0]["size"], alloc(self.p("loose1.txt")) + alloc(self.p("loose2.txt")))
        named = {row["name"]: row for row in rows if not row.get("loose")}
        self.assertEqual(set(named), {"big", "node_modules", "emptydir"})
        self.assertEqual(named["node_modules"]["rebuildable"], scanner.REBUILDABLE["node_modules"])
        self.assertIsNone(named["big"]["rebuildable"])
        self.assertFalse(named["big"]["hasChildren"])
        self.assertEqual(sum(sizes), r.root.size)

    def test_no_loose_row_without_files(self):
        write(self.p("a", "f"), 10)
        r = scanner.scan(self.root)
        self.assertFalse(any(row.get("loose") for row in scanner.node_children(r.root)))
        rows = scanner.node_children(scanner.find_node(r.root, "a"))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["loose"])

    def test_children_limit(self):
        for i in range(10):
            write(self.p(f"d{i}", "f"), 10)
        r = scanner.scan(self.root)
        self.assertEqual(len(scanner.node_children(r.root, limit=3)), 3)


class TestHardLinks(ScannerBase):
    def test_hardlinks_counted_once(self):
        """Hard links are counted once, matching du."""
        f = write(self.p("a", "big.bin"), 500_000)
        os.link(f, self.p("b_link.bin"))
        r = scanner.scan(self.root)
        self.assertEqual(r.root.size, alloc(f))
        self.assertEqual(r.root.files, 1)


if __name__ == "__main__":
    unittest.main()
