"""Search by meaning, beside the search by words: a small model on the processor (never the graphics card) turns short
texts into vectors, so "destroyed car" also finds sedan_wreck. Used for memory, notebooks, earlier chats and the Reach
App's project files.

Off until an admin switches it on (Account page); only then is the model downloaded, pinned in externals.json. Its
server is started when a search needs it and stopped after IDLE seconds. Vectors are kept under a hash of the text, so
each text is read once; the texts themselves are not stored here. Everything still works, by words only, without it.
"""
import array
import ctypes
import hashlib
import json
import math
import os
import re
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import nbcore
import paths

SWITCH = os.path.join(paths.DATA, "search-model.json")
MODEL = os.path.join(paths.ROOT, "models", "search-model.gguf")
STORE = os.path.join(paths.DATA, "meaning.db")
LLAMA = os.path.join(paths.HOME, "llama", "llama-server.exe")
DIM, TEXT_MAX, IDLE, KEEP_DAYS, QUEUE_MAX = 256, 1500, 600, 60, 50000
STATE = {"download": None, "error": ""}
_lock, _run, _queue, _engine = threading.Lock(), threading.RLock(), {}, {}


def is_on():
    return bool(nbcore.glance(SWITCH, {}).get("on")) and os.path.isfile(MODEL) and os.path.isfile(LLAMA)


# ---------- switching on: the one download ----------

def pinned():
    with open(os.path.join(os.path.dirname(paths.APP), "externals.json"), encoding="utf-8-sig") as f:
        return next(x for x in json.load(f)["files"] if x["id"] == "search-model")


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _host_ok(url):
    u = urllib.parse.urlsplit(url)
    h = (u.hostname or "").lower()
    return u.scheme == "https" and (h == "huggingface.co" or h.endswith((".huggingface.co", ".hf.co")))


def _fetch(url):
    import updater
    for _ in range(6):
        if not _host_ok(url):
            raise RuntimeError("refused to download from another site")
        try:
            return updater._opener.open(urllib.request.Request(url, headers={"User-Agent": "Reach-Updater"}), timeout=60)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            raise
    raise RuntimeError("too many redirects")


def _install(log):
    part = MODEL + ".part"
    try:
        p = pinned()
        if not (os.path.isfile(MODEL) and _sha(MODEL) == p["sha256"]):
            os.makedirs(os.path.dirname(MODEL), exist_ok=True)
            got = 0
            with _fetch(p["url"]) as r, open(part, "wb") as out:
                for b in iter(lambda: r.read(1 << 20), b""):
                    got += len(b)
                    if got > p["size"]:
                        break
                    out.write(b)
                    STATE["download"] = int(got * 100 / p["size"])
            if os.path.getsize(part) != p["size"] or _sha(part) != p["sha256"]:
                raise RuntimeError("the download didn't match its checksum")
            os.replace(part, MODEL)
        nbcore.write_json(SWITCH, {"on": True})
        log("search by meaning: on")
    except Exception as e:  # noqa: BLE001
        STATE["error"] = str(e)[:200]
        log("search by meaning: not switched on:", e)
        if os.path.exists(part):
            os.remove(part)
    finally:
        STATE["download"] = None


def switch(on, log):
    STATE["error"] = ""
    if not on:
        nbcore.write_json(SWITCH, {"on": False})
        stop()
    elif STATE["download"] is None:
        STATE["download"] = 0
        threading.Thread(target=_install, args=(log,), daemon=True, name="search-model").start()


def page_html(esc, admin):
    out = ['<h2 id="meaning">Search by meaning</h2><p>Finds memories, notebooks, earlier chats and project files also when they use other words '
           'than the question. It runs on the processor and uses no graphics memory. ']
    if STATE["download"] is not None:
        return "".join(out) + f"Downloading, {STATE['download']}%. Reload this page to see how far it is.</p>"
    on = is_on()
    out.append("It is on." if on else "It is off; search goes by words only.")
    if STATE["error"]:
        out.append(f" Switching on failed: {esc(STATE['error'])}.")
    if on and _queue:
        out.append(f" {len(_queue)} texts are still waiting to be read.")
    out.append("</p>")
    if admin:
        there = os.path.isfile(MODEL)
        what = "Switch off" if on else "Switch on" if there else "Switch on (downloads 146 MB from Hugging Face)"
        out.append(f'<form method="post"><input type="hidden" name="action" value="meaning"><button name="on" value="{"" if on else "1"}">{what}</button></form>')
    return "".join(out)


# ---------- the small model's own server ----------

def _tie(proc):
    """Windows ends the small server together with the gateway, however the gateway ends."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = k.CreateJobObjectW(None, None)
    info = (ctypes.c_byte * 144)()                              # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, 64-bit
    ctypes.c_uint32.from_buffer(info, 16).value = 0x2000        # LimitFlags: kill on job close
    k.SetInformationJobObject(ctypes.c_void_p(job), 9, info, 144)
    k.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(proc._handle)))
    return job


def _start():
    p = _engine.get("proc")
    if p and p.poll() is None:
        return
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "CUDA_VISIBLE_DEVICES": "-1"}
    p = subprocess.Popen([LLAMA, "-m", MODEL, "--embeddings", "--pooling", "mean", "--device", "none", "-c", "8192", "-b", "2048", "-ub", "2048",
                          "-np", "4", "-t", str(max(2, (os.cpu_count() or 4) // 2)), "--host", "127.0.0.1", "--port", str(port)], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=0x08000000 | 0x4000)     # no window, below normal priority
    _engine.update(proc=p, port=port, job=_tie(p), used=time.time())
    end = time.time() + 60
    while time.time() < end and p.poll() is None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                if r.status == 200:
                    return
        except OSError:
            time.sleep(0.2)
    stop()
    raise RuntimeError("the search model didn't start")


def stop():
    with _run:
        p = _engine.pop("proc", None)
        if p and p.poll() is None:
            p.kill()
            p.wait(10)
        job = _engine.pop("job", None)
        if job:
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(job))


def _ask(texts):
    _engine["used"] = time.time()
    req = urllib.request.Request(f"http://127.0.0.1:{_engine['port']}/v1/embeddings", json.dumps({"input": texts}).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        rows = sorted(json.loads(r.read())["data"], key=lambda x: x["index"])
    out = []
    for x in rows:
        v = x["embedding"]
        mean = sum(v) / len(v)                         # the model's own way to a shorter vector: centre, cut, scale
        v = [a - mean for a in v[:DIM]]
        size = math.sqrt(sum(a * a for a in v)) or 1.0
        out.append(array.array("f", [a / size for a in v]))
    return out


def _vectors(texts):
    with _run:
        _start()
        try:
            return _ask(texts)
        except urllib.error.HTTPError:                 # one of them is too long or odd: that one gets no vector
            out = []
            for t in texts:
                try:
                    out += _ask([t])
                except urllib.error.HTTPError:
                    out.append(array.array("f", [0.0] * DIM))
            return out


# ---------- vectors kept between searches ----------

def _db():
    con = sqlite3.connect(STORE, timeout=20)
    con.execute("create table if not exists v(k blob primary key, v blob, used integer) without rowid")
    return con


def _key(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).digest()[:16]


def _read(texts, until, go_on=lambda: True):
    """Vectors for new texts, short ones together, until the time is up. Returns how many were done."""
    done = 0
    while done < len(texts) and time.time() < until and go_on():
        part, size = [], 0
        for t in texts[done:done + 32]:
            if part and size + len(t) > 3000:
                break
            part.append(t)
            size += len(t)
        vecs = _vectors(["search_document: " + t for t in part])
        con = _db()
        with con:
            con.executemany("insert or replace into v values(?,?,?)", [(_key(t), v.tobytes(), int(time.time())) for t, v in zip(part, vecs)])
        con.close()
        done += len(part)
    return done


def rank(query, texts, seconds=8):
    """How near each text is to the query (about 0.4 unrelated, 0.6 and up related), None where it wasn't read in time;
    those are read in the background for the next search. None for everything when switched off."""
    texts = [str(t or "")[:TEXT_MAX] for t in texts]
    if not is_on() or not texts or not str(query or "").strip():
        return None
    until = time.time() + seconds
    q = _vectors(["search_query: " + str(query)[:TEXT_MAX]])[0]
    keys = [_key(t) for t in texts]
    con = _db()
    have, now = {}, int(time.time())

    def load(ks):
        for i in range(0, len(ks), 500):
            part = ks[i:i + 500]
            marks = ",".join("?" * len(part))
            have.update(con.execute(f"select k, v from v where k in ({marks})", part).fetchall())
            with con:
                con.execute(f"update v set used=? where k in ({marks}) and used<?", [now, *part, now - 86400])
    load(list(dict.fromkeys(keys)))
    new = list(dict.fromkeys(t for t, k in zip(texts, keys) if k not in have and t.strip()))
    done = _read(new, until)
    load([_key(t) for t in new[:done]])
    con.close()
    later(new[done:])
    out = []
    for k in keys:
        b = have.get(k)
        out.append(round(sum(map(float.__mul__, q, array.array("f", b))), 4) if b else None)
    return out


def later(texts):
    with _lock:
        for t in texts:
            if len(_queue) >= QUEUE_MAX:
                break
            _queue[t[:TEXT_MAX]] = 1


def forget(texts):
    """Drops what was kept of these texts (their notebook was deleted)."""
    with _lock:
        for t in texts:
            _queue.pop(t[:TEXT_MAX], None)
    if not os.path.exists(STORE):
        return
    con = _db()
    con.execute("pragma secure_delete=on")
    with con:
        con.executemany("delete from v where k=?", [(_key(t[:TEXT_MAX]),) for t in texts])
    con.close()


def loop(idle, collect, log):
    """Background: reads waiting texts while nobody uses the model, gathers new ones every half hour, stops the small
    server when it isn't used."""
    gathered = pruned = 0
    while True:
        time.sleep(5)
        try:
            if not is_on():
                with _lock:
                    _queue.clear()
                continue
            if idle() and time.time() - gathered > 1800:
                gathered = time.time()
                later(collect())
            if time.time() - pruned > 86400:
                pruned = time.time()
                con = _db()
                with con:
                    con.execute("delete from v where used<?", (int(time.time()) - KEEP_DAYS * 86400,))
                con.close()
            if idle() and _queue:
                with _lock:
                    part = list(_queue)[:256]
                con = _db()
                new = [t for t in part if t.strip() and not con.execute("select 1 from v where k=?", (_key(t),)).fetchone()]
                con.close()
                left = set(new[_read(new, time.time() + 60, idle):])
                with _lock:
                    for t in part:
                        if t not in left:
                            _queue.pop(t, None)
            if _engine.get("proc") and time.time() - _engine.get("used", 0) > IDLE:
                stop()
        except Exception as e:  # noqa: BLE001
            log("search by meaning:", type(e).__name__, e)
            time.sleep(120)


# ---------- words and meaning together ----------

SMALL = set("a an and are as at be by did do does for from had has have how i in is it its me my of on or our that the their there they this to was we "
            "were what when where which who why will with you your about any".split())


def words(s):
    every = [w for w in re.findall(r"\w+", str(s or "").lower()) if len(w) > 1]
    return [w for w in every if w not in SMALL] or every


def chunks(text, size=1000, most=60):
    """A long text in pieces, cut at line ends or spaces."""
    text, out = str(text or "").strip(), []
    while text and len(out) < most:
        cut = len(text) if len(text) <= size else max(text.rfind("\n", size // 2, size), text.rfind(" ", size // 2, size))
        cut = cut if cut > 0 else size
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    return out


def best(query, texts, near):
    """[(score, index)] best first. A text counts when it has a word of the question, or is clearly near in meaning."""
    ws = words(query)
    near = near or [None] * len(texts)
    top = max((n for n in near if n is not None), default=0)
    out = []
    for i, (t, n) in enumerate(zip(texts, near)):
        low = t.lower()
        share = sum(w in low for w in ws) / len(ws) if ws else 0
        if share or (n is not None and n >= 0.56 and n >= top - 0.1):
            out.append((0.5 * share + (n if n is not None else 0.4), i))
    return sorted(out, key=lambda x: (-x[0], x[1]))
