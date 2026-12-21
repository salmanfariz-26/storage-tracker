"""Sorting files into plain-language kinds (Photos, Movies, ...) from metadata only.

This is an estimate and the UI says so. A file's kind comes from:
  1. the package or tool folder it sits in (a Photos library, an .app, node_modules ...),
     decided by folder name, and otherwise
  2. its file extension.
Nothing here opens a file. A photo saved with the wrong extension is misfiled, and
nothing about a photo's subject (a wedding, a birthday) can be known this way: that is
what user-defined sections are for.
"""

from __future__ import annotations

import re

# (id, label, one-line plain description, extensions)
CATEGORIES: list[tuple[str, str, str, tuple[str, ...]]] = [
    ("screenshots", "Screenshots", "Images with screenshot-style names, collected from across this scan.", ()),
    ("photos", "Photos & images", "Pictures and image files, including RAW camera files.",
     ("jpg", "jpeg", "heic", "heif", "png", "gif", "tif", "tiff", "bmp", "webp", "avif",
      "cr2", "cr3", "nef", "arw", "dng", "orf", "rw2", "raf", "srw", "psd", "svg", "ico", "icns")),
    ("video", "Movies & video", "Films, screen recordings and video clips.",
     ("mov", "mp4", "m4v", "mkv", "avi", "wmv", "webm", "mts", "m2ts", "3gp", "mpg", "mpeg", "flv", "braw")),
    ("audio", "Music & audio", "Songs, podcasts, voice memos and sound files.",
     ("mp3", "m4a", "aac", "wav", "flac", "aiff", "aif", "ogg", "opus", "alac", "caf", "mid", "midi", "m4b")),
    ("documents", "Documents", "PDFs, office files, notes, e-books and spreadsheets.",
     ("pdf", "doc", "docx", "pages", "key", "ppt", "pptx", "xls", "xlsx", "numbers", "txt", "rtf",
      "md", "odt", "ods", "odp", "epub", "csv", "tex")),
    ("archives", "Archives & installers", "Zip files, compressed archives, disk images and installer packages.",
     ("zip", "dmg", "pkg", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar", "iso", "ipa", "xip", "zst", "mpkg")),
    ("vms", "Virtual machines & disk images", "Disks used by Docker, virtual machines and emulators.",
     ("vmdk", "vdi", "qcow2", "vhd", "vhdx", "img", "sparseimage", "hdd", "utm")),
    ("code", "Code & project files", "Source code and project files you or your tools wrote.",
     ("py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "java", "kt", "swift", "m", "mm", "c", "h", "cpp", "cc",
      "hpp", "rs", "go", "rb", "php", "cs", "scala", "sh", "zsh", "json", "yaml", "yml", "toml", "html",
      "css", "scss", "sql", "ipynb", "lock", "gradle", "xml", "proto", "vue", "svelte", "dart", "lua", "r")),
    ("dev", "Developer packages & build output",
     "Downloaded packages, build output and caches that developer tools usually generate.", ()),
    ("apps", "Apps", "Applications and their bundled files.", ()),
    ("other", "Other", "Files whose kind can't be told from the name.", ()),
]

LABELS = {cid: label for cid, label, _, _ in CATEGORIES}
DESCRIPTIONS = {cid: desc for cid, _, desc, _ in CATEGORIES}
IDS = [cid for cid, _, _, _ in CATEGORIES]

_BY_EXT: dict[str, str] = {}
for _cid, _label, _desc, _exts in CATEGORIES:
    for _e in _exts:
        _BY_EXT.setdefault(_e, _cid)

# Folders (packages) whose whole contents count as one kind, decided by the folder name.
PACKAGE_SUFFIXES = {
    ".photoslibrary": "photos",
    ".aplibrary": "photos",
    ".lrdata": "photos",
    ".fcpbundle": "video",
    ".imovielibrary": "video",
    ".tvlibrary": "video",
    ".musiclibrary": "audio",
    ".band": "audio",
    ".logicx": "audio",
    ".app": "apps",
    ".sparsebundle": "vms",
    ".utm": "vms",
    ".pvm": "vms",
    ".vmwarevm": "vms",
    ".xcarchive": "dev",
}

# Single files known by full name.
NAMED_FILES = {"docker.raw": "vms", "docker.qcow2": "vms"}


def package_kind(dir_name: str) -> str | None:
    low = dir_name.lower()
    for suffix, cid in PACKAGE_SUFFIXES.items():
        if low.endswith(suffix) and len(low) > len(suffix):
            return cid
    return None


def classify(file_name: str, context: str | None = None) -> str:
    """Kind of one file. ``context`` is the kind of the package/tool folder it sits in."""
    if context:
        return context
    low = file_name.lower()
    if low in NAMED_FILES:
        return NAMED_FILES[low]
    if "." not in low.strip("."):
        return "other"
    ext = low.rsplit(".", 1)[-1]
    if _BY_EXT.get(ext) == "photos" and re.search(r"(?:^|[\s_.-])(?:screenshot|screen[\s_.-]+shot)(?:[\s_.-]|\d|$)", low.rsplit(".", 1)[0]):
        return "screenshots"
    return _BY_EXT.get(ext, "other")


def public_list() -> list[dict]:
    return [{"id": cid, "label": label, "description": desc,
             "basis": "file name" if cid == "screenshots" else "folder name" if cid in ("dev", "apps") else "file extension" if exts else "no match",
             "examples": [f".{e}" for e in exts[:6]]}
            for cid, label, desc, exts in CATEGORIES]
