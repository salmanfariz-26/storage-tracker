# Storage Tracker

![Storage Tracker showing a folder as a disk platter, with demo data](docs/platter.png)

A local storage dashboard for macOS, Windows and Linux. It groups files by kind so you can see what is using space on your computer.

- Real **total / used / available** for the system volume, plus any other mounted volumes.
- **Tracked folders** you choose, each with a size history and change since the last scan.
- A **folder map** for each scan, drawn as a disk platter: the open folder sits in the
  middle, the folders inside it are slices of the inner ring, and their folders are on the
  outer ring. The wider the slice, the more space it uses. Click a slice (or press Enter on
  it) to open that folder. Ochre hatched slices are marked **rebuildable**: folders
  whose *name* matches ones developer tools usually generate (`node_modules`,
  `DerivedData`, `target`, `.venv`, `.gradle`, caches). This is a name-based heuristic,
  not a guarantee and not a recommendation to remove anything. A project, an offline
  build or a pinned toolchain may still need them, and the app never deletes them. Tabs
  below list contents, rebuildable folders, largest files, file types and the size history.
- **By kind of file**: a scanned folder split into plain groups (Photos & images, Movies &
  video, Music & audio, Documents, Archives & installers, Virtual machines & disk images,
  Python code, Java code, Other code & project files, Developer packages & build output,
  Apps, App data & caches, Other), with where each kind mostly
  lives and its largest files. This is an **estimate from file names**: the extension, or
  the app folder a file sits in (a Photos library counts as photos, `node_modules` as
  developer packages). Files with no telling ending that sit inside a `Library` or
  `AppData` folder count as app data. Files are never opened, so a photo's subject can't
  be known.
- **Your sections**: your own groups, such as "Function photos". Pick folders and individual
  files by clicking through Home, Pictures, Movies and so on. No paths to type. A folder can be
  limited to one kind ("only photos") or to its own level. A section is a saved list only:
  nothing is moved, copied, renamed or deleted. Measuring shows its size, kinds, items that
  are no longer there, unreadable items, and files shared with other sections.
- Honest about gaps: folders your operating system blocks, other volumes skipped, items that vanished mid-scan.

Python 3 standard library and plain HTML/CSS/JS. No dependencies, no build step, no
network access beyond `127.0.0.1`.

## Connect it to your computer

Storage Tracker runs on the computer whose storage you want to inspect. It reads local file metadata directly; no cloud account or storage connection is needed. Install Python 3.10 or newer, download or copy this project to that computer, then start it from the project folder:

- **macOS / Linux:** run `python3 -m storagetracker --open` in Terminal.
- **Windows:** run `py -3 -m storagetracker --open` in PowerShell or Command Prompt (or `python -m storagetracker --open` if that is how Python is installed).

Alternatively, use `start.command` on macOS, `start.sh` on Linux, or `start.bat` on Windows. Open `http://127.0.0.1:8765/` if the browser does not open automatically. Select **Home folder** to scan your personal files across Downloads, Documents and other subfolders. The scan groups similar files together without moving them. To scan another drive or folder, enter its full path and choose **Track**. Rescan after files change. Keep the terminal open while using the app; press Ctrl+C to stop it.

Each scan stays within one filesystem, so scan other drives or mounted volumes separately. The operating system may deny access to protected items; the app reports those gaps. On Windows, file sizes are logical sizes when allocated block information is unavailable, so sparse or compressed files may differ from disk usage. These desktop operating systems are the intended targets; this project is not packaged for mobile devices or every possible operating system.

## Start it

```sh
cd ~/Documents/Skydive/StorageTracker
python3 -m storagetracker            # then open http://127.0.0.1:8765/
python3 -m storagetracker --open     # same, and opens your browser
python3 -m storagetracker --port 9000
```

Stop with `Ctrl+C`. If the port is busy, the server says so and suggests another.

`--demo-disk` shows made-up disk totals for screenshots. Omit it to use your computer's real disk totals.

Then add a folder (e.g. `~/Library/Developer` or `~/code`) or pick one of the suggestions.
Adding a folder starts a scan; **Rescan** later to record a new point in its history.
Press `/` to jump to the path field and `Esc` to go up a level when drilling in.

## Privacy and safety

- **Localhost only.** The server binds to `127.0.0.1` and refuses to bind anywhere else.
  Requests with a non-loopback `Host` header are rejected (blocks DNS rebinding), and API
  calls from other origins are refused. A strict Content-Security-Policy stops the page
  loading anything external.
- **Metadata only.** Scans use `os.scandir` / `lstat`: names, sizes and allocated blocks.
  File contents are never opened. Symlinks are not followed; other volumes are not entered.
- **Scans run only when you click.** Nothing scans in the background.
- **Read-only.** The app never deletes, moves or edits your files and never changes
  system settings. "Stop tracking" only removes a folder from the app's list; its scan
  history is kept and comes back if you track it again.
- **Sections are virtual.** Removing a section moves it to a "Removed" list you can bring it
  back from. Your files are never touched either way.
- **The picker** lists only your Home folder and folders you track, by name, size and kind.
- **What's stored:** `data/state.json` (tracked paths, size history, section definitions:
  names and the picked paths). Detailed breakdowns
  stay in memory and vanish when the server stops. Delete `data/` to reset.

## Permissions (Full Disk Access)

macOS protects some locations (Mail, Messages, Safari, other apps' containers). Those
show up as "couldn't be read" and the folder total becomes a lower bound. To include them,
grant **Full Disk Access** to the terminal app you start the server from (System Settings
› Privacy & Security › Full Disk Access), then restart the server. The app never asks for
or changes this itself. It works without it, just with less complete numbers.

## Scanning "/"

On macOS, `/` is the sealed, read-only system volume and your data lives on the Data
volume. A scan of `/` therefore scans `/System/Volumes/Data`, and the page says so above
the map (also when you enter that path directly). Without Full Disk Access, other users'
folders, Mail, Messages, Safari and app containers are skipped and listed as unreadable,
so the total is a lower bound. System files on the sealed volume and local snapshots are
not counted.

## How sizes are measured

- **Allocated bytes** (`st_blocks × 512`) where the OS provides them; otherwise logical file size. On platforms without allocated block information, sparse and compressed files can be overestimated.
- Decimal units (1 GB = 1,000,000,000 bytes), matching Finder.
- Disk "used" on macOS = total − available from `statvfs` on `/System/Volumes/Data`. On APFS the
  volumes in a container share free space, so "used" includes the system volume and
  snapshots, and **purgeable** space is not reported separately. Finder's figure may differ.
- **One file is one file.** A file means one file on disk (device + inode). Its bytes and its
  file count are counted once, everywhere:
  - Scans: a hard link's extra names add no bytes and no file.
  - Kinds: each file is in exactly one kind, so the kinds add up to the folder's total
    size and file count.
  - Sections: a section counts its unique files. A file you picked twice (a file and its
    folder) and a file under two names (a hard link) are counted once, and the page
    explains each case separately.
  - The "all sections" total counts each file once even when sections share files; the
    page shows which sections share how much.
  - Each picked item's row counts what that item reaches, so rows can add up to more than
    the section.
- APFS clones are separate files that share blocks, so they may still be counted more than once.

## Online demo

The online demo runs the real app on a free [Render](https://render.com) web service, set up
by `render.yaml`. It starts with `python -m storagetracker --hosted`, which:

- creates a folder of made-up demo files (photos, videos, Python and Java projects, app data)
  and only ever scans, browses or measures inside it, never the server's own files;
- shows made-up disk figures instead of the server's real ones;
- accepts requests only from its own page, caps how many folders and sections visitors can add,
  and keeps the demo folder tracked so every visitor has something to look at;
- says at the top of the page that it is a demo, with a link back here.

It can't show a visitor's own computer: for that, download it and run it locally. On the free
plan the service sleeps after about 15 minutes without visitors, so the first visit after that
takes 30 to 60 seconds. Everything a visitor adds is reset whenever the service restarts.

Upkeep is automatic: Render redeploys on every push to `main`, and the GitHub Actions workflow
in `.github/workflows/tests.yml` runs every test on macOS, Linux and Windows with three Python
versions, and checks that the online demo starts, on every push and on the 1st of each month.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

138 tests. They build synthetic directory trees in temporary folders and start the server
on a random loopback port, with a temporary home and volumes folder. Disk totals are
mocked, `/` mapping is tested against a fake Data volume, and no real user folder or
volume is read. Kind and section tests check that totals add up, overlaps and shared
files are counted once, hard links are handled, and measuring leaves the tree unchanged.

## Layout

```
storagetracker/
  scanner.py   metadata-only tree walk (iterative, cancellable, no symlinks, one device)
  disk.py      volume totals via statvfs
  categories.py  file kinds from extensions and app/tool folder names
  sections.py    section definitions, the folder picker, section measuring
  state.py     tracked folders, sections + history, atomic JSON writes
  server.py    stdlib HTTP server, API, static files, request guards
static/        index.html, app.js, sections.js, app.css, favicon.svg, privacy.html, terms.html, 404.html
tests/         unittest suite using synthetic data
data/          created at runtime (git-ignored)
```

## API (local)

| Method | Path | Purpose |
|---|---|---|
| GET  | `/api/disk` | Volume totals |
| GET  | `/api/folders` | Tracked folders, history, suggestions |
| POST | `/api/folders` | `{path}` start tracking |
| POST | `/api/folders/remove` | `{path}` stop tracking (files untouched) |
| POST | `/api/scans` | `{path}` start a scan, returns job |
| GET  | `/api/scans/<id>` | Progress / result |
| GET  | `/api/scans/<id>/children?rel=a/b` | Drill into a subfolder of a finished scan |
| POST | `/api/scans/<id>/cancel` | Cancel |
| GET  | `/api/categories` | Kinds of file and how each is recognised |
| GET  | `/api/places` | Starting places for the picker |
| GET  | `/api/browse?path=` | One folder's contents for the picker (Home and tracked folders only) |
| GET/POST | `/api/sections` | List sections; create (`{name, items}`) or update (`{id, name, items}`) |
| POST | `/api/sections/remove`, `/api/sections/restore` | `{id}` move to / back from "Removed" |
| GET/POST | `/api/sections/measure` | Start measuring all sections / progress and result |

POSTs need `Content-Type: application/json` and `X-Storage-Tracker: 1`.

## Limitations

- Breakdowns are not persisted. After a restart you see the last total and history, and
  you rescan for details.
- A full scan of a large home folder can take minutes and hold per-folder data in memory
  (directories only, not individual files). At most 3 scans run at once, and the last 3
  finished scans are kept.
- Paths longer than macOS's 1024-character limit can't be opened and are counted as
  skipped items.
- The map draws two levels at a time and leaves out folders beyond the largest 200 at one
  level (the page says how many).
- No scheduled scans. Run them when you want a data point.
- Kinds are estimates from names. A `.jpg` renamed to `.txt` counts as a document, and
  a photo's subject (a wedding, a birthday) can't be recognised. Use a section for that.
- Sections remember picked files by location. A moved or renamed file drops out and the
  section reports it as "no longer there". A picked folder includes anything added later.
- At most 2,000 picks per section and 100 sections. The picker lists up to 1,000 entries per
  folder (the rest can be included by picking the folder or an "All … here" option).
- Symlinks ("shortcuts") are shown in the picker but not followed or counted.
- Section measuring walks the picked folders again each time; it doesn't reuse a scan.
