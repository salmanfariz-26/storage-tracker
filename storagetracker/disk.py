"""Volume totals from statvfs. No file names, no contents: just block counts."""

from __future__ import annotations

import os
import sys
import shutil
import string

# On macOS since Catalina, "/" is a read-only sealed system volume and user data
# lives on the Data volume. Both share one APFS container, so free space is the same,
# but the Data volume is the one that grows.
PRIMARY_CANDIDATES = ["/System/Volumes/Data", "/"]


def volume_stats(path: str) -> dict:
    if os.name == "nt":
        usage = shutil.disk_usage(path)
        return {"path": path, "total": usage.total, "used": usage.used,
                "available": usage.free, "freeIncludingReserved": usage.free,
                "usedPercent": round(usage.used / usage.total * 100, 2) if usage.total else 0.0}
    st = os.statvfs(path)
    frsize = st.f_frsize or st.f_bsize
    total = st.f_blocks * frsize
    available = st.f_bavail * frsize  # what a normal user can still write
    free_raw = st.f_bfree * frsize
    used = max(total - available, 0)
    return {
        "path": path,
        "total": total,
        "used": used,
        "available": available,
        "freeIncludingReserved": free_raw,
        "usedPercent": round(used / total * 100, 2) if total else 0.0,
    }


def primary_volume() -> dict:
    candidates = [os.path.expanduser("~")] if os.name == "nt" else (PRIMARY_CANDIDATES if sys.platform == "darwin" else ["/"])
    for candidate in candidates:
        if os.path.isdir(candidate):
            try:
                info = volume_stats(candidate)
                info["label"] = "Macintosh HD" if sys.platform == "darwin" else "This computer"
                return info
            except OSError:
                continue
    raise OSError("Could not read any system volume")


def _fs_key(path: str):
    """Identity of the filesystem behind ``path`` (two identical empty drives differ)."""
    try:
        if os.name == "nt":
            return os.path.normcase(os.path.splitdrive(os.path.realpath(path))[0])
        return os.statvfs(path).f_fsid or os.stat(path).st_dev
    except (OSError, AttributeError):
        return None


def other_volumes(volumes_dir: str = "/Volumes") -> list[dict]:
    """External / secondary volumes mounted under /Volumes, de-duplicated against
    the boot volume (macOS keeps a symlink to "/" in there)."""
    out: list[dict] = []
    if os.name == "nt":
        home_drive = os.path.normcase(os.path.splitdrive(os.path.expanduser("~"))[0])
        for letter in string.ascii_uppercase:
            path = letter + ":\\"
            if os.path.normcase(path[:2]) == home_drive or not os.path.isdir(path):
                continue
            try:
                info = volume_stats(path)
                info["label"] = path
                out.append(info)
            except OSError:
                continue
        return out
    seen = {k for k in (_fs_key(p) for p in PRIMARY_CANDIDATES) if k is not None}
    try:
        names = sorted(os.listdir(volumes_dir))
    except OSError:
        return out
    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(volumes_dir, name)
        try:
            if os.path.islink(path) or not os.path.ismount(path):
                continue
            info = volume_stats(path)
        except OSError as exc:
            out.append({"path": path, "label": name, "error": exc.strerror or str(exc)})
            continue
        key = _fs_key(path)
        if (key is not None and key in seen) or info["total"] == 0:
            continue
        if key is not None:
            seen.add(key)
        info["label"] = name
        out.append(info)
    return out
