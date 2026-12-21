"""HTTP server for Storage Tracker. Standard library only.

Normally it binds to this computer only (127.0.0.1). ``--hosted`` is the public online
demo: it listens on all interfaces but only ever looks inside a made-up demo folder
(see hosted.py), never at the server's own files.
"""

from __future__ import annotations

import argparse
import errno
import json
import mimetypes
import os
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import categories, disk, hosted, scanner, sections
from .state import StateStore

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.realpath(os.path.join(PROJECT_ROOT, "static"))
DEFAULT_DATA_DIR = os.path.join(PROJECT_ROOT, "data")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
MAX_BODY = 16 * 1024
DATA_VOLUME = "/System/Volumes/Data"
ROOT_NOTE = (
    "This is the Data volume (/System/Volumes/Data), where your files, apps and other users' "
    'folders live. If you asked for "/", this is what Storage Tracker scans instead, because on '
    "macOS \"/\" is the read-only system volume. Without Full Disk Access for your terminal app, protected areas such as "
    "other users' home folders, Mail, Messages, Safari and app containers can't be read: they "
    "are listed as unreadable and the total is a lower bound, usually below the disk's used figure. "
    "macOS system files on the sealed volume and local snapshots are not counted."
)
MAX_JOBS_KEPT = 3  # finished scans kept in memory; each holds a folder tree
MAX_RUNNING = 3
HOSTED_MAX_FOLDERS = 40  # tracked folders kept by the public demo
HOSTED_MAX_REMOVED_SECTIONS = 50
OUTSIDE_DEMO = ("This online demo can only look inside its own demo folder. "
                "Download Storage Tracker from GitHub to scan your own computer.")
TREEMAP_NESTED = 16  # grandchildren sent per folder for the two-level treemap

# Common places engineers lose space. Only offered if they exist on this Mac.
SUGGESTIONS = [
    ("", "Home folder"),
    ("Library/Developer", "Xcode, simulators, device support"),
    ("Library/Caches", "App and tool caches"),
    ("Library/Containers", "Sandboxed apps, incl. Docker's disk image"),
    ("Library/Application Support", "App data"),
    ("Downloads", "Downloads"),
    ("Documents", "Documents"),
    ("Desktop", "Desktop"),
    (".npm", "npm cache"),
    (".cargo", "Rust toolchains and crates"),
    (".gradle", "Gradle caches"),
    (".m2", "Maven repository"),
    (".docker", "Docker CLI data"),
    (".cache", "XDG caches (pip, huggingface, ...)"),
    (".rustup", "Rust toolchains"),
    (".pyenv", "Python versions"),
    (".nvm", "Node versions"),
]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def os_error_to_api(exc: OSError, path: str) -> ApiError:
    if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM):
        return ApiError(
            403,
            "permission_denied",
            ("macOS blocked access. Give your terminal app Full Disk Access in System Settings, then restart the server."
             if sys.platform == "darwin" else "Your operating system blocked access to this folder. Check its permissions."),
        )
    if isinstance(exc, FileNotFoundError):
        return ApiError(404, "not_found", "That folder does not exist.")
    if isinstance(exc, NotADirectoryError):
        return ApiError(400, "not_a_directory", "That path is a file, not a folder.")
    return ApiError(500, "os_error", exc.strerror or str(exc))


def normalize_path(raw, home: str, confine: str | None = None) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError(400, "bad_path", "Enter a folder path.")
    if "\x00" in raw or len(raw) > 4096:
        raise ApiError(400, "bad_path", "That path is not valid.")
    raw = raw.strip()
    if raw == "~" or raw.startswith(("~/", "~\\")):
        raw = os.path.join(home, raw[2:].replace("/", os.sep).replace("\\", os.sep)) if len(raw) > 1 else home
    if not os.path.isabs(raw):
        raise ApiError(400, "bad_path", "Use an absolute path, or one starting with ~/")
    path = os.path.realpath(raw)
    # On macOS "/" is the sealed system volume; user data sits on the Data volume,
    # joined to "/" by firmlinks. Scanning "/" itself would skip nearly everything,
    # so "/" means the Data volume here. The UI says so (see ROOT_NOTE).
    if confine is not None:
        if not hosted.inside(path, confine):
            raise ApiError(403, "outside_demo", OUTSIDE_DEMO)
    elif path == "/" and os.path.isdir(DATA_VOLUME):
        path = DATA_VOLUME
    try:
        st = os.stat(path)
    except OSError as exc:
        raise os_error_to_api(exc, path)
    if not os.path.isdir(path):
        raise ApiError(400, "not_a_directory", "That path is a file, not a folder.")
    del st
    return path


class Job:
    def __init__(self, path: str):
        self.id = uuid.uuid4().hex[:12]
        self.path = path
        self.status = "running"  # running | done | cancelled | error
        self.progress = scanner.Progress()
        self.cancel = threading.Event()
        self.result: scanner.ScanResult | None = None
        self.error: dict | None = None
        self.finished: float | None = None

    def summary(self) -> dict:
        p = self.progress
        out = {
            "id": self.id,
            "path": self.path,
            "status": self.status,
            "progress": {
                "files": p.files,
                "dirs": p.dirs,
                "bytes": p.bytes,
                "elapsed": round((self.finished or time.time()) - p.started, 2),
            },
        }
        if self.path == DATA_VOLUME:
            out["note"] = ROOT_NOTE
        if self.error:
            out["error"] = self.error
        r = self.result
        if r is not None:
            total_ext = sorted(r.extensions.items(), key=lambda kv: kv[1][0], reverse=True)
            out["result"] = {
                "size": r.root.size,
                "files": r.root.files,
                "dirs": r.root.dirs,
                "elapsed": round(r.elapsed, 2),
                "children": scanner.node_children(r.root, nested=TREEMAP_NESTED),
                "hidden": scanner.hidden_children(r.root),
                "skippedMountsCount": r.skipped_mounts_count,
                "topFiles": [{"size": s, "path": rel} for s, rel in r.top_files],
                "extensions": [{"ext": e, "size": v[0], "count": v[1]} for e, v in total_ext[:14]],
                "extensionsOther": sum(v[0] for _, v in total_ext[14:]),
                "kinds": kinds_payload(r),
                "rebuildable": [{"size": s, "path": rel, "kind": k} for s, rel, k in r.rebuildable],
                "rebuildableTotal": sum(s for s, _, _ in r.rebuildable),
                "denied": r.denied,
                "deniedCount": r.denied_count,
                "errors": r.errors,
                "skippedMounts": r.skipped_mounts,
                "symlinks": r.symlinks,
            }
        return out


def kinds_payload(r: scanner.ScanResult) -> list[dict]:
    """Kinds of file in a scan, largest first, each with where it mostly lives."""
    out = []
    for cid in categories.IDS:
        if cid not in r.kinds:
            continue
        size, files = r.kinds[cid]
        where = sorted(r.kind_where.get(cid, {}).items(), key=lambda kv: -kv[1])
        out.append({
            "id": cid,
            "label": categories.LABELS[cid],
            "description": categories.DESCRIPTIONS[cid],
            "size": size,
            "files": files,
            # "" means files sitting directly in the scanned folder
            "where": [{"name": name or None, "size": b} for name, b in where[:6]],
            "whereOther": sum(b for _, b in where[6:]),
            "top": [{"size": s, "path": p} for s, p in r.kind_top.get(cid, [])],
        })
    out.sort(key=lambda k: -k["size"])
    return out


class SectionJob:
    def __init__(self):
        self.id = uuid.uuid4().hex[:12]
        self.status = "running"
        self.progress = sections.SectionProgress()
        self.cancel = threading.Event()
        self.result: dict | None = None
        self.error: dict | None = None
        self.finished: float | None = None

    def summary(self) -> dict:
        out = {"id": self.id, "status": self.status,
               "progress": {"files": self.progress.files,
                            "elapsed": round((self.finished or time.time()) - self.progress.started, 2)}}
        if self.result is not None:
            out["result"] = self.result
        if self.error:
            out["error"] = self.error
        return out


class App:
    def __init__(self, data_dir: str, home: str, volumes_dir: str = "/Volumes", demo_disk: bool = False,
                 hosted_mode: bool = False):
        self.hosted = hosted_mode
        self.demo_disk = demo_disk or hosted_mode  # never report the server's real disk
        self.store = StateStore(data_dir)
        self.home = home
        self.volumes_dir = volumes_dir
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    @property
    def confine(self) -> str | None:
        """In hosted mode every path must sit inside the demo home."""
        return os.path.realpath(self.home) if self.hosted else None

    # ----- scans -------------------------------------------------------------
    def start_scan(self, path: str) -> Job:
        with self.lock:
            running = [j for j in self.jobs.values() if j.status == "running"]
            for job in running:
                if job.path == path:
                    return job
            if len(running) >= MAX_RUNNING:
                raise ApiError(429, "too_many_scans",
                               f"{MAX_RUNNING} scans are already running. Cancel one or wait for it to finish.")
            job = Job(path)
            self.jobs[job.id] = job
            finished = [j for j in self.jobs.values() if j.status != "running"]
            finished.sort(key=lambda j: j.finished or 0)
            for old in finished[: max(0, len(finished) - MAX_JOBS_KEPT)]:
                self.jobs.pop(old.id, None)
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    def _run(self, job: Job) -> None:
        try:
            result = scanner.scan(job.path, job.progress, job.cancel)
            tracked = {f["path"] for f in self.store.folders()}
            if job.path in tracked:
                self.store.record(job.path, result.root.size, result.root.files, result.denied_count)
            job.result = result
            job.status = "done"  # set last, so a poller that sees "done" also sees the history
        except scanner.Cancelled:
            job.status = "cancelled"
        except OSError as exc:
            err = os_error_to_api(exc, job.path)
            job.status = "error"
            job.error = {"code": err.code, "message": err.message}
        except Exception as exc:  # keep the server alive, report it
            job.status = "error"
            job.error = {"code": "internal", "message": f"Scan failed: {exc.__class__.__name__}"}
        finally:
            job.finished = time.time()

    def get_job(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if job is None:
            raise ApiError(404, "no_such_scan", "That scan is no longer in memory. Run it again.")
        return job

    # ----- sections -----------------------------------------------------------
    def roots(self) -> list[str]:
        """Places the picker may show and sections may include: Home and tracked folders."""
        return [os.path.realpath(self.home)] + [f["path"] for f in self.store.folders()]

    def section_view(self, s: dict) -> dict:
        home = os.path.realpath(self.home)  # picked paths are resolved, so compare with the resolved home
        items = [{**it, "label": sections.friendly(it["path"], home),
                  "name": os.path.basename(it["path"]) or it["path"]} for it in s["items"]]
        return {"id": s["id"], "name": s["name"], "items": items, "created": s.get("created"),
                "removed": s.get("removed"), "history": s.get("history", [])[-30:]}

    def start_measure(self) -> SectionJob:
        with self.lock:
            job = getattr(self, "section_job", None)
            if job is not None and job.status == "running":
                return job
            job = SectionJob()
            self.section_job = job
        threading.Thread(target=self._measure, args=(job,), daemon=True).start()
        return job

    def _measure(self, job: SectionJob) -> None:
        try:
            current, _ = self.store.sections()
            result = sections.measure(current, job.cancel, job.progress)
            self.store.record_sections({r["id"]: (r["size"], r["files"]) for r in result["sections"]})
            job.result = result
            job.status = "done"
        except scanner.Cancelled:
            job.status = "cancelled"
        except Exception as exc:
            job.status = "error"
            job.error = {"code": "internal", "message": f"Measuring failed: {exc.__class__.__name__}"}
        finally:
            job.finished = time.time()

    def suggestions(self) -> list[dict]:
        out = []
        for rel, why in SUGGESTIONS:
            path = os.path.join(self.home, rel) if rel else self.home
            if os.path.isdir(path):
                out.append({"path": path, "display": "~/" + rel if rel else "~", "why": why})
        return out


def make_handler(app: App, port_ref: list[int]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "StorageTracker"
        sys_version = ""

        def log_message(self, fmt, *args):  # quiet: no paths in terminal logs
            pass

        # ----- guards ---------------------------------------------------------
        def _host_name(self) -> str | None:
            host = (self.headers.get("Host") or "").strip()
            if host.startswith("["):
                end = host.find("]")
                return host[1:end].lower() if end > 0 else None
            return (host.rsplit(":", 1)[0] if ":" in host else host).lower() or None

        def _host_ok(self) -> bool:
            """Blocks DNS-rebinding: only accept requests addressed to loopback.
            The public demo has no private data to rebind to, so any Host is accepted."""
            if app.hosted:
                return self._host_name() is not None
            host = (self.headers.get("Host") or "").strip()
            if host.startswith("["):
                end = host.find("]")
                if end < 0 or (host[end + 1 :] and not host[end + 1 :].startswith(":")):
                    return False
                name = host[1:end]
            else:
                name = host.rsplit(":", 1)[0] if ":" in host else host
            return name in LOOPBACK

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if origin == "null" and self.command != "GET":
                return False  # sandboxed frames and file:// pages send "null"
            if origin and origin != "null":
                parsed = urlparse(origin)
                if app.hosted:
                    if parsed.hostname != self._host_name():
                        return False  # the page must come from this same site
                elif parsed.hostname not in LOOPBACK or parsed.port != port_ref[0]:
                    return False
            site = self.headers.get("Sec-Fetch-Site")
            if site and site not in ("same-origin", "none"):
                return False
            return True

        def _send_json(self, status: int, payload) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)

        def _security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            if app.hosted:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
                "style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )

        def _error(self, err: ApiError) -> None:
            self._send_json(err.status, {"error": {"code": err.code, "message": err.message}})

        def _body(self) -> dict:
            if self.headers.get("X-Storage-Tracker") != "1":
                raise ApiError(403, "forbidden", "Missing request header.")
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
            if ctype != "application/json":
                raise ApiError(415, "bad_content_type", "Expected JSON.")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "bad_request", "Bad Content-Length.")
            if length < 0:
                raise ApiError(400, "bad_request", "Bad Content-Length.")
            if length > MAX_BODY:
                raise ApiError(413, "too_large", "Request too large.")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw or b"{}")
            except ValueError:
                raise ApiError(400, "bad_json", "Request body is not valid JSON.")
            if not isinstance(data, dict):
                raise ApiError(400, "bad_json", "Expected a JSON object.")
            return data

        # ----- routing --------------------------------------------------------
        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_HEAD(self):
            self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)

        def _dispatch(self, method: str) -> None:
            if not self._host_ok():
                self.send_error(HTTPStatus.MISDIRECTED_REQUEST, "Host not allowed")
                return
            url = urlparse(self.path)
            try:
                if url.path.startswith("/api/"):
                    if not self._origin_ok():
                        raise ApiError(403, "forbidden", "Cross-origin request refused.")
                    self._api(method, url)
                elif method == "GET":
                    self._static(url.path)
                else:
                    raise ApiError(405, "method_not_allowed", "Method not allowed.")
            except ApiError as err:
                self._error(err)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                self._error(ApiError(500, "internal", f"Server error: {exc.__class__.__name__}"))

        def _api(self, method: str, url) -> None:
            parts = [p for p in url.path.split("/") if p][1:]  # drop "api"
            q = parse_qs(url.query)

            if parts == ["disk"] and method == "GET":
                if app.demo_disk:
                    self._send_json(200, demo_disk_payload())
                    return
                try:
                    primary = disk.primary_volume()
                except OSError as exc:
                    raise ApiError(500, "disk_unreadable", f"Could not read disk totals: {exc}")
                self._send_json(200, {
                    "primary": primary,
                    "others": disk.other_volumes(app.volumes_dir),
                    "at": time.time(),
                })
                return

            if parts == ["folders"] and method == "GET":
                folders = app.store.folders()
                for f in folders:
                    if f["path"] == DATA_VOLUME:
                        f["note"] = ROOT_NOTE
                self._send_json(200, {"folders": folders, "suggestions": app.suggestions(), "home": app.home,
                                      "dataVolume": DATA_VOLUME, "platform": sys.platform,
                                      "hosted": app.hosted})
                return

            if parts == ["folders"] and method == "POST":
                raw = self._body().get("path")
                path = normalize_path(raw, app.home, app.confine)
                if app.hosted and len(app.store.folders()) >= HOSTED_MAX_FOLDERS:
                    raise ApiError(400, "too_many_folders", "The demo is tracking as many folders as it can. Stop tracking one first.")
                added = app.store.add_folder(path)
                payload = {"path": path, "added": added}
                if path == DATA_VOLUME:
                    payload["note"] = ROOT_NOTE
                    if isinstance(raw, str) and raw.strip() == "/":
                        payload["mappedFrom"] = "/"
                self._send_json(201 if added else 200, payload)
                return

            if parts == ["folders", "remove"] and method == "POST":
                raw = self._body().get("path")
                if not isinstance(raw, str) or not raw.strip():
                    raise ApiError(400, "bad_path", "Missing path.")
                raw = raw.strip()
                if raw == "~" or raw.startswith(("~/", "~\\")):
                    raw = app.home + raw[1:]
                if app.hosted and os.path.realpath(raw) == app.confine:
                    raise ApiError(403, "demo_folder", "The demo folder stays tracked so every visitor has something to see.")
                # The folder may no longer exist, so normalise without requiring it.
                if not (app.store.remove_folder(raw) or app.store.remove_folder(os.path.realpath(raw))):
                    raise ApiError(404, "not_tracked", "That folder is not being tracked.")
                self._send_json(200, {"removed": raw})
                return

            if parts == ["scans"] and method == "POST":
                raw = self._body().get("path")
                path = normalize_path(raw, app.home, app.confine)
                job = app.start_scan(path)
                self._send_json(202, job.summary())
                return

            if len(parts) == 2 and parts[0] == "scans" and method == "GET":
                self._send_json(200, app.get_job(parts[1]).summary())
                return

            if len(parts) == 3 and parts[0] == "scans" and parts[2] == "cancel" and method == "POST":
                self._body()
                job = app.get_job(parts[1])
                job.cancel.set()
                self._send_json(200, {"id": job.id, "status": "cancelling" if job.status == "running" else job.status})
                return

            if len(parts) == 3 and parts[0] == "scans" and parts[2] == "children" and method == "GET":
                job = app.get_job(parts[1])
                if job.result is None:
                    raise ApiError(409, "not_ready", "Scan has not finished.")
                rel = (q.get("rel") or [""])[0]
                node = scanner.find_node(job.result.root, rel)
                if node is None:
                    raise ApiError(404, "no_such_folder", "That folder is not in this scan.")
                self._send_json(200, {
                    "rel": rel,
                    "size": node.size,
                    "files": node.files,
                    "dirs": node.dirs,
                    "denied": node.denied,
                    "children": scanner.node_children(node, nested=TREEMAP_NESTED),
                    "hidden": scanner.hidden_children(node),
                    "rebuildable": node.kind,
                    "inRebuildable": node.inside or bool(node.kind),
                })
                return

            if parts[:1] in (["categories"], ["places"], ["browse"], ["sections"]):
                self._sections_api(method, parts, q)
                return

            raise ApiError(404, "not_found", "No such endpoint.")

        def _sections_api(self, method: str, parts: list[str], q: dict) -> None:
            try:
                if parts == ["categories"] and method == "GET":
                    self._send_json(200, {"categories": categories.public_list()})
                    return
                if parts == ["places"] and method == "GET":
                    tracked = [f["path"] for f in app.store.folders()]
                    self._send_json(200, {"places": sections.places(os.path.realpath(app.home), tracked)})
                    return
                if parts == ["browse"] and method == "GET":
                    path = (q.get("path") or [""])[0]
                    if not path or "\x00" in path or not os.path.isabs(path):
                        raise ApiError(400, "bad_path", "Pick a place to browse.")
                    self._send_json(200, sections.browse(path, app.roots(), os.path.realpath(app.home)))
                    return
                if parts == ["sections"] and method == "GET":
                    current, removed = app.store.sections()
                    job = getattr(app, "section_job", None)
                    self._send_json(200, {
                        "sections": [app.section_view(s) for s in current],
                        "removed": [app.section_view(s) for s in removed[::-1]],
                        "measure": job.summary() if job else None,
                    })
                    return
                if parts == ["sections"] and method == "POST":
                    body = self._body()
                    clean = sections.clean_definition(body, app.roots(), os.path.realpath(app.home))
                    sid = body.get("id")
                    if sid is not None and not isinstance(sid, str):
                        raise ApiError(400, "bad_section", "Bad section id.")
                    if not sid:
                        current, removed = app.store.sections()
                        if app.hosted and len(removed) >= HOSTED_MAX_REMOVED_SECTIONS:
                            raise ApiError(400, "too_many_sections", "The demo has too many removed sections. Restore one instead.")
                        if len(current) >= sections.MAX_SECTIONS:
                            raise ApiError(400, "too_many_sections", f"You can have up to {sections.MAX_SECTIONS} sections.")
                        clean["new_id"] = sections.new_id()
                    else:
                        clean["id"] = sid
                    try:
                        saved = app.store.save_section(clean)
                    except KeyError:
                        raise ApiError(404, "no_such_section", "That section doesn't exist any more.")
                    self._send_json(200 if sid else 201, app.section_view(saved))
                    return
                if parts in (["sections", "remove"], ["sections", "restore"]) and method == "POST":
                    sid = self._body().get("id")
                    fn = app.store.remove_section if parts[1] == "remove" else app.store.restore_section
                    if not isinstance(sid, str) or not fn(sid):
                        raise ApiError(404, "no_such_section", "That section doesn't exist.")
                    self._send_json(200, {"id": sid, parts[1] + "d": True})
                    return
                if parts == ["sections", "measure"] and method == "POST":
                    self._body()
                    current, _ = app.store.sections()
                    if not current:
                        raise ApiError(400, "no_sections", "Make a section first.")
                    self._send_json(202, app.start_measure().summary())
                    return
                if parts == ["sections", "measure"] and method == "GET":
                    job = getattr(app, "section_job", None)
                    if job is None:
                        raise ApiError(404, "not_measured", "Sections haven't been measured yet.")
                    self._send_json(200, job.summary())
                    return
            except sections.SectionError as err:
                raise ApiError(err.status, err.code, err.message)
            raise ApiError(404, "not_found", "No such endpoint.")

        def _static(self, path: str) -> None:
            if path in ("", "/"):
                path = "/index.html"
            rel = os.path.normpath(path.lstrip("/"))
            full = os.path.realpath(os.path.join(STATIC_DIR, rel))
            dotfile = any(part.startswith(".") for part in rel.split(os.sep))
            if dotfile or not full.startswith(STATIC_DIR + os.sep) or not os.path.isfile(full):
                full = os.path.join(STATIC_DIR, "404.html")
                status = 404
            else:
                status = 200
            with open(full, "rb") as fh:
                body = fh.read()
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)

    return Handler


def demo_disk_payload() -> dict:
    """Made-up disk figures for screenshots and design review (--demo-disk)."""
    def vol(label, path, total, avail):
        used = total - avail
        return {"path": path, "label": label, "total": total, "used": used, "available": avail,
                "freeIncludingReserved": avail, "usedPercent": round(used / total * 100, 2)}
    return {
        "primary": vol("Demo disk", "/", 1_000_000_000_000, 137_400_000_000),
        "others": [vol("Scratch (demo)", "/Volumes/Scratch", 2_000_000_000_000, 1_360_000_000_000)],
        "at": time.time(),
        "demo": True,
    }


def create_server(port: int = 8765, data_dir: str = DEFAULT_DATA_DIR, home: str | None = None,
                  volumes_dir: str = "/Volumes", host: str = "127.0.0.1",
                  demo_disk: bool = False, hosted_mode: bool = False) -> ThreadingHTTPServer:
    # Only the public demo, which is confined to its made-up folder, may listen beyond loopback.
    if host not in ("127.0.0.1", "::1", "localhost") and not (hosted_mode and host in ("0.0.0.0", "::")):
        raise ValueError("Storage Tracker only binds to loopback.")
    if hosted_mode and not home:
        raise ValueError("Hosted mode needs its demo home folder.")
    app = App(data_dir, home or os.path.expanduser("~"), volumes_dir, demo_disk, hosted_mode)
    port_ref = [port]
    server = ThreadingHTTPServer((host, port), make_handler(app, port_ref))
    port_ref[0] = server.server_address[1]
    server.daemon_threads = True
    server.app = app  # type: ignore[attr-defined]
    return server


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="storagetracker", description="Local Mac storage tracker (localhost only).")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="Where tracked folders and history are kept")
    parser.add_argument("--home", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--volumes-dir", default="/Volumes", help=argparse.SUPPRESS)
    parser.add_argument("--open", action="store_true", help="Open the page in your default browser")
    parser.add_argument("--demo-disk", action="store_true", help="Show made-up disk totals (for screenshots)")
    parser.add_argument("--hosted", action="store_true",
                        help="Public online demo: listen on all interfaces (port from $PORT) and scan only "
                             "a made-up demo folder, never this computer's files")
    args = parser.parse_args(argv)

    if args.hosted:
        base = tempfile.mkdtemp(prefix="storagetracker-demo-")
        home = hosted.build_demo_home(base)
        port = int(os.environ.get("PORT") or args.port)
        server = create_server(port, os.path.join(base, "data"), home, os.path.join(base, "volumes"),
                               host="0.0.0.0", hosted_mode=True)
        server.app.store.add_folder(home)  # visitors start on the demo folder        print(f"Storage Tracker online demo listening on port {server.server_address[1]} (demo files only)", flush=True)
        try:
            server.serve_forever()
        finally:
            server.server_close()
        return

    try:
        server = create_server(args.port, args.data_dir, args.home, args.volumes_dir, demo_disk=args.demo_disk)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise SystemExit(f"Port {args.port} is busy. Try: python3 -m storagetracker --port {args.port + 1}")
        raise
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Storage Tracker running at {url}  (localhost only, Ctrl+C to stop)")
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
