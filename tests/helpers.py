"""Shared helpers. Everything here works only on synthetic trees in temp dirs."""

import os
import stat
import tempfile


def write(path, size=0, data=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data if data is not None else b"x" * size)
    return path


def alloc(path):
    """Bytes the scanner should count for one entry (allocated blocks, or the size on
    systems such as Windows that don't report blocks)."""
    from storagetracker.scanner import allocated
    return allocated(os.lstat(path))


def tree_alloc(root):
    """Expected scanner total: every entry below root (files, symlinks), not dirs."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            total += alloc(os.path.join(dirpath, name))
        for name in dirnames:
            p = os.path.join(dirpath, name)
            if os.path.islink(p):
                total += alloc(p)
    return total


class TempTree:
    """TemporaryDirectory under the system temp dir that restores permissions
    and can remove trees deeper than PATH_MAX."""

    def __init__(self):
        self._td = tempfile.TemporaryDirectory(prefix="st-test-")
        self.path = os.path.realpath(self._td.name)
        self._locked = []

    def lock(self, path):
        os.chmod(path, 0)
        self._locked.append(path)

    def cleanup(self):
        for p in reversed(self._locked):
            try:
                os.chmod(p, stat.S_IRWXU)
            except OSError:
                pass
        self._td.cleanup()


def make_deep(root, depth, name="d", leaf_bytes=5000):
    """Create root/d/d/.../d (depth levels) using dir_fd so it can exceed PATH_MAX."""
    fd = os.open(root, os.O_RDONLY)
    try:
        for _ in range(depth):
            os.mkdir(name, dir_fd=fd)
            nfd = os.open(name, os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = nfd
        ffd = os.open("leaf.bin", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd)
        os.write(ffd, b"x" * leaf_bytes)
        os.close(ffd)
    finally:
        os.close(fd)
