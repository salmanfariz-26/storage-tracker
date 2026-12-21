"""File groups span directories and screenshots are identified by name."""
import os
import tempfile
import unittest

from storagetracker import categories, scanner


class FileGroups(unittest.TestCase):
    def test_groups_across_folders(self):
        with tempfile.TemporaryDirectory() as root:
            for folder in ("Downloads", "Documents"):
                os.mkdir(os.path.join(root, folder))
                for name in ("Screenshot 2026-01-01.png", "movie.mov"):
                    with open(os.path.join(root, folder, name), "wb") as f:
                        f.write(b"example")
            result = scanner.scan(root)
            self.assertEqual(result.kinds["screenshots"][1], 2)
            self.assertEqual(result.kinds["video"][1], 2)
            self.assertEqual(set(result.kind_where["screenshots"]), {"Downloads", "Documents"})
            self.assertEqual(set(result.kind_where["video"]), {"Downloads", "Documents"})
            self.assertEqual(sum(v[0] for v in result.kinds.values()), result.root.size)

    def test_screenshot_detection_is_limited_to_images(self):
        self.assertEqual(categories.classify("screen_shot_42.PNG"), "screenshots")
        self.assertEqual(categories.classify("Screenshot notes.pdf"), "documents")
        self.assertEqual(categories.classify("holiday.png"), "photos")
        self.assertEqual(categories.classify("Screenshot.png", "apps"), "apps")


if __name__ == "__main__":
    unittest.main()
