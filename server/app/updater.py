"""Reach Server's own updates.

Every 6 hours the gateway reads the latest release of Reach's GitHub repository (only that repository, over HTTPS; every
redirect is checked against the same short host list). If it is newer than the running version, the server installer
from that release is downloaded and checked against the size and SHA-256 in the release's manifest.json. Then:
  mode auto (default): it is run with /update the next time nobody is using Reach (no request for 10 minutes, no
                       research job or scheduled task running). A version that was rolled back isn't tried again by itself;
  mode ask:            the account page shows it, and an admin clicks "Install now";
  mode off:            nothing is checked.
The installer swaps in the new version, restarts Reach, and goes back to the previous version if the new one doesn't
start. Its result (update-result.json) is shown on the account page with the installed version.
The mode is [updates] mode in server.ini, also set from the account page.

A release can also list optional add-ons. Those of the running version are shown on the account page; a new one is
pointed out once, and "OK, don't show again" lasts until the next version. Add-ons for the Reach App are installed there,
on the PC they work on; the server doesn't install any.
"""
import hashlib
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request

import paths

REPO = "Dude37Vibes/Reach-Code-Research"
HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
CHECK_EVERY = 6 * 3600
IDLE_SECONDS = 600
STATE = {"checked": 0, "offered": None, "file": None, "error": None, "state": "", "approved": False, "addons": []}
LOCK = threading.Lock()


def home():
    return os.environ.get("REACH_HOME") or paths.HOME


def installed_version():
    try:
        with open(os.path.join(home(), "current.txt"), encoding="utf-8-sig") as f:
            return f.read().strip()
    except OSError:
        return os.path.basename(os.path.dirname(paths.APP)) if os.path.basename(os.path.dirname(os.path.dirname(paths.APP))) == "versions" else "development copy"


def ini_path():
    return os.path.join(paths.SETTINGS, "server.ini")


def mode():
    sec = ""
    try:
        with open(ini_path(), encoding="utf-8-sig") as f:
            for line in f:
                s = line.strip()
                if s.startswith("["):
                    sec = s.strip("[]").strip().lower()
                elif sec == "updates" and "=" in s and s.split("=", 1)[0].strip().lower() == "mode":
                    v = s.split("=", 1)[1].strip().lower()
                    return v if v in ("auto", "ask", "off") else "auto"
    except OSError:
        pass
    return "auto"


def set_mode(value):
    """Writes [updates] mode in server.ini, keeping every other line as it is."""
    value = value if value in ("auto", "ask", "off") else "auto"
    try:
        with open(ini_path(), encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    out, sec, done = [], "", False
    for line in lines:
        s = line.strip()
        if s.startswith("["):
            if sec == "updates" and not done:
                out.append(f"mode = {value}")
                done = True
            sec = s.strip("[]").strip().lower()
        elif sec == "updates" and "=" in s and s.split("=", 1)[0].strip().lower() == "mode":
            out.append(f"mode = {value}")
            done = True
            continue
        out.append(line)
    if not done:
        if sec != "updates":
            out += ["", "[updates]"]
        out.append(f"mode = {value}")
    os.makedirs(os.path.dirname(ini_path()), exist_ok=True)
    with open(ini_path(), "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _get(url, accept=None, max_bytes=None):
    """GET over HTTPS from the pinned hosts only, following redirects by hand so each hop is checked."""
    for _ in range(6):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or (u.hostname or "").lower() not in HOSTS:
            raise RuntimeError(f"refused to contact {u.hostname}: not one of Reach's update hosts")
        req = urllib.request.Request(url, headers={"User-Agent": "Reach-Updater", **({"Accept": accept} if accept else {})})
        try:
            resp = _opener.open(req, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            raise
        return resp
    raise RuntimeError("too many redirects")


def _version_tuple(v):
    try:
        return tuple(int(x) for x in v.split("."))
    except (ValueError, AttributeError):
        return (0,)


def latest():
    """(version, server asset dict with url/size/sha256) of the latest release, or raises."""
    with _get(f"https://api.github.com/repos/{REPO}/releases/latest", "application/vnd.github+json") as r:
        rel = json.loads(r.read(4 << 20))
    urls = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
    if "manifest.json" not in urls:
        raise RuntimeError("the latest release has no manifest.json")
    with _get(urls["manifest.json"]) as r:
        man = json.loads(r.read(1 << 20))
    STATE["addons"] = read_addons(man, urls)
    for f in man.get("files", []):
        if f.get("part") == "server" and f.get("name") == os.path.basename(f.get("name") or "") and f.get("name") in urls:
            return man["version"], {"url": urls[f["name"]], "size": int(f["size"]), "sha256": f["sha256"].lower(), "name": f["name"]}
    raise RuntimeError("the latest release has no server installer")


def read_addons(man, urls):
    """The release's add-ons. They came later than the first releases; a fault in the list never stops an update."""
    try:
        return [{"version": str(man["version"]), **{k: str(a.get(k) or "") for k in ("id", "name", "part", "description", "needs")}}
                for a in man.get("addons") or [] if a.get("id") and a.get("file") in urls]
    except Exception:   # noqa: BLE001
        return []


def _seen_path():
    return os.path.join(paths.DATA, "addons-seen.json")


def _seen():
    try:
        with open(_seen_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def addons():
    """The running version's add-ons; "new" ones haven't been answered in this version."""
    v, seen = installed_version(), _seen()
    return [{**a, "new": seen.get(a["id"]) != v} for a in STATE["addons"] if a["version"] == v]


def addons_answered():
    v = installed_version()
    with open(_seen_path(), "w", encoding="utf-8") as f:
        json.dump({**_seen(), **{a["id"]: v for a in addons()}}, f)


def _download(asset):
    folder = os.path.join(paths.ROOT, "downloads", "update")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, asset["name"])
    if os.path.isfile(dest) and os.path.getsize(dest) == asset["size"] and _sha(dest) == asset["sha256"]:
        return dest
    part = dest + ".part"
    with _get(asset["url"]) as r, open(part, "wb") as out:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            out.write(b)
    if os.path.getsize(part) != asset["size"] or _sha(part) != asset["sha256"]:
        os.remove(part)
        raise RuntimeError("the download didn't match the release's checksum")
    os.replace(part, dest)
    for old in os.listdir(folder):   # keep only this one
        if old != asset["name"]:
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
    return dest


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def check(log):
    """One check; downloads a newer server installer when the mode allows."""
    with LOCK:
        STATE["checked"] = time.time()
        try:
            v, asset = latest()
            if _version_tuple(v) <= _version_tuple(installed_version()):
                STATE.update(offered=None, file=None, state="", error=None)
                return
            STATE.update(offered=v, state="downloading", error=None)
            STATE["file"] = _download(asset)
            STATE["state"] = "ready"
            log(f"update: Reach Server {v} downloaded and checked")
        except Exception as e:   # noqa: BLE001 - shown on the account page
            STATE.update(state="failed", error=str(e)[:300])
            log("update check failed:", str(e)[:300])


def install(log):
    """Starts the downloaded installer with /update. It stops this gateway, so nothing runs after this."""
    f = STATE.get("file")
    if not f or not os.path.isfile(f):
        return False
    log(f"update: installing Reach Server {STATE['offered']}")
    STATE["state"] = "installing"
    flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: it outlives the gateway
    subprocess.Popen([f, "/update"], creationflags=flags, close_fds=True)
    return True


def last_result():
    try:
        with open(os.path.join(paths.DATA, "update-result.json"), encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def failed_before(version):
    """True when the last update was to this version and it was rolled back: it isn't installed again by itself."""
    r = last_result()
    return bool(r and r.get("ok") is False and r.get("to") == version)


def page_html(esc, admin):
    """The Updates section of the account page."""
    v = installed_version()
    m = mode()
    out = [f"<h2 id=\"updates\">Updates</h2><p>Reach Server {esc(v)}."]
    r = last_result()
    if r:
        out.append(f" Last update ({esc(r.get('at', ''))}): " + (f"{esc(r.get('from', ''))} to {esc(r.get('to', ''))}, installed."
                                                                   if r.get("ok") else f"not installed: {esc(r.get('error', ''))}"))
    out.append("</p>")
    st = STATE["state"]
    if m == "off":
        out.append("<p>Updates are off.</p>")
    elif st == "ready":
        out.append(f"<p>Reach Server {esc(STATE['offered'])} is downloaded and checked. "
                   + ("It didn't start on this PC last time, so it isn't installed again by itself." if failed_before(STATE["offered"])
                      else "It installs the next time nobody is using Reach." if m == "auto" else "") + "</p>")
    elif st == "failed":
        out.append(f"<p>The last update check failed: {esc(STATE['error'] or '')}</p>")
    elif STATE["checked"]:
        out.append(f"<p>Up to date (checked {time.strftime('%Y-%m-%d %H:%M', time.localtime(STATE['checked']))}).</p>")
    if admin:
        sel = "".join(f'<option value="{k}"{" selected" if k == m else ""}>{t}</option>'
                      for k, t in (("auto", "automatically, when nobody is using Reach"), ("ask", "ask me first"), ("off", "off")))
        out.append('<form method="post"><input type="hidden" name="action" value="updates">'
                   f'<label>Install updates <select name="mode">{sel}</select></label> '
                   '<button name="do" value="save">Save</button> <button name="do" value="check">Check now</button>'
                   + (' <button name="do" value="install">Install now</button>' if st == "ready" else "") + "</form>")
    extra = addons()
    if extra:
        out.append("<h2 id=\"addons\">Add-ons</h2>")
        for a in extra:
            where = "Install it in the Reach App: click Reach App at the top of a chat." if a["part"] == "app" else ""
            out.append(f"<p>{'New: ' if a['new'] else ''}<b>{esc(a['name'])}</b> (optional). {esc(a['description'])} Needs {esc(a['needs'])} {where}</p>")
        if admin and any(a["new"] for a in extra):
            out.append('<form method="post"><input type="hidden" name="action" value="addons"><button>OK, don\'t show as new again</button></form>')
    return "".join(out)


def loop(idle, log):
    """Background thread: checks every 6 hours (first after 2 minutes); installs in auto mode when idle() is true."""
    time.sleep(120)
    while True:
        m = mode()
        if m != "off":
            if time.time() - STATE["checked"] >= CHECK_EVERY:
                check(log)
            if STATE["state"] == "ready" and (STATE["approved"] or (m == "auto" and not failed_before(STATE["offered"]))) and idle(IDLE_SECONDS):
                if install(log):
                    return
        time.sleep(60)
