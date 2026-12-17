"""Nightly backup of Reach's own data. Run by the gateway, not a Windows task.

Each run makes one dated folder under the backups folder (<data>\\backups unless server.ini names another), keeping
14 days:
  reach.db          VACUUM INTO copy, with the sessions table emptied (sign-in tokens are never copied)
  reach-data.zip    <data>\\reach-data without reach.db and without keys, passwords or tokens (EXCLUDED below)
  server.ini        the settings, with the values of keys left out
  notebook.zip      <data>\\notebook, without the kept text of web pages (deepwork.py)
  manifest.json     row counts per table, the file list of each zip, what was left out and what could not be read

To look into a backup or get something back: python reach_backup.py restore <dated folder> <new empty folder>

When: once a day at a quiet moment from 03:30, never while an answer is in progress. If the last good backup is
more than 24 hours old (the PC was off at night), at the next quiet moment after start. If the backup folder's
drive isn't there, the run is skipped with one log line."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # the Python that Reach installs doesn't look there by itself
import paths  # noqa: E402
import datetime
import fnmatch
import json
import re
import shutil
import sqlite3
import threading
import time
import zipfile

DATA = paths.DATA
NOTEBOOK = paths.NOTEBOOK
DEST = paths.BACKUPS
STATUS = os.path.join(DATA, "backup-status.json")
KEEP_DAYS = 14
QUIET_FROM = (3, 30)
MAX_AGE_H = 24
# Files directly in reach-data that never go into a zip: keys, passwords, tokens, flags. In the folders below it are the
# accounts' own files, and those are kept whatever they are called.
EXCLUDED = ["reach.db", "reach.db-*", "*key*", "*.key", "*password*", "*passwd*", "*.pw", "*token*", "*secret*",
            "test-account*", "*.flag", "*.pid"]
REBUILT = ["index.db", "index.db-*", "meaning.db", "meaning.db-*", "locks"]      # search indexes, made again from the rest
EMPTIED_TABLES = ["sessions"]
LOCK = threading.Lock()


def _excluded(rel):
    return os.path.dirname(rel) == "" and any(fnmatch.fnmatch(rel.lower(), p) for p in EXCLUDED)


def _rebuilt(rel):
    return os.path.dirname(rel) == "" and any(fnmatch.fnmatch(rel.lower(), p) for p in REBUILT)


def _settings(dest):
    """server.ini without the values of keys, passwords and the like."""
    try:
        with open(os.path.join(paths.SETTINGS, "server.ini"), "rb") as f:
            lines = f.read().decode("utf-8", "surrogateescape").splitlines(keepends=True)
    except FileNotFoundError:
        return False
    with open(dest, "wb") as f:
        for line in lines:
            m = re.match(r"(\s*[;#]?\s*[\w.-]*(?:key|token|secret|passw|pwd)[\w.-]*\s*[=:]).*?(\r?\n?)$", line, re.I | re.S)
            f.write((m.group(1) + m.group(2) if m else line).encode("utf-8", "surrogateescape"))
    return True


def status():
    try:
        with open(STATUS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _set_status(**kw):
    s = status()
    s.update(kw)
    tmp = STATUS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, STATUS)


def _counts(db_path):
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        names = [r[0] for r in c.execute("select name from sqlite_master where type='table'")]
        return {n: c.execute(f'select count(*) from "{n}"').fetchone()[0] for n in names}
    finally:
        c.close()


def _zip(src, dest_zip, left_out, failed):
    """Zips a folder; names left out on purpose and files that could not be read are added to the two lists."""
    files, top = [], os.path.basename(src)
    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for root, folders, names in os.walk(src):
            if root == src and "locks" in folders:
                folders.remove("locks")         # empty files that only mark who is saving
            if src == NOTEBOOK and os.path.relpath(root, src).count(os.sep) == 1 and "pages" in folders:
                folders.remove("pages")         # in a chat's folder: web pages, opened again when they are needed
            for n in names:
                full = os.path.join(root, n)
                rel = os.path.relpath(full, src)
                if _rebuilt(rel):
                    continue
                if src == DATA and _excluded(rel):
                    left_out.append(f"{top}/{rel}")
                    continue
                try:
                    z.write(full, rel)
                    files.append(rel.replace("\\", "/"))
                except (OSError, ValueError) as e:
                    if os.path.exists(full):                 # else it was removed just now
                        failed.append(f"{top}/{rel}".replace("\\", "/") + f" ({type(e).__name__})")
    return sorted(files)


def run(log=print, reason="nightly"):
    """One backup. Returns the folder, or None (skipped or failed; the status file says why)."""
    with LOCK:
        t0 = time.time()
        drive = os.path.splitdrive(DEST)[0] + "\\"
        if not os.path.exists(drive):
            log(f"backup: skipped, {drive} isn't there")
            _set_status(last_try=time.strftime("%Y-%m-%d %H:%M:%S"), last_ok=False, message=f"skipped: {drive} isn't there")
            return None
        day = time.strftime("%Y-%m-%d")
        folder = os.path.join(DEST, day)
        work = folder + ".partial"
        try:
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work)
            db_copy = os.path.join(work, "reach.db")
            src = sqlite3.connect(os.path.join(DATA, "reach.db"), timeout=30)
            try:
                src.execute("VACUUM INTO ?", (db_copy,))
            finally:
                src.close()
            c = sqlite3.connect(db_copy)
            try:
                for t in EMPTIED_TABLES:
                    c.execute(f'delete from "{t}"')
                c.commit()
                c.execute("VACUUM")                           # the emptied rows don't linger in free pages
            finally:
                c.close()
            left_out, failed = [], []
            man = {"made": time.strftime("%Y-%m-%d %H:%M:%S"), "reason": reason, "counts": _counts(db_copy),
                   "emptied_tables": EMPTIED_TABLES, "excluded_from_reach_data": EXCLUDED,
                   "reach_data": _zip(DATA, os.path.join(work, "reach-data.zip"), left_out, failed),
                   "notebook": _zip(NOTEBOOK, os.path.join(work, "notebook.zip"), left_out, failed) if os.path.isdir(NOTEBOOK) else [],
                   "settings": _settings(os.path.join(work, "server.ini")), "left_out": left_out, "could_not_read": failed}
            with open(os.path.join(work, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(man, f, indent=1)
            if os.path.exists(folder):                       # a second run the same day replaces the first
                shutil.rmtree(folder)
            os.replace(work, folder)
            _prune(log)
            secs = time.time() - t0
            size = sum(os.path.getsize(os.path.join(folder, n)) for n in os.listdir(folder))
            log(f"backup: {folder} ({size // 1024} KB, {secs:.1f} s, {reason})")
            missed = f"; {len(failed)} file(s) could not be read: {', '.join(failed[:3])}{' and others' if len(failed) > 3 else ''}" if failed else ""
            if missed:
                log("backup: not complete" + missed)
            _set_status(last_try=man["made"], last_ok=True, last_good=man["made"], last_good_epoch=time.time(),
                        folder=folder, message=f"{size // 1024} KB in {secs:.1f} s{missed}")
            return folder
        except Exception as e:  # noqa: BLE001
            shutil.rmtree(work, ignore_errors=True)
            log("backup: FAILED:", e.__class__.__name__, str(e)[:200])
            _set_status(last_try=time.strftime("%Y-%m-%d %H:%M:%S"), last_ok=False,
                        message="failed: " + e.__class__.__name__)
            return None


def _prune(log):
    cutoff = datetime.date.today() - datetime.timedelta(days=KEEP_DAYS)
    for n in os.listdir(DEST):
        try:
            d = datetime.datetime.strptime(n, "%Y-%m-%d").date()
        except ValueError:
            continue                                         # only our own dated folders are ever removed
        if d < cutoff:
            shutil.rmtree(os.path.join(DEST, n), ignore_errors=True)
            log(f"backup: removed {n} (older than {KEEP_DAYS} days)")


def restore_to(folder, dest):
    """Unpack the backup in `folder` into `dest` (a new or empty folder) and check it. Returns a list of problems
    (empty = good)."""
    real = lambda p: os.path.normcase(os.path.realpath(p))  # noqa: E731
    if any(real(dest) == real(x) or real(dest).startswith(real(x) + os.sep) for x in (paths.ROOT, DATA, NOTEBOOK, paths.SETTINGS)):
        raise ValueError("A backup is never unpacked into the data folder Reach is using. Name another folder.")
    if os.path.exists(dest) and (not os.path.isdir(dest) or os.listdir(dest)):
        raise ValueError(f"{dest} already has something in it. Name a new or empty folder.")
    with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
        man = json.load(f)
    os.makedirs(os.path.join(dest, "reach-data"), exist_ok=True)
    os.makedirs(os.path.join(dest, "notebook"), exist_ok=True)
    shutil.copy2(os.path.join(folder, "reach.db"), os.path.join(dest, "reach-data", "reach.db"))
    if os.path.exists(os.path.join(folder, "server.ini")):
        shutil.copy2(os.path.join(folder, "server.ini"), os.path.join(dest, "server.ini"))
    problems = []
    got = _counts(os.path.join(dest, "reach-data", "reach.db"))
    if got != man["counts"]:
        problems.append(f"row counts differ: {got} vs {man['counts']}")
    c = sqlite3.connect(os.path.join(dest, "reach-data", "reach.db"))
    try:
        if c.execute("pragma integrity_check").fetchone()[0] != "ok":
            problems.append("integrity check failed")
    finally:
        c.close()
    for zname, sub, key in (("reach-data.zip", "reach-data", "reach_data"), ("notebook.zip", "notebook", "notebook")):
        zp = os.path.join(folder, zname)
        if not os.path.exists(zp):
            if man.get(key):
                problems.append(f"{zname} missing")
            continue
        with zipfile.ZipFile(zp) as z:
            bad = z.testzip()
            if bad:
                problems.append(f"{zname}: {bad} is damaged")
            z.extractall(os.path.join(dest, sub))
            if sorted(n for n in z.namelist() if not n.endswith("/")) != man[key]:
                problems.append(f"{zname}: file list differs from the manifest")
    return problems


def latest():
    if not os.path.isdir(DEST):
        return None
    days = sorted(n for n in os.listdir(DEST) if len(n) == 10 and os.path.exists(os.path.join(DEST, n, "manifest.json")))
    return os.path.join(DEST, days[-1]) if days else None


def due(now=None):
    """'nightly', 'overdue' or None."""
    now = now or datetime.datetime.now()
    s = status()
    good = s.get("last_good_epoch", 0)
    age_h = (time.time() - good) / 3600
    done_today = s.get("last_good", "").startswith(now.strftime("%Y-%m-%d"))
    if not done_today and (now.hour, now.minute) >= QUIET_FROM and age_h > 6:
        return "nightly"
    if age_h > MAX_AGE_H:
        return "overdue"
    return None


def loop(is_quiet, log=print, first_wait=300):
    """For the gateway: every 10 minutes, back up when due and quiet. Waits a few minutes after start first."""
    time.sleep(first_wait)
    while True:
        try:
            why = due()
            if why and is_quiet():
                run(log, why)
        except Exception as e:  # noqa: BLE001
            log("backup loop:", e.__class__.__name__)
        time.sleep(600)


def page_line():
    """One line for the account page."""
    s = status()
    if not s:
        return "Backups: none yet."
    if s.get("last_ok"):
        return f"Last backup: {s.get('last_good')} to {s.get('folder')} ({s.get('message')})."
    good = s.get("last_good")
    return (f"Last backup attempt {s.get('last_try')} didn't succeed ({s.get('message')}). "
            + (f"Last good backup: {good}." if good else "No good backup yet."))


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "restore":
        sys.exit("python reach_backup.py restore <dated backup folder> <new empty folder>")
    try:
        found = restore_to(sys.argv[2], sys.argv[3])
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        sys.exit(f"Not restored: {e}")
    print("Problems:\n  " + "\n  ".join(found) if found else f"Unpacked to {sys.argv[3]} and checked: complete.")
    sys.exit(1 if found else 0)
