"""Maps from the Reach App that wait for their lighting to be baked on this PC.

The app's PC may have no graphics card with ray tracing, which the bake in the CS2 Workshop Tools needs. The app then
sends the map file here, with the textures and models the map uses that Reach brought into the user's addon. It waits
here until the user starts the bake with "Bake map lighting" in the Start menu (bake.ps1); the app fetches the result.

Nothing in here starts a program, and nothing here can: a request only stores files, reads a finished map, or removes a
job. What is sent is named by its SHA-256 until the job is made. Then the only names from a request that become part of a
path are the map's (small letters, digits, _) and those that fit NAME: three kinds of compiled game data, in the two
folders Reach uses for what it brings along. Admin accounts only.

  <data>\\downloads\\map-bakes\\files\\<sha256>    what was sent. Kept for a while, so that a broken transfer goes on where it
                                              stopped and an unchanged file isn't sent again for the next bake
  <data>\\downloads\\map-bakes\\<id>\\           job.json (written last: only then it is a job), <map>.vmap, addon-files\\...,
                                              cancel (the user cancelled it while it was being baked);
                                              by bake.ps1: state.json, <map>-lighting.log and <map>.vpk
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import threading
import time

import paths

ROOT = os.path.join(paths.ROOT, "downloads", "map-bakes")   # not in reach-data: the nightly backup leaves it out
HELD = os.path.join(ROOT, "bake.lock")                      # held open by bake.ps1 for as long as it runs
STORE = os.path.join(ROOT, "files")
NAME = re.compile(r"(?:materials|models)/reach_assets(?:/[a-z0-9_-]{1,64}){0,6}/[a-z0-9_-][a-z0-9_.-]{0,120}\.(?:vmat|vtex|vmdl)_c")
DEVICE = re.compile(r"con|prn|aux|nul|com\d|lpt\d")          # no file can have these names in Windows, whatever follows the dot
MAX_MAP = 64_000_000
MAX_FILE = 200_000_000
MAX_FILES = 500
MAX_ALL = 1_000_000_000      # one map with everything it needs
MAX_STORE = 5_000_000_000
SPARE = 1_000_000_000        # disk space left alone
MAX_WAITING = 10
KEEP_DAYS = 14
LOCK = threading.Lock()


def running():
    """True while bake.ps1 runs: Windows releases the file when that program ends, however it ends."""
    try:
        with open(HELD, "rb"):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _read(folder, name):
    try:
        with open(os.path.join(folder, name), encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _jobs():
    """(folder, job) of every job, the oldest first."""
    try:
        names = [n for n in os.listdir(ROOT) if re.fullmatch(r"[0-9a-f]{16}", n)]
    except OSError:
        return []
    found = [(os.path.join(ROOT, n), _read(os.path.join(ROOT, n), "job.json")) for n in names]
    return sorted(((f, j) for f, j in found if j.get("user")), key=lambda x: x[1].get("at", 0))


def _cancelled(folder):
    return os.path.exists(os.path.join(folder, "cancel"))


def _last_line(folder, name):
    """The last thing the compiler said: the only sign of progress it gives."""
    try:
        with open(os.path.join(folder, name + "-lighting.log"), "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4000))
            lines = [x.strip() for x in f.read().decode("utf-8", "replace").splitlines() if x.strip()]
        return lines[-1][:200] if lines else ""
    except OSError:
        return ""


def view(folder, job):
    """What the app is told about a job."""
    s = _read(folder, "state.json")
    out = {"id": os.path.basename(folder), "map": job["map"], "state": s.get("state") or "waiting", "text": str(s.get("text") or "")}
    if out["state"] == "baking":
        if running():
            out["minutes"] = max(0, int((time.time() - os.path.getmtime(os.path.join(folder, "state.json"))) / 60))
            out["line"] = _last_line(folder, job["map"])
        else:
            out.update(state="waiting", text="The bake was broken off before it was done. Start it again on the PC with the Reach Server.")
    if out["state"] == "done":
        out.update({k: s.get(k) for k in ("size", "sha256", "build")})
    return out


def _stored(sha):
    return os.path.join(STORE, sha)


def _room(need):
    """Makes room among the kept files, the longest unused first; raises ValueError when the disk is full."""
    os.makedirs(STORE, exist_ok=True)
    have = sorted((os.path.getmtime(p), os.path.getsize(p), p) for p in (_stored(n) for n in os.listdir(STORE)) if not p.endswith(".part"))
    over = sum(s for _, s, _ in have) + need - MAX_STORE
    for _, size, p in have:
        if over <= 0:
            break
        os.remove(p)
        over -= size
    if shutil.disk_usage(STORE).free < need + SPARE:
        raise ValueError("The PC with the Reach Server doesn't have enough free disk space for this.")


def receive(h, sha):
    """One file, written straight to disk. It is kept only when it is whole: its SHA-256 is its name."""
    n = h.headers.get("Content-Length") or ""
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("That isn't a file's SHA-256.")
    if not n.isdigit() or int(n) > MAX_FILE:
        raise ValueError(f"The file is too big (limit {MAX_FILE // 1_000_000} MB).")
    with LOCK:
        _room(int(n))
    part, left, got = _stored(secrets.token_hex(8) + ".part"), int(n), hashlib.sha256()
    h._unread, h.close_connection = False, True           # from here on the body is read here; a broken one ends the connection
    try:
        h.connection.settimeout(60)
        with open(part, "wb") as f:
            while left:
                b = h.rfile.read(min(1 << 20, left))
                if not b:
                    raise ValueError("The transfer broke off.")
                f.write(b)
                got.update(b)
                left -= len(b)
        h.close_connection = False
        if got.hexdigest() != sha:
            raise ValueError("The file didn't arrive whole.")
        os.replace(part, _stored(sha))
    except TimeoutError:
        raise ValueError("The transfer broke off.") from None
    finally:
        h.connection.settimeout(None)
        if os.path.exists(part):
            os.remove(part)


def _asked(job):
    """Checks what a request says about a map: (map name, its game version, [(name or None for the map, size, sha256)])."""
    name, files = job.get("map"), job.get("files")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_]{1,40}", name) or DEVICE.fullmatch(name):
        raise ValueError("The map name may hold only small letters, numbers and _.")
    if not isinstance(files, list) or len(files) > MAX_FILES or not all(isinstance(f, dict) for f in files):
        raise ValueError(f"The map uses too many files (limit {MAX_FILES}).")
    out = [(None, job.get("size"), job.get("sha256"))] + [(f.get("name"), f.get("size"), f.get("sha256")) for f in files]
    for n, size, sha in out:
        if type(size) is not int or not 0 < size <= (MAX_FILE if n else MAX_MAP) or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("The map file or one of its files is too big.")
    for n, _, _ in out[1:]:
        if not isinstance(n, str) or len(n) > 160 or not NAME.fullmatch(n) or any(DEVICE.fullmatch(p.split(".")[0]) for p in n.split("/")):
            raise ValueError(f"Reach doesn't take a file with this name: {str(n)[:100]}")
    if len({n for n, _, _ in out}) != len(out) or sum(s for _, s, _ in out) > MAX_ALL:
        raise ValueError(f"The map with its textures and models is too big (limit {MAX_ALL // 1_000_000} MB).")
    build = job.get("build")
    return name, build if isinstance(build, str) and re.fullmatch(r"[0-9.]{1,20}", build) else "", out


def add(user, job):
    """Makes the job when every file is here, else says which are missing. Raises ValueError with a text for the user."""
    name, build, files = _asked(job)
    with LOCK:
        if len([f for f, _ in _jobs() if not _cancelled(f)]) >= MAX_WAITING:
            raise ValueError(f"{MAX_WAITING} maps are here already. Bake or cancel one first.")
        missing = sorted({sha for _, _, sha in files if not os.path.isfile(_stored(sha))})
        if missing:
            return {"missing": missing}
        for n, size, sha in files:
            with open(_stored(sha), "rb") as f:
                head = f.read(17)
            if os.path.getsize(_stored(sha)) != size or (struct.unpack_from("<H", head.ljust(17), 4)[0] != 12 if n else head != b"<!-- dmx encoding"):
                raise ValueError(f"{n or 'The map file'} isn't what its name says.")
        if shutil.disk_usage(ROOT).free < sum(s for _, s, _ in files) + SPARE:
            raise ValueError("The PC with the Reach Server doesn't have enough free disk space for this.")
        folder = os.path.join(ROOT, secrets.token_hex(8))
        try:
            os.mkdir(folder)
            for n, _, sha in files:
                to = os.path.join(folder, "addon-files", *n.split("/")) if n else os.path.join(folder, name + ".vmap")
                os.makedirs(os.path.dirname(to), exist_ok=True)
                shutil.copyfile(_stored(sha), to)
                os.utime(_stored(sha))                     # used today
            with open(os.path.join(folder, "job.new"), "w", encoding="utf-8") as f:
                json.dump({"user": user, "map": name, "at": time.time(), "build": build}, f)
            os.rename(os.path.join(folder, "job.new"), os.path.join(folder, "job.json"))
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise
    return {"id": os.path.basename(folder)}


def remove(folder):
    """A job that is being baked now is only marked: bake.ps1 removes it when the compiler is done with it."""
    if running() and _read(folder, "state.json").get("state") == "baking":
        with open(os.path.join(folder, "cancel"), "w", encoding="utf-8"):
            pass
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return True


def clean():
    """Once a day: what is older than KEEP_DAYS, and what a broken transfer or bake left."""
    if running() or not os.path.isdir(ROOT):
        return
    for n in os.listdir(ROOT):
        folder = os.path.join(ROOT, n)
        if re.fullmatch(r"[0-9a-f]{16}", n) and (_cancelled(folder) or os.path.getmtime(folder) < time.time() - KEEP_DAYS * 86400):
            shutil.rmtree(folder, ignore_errors=True)
    for n in os.listdir(STORE) if os.path.isdir(STORE) else []:
        if os.path.getmtime(_stored(n)) < time.time() - (1 if n.endswith(".part") else KEEP_DAYS) * 86400:
            os.remove(_stored(n))


def handle(h, user, admin, sub, query):
    """/reach/api/bakes: GET lists this account's jobs; POST {map, build, size, sha256, files: [{name, size, sha256}]} makes
    one, or answers {missing: [sha256]}. /reach/api/bakes/file/<sha256>: PUT sends one of those.
    /reach/api/bakes/<id>: GET is the finished map, DELETE cancels or removes the job."""
    if not admin:
        return h.send_json({"error": "Only an admin account of this Reach Server can have maps baked."}, 403)
    mine = {os.path.basename(f): (f, j) for f, j in _jobs() if j["user"] == user and not _cancelled(f)}
    if not sub and h.command == "GET":
        return h.send_json({"user": user, "jobs": [view(f, j) for f, j in mine.values()]})
    try:
        if not sub and h.command == "POST":
            n = h.headers.get("Content-Length") or ""
            if not n.isdigit() or int(n) > 1_000_000:
                return h.send_json({"error": "The list of files is too long."}, 413)
            job = json.loads(h.body())
            return h.send_json({"user": user, **add(user, job if isinstance(job, dict) else {})})
        if sub.startswith("file/") and h.command == "PUT":
            receive(h, sub[5:])
            return h.send_json({"ok": True})
    except ValueError as e:          # also what isn't JSON
        return h.send_json({"error": str(e)}, 400)
    if sub not in mine:          # the id is looked up in the list, never made into a path
        return h.send_json({"error": "No such bake."}, 404)
    folder, job = mine[sub]
    if h.command == "DELETE":
        return h.send_json({"removed": remove(folder)})
    if h.command != "GET" or view(folder, job)["state"] != "done":
        return h.send_json({"error": "This bake isn't done."}, 409)
    with open(os.path.join(folder, job["map"] + ".vpk"), "rb") as f:
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
        h.end_headers()
        shutil.copyfileobj(f, h.wfile, 1 << 20)
