"""Portable disk accounting and shortcut handling."""
import os
import stat
import unittest
from types import SimpleNamespace
from unittest import mock

from storagetracker import disk, scanner, server


class PlatformSupport(unittest.TestCase):
    def test_windows_disk_usage_fallback(self):
        usage = SimpleNamespace(total=1000, used=600, free=400)
        with mock.patch.object(disk.os, "name", "nt"), mock.patch.object(disk.shutil, "disk_usage", return_value=usage):
            result = disk.volume_stats("C:\\")
        self.assertEqual((result["total"], result["used"], result["available"], result["usedPercent"]), (1000, 600, 400, 60.0))

    def test_file_size_when_blocks_unavailable(self):
        self.assertEqual(scanner.allocated(SimpleNamespace(st_size=123)), 123)

    def test_reparse_points_are_not_followed(self):
        with mock.patch.object(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400, create=True):
            self.assertTrue(scanner.is_shortcut(SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)))
            self.assertFalse(scanner.is_shortcut(SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0)))

    def test_home_path_with_backslash(self):
        home = os.path.realpath(os.path.dirname(__file__))
        self.assertEqual(server.normalize_path("~\\", home), home)


if __name__ == "__main__":
    unittest.main()
