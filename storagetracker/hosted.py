"""Hosted (public demo) mode: a made-up home folder for the online demo to scan.

When Storage Tracker runs on a web server (``--hosted``), it must never look at the
server's own files. Instead it builds this small demo home in a temporary folder at
startup, and every scan, browse and section is confined to it (see server.py).
All names and sizes here are invented.
"""

from __future__ import annotations

import os

MB = 1024 * 1024
KB = 1024

# (relative path, size in bytes). Folders are created as needed.
DEMO_FILES: list[tuple[str, int]] = [
    # Photos and videos
    ("Pictures/Trip to the hills/IMG_0412.heic", 3 * MB),
    ("Pictures/Trip to the hills/IMG_0413.heic", 3 * MB),
    ("Pictures/Trip to the hills/IMG_0420.jpg", 2 * MB),
    ("Pictures/College fest/DSC_1180.jpg", 4 * MB),
    ("Pictures/College fest/DSC_1181.jpg", 4 * MB),
    ("Pictures/College fest/DSC_1195.png", 1 * MB),
    ("Desktop/Screenshot 2026-11-02 at 10.14.03.png", 600 * KB),
    ("Desktop/Screenshot 2026-11-09 at 18.40.51.png", 700 * KB),
    ("Movies/Fest highlights.mp4", 9 * MB),
    ("Movies/Screen recording - lab demo.mov", 6 * MB),
    # Documents and downloads
    ("Documents/Semester 3/Data structures notes.pdf", 2 * MB),
    ("Documents/Semester 3/Lab record.docx", 800 * KB),
    ("Documents/Resume.pdf", 300 * KB),
    ("Downloads/jdk-21_macos-aarch64_bin.dmg", 8 * MB),
    ("Downloads/dataset-sample.zip", 5 * MB),
    ("Downloads/lecture-slides.pdf", 3 * MB),
    ("Music/Focus playlist/track01.mp3", 4 * MB),
    # Code: Python, Java and a web project with its downloaded packages
    ("Projects/weather-bot/bot.py", 40 * KB),
    ("Projects/weather-bot/forecast.py", 30 * KB),
    ("Projects/weather-bot/analysis.ipynb", 2 * MB),
    ("Projects/weather-bot/.venv/lib/site-packages/numpy/core.so", 7 * MB),
    ("Projects/weather-bot/.venv/lib/site-packages/pandas/frame.so", 6 * MB),
    ("Projects/library-system/src/main/java/Library.java", 60 * KB),
    ("Projects/library-system/src/main/java/Book.java", 20 * KB),
    ("Projects/library-system/target/library-system-1.0.jar", 3 * MB),
    ("Projects/library-system/target/classes/Library.class", 50 * KB),
    ("Projects/portfolio-site/index.html", 30 * KB),
    ("Projects/portfolio-site/app.js", 50 * KB),
    ("Projects/portfolio-site/node_modules/react-dom/cjs/react-dom.development.js", 4 * MB),
    ("Projects/portfolio-site/node_modules/typescript/lib/typescript.js", 8 * MB),
    # What apps keep for themselves
    ("Library/Caches/com.example.browser/Cache_Data", 9 * MB),
    ("Library/Application Support/Chat App/IndexedDB/data", 6 * MB),
    ("Library/Containers/com.example.notes/Data/store", 2 * MB),
]

_CHUNK = b"\0" * MB


def build_demo_home(base: str) -> str:
    """Write the demo files under ``base``/home and return that folder's path."""
    home = os.path.join(base, "home")
    for rel, size in DEMO_FILES:
        path = os.path.join(home, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:  # real bytes, so the files take real space
            left = size
            while left > 0:
                n = min(left, len(_CHUNK))
                fh.write(_CHUNK[:n])
                left -= n
    return os.path.realpath(home)


def inside(path: str, root: str) -> bool:
    """True if ``path`` is ``root`` or somewhere inside it (both already resolved)."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)
