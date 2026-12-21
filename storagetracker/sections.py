"""Your own sections ("Function photos", "Client work") and the folder browser used
to pick what goes in them.

A section is a saved list of picked folders and files. It is virtual: nothing is
moved, copied, renamed, tagged or deleted. Measuring a section reads metadata only
(names, sizes, file identity), exactly like a scan.

Counting rule (the same as scanner.py): a "file" is one file on disk, identified
by (device, inode). Bytes and file counts both count each file once.
- section size/files: unique files in the section;
- item rows: unique files that item reaches, so rows can add up to more than the
  section when items overlap;
- the all-sections total: unique files across every section.

Honesty rules:
- a file is counted once per section even if picked twice (a file and its folder);
  that overlap is reported as overlapWithin. A file reached under a second name
  (a hard link) is reported separately as linkedWithin;
- files shared between sections are reported per pair, and the overall total counts
  each file once;
- picked items that no longer exist, and folders macOS won't let us read, are counted
  and shown, never silently dropped.
"""

from __future__ import annotations

import os
import stat
import threading
import time
import uuid

from . import categories
from .scanner import REBUILDABLE, Cancelled, allocated, is_shortcut

MAX_ITEMS = 2000           # picked items per section
MAX_SECTIONS = 100
MAX_NAME = 80
BROWSE_LIMIT = 1000        # entries listed per folder in the picker
KIND_IDS = set(categories.IDS)

PLACES = [  # starting points in the picker, plain names, only shown if they exist
    ("", "Home"),
    ("Desktop", "Desktop"),
    ("Documents", "Documents"),
    ("Downloads", "Downloads"),
    ("Pictures", "Pictures"),
    ("Movies", "Movies"),
    ("Music", "Music"),
]


class SectionError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ----------------------------------------------------------------------------- paths

def within(path: str, roots: list[str]) -> bool:
    path = os.path.normcase(os.path.normpath(path))
    for r in roots:
        r = os.path.normcase(os.path.normpath(r))
        if path == r or path.startswith(r.rstrip(os.sep) + os.sep):
            return True
    return False


def friendly(path: str, home: str, roots: list[str] | None = None) -> str:
    """'Home › Pictures › 2024' instead of /Users/name/Pictures/2024."""
    if path == home:
        return "Home"
    if path.startswith(home + os.sep):
        return "Home › " + " › ".join(path[len(home) + 1:].split(os.sep))
    return " › ".join(p for p in path.split(os.sep) if p) or path


def context_for_path(path: str) -> str | None:
    """Kind imposed by a package or tool folder among the *parent* folders of ``path``
    (outermost wins). For a folder's own contents pass ``folder + "/x"``."""
    for part in path.split(os.sep)[:-1]:
        if not part:
            continue
        if part in REBUILDABLE:
            return "dev"
        k = categories.package_kind(part)
        if k:
            return k
    return None


# ----------------------------------------------------------------------------- browse

def places(home: str, tracked: list[str]) -> list[dict]:
    out = []
    for rel, label in PLACES:
        p = os.path.join(home, rel) if rel else home
        if os.path.isdir(p):
            out.append({"path": p, "label": label})
    for t in tracked:
        if not within(t, [home]) and os.path.isdir(t):
            out.append({"path": t, "label": friendly(t, home)})
    return out


def browse(path: str, roots: list[str], home: str) -> dict:
    """List one folder for the picker. Metadata only; symlinks are shown but not followed."""
    real = os.path.realpath(path)
    if not within(real, roots):
        raise SectionError("outside", "That location isn't available here. Pick from your Home folder or a tracked folder.", 403)
    try:
        it = os.scandir(real)
    except PermissionError:
        raise SectionError("permission_denied",
                           "Your operating system did not allow access to this folder. Check its permissions.", 403)
    except FileNotFoundError:
        raise SectionError("not_found", "That folder no longer exists.", 404)
    except NotADirectoryError:
        raise SectionError("not_a_directory", "That's a file, not a folder.", 400)

    folders, files, kinds_here = [], [], {}
    total = 0
    unreadable = 0
    ctx = context_for_path(real + os.sep + "x")
    with it:
        for entry in it:
            total += 1
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                unreadable += 1
                continue
            if is_shortcut(st):
                files.append({"name": entry.name, "path": entry.path, "type": "shortcut"})
                continue
            if stat.S_ISDIR(st.st_mode):
                pk = "dev" if entry.name in REBUILDABLE else categories.package_kind(entry.name)
                folders.append({"name": entry.name, "path": entry.path, "type": "folder",
                                "package": categories.LABELS.get(pk) if pk else None})
                continue
            kind = categories.classify(entry.name, ctx, categories.under_appdata(real))
            size = allocated(st)
            k = kinds_here.setdefault(kind, [0, 0])
            k[0] += 1
            k[1] += size
            files.append({"name": entry.name, "path": entry.path, "type": "file", "size": size,
                          "kind": kind, "kindLabel": categories.LABELS[kind]})
    folders.sort(key=lambda e: e["name"].lower())
    files.sort(key=lambda e: e["name"].lower())
    entries = folders + files
    shown = entries[:BROWSE_LIMIT]

    # breadcrumb from the closest allowed root
    root = max((r for r in roots if within(real, [r])), key=len)
    crumbs = [{"path": root, "label": friendly(root, home) if root != home else "Home"}]
    if real != root:
        acc = root
        for part in real[len(root):].strip(os.sep).split(os.sep):
            acc = os.path.join(acc, part)
            crumbs.append({"path": acc, "label": part})
    return {
        "path": real,
        "label": friendly(real, home),
        "crumbs": crumbs,
        "entries": shown,
        "hiddenCount": len(entries) - len(shown),
        "unreadable": unreadable,
        "kindsHere": [{"kind": k, "label": categories.LABELS[k], "files": v[0], "size": v[1]}
                      for k, v in sorted(kinds_here.items(), key=lambda kv: -kv[1][1])],
    }


# ----------------------------------------------------------------------------- definitions

def clean_definition(raw: dict, roots: list[str], home: str) -> dict:
    """Validate a section sent by the page. Paths must be inside allowed places."""
    if not isinstance(raw, dict):
        raise SectionError("bad_section", "Expected a section.")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise SectionError("bad_name", "Give the section a name, like \"Function photos\".")
    name = " ".join(name.split())[:MAX_NAME]
    items = raw.get("items")
    if not isinstance(items, list) or not items:
        raise SectionError("no_items", "Pick at least one folder or file for this section.")
    if len(items) > MAX_ITEMS:
        raise SectionError("too_many_items", f"A section can hold up to {MAX_ITEMS} picked items. "
                           "Pick the folder that holds them instead, optionally limited to one kind of file.")
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("path"), str):
            raise SectionError("bad_item", "One of the picked items isn't valid.")
        p = it["path"]
        if "\x00" in p or not os.path.isabs(p):
            raise SectionError("bad_item", "One of the picked items isn't valid.")
        p = os.path.normpath(p)
        if not within(os.path.realpath(p), roots):
            raise SectionError("outside", "Sections can only hold things from your Home folder or tracked folders.", 403)
        kind = it.get("type")
        if kind not in ("folder", "file"):
            raise SectionError("bad_item", "Each picked item must be a folder or a file.")
        only = it.get("only") or []
        if not isinstance(only, list) or any(k not in KIND_IDS for k in only):
            raise SectionError("bad_item", "Unknown kind of file in a filter.")
        recursive = bool(it.get("recursive", True)) if kind == "folder" else False
        only = sorted(set(only))
        key = (p, kind, tuple(only), recursive)
        if key in seen:
            continue
        seen.add(key)
        out.append({"path": p, "type": kind, "only": only, "recursive": recursive})
    return {"name": name, "items": out}


def new_id() -> str:
    return uuid.uuid4().hex[:10]


# ----------------------------------------------------------------------------- measuring

class SectionProgress:
    def __init__(self):
        self.files = 0
        self.started = time.time()


def _walk(item: dict, cancel: threading.Event, progress: SectionProgress):
    """Yield (key, size, kind, path) for every file an item covers, plus counters.
    Returns via StopIteration value: dict(missing, denied, errors, excluded)."""
    if cancel.is_set():
        raise Cancelled()  # also stops sections made only of picked files
    path = item["path"]
    only = set(item["only"])
    counts = {"missing": 0, "denied": 0, "errors": 0, "excluded": 0}
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        counts["missing"] = 1
        return counts
    except PermissionError:
        counts["denied"] = 1
        return counts
    except OSError:
        counts["errors"] = 1
        return counts

    if is_shortcut(st):
        counts["missing"] = 1
        return counts

    if item["type"] == "file":
        if not stat.S_ISREG(st.st_mode):
            counts["missing"] = 1  # replaced by a folder or a shortcut since it was picked
            return counts
        kind = categories.classify(os.path.basename(path), context_for_path(path),
                                   categories.under_appdata(os.path.dirname(path)))
        if only and kind not in only:
            counts["excluded"] = 1
            return counts
        progress.files += 1
        yield (st.st_dev, st.st_ino), allocated(st), kind, path
        return counts

    if not stat.S_ISDIR(st.st_mode):
        counts["missing"] = 1
        return counts
    device = st.st_dev
    stack = [(path, context_for_path(path + os.sep + "x"))]
    while stack:
        if cancel.is_set():
            raise Cancelled()
        d, ctx = stack.pop()
        in_appdata = categories.under_appdata(d)
        try:
            it = os.scandir(d)
        except PermissionError:
            counts["denied"] += 1
            continue
        except OSError:
            counts["errors"] += 1
            continue
        with it:
            for entry in it:
                try:
                    est = entry.stat(follow_symlinks=False)
                except PermissionError:
                    counts["denied"] += 1
                    continue
                except OSError:
                    counts["errors"] += 1
                    continue
                if is_shortcut(est):
                    continue  # shortcuts are not followed and not counted
                if stat.S_ISDIR(est.st_mode):
                    if item["recursive"] and est.st_dev == device:
                        sub = ctx or ("dev" if entry.name in REBUILDABLE else categories.package_kind(entry.name))
                        stack.append((entry.path, sub))
                    continue
                kind = categories.classify(entry.name, ctx, in_appdata)
                if only and kind not in only:
                    counts["excluded"] += 1
                    continue
                progress.files += 1
                yield (est.st_dev, est.st_ino), allocated(est), kind, entry.path
    return counts


def measure(sections: list[dict], cancel: threading.Event | None = None,
            progress: SectionProgress | None = None) -> dict:
    """Measure every section. File identities are held only while measuring."""
    cancel = cancel or threading.Event()
    progress = progress or SectionProgress()
    t0 = time.time()
    files_of: dict[str, dict[tuple[int, int], int]] = {}
    results = []
    for sec in sections:
        seen: dict[tuple[int, int], int] = {}
        by_kind: dict[str, int] = {}
        overlap_within = 0      # the same file reached twice through your picks
        linked = 0              # one file under two names (a hard link), counted once
        paths_seen: set[str] = set()
        totals = {"missing": 0, "denied": 0, "errors": 0, "excluded": 0}
        item_rows = []
        for item in sec["items"]:
            gen = _walk(item, cancel, progress)
            item_keys: set[tuple[int, int]] = set()
            isize = 0
            while True:
                try:
                    key, size, kind, fpath = next(gen)
                except StopIteration as stop:
                    counts = stop.value or {}
                    break
                if key not in item_keys:
                    item_keys.add(key)
                    isize += size
                picked_twice = fpath in paths_seen
                paths_seen.add(fpath)
                if key in seen:
                    if picked_twice:
                        overlap_within += size
                    else:
                        linked += size
                    continue
                seen[key] = size
                by_kind[kind] = by_kind.get(kind, 0) + size
            ifiles = len(item_keys)
            for k in totals:
                totals[k] += counts.get(k, 0)
            item_rows.append({"path": item["path"], "type": item["type"], "size": isize, "files": ifiles,
                              "missing": bool(counts.get("missing")), "denied": counts.get("denied", 0)})
        files_of[sec["id"]] = seen
        results.append({
            "id": sec["id"],
            "size": sum(seen.values()),
            "files": len(seen),
            "kinds": [{"kind": k, "label": categories.LABELS[k], "size": v}
                      for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1])],
            "overlapWithin": overlap_within,
            "linkedWithin": linked,
            "items": item_rows,
            **totals,
        })

    # Files that sit in more than one section, per pair; and a total that counts each file once.
    ids = [s["id"] for s in sections]
    shared = []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            fa, fb = files_of[a], files_of[b]
            small, big = (fa, fb) if len(fa) <= len(fb) else (fb, fa)
            both = [k for k in small if k in big]
            if both:
                shared.append({"a": a, "b": b, "size": sum(small[k] for k in both), "files": len(both)})
    union: dict[tuple[int, int], int] = {}
    for f in files_of.values():
        union.update(f)
    sum_sections = sum(r["size"] for r in results)
    files_of.clear()
    return {
        "sections": results,
        "shared": shared,
        "total": sum(union.values()),
        "sumOfSections": sum_sections,
        "elapsed": round(time.time() - t0, 2),
    }
