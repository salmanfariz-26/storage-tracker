import glob
import json
import os
import unittest
from unittest import mock

try:
    from helpers import TempTree
except ImportError:
    from .helpers import TempTree

from storagetracker import state
from storagetracker.state import StateStore


class TestStateStore(unittest.TestCase):
    def setUp(self):
        self.t = TempTree()
        self.addCleanup(self.t.cleanup)
        self.data = os.path.join(self.t.path, "data")  # does not exist yet

    def read_json(self):
        with open(os.path.join(self.data, "state.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_empty_store(self):
        s = StateStore(self.data)
        self.assertEqual(s.folders(), [])
        self.assertFalse(os.path.exists(self.data))  # nothing written until a change

    def test_add_remove_duplicate(self):
        s = StateStore(self.data)
        self.assertTrue(s.add_folder("/tmp/a"))
        self.assertTrue(s.add_folder("/tmp/b"))
        self.assertFalse(s.add_folder("/tmp/a"))
        self.assertEqual([f["path"] for f in s.folders()], ["/tmp/a", "/tmp/b"])
        self.assertTrue(s.remove_folder("/tmp/a"))
        self.assertFalse(s.remove_folder("/tmp/a"))
        self.assertFalse(s.remove_folder("/never"))
        self.assertEqual([f["path"] for f in s.folders()], ["/tmp/b"])
        # Persisted and reloadable.
        s2 = StateStore(self.data)
        self.assertEqual([f["path"] for f in s2.folders()], ["/tmp/b"])
        self.assertIsInstance(s2.folders()[0]["added"], float)

    def test_history_record_and_cap(self):
        s = StateStore(self.data)
        s.add_folder("/x")
        for i in range(state.HISTORY_LIMIT + 25):
            s.record("/x", i * 10, i, 0)
        hist = self.read_json()["history"]["/x"]
        self.assertEqual(len(hist), state.HISTORY_LIMIT)
        self.assertEqual(hist[-1]["size"], (state.HISTORY_LIMIT + 24) * 10)
        self.assertEqual(hist[0]["size"], 25 * 10)
        self.assertEqual(set(hist[0]), {"t", "size", "files", "denied"})
        # folders() returns at most the last 30 points.
        f = s.folders()[0]
        self.assertEqual(len(f["history"]), 30)
        self.assertEqual(f["history"][-1]["size"], hist[-1]["size"])
        s2 = StateStore(self.data)
        self.assertEqual(len(s2.folders()[0]["history"]), 30)

    def test_corrupt_state_moved_aside_and_recovers(self):
        os.makedirs(self.data)
        with open(os.path.join(self.data, "state.json"), "w") as fh:
            fh.write("{not json")
        s = StateStore(self.data)
        self.assertEqual(s.folders(), [])
        aside = glob.glob(os.path.join(self.data, "state.json.corrupt-*"))
        self.assertEqual(len(aside), 1)
        with open(aside[0]) as fh:
            self.assertEqual(fh.read(), "{not json")
        self.assertTrue(s.add_folder("/y"))
        self.assertEqual(self.read_json()["folders"][0]["path"], "/y")

    def test_non_object_state_moved_aside(self):
        os.makedirs(self.data)
        with open(os.path.join(self.data, "state.json"), "w") as fh:
            json.dump([1, 2, 3], fh)
        s = StateStore(self.data)
        self.assertEqual(s.folders(), [])
        self.assertEqual(len(glob.glob(os.path.join(self.data, "state.json.corrupt-*"))), 1)

    def test_wrong_shaped_state_recovers(self):
        """A state file with non-list 'folders' is set aside and the store starts clean."""
        os.makedirs(self.data)
        with open(os.path.join(self.data, "state.json"), "w") as fh:
            json.dump({"folders": "x", "history": []}, fh)
        s = StateStore(self.data)
        self.assertEqual(s.folders(), [])

    def test_atomic_save_valid_json_and_no_temp_left(self):
        s = StateStore(self.data)
        for i in range(20):
            s.add_folder(f"/p{i}")
            s.record(f"/p{i}", i, i, 0)
            self.read_json()  # always parseable
        leftovers = [n for n in os.listdir(self.data) if n != "state.json"]
        self.assertEqual(leftovers, [])

    def test_failed_save_keeps_previous_file(self):
        s = StateStore(self.data)
        s.add_folder("/keep")
        before = self.read_json()
        with mock.patch.object(state.json, "dump", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                s.add_folder("/new")
        self.assertEqual(self.read_json(), before)
        self.assertEqual([n for n in os.listdir(self.data) if n != "state.json"], [])


if __name__ == "__main__":
    unittest.main()
