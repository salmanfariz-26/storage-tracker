"""Tiny JSON store for the folders you track and their size history.

Lives in the project's data/ directory by default. Nothing leaves this machine.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time

HISTORY_LIMIT = 120


class StateStore:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, "state.json")
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("state is not an object")
            if not isinstance(data.get("folders", []), list) or not isinstance(data.get("history", {}), dict):
                raise ValueError("state has the wrong shape")
            if not all(isinstance(f, dict) and isinstance(f.get("path"), str) for f in data.get("folders", [])):
                raise ValueError("state has a malformed folder entry")
            if not all(isinstance(h, list) for h in data.get("history", {}).values()):
                raise ValueError("state has malformed history")
            for key in ("sections", "removedSections"):
                secs = data.get(key, [])
                if not isinstance(secs, list) or not all(
                        isinstance(s, dict) and isinstance(s.get("id"), str) and isinstance(s.get("items"), list)
                        for s in secs):
                    raise ValueError("state has malformed sections")
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError):
            # Corrupt file: keep it aside instead of silently discarding the history.
            try:
                stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.monotonic_ns()}"
                os.replace(self.path, f"{self.path}.corrupt-{stamp}")
            except OSError:
                pass
            data = {}
        data.setdefault("folders", [])
        data.setdefault("history", {})
        data.setdefault("sections", [])
        data.setdefault("removedSections", [])
        return data

    def _save(self) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.data_dir, prefix=".state-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._state, fh, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)  # our own temp file, never user data
            except OSError:
                pass
            raise

    def folders(self) -> list[dict]:
        with self._lock:
            out = []
            for f in self._state["folders"]:
                hist = self._state["history"].get(f["path"], [])
                out.append({**f, "history": hist[-30:]})
            return out

    def add_folder(self, path: str) -> bool:
        with self._lock:
            if any(f["path"] == path for f in self._state["folders"]):
                return False
            self._state["folders"].append({"path": path, "added": time.time()})
            self._save()
            return True

    def remove_folder(self, path: str) -> bool:
        """Stops tracking a folder. Only touches this app's own state file."""
        with self._lock:
            before = len(self._state["folders"])
            self._state["folders"] = [f for f in self._state["folders"] if f["path"] != path]
            if len(self._state["folders"]) == before:
                return False
            self._save()
            return True

    # ----- your own sections (virtual groupings; files are never touched) -----
    def sections(self) -> tuple[list[dict], list[dict]]:
        with self._lock:
            return (json.loads(json.dumps(self._state["sections"])),
                    json.loads(json.dumps(self._state["removedSections"])))

    def save_section(self, section: dict) -> dict:
        """Create (no id) or update (existing id) a section definition."""
        with self._lock:
            secs = self._state["sections"]
            if section.get("id"):
                for s in secs:
                    if s["id"] == section["id"]:
                        s["name"], s["items"], s["updated"] = section["name"], section["items"], time.time()
                        self._save()
                        return s
                raise KeyError(section["id"])
            s = {"id": section["new_id"], "name": section["name"], "items": section["items"],
                 "created": time.time(), "history": []}
            secs.append(s)
            self._save()
            return s

    def remove_section(self, sid: str) -> bool:
        """Moves the definition to 'removed', where it can be restored. Files are untouched."""
        with self._lock:
            for i, s in enumerate(self._state["sections"]):
                if s["id"] == sid:
                    s["removed"] = time.time()
                    self._state["removedSections"].append(self._state["sections"].pop(i))
                    del self._state["removedSections"][:-50]
                    self._save()
                    return True
            return False

    def restore_section(self, sid: str) -> bool:
        with self._lock:
            for i, s in enumerate(self._state["removedSections"]):
                if s["id"] == sid:
                    s.pop("removed", None)
                    self._state["sections"].append(self._state["removedSections"].pop(i))
                    self._save()
                    return True
            return False

    def record_sections(self, sizes: dict[str, tuple[int, int]]) -> None:
        with self._lock:
            now = time.time()
            for s in self._state["sections"]:
                if s["id"] in sizes:
                    size, files = sizes[s["id"]]
                    s.setdefault("history", []).append({"t": now, "size": size, "files": files})
                    del s["history"][:-HISTORY_LIMIT]
            self._save()

    def record(self, path: str, size: int, files: int, denied: int) -> None:
        with self._lock:
            hist = self._state["history"].setdefault(path, [])
            hist.append({"t": time.time(), "size": size, "files": files, "denied": denied})
            del hist[:-HISTORY_LIMIT]
            self._save()
