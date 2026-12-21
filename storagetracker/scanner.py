"""Metadata-only folder scanner.

Walks a directory tree with os.scandir + lstat. It never opens or reads a
file's contents, never follows symlinks, and never crosses onto another
mounted volume. Sizes are *allocated* bytes (st_blocks * 512), which is what
actually costs disk space: sparse files (Docker.raw, VM images) are counted
for what they occupy, not their logical length.

Counting rule, shared with sections.py: a "file" is one file on disk, identified
by (device, inode). Hard links are several names for one file, so the file and its
bytes are counted once, at the first name the walk meets; later names add nothing
to sizes, file counts, kinds or extensions. Kind file counts therefore add up to
the folder's file count, and kind bytes to its size.
"""

from __future__ import annotations

import heapq
import os
import stat
import threading
import time
from dataclasses import dataclass, field

from . import categories

# Directory names that usually hold tool-generated output (packages, builds, caches).
# Matched by name only, and only reported. Nothing in this app deletes anything.
REBUILDABLE = {
    "node_modules": "npm / yarn / pnpm packages",
    ".next": "Next.js build cache",
    ".nuxt": "Nuxt build cache",
    ".svelte-kit": "SvelteKit build output",
    ".turbo": "Turborepo cache",
    ".parcel-cache": "Parcel cache",
    "dist": "Build output",
    "build": "Build output",
    "target": "Rust / Maven build output",
    ".gradle": "Gradle cache",
    "DerivedData": "Xcode derived data",
    "Pods": "CocoaPods dependencies",
    ".venv": "Python virtualenv",
    "venv": "Python virtualenv",
    "__pycache__": "Python bytecode",
    ".pytest_cache": "pytest cache",
    ".mypy_cache": "mypy cache",
    ".ruff_cache": "ruff cache",
    ".tox": "tox environments",
    ".terraform": "Terraform providers",
    ".cache": "Tool cache",
}

TOP_FILES = 40
KIND_TOP_FILES = 10
MAX_DENIED_LISTED = 200


def is_shortcut(st: os.stat_result) -> bool:
    """Avoid following symlinks and Windows junctions/reparse points."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def entry_stat(entry: os.DirEntry) -> os.stat_result:
    """Stat of a directory entry without following links.

    On Windows, DirEntry.stat() leaves st_dev, st_ino and st_nlink at 0, which would make
    every subfolder look like another drive (and skip it) and hide hard links. There we
    ask the file system directly, which fills them in.
    """
    if os.name == "nt":
        return os.stat(entry.path, follow_symlinks=False)
    return entry.stat(follow_symlinks=False)


def allocated(st: os.stat_result) -> int:
    blocks = getattr(st, "st_blocks", None)
    if blocks is None:  # non-POSIX fallback
        return st.st_size
    return blocks * 512


def extension_of(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    if base.startswith(".") and base.count(".") == 1:
        return "(dotfile)"
    if "." not in base:
        return "(none)"
    ext = base.rsplit(".", 1)[-1].lower()
    return "." + ext if len(ext) <= 12 else "(other)"


class Node:
    """A directory in the scanned tree. Files are folded into their parent."""

    __slots__ = ("name", "size", "files", "dirs", "children", "denied", "kind", "inside")

    def __init__(self, name: str):
        self.name = name
        self.size = 0
        self.files = 0  # recursive file count
        self.dirs = 0  # recursive subdirectory count
        self.children: dict[str, Node] = {}
        self.denied = False
        self.kind: str | None = None  # set on the outermost rebuildable folder only
        self.inside = False  # True for everything below a rebuildable folder

    def own_files_size(self) -> int:
        return self.size - sum(c.size for c in self.children.values())


class Cancelled(Exception):
    pass


@dataclass
class Progress:
    files: int = 0
    dirs: int = 0
    bytes: int = 0
    started: float = field(default_factory=time.time)
    current: str = ""


@dataclass
class ScanResult:
    root_path: str
    root: Node
    top_files: list[tuple[int, str]]
    extensions: dict[str, list[int]]  # ext -> [bytes, count]
    rebuildable: list[tuple[int, str, str]]  # (bytes, relpath, kind)
    denied: list[str]
    denied_count: int
    errors: int
    skipped_mounts: list[str]
    skipped_mounts_count: int
    symlinks: int
    elapsed: float
    # Kinds of file (see categories.py), an estimate from names only.
    kinds: dict[str, list[int]] = field(default_factory=dict)  # kind -> [bytes, files]
    kind_where: dict[str, dict[str, int]] = field(default_factory=dict)  # kind -> {top-level item: bytes}
    kind_top: dict[str, list[tuple[int, str]]] = field(default_factory=dict)  # kind -> largest files


def scan(
    root_path: str,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ScanResult:
    """Scan ``root_path`` (must be a directory). Raises OSError if the root
    itself cannot be read; everything below it degrades gracefully."""
    root_path = os.path.realpath(os.path.expanduser(root_path))
    root_st = os.stat(root_path)
    if not stat.S_ISDIR(root_st.st_mode):
        raise NotADirectoryError(root_path)
    # Fail fast with a real PermissionError when the root is unreadable.
    with os.scandir(root_path):
        pass

    progress = progress or Progress()
    cancel = cancel or threading.Event()
    device = root_st.st_dev
    t0 = time.time()

    root = Node(os.path.basename(root_path) or root_path)
    top: list[tuple[int, str]] = []  # min-heap of (size, relpath)
    exts: dict[str, list[int]] = {}
    rebuild: list[tuple[int, str, str]] = []
    denied: list[str] = []
    denied_count = 0
    errors = 0
    skipped_mounts: list[str] = []
    symlinks = 0
    seen_inodes: set[tuple[int, int]] = set()  # hard links: count each inode once
    kinds: dict[str, list[int]] = {}
    kind_where: dict[str, dict[str, int]] = {}
    kind_top: dict[str, list[tuple[int, str]]] = {}
    # Kind imposed by a package or tool folder (Photos library, .app, node_modules ...).
    root_name = os.path.basename(root_path)
    context: dict[int, str | None] = {
        id(root): ("dev" if root_name in REBUILDABLE else categories.package_kind(root_name))
    }

    # Whether each folder sits inside an app-data folder (Library, AppData).
    appdata: dict[int, bool] = {id(root): categories.under_appdata(root_path)}

    def add_kind(cid: str, size: int, rel_path: str, is_file: bool) -> None:
        b = kinds.setdefault(cid, [0, 0])
        b[0] += size
        b[1] += 1 if is_file else 0
        top_item = rel_path.split("/", 1)[0] if "/" in rel_path else ""
        where = kind_where.setdefault(cid, {})
        where[top_item] = where.get(top_item, 0) + size
        if is_file:
            heap = kind_top.setdefault(cid, [])
            if len(heap) < KIND_TOP_FILES:
                heapq.heappush(heap, (size, rel_path))
            elif size > heap[0][0]:
                heapq.heapreplace(heap, (size, rel_path))

    # Iterative post-order walk so very deep trees cannot hit the recursion limit.
    # Stack entries: (node, abs_path, rel_path, rebuild_kind_or_None, inside_rebuildable, expanded)
    stack: list[tuple[Node, str, str, str | None, bool, bool]] = [(root, root_path, "", None, False, False)]
    parents: dict[int, Node] = {}

    while stack:
        node, abspath, rel, kind, inside, expanded = stack.pop()
        if expanded:
            context.pop(id(node), None)
            appdata.pop(id(node), None)
            parent = parents.pop(id(node), None)
            if parent is not None:
                parent.size += node.size
                parent.files += node.files
                parent.dirs += node.dirs + 1
            if kind and node.size:
                rebuild.append((node.size, rel, kind))
            continue

        if cancel.is_set():
            raise Cancelled()
        progress.current = rel
        stack.append((node, abspath, rel, kind, inside, True))
        try:
            it = os.scandir(abspath)
        except PermissionError:
            node.denied = True
            denied_count += 1
            if len(denied) < MAX_DENIED_LISTED:
                denied.append(rel or ".")
            continue
        except OSError:
            errors += 1
            continue

        with it:
            while True:
                try:
                    entry = next(it)
                except StopIteration:
                    break
                except PermissionError:
                    node.denied = True
                    denied_count += 1
                    if len(denied) < MAX_DENIED_LISTED:
                        denied.append(rel or ".")
                    break
                except OSError:
                    errors += 1
                    break
                child_rel = f"{rel}/{entry.name}" if rel else entry.name
                try:
                    st = entry_stat(entry)
                except PermissionError:
                    denied_count += 1
                    if len(denied) < MAX_DENIED_LISTED:
                        denied.append(child_rel)
                    continue
                except OSError:
                    errors += 1
                    continue

                mode = st.st_mode
                if is_shortcut(st):
                    symlinks += 1
                    size = allocated(st)
                    node.size += size
                    add_kind("other", size, child_rel, False)  # keeps kinds summing to the total
                    continue
                if stat.S_ISDIR(mode):
                    if st.st_dev != device:
                        skipped_mounts.append(child_rel)
                        continue
                    child = Node(entry.name)
                    node.children[entry.name] = child
                    parents[id(child)] = node
                    progress.dirs += 1
                    # Report the outermost match only (node_modules inside node_modules is noise).
                    child_kind = None if inside else REBUILDABLE.get(entry.name)
                    child.kind = child_kind
                    child.inside = inside
                    parent_ctx = context.get(id(node))
                    context[id(child)] = parent_ctx or ("dev" if REBUILDABLE.get(entry.name)
                                                        else categories.package_kind(entry.name))
                    appdata[id(child)] = appdata.get(id(node), False) or entry.name in categories.APPDATA_DIRS
                    stack.append((child, entry.path, child_rel, child_kind, inside or bool(child_kind), False))
                    continue

                # Regular files and anything else (sockets, fifos) count by allocation.
                if st.st_nlink > 1:
                    key = (st.st_dev, st.st_ino)
                    if key in seen_inodes:
                        # Another name for a file already counted: no extra bytes and no extra
                        # file, so folder, kind and section counts all agree (one file, once).
                        continue
                    seen_inodes.add(key)
                size = allocated(st)
                node.size += size
                node.files += 1
                progress.files += 1
                progress.bytes += size
                bucket = exts.setdefault(extension_of(entry.name), [0, 0])
                bucket[0] += size
                bucket[1] += 1
                add_kind(categories.classify(entry.name, context.get(id(node)), appdata.get(id(node), False)),
                         size, child_rel, True)
                if len(top) < TOP_FILES:
                    heapq.heappush(top, (size, child_rel))
                elif size > top[0][0]:
                    heapq.heapreplace(top, (size, child_rel))

    rebuild.sort(reverse=True)
    return ScanResult(
        root_path=root_path,
        root=root,
        top_files=sorted(top, reverse=True),
        extensions=exts,
        rebuildable=rebuild[:60],
        denied=denied,
        denied_count=denied_count,
        errors=errors,
        skipped_mounts=skipped_mounts[:50],
        skipped_mounts_count=len(skipped_mounts),
        symlinks=symlinks,
        elapsed=time.time() - t0,
        kinds=kinds,
        kind_where=kind_where,
        kind_top={k: sorted(v, reverse=True) for k, v in kind_top.items()},
    )


def find_node(root: Node, rel: str) -> Node | None:
    node = root
    for part in [p for p in rel.split("/") if p]:
        node = node.children.get(part)
        if node is None:
            return None
    return node


def _describe(c: Node) -> dict:
    return {
        "name": c.name,
        "size": c.size,
        "files": c.files,
        "dirs": c.dirs,
        "hasChildren": bool(c.children),
        "denied": c.denied,
        "rebuildable": c.kind,  # outermost match only, consistent with the scan summary
        "inRebuildable": c.inside,
    }


def node_children(node: Node, limit: int = 200, nested: int = 0) -> list[dict]:
    """Children of ``node``, largest first, plus a row for files sitting directly in it.
    With ``nested`` > 0 each child also carries its own largest ``nested`` children,
    so the client can draw a two-level treemap without another request."""
    kids = sorted(node.children.values(), key=lambda n: n.size, reverse=True)
    out = []
    for c in kids[:limit]:
        row = _describe(c)
        if nested and c.children:
            sub = sorted(c.children.values(), key=lambda n: n.size, reverse=True)
            row["children"] = [_describe(g) for g in sub[:nested]]
            row["otherSize"] = sum(g.size for g in sub[nested:])
            row["otherCount"] = max(len(sub) - nested, 0)
            row["looseSize"] = c.own_files_size()
        out.append(row)
    loose = node.own_files_size()
    if loose > 0:
        out.append({"name": None, "size": loose, "files": node.files - sum(c.files for c in kids), "loose": True})
        out.sort(key=lambda r: r["size"], reverse=True)
    return out


def hidden_children(node: Node, limit: int = 200) -> dict:
    """How many subfolders node_children() left out, and their combined size."""
    kids = sorted(node.children.values(), key=lambda n: n.size, reverse=True)[limit:]
    return {"count": len(kids), "size": sum(c.size for c in kids)}
