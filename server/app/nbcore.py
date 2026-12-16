"""Shared storage for Reach notebooks: one notebook per chat.

Layout:  <data>\\notebook\\<user>\\<chat>\\
    meta.json        name, created, continued_from
    entries.jsonl    notebook entries (leads, ruled out, facts, ...), rewritten on change
    searches.jsonl   automatic search log (written by the gateway)
    opened.jsonl     pages, PDFs and images that were opened (written by the gateway)
    files\\          drafts and other files saved by Reach or seeded
Shared notebooks anyone can continue from live in <data>\\notebook\\_shared\\<id>\\.
"""
import paths  # noqa: E402
import hashlib, json, os, re, shutil, sqlite3, threading, time
import uuid

ROOT = os.environ.get("REACH_NOTEBOOK_ROOT") or paths.NOTEBOOK
SHARED = "_shared"
SECTIONS = [
    ("goal", "Goal"),
    ("details", "User's details (verbatim)"),
    ("correction", "User's later corrections"),
    ("lead", "Promising leads"),
    ("ruled_out", "Ruled out"),
    ("fact", "Key facts"),
    ("tried", "What was tried"),
    ("next_step", "Next steps"),
    ("answer", "Answers given"),
    ("note", "Notes"),
]
SECTION_KEYS = [k for k, _ in SECTIONS]
_lock = threading.RLock()


def safe_id(text, default="unsorted"):
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", str(text or "")).strip("-.")
    return text[:80] or default


def nb_dir(user, chat):
    return os.path.join(ROOT, safe_id(user, "local"), safe_id(chat))


def shared_dir(nb_id):
    return os.path.join(ROOT, SHARED, safe_id(nb_id))


def ensure(path, name=None, chat=None):
    os.makedirs(os.path.join(path, "files"), exist_ok=True)
    meta_path = os.path.join(path, "meta.json")
    meta = read_json(meta_path, {})
    changed = False
    if not meta:
        meta = {"name": name or "Untitled chat", "chat": chat, "created": now()}
        changed = True
    elif name and meta.get("name") != name and not meta.get("name_locked"):
        meta["name"] = name
        changed = True
    if changed:
        write_json(meta_path, meta)
    return meta


def now():
    return time.strftime("%Y-%m-%d %H:%M")


def _read_all(path):
    """The file's text, or None when there is no such file. A file in use is tried again for half a second; then this
    raises, because a caller that took it for empty would write that back over the real one."""
    for wait in (.05, .15, .3, 0):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return None
        except UnicodeDecodeError:
            _keep_bad(path)
            raise
        except OSError:
            if not wait:
                raise
            time.sleep(wait)


def _keep_bad(path):
    """A copy of a damaged file (the first one found stays)."""
    if not os.path.exists(path + ".bad"):
        shutil.copyfile(path, path + ".bad")


def read_json(path, default):
    """default only when there is no file; an unreadable or damaged one raises."""
    text = _read_all(path)
    if text is None:
        return default
    try:
        return json.loads(text)
    except ValueError as e:
        _keep_bad(path)
        raise ValueError(f"{os.path.basename(path)} is damaged; a copy is kept as {os.path.basename(path)}.bad ({e})") from e


def glance(path, default):
    """read_json for lists and searches over many items, where one damaged file must not hide the rest, and for files whose
    loss doesn't matter (preferences, caches, progress). Never write its result back."""
    try:
        return read_json(path, default)
    except (OSError, ValueError):
        return default


def start_over(path, default):
    """For small files that only hold preferences, caches or times and are written back: a damaged one starts over (its
    .bad copy stays). One that is in use raises, so it is never overwritten."""
    try:
        return read_json(path, default)
    except ValueError:
        return default


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    for wait in (.02, .05, .1, .2, 0):
        try:
            return os.replace(tmp, path)
        except PermissionError:         # Windows: another part of Reach is reading the file at this very moment
            if not wait:
                raise
            time.sleep(wait)


def read_jsonl(path):
    out = []
    for line in (_read_all(path) or "").split("\n"):
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except ValueError:
                _keep_bad(path)   # the other lines still count
    return out


def append_jsonl(path, record):
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def write_jsonl(path, records):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


# ---------- entries ----------

def entries(path):
    return read_jsonl(os.path.join(path, "entries.jsonl"))


def add_entry(path, section, text, link=None):
    section = normalize_section(section)
    with _lock:
        items = entries(path)
        prefix = {"lead": "L", "ruled_out": "R", "fact": "F", "next_step": "N", "details": "D",
                  "correction": "C", "goal": "G", "tried": "T", "answer": "A", "note": "M"}[section]
        num = 1 + max([int(e["id"][1:]) for e in items if e.get("id", "").startswith(prefix) and e["id"][1:].isdigit()] or [0])
        entry = {"id": f"{prefix}{num}", "section": section, "text": text.strip(), "time": now()}
        if link:
            entry["link"] = link.strip()
        items.append(entry)
        write_jsonl(os.path.join(path, "entries.jsonl"), items)
    return entry


def update_entry(path, entry_id, text=None, section=None, link=None, reason=None):
    with _lock:
        items = entries(path)
        for e in items:
            if e.get("id", "").lower() == entry_id.strip().lower():
                if section:
                    section = normalize_section(section)
                    if section != e["section"]:
                        e.setdefault("history", []).append(f"moved from {e['section']} {now()}")
                        e["section"] = section
                if text:
                    e["text"] = text.strip()
                if link:
                    e["link"] = link.strip()
                if reason:
                    e["text"] = e["text"].rstrip() + f" (Reason: {reason.strip()})"
                e["time"] = now()
                write_jsonl(os.path.join(path, "entries.jsonl"), items)
                return e
    return None


def delete_entry(path, entry_id):
    with _lock:
        items = entries(path)
        keep = [e for e in items if e.get("id", "").lower() != entry_id.strip().lower()]
        if len(keep) == len(items):
            return False
        write_jsonl(os.path.join(path, "entries.jsonl"), keep)
        return True


def normalize_section(section):
    s = (section or "note").strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {"leads": "lead", "ruled": "ruled_out", "ruledout": "ruled_out", "rejected": "ruled_out",
               "facts": "fact", "next": "next_step", "next_steps": "next_step", "todo": "next_step",
               "notes": "note", "user_details": "details", "detail": "details", "corrections": "correction",
               "answers": "answer", "tries": "tried", "attempts": "tried"}
    s = aliases.get(s, s)
    if s not in SECTION_KEYS:
        raise ValueError(f"Unknown section '{section}'. Use one of: {', '.join(SECTION_KEYS)}")
    return s


def render(path, section=None):
    meta = read_json(os.path.join(path, "meta.json"), {})
    items = entries(path)
    lines = [f"# Notebook: {meta.get('name', 'Untitled')}"]
    if meta.get("continued_from"):
        lines.append(f"(Continued from: {meta['continued_from']})")
    wanted = [normalize_section(section)] if section else SECTION_KEYS
    for key, title in SECTIONS:
        if key not in wanted:
            continue
        group = [e for e in items if e.get("section") == key]
        if not group:
            continue
        lines.append(f"\n## {title}")
        for e in group:
            link = f" — {e['link']}" if e.get("link") else ""
            lines.append(f"- [{e['id']}] {e['text']}{link}")
    s = searches(path)
    o = read_jsonl(os.path.join(path, "opened.jsonl"))
    files = list_files(path)
    lines.append(f"\n## Log\n{len(s)} searches and {len(o)} opened pages are logged "
                 "(check with notebook_check_searched).")
    if files:
        lines.append("Files: " + ", ".join(f["name"] for f in files))
    return "\n".join(lines)


# ---------- search log ----------

def searches(path):
    return read_jsonl(os.path.join(path, "searches.jsonl"))


def log_search(path, engine, query, results):
    append_jsonl(os.path.join(path, "searches.jsonl"),
                 {"time": now(), "engine": engine or "", "query": query or "", "results": results[:40]})


def log_opened(path, tool, url, failed=False):
    append_jsonl(os.path.join(path, "opened.jsonl"), {"time": now(), "tool": tool, "url": url, **({"failed": True} if failed else {})})


_word = re.compile(r"[a-z0-9]+")
_stop = set("the a an of and or in on for to with by from is are was it this that at as".split())


def tokens(text):
    return {w for w in _word.findall((text or "").lower()) if w not in _stop and len(w) > 1}


def norm_url(url):
    u = (url or "").strip().lower()
    u = re.sub(r"^https?://(www\.)?", "", u)
    return u.rstrip("/")


def check_searched(path, query=None, url=None, limit=8):
    out = []
    log = searches(path)
    if query:
        q = tokens(query)
        scored = []
        for i, s in enumerate(log):
            t = tokens(s.get("query"))
            if not q or not t:
                continue
            score = len(q & t) / len(q | t)
            if score >= 0.35 or s.get("query", "").strip().lower() == query.strip().lower():
                scored.append((score, i, s))
        scored.sort(key=lambda x: -x[0])
        if scored:
            out.append(f"Similar searches already run ({len(scored)}):")
            for score, i, s in scored[:limit]:
                top = "; ".join(r.get("title", "")[:60] for r in s.get("results", [])[:3])
                out.append(f"- {int(score*100)}% match, {s.get('engine')}: \"{s.get('query')}\" "
                           f"({len(s.get('results', []))} results{': ' + top if top else ''})")
        else:
            out.append("No similar search has been run in this chat's notebook.")
    if url:
        n = norm_url(url)
        hits = []
        for s in log:
            for r in s.get("results", []):
                if norm_url(r.get("link")) == n:
                    hits.append(f"- appeared in results of {s.get('engine')}: \"{s.get('query')}\"")
                    break
        opened = [o for o in read_jsonl(os.path.join(path, "opened.jsonl")) if norm_url(o.get("url")) == n]
        for o in opened[:3]:
            hits.append(f"- already opened with {o.get('tool')} at {o.get('time')}")
        noted = [e for e in entries(path) if e.get("link") and norm_url(e["link"]) == n]
        for e in noted:
            hits.append(f"- noted as [{e['id']}] ({e['section']}): {e['text'][:120]}")
        out.append(f"Link {url}:" if hits else f"Link {url} has not been seen or opened in this chat's notebook.")
        out.extend(hits[:limit])
    return "\n".join(out) or "Give a query or a url to check."


# ---------- files ----------

def safe_name(name):
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = re.sub(r"[^A-Za-z0-9 ._()-]+", "-", name).strip(" .")
    if not name:
        raise ValueError("Give a file name, for example outline.md")
    return name[:120]


def list_files(path):
    d = os.path.join(path, "files")
    out = []
    try:
        for n in sorted(os.listdir(d)):
            p = os.path.join(d, n)
            if os.path.isfile(p) and not n.endswith(".tmp"):
                st = os.stat(p)
                out.append({"name": n, "size": st.st_size,
                            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
    except OSError:
        pass
    return out


def file_path(path, name):
    return os.path.join(path, "files", safe_name(name))


def keep_file(path, name, data):
    """Saves a file under its name, or with a number when a different file has that name. Returns the name it got."""
    name = safe_name(name)
    stem, ext = os.path.splitext(name)
    os.makedirs(os.path.join(path, "files"), exist_ok=True)
    with _lock:
        for n in range(1, 1000):
            tail = f" ({n})" if n > 1 else ""
            own = safe_name(stem[:max(1, 120 - len(tail) - len(ext))] + tail + ext)
            fp = file_path(path, own)
            if os.path.exists(fp):
                if os.path.getsize(fp) == len(data):
                    with open(fp, "rb") as f:
                        same = f.read() == data
                    if same:
                        os.utime(fp)
                        return own
                continue
            with open(fp, "wb") as f:
                f.write(data)
            return own
    raise ValueError("There are too many files with that name.")


def clean_uploads(user, needed, days=7):
    """Removes attached files that no chat took over, after some days. needed(name): a saved chat still mentions it."""
    up = nb_dir(user, "_uploads")
    for f in list_files(up):
        fp = os.path.join(up, "files", f["name"])
        try:
            if time.time() - os.path.getmtime(fp) > days * 86400 and not needed(f["name"]):
                os.remove(fp)
        except OSError:
            pass


# ---------- notebooks of a user ----------

DELETED = "-deleted"      # no account's folder: safe_id never begins with a dash


def own_notebook(user, chat):
    """The folder of this chat's own notebook, or None: never a shared one, another chat's, or anything outside the
    account's notebook folder."""
    chat = str(chat or "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{6,78}[A-Za-z0-9]", chat) or safe_id(user, "local") == SHARED:
        return None
    base = os.path.join(ROOT, safe_id(user, "local"))
    path = nb_dir(user, chat)
    if os.path.dirname(path) != base or os.path.basename(path) != chat or not os.path.isdir(path):
        return None
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.join(os.path.realpath(base), chat)):   # a link to elsewhere
        return None
    meta = glance(os.path.join(path, "meta.json"), None)
    if not isinstance(meta, dict) or meta.get("chat") not in (None, "", chat):
        return None
    return path


def delete_notebook(user, chat):
    """Deletes a chat's own notebook with its files and everything the searches kept of it. True when it is gone.
    It is moved away first, so a file that is in use leaves the whole notebook as it was."""
    import meaning
    path = own_notebook(user, chat)
    if not path:
        return False
    with _lock:
        db = reindex(user)
        try:
            texts = [c for (body,) in db.execute("select body from docs where book=?", (path,)).fetchall() for c in meaning.chunks(body)]
            os.makedirs(os.path.join(ROOT, DELETED), exist_ok=True)
            away = os.path.join(ROOT, DELETED, uuid.uuid4().hex)
            os.rename(path, away)
            db.execute("pragma secure_delete=on")
            forget(db, path)
            db.execute("insert into docs(docs) values('optimize')")   # or the words stay in the index's old parts
            db.commit()
        finally:
            db.close()
    meaning.forget(texts)
    shutil.rmtree(away, ignore_errors=True)   # what another program holds now goes with the next daily cleaning
    return True


def empty_deleted():
    shutil.rmtree(os.path.join(ROOT, DELETED), ignore_errors=True)


def is_private(path):
    """A notebook imported from a .reachnb file belongs to its own chat only."""
    return bool(read_json(os.path.join(path, "meta.json"), {}).get("private_to_chat"))


def list_notebooks(user, include_shared=True, here=None, hide_private=False):
    """hide_private: leave out notebooks that belong to another chat only (used for the model's tools)."""
    out = []
    bases = [(os.path.join(ROOT, safe_id(user, "local")), False)]
    if include_shared:
        bases.append((os.path.join(ROOT, SHARED), True))
    for base, shared in bases:
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for n in names:
            p = os.path.join(base, n)
            meta = glance(os.path.join(p, "meta.json"), None)
            if meta is None:
                continue
            if hide_private and meta.get("private_to_chat") and p != here:
                continue
            ent = os.path.join(p, "entries.jsonl")
            mtime = os.path.getmtime(ent) if os.path.exists(ent) else os.path.getmtime(p)
            out.append({"id": n, "name": meta.get("name", n), "shared": shared, "path": p,
                        "entries": len(entries(p)), "searches": len(searches(p)),
                        "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime)), "mtime": mtime})
    out.sort(key=lambda x: -x["mtime"])
    return out


def find_notebook(user, ref, exclude=None):
    ref_l = (ref or "").strip().lower()
    books = [b for b in list_notebooks(user, here=exclude, hide_private=True) if b["path"] != exclude]
    for b in books:
        if b["id"].lower() == ref_l:
            return b
    matches = [b for b in books if ref_l and ref_l in b["name"].lower()]
    return matches[0] if len(matches) == 1 else (matches if matches else None)


def continue_from(src, dst):
    """Copy the source notebook's entries, logs and files into the destination notebook."""
    import shutil
    with _lock:
        src_entries = entries(src)
        dst_entries = entries(dst)
        have = {(e["section"], e["text"]) for e in dst_entries}
        added = 0
        for e in src_entries:
            if (e["section"], e["text"]) not in have:
                dst_entries.append(dict(e))
                added += 1
        # renumber ids that collide
        seen = set()
        for e in dst_entries:
            if e["id"] in seen:
                prefix = e["id"][0]
                n = 1 + max(int(x[1:]) for x in seen if x[0] == prefix and x[1:].isdigit())
                e["id"] = f"{prefix}{n}"
            seen.add(e["id"])
        write_jsonl(os.path.join(dst, "entries.jsonl"), dst_entries)
        for fname in ("searches.jsonl", "opened.jsonl"):
            recs = read_jsonl(os.path.join(src, fname))
            if recs:
                with open(os.path.join(dst, fname), "a", encoding="utf-8") as f:
                    for r in recs:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.makedirs(os.path.join(dst, "files"), exist_ok=True)
        copied = 0
        for f in list_files(src):
            target = os.path.join(dst, "files", f["name"])
            if not os.path.exists(target):
                shutil.copy2(os.path.join(src, "files", f["name"]), target)
                copied += 1
        meta_path = os.path.join(dst, "meta.json")
        meta = read_json(meta_path, {})
        src_meta = read_json(os.path.join(src, "meta.json"), {})
        meta["continued_from"] = src_meta.get("name", os.path.basename(src))
        write_json(meta_path, meta)
    return added, len(read_jsonl(os.path.join(src, "searches.jsonl"))), copied


# ---------- notebook files (.reachnb) ----------
# A whole notebook packed into one zip file, kept outside Reach (for example in Downloads). Dropping it into a chat
# imports it into that chat's notebook only, marked private to that chat.

PACKAGE_EXT = ".reachnb"
_PACKAGE_TOP = ("meta.json", "entries.jsonl", "searches.jsonl", "opened.jsonl", "start-message.txt")
PACKAGE_MAX = 500_000_000


def export_package(src, out_path, start_message=None):
    import zipfile
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for n in _PACKAGE_TOP[:4]:
            p = os.path.join(src, n)
            if os.path.exists(p):
                z.write(p, n)
        for f in list_files(src):
            z.write(os.path.join(src, "files", f["name"]), "files/" + f["name"])
        if start_message:
            z.writestr("start-message.txt", start_message)
    return out_path


def package_info(data):
    """Name and start message of a .reachnb file, checking that it is one."""
    import io, zipfile
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("That file is not a Reach notebook.")
    names = set(z.namelist())
    if "entries.jsonl" not in names:
        raise ValueError("That file is not a Reach notebook (no notebook entries in it).")
    if sum(i.file_size for i in z.infolist()) > PACKAGE_MAX:
        raise ValueError("That notebook is too big to import.")
    try:
        meta = json.loads(z.read("meta.json")) if "meta.json" in names else {}
    except ValueError:
        meta = {}
    start = z.read("start-message.txt").decode("utf-8", "replace") if "start-message.txt" in names else ""
    return meta.get("name") or "Imported notebook", start


def import_package(data, dst, chat=None):
    """Unpack a .reachnb into a temporary folder and copy it into the chat's notebook (dst)."""
    import io, shutil, tempfile, zipfile
    name, start = package_info(data)
    z = zipfile.ZipFile(io.BytesIO(data))
    tmp = tempfile.mkdtemp(prefix="reachnb-")
    try:
        os.makedirs(os.path.join(tmp, "files"))
        for info in z.infolist():
            n = info.filename.replace("\\", "/")
            if info.is_dir():
                continue
            if n in _PACKAGE_TOP[:4]:
                target = os.path.join(tmp, n)
            elif n.startswith("files/") and n.count("/") == 1 and len(n) > 6:
                target = os.path.join(tmp, "files", safe_name(n[6:]))
            else:
                continue                      # anything else in the zip is ignored
            with z.open(info) as s, open(target, "wb") as d:
                shutil.copyfileobj(s, d)
        ensure(dst, chat=chat)
        added, logged, copied = continue_from(tmp, dst)
        with _lock:
            meta_path = os.path.join(dst, "meta.json")
            meta = read_json(meta_path, {})
            meta["private_to_chat"] = True
            meta["imported_file"] = name
            meta["continued_from"] = name
            write_json(meta_path, meta)
        return {"name": name, "start": start, "items": added, "searches": logged, "files": copied}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- search across all notebooks ----------

def _index_db():
    os.makedirs(ROOT, exist_ok=True)
    db = sqlite3.connect(os.path.join(ROOT, "index.db"))
    db.execute("create virtual table if not exists docs using fts5(owner unindexed, book unindexed, kind unindexed, ref unindexed, body)")
    db.execute("create table if not exists stamps(book text primary key, stamp real)")      # up to 1.6.7; its values stay as they are
    db.execute("create table if not exists stamps2(book text primary key, stamp text)")
    return db


def _book_stamp(p):
    """Changes when anything in the notebook does, also when a file is removed or replaced by an older one."""
    parts = []
    for name in ("entries.jsonl", "searches.jsonl", "opened.jsonl", "meta.json"):
        fp = os.path.join(p, name)
        if os.path.exists(fp):
            parts.append((name, os.path.getmtime(fp), os.path.getsize(fp)))
    for f in list_files(p):
        fp = os.path.join(p, "files", f["name"])
        if os.path.exists(fp):
            parts.append((f["name"], os.path.getmtime(fp), os.path.getsize(fp)))
    return hashlib.sha256(repr(parts).encode("utf-8", "replace")).hexdigest()


def forget(db, book):
    db.execute("delete from docs where book=?", (book,))
    db.execute("delete from stamps where book=?", (book,))
    db.execute("delete from stamps2 where book=?", (book,))


def reindex(user):
    db = _index_db()
    owner = safe_id(user, "local")
    for (gone,) in db.execute("select book from stamps union select book from stamps2 union select distinct book from docs").fetchall():
        if not os.path.isdir(gone):
            forget(db, gone)
    for b in list_notebooks(user):
        key = b["path"]
        stamp = _book_stamp(key)
        row = db.execute("select stamp from stamps2 where book=?", (key,)).fetchone()
        if row and row[0] == stamp:
            continue
        db.execute("delete from docs where book=?", (key,))
        own = SHARED if b["shared"] else owner
        name = b["name"]
        for e in entries(key):
            db.execute("insert into docs values(?,?,?,?,?)", (own, key, e["section"], e["id"],
                                                              f"{name}: {e['text']} {e.get('link', '')}"))
        for s in searches(key):
            body = s.get("query", "") + " " + " ".join(f"{r.get('title', '')} {r.get('link', '')}" for r in s.get("results", []))
            db.execute("insert into docs values(?,?,?,?,?)", (own, key, "search", s.get("query", "")[:200], body))
        for f in list_files(key):
            if f["name"].lower().endswith((".md", ".txt", ".json", ".csv", ".html")):
                try:
                    with open(os.path.join(key, "files", f["name"]), encoding="utf-8", errors="replace") as fh:
                        body = fh.read(400000)
                except OSError:
                    continue
                db.execute("insert into docs values(?,?,?,?,?)", (own, key, "file", f["name"], body))
        db.execute("insert or replace into stamps2 values(?,?)", (key, stamp))
    db.commit()
    return db


def book_texts(user, here=None):
    """[(book folder, kind, ref, text)] of the account's own notebooks, long texts in pieces, for search by meaning."""
    import meaning
    db = reindex(user)
    rows = db.execute("select book, kind, ref, body from docs where owner = ?", (safe_id(user, "local"),)).fetchall()
    db.close()
    private = {b: glance(os.path.join(b, "meta.json"), {"private_to_chat": True}).get("private_to_chat") for b in {r[0] for r in rows}}
    return [(book, kind, ref, c) for book, kind, ref, body in rows if not private[book] or book == here for c in meaning.chunks(body)]


def search_meaning(user, query, rank, limit=15, here=None):
    """search_all by words and meaning together; None when search by meaning is off."""
    import meaning
    rows = book_texts(user, here)
    near = rank(query, [r[3] for r in rows]) if rows else None
    if near is None:
        return None
    out, seen = [], set()
    for _, i in meaning.best(query, [r[3] for r in rows], near):
        book, kind, ref, text = rows[i]
        if (book, kind, ref) in seen:
            continue
        seen.add((book, kind, ref))
        meta = glance(os.path.join(book, "meta.json"), {})
        out.append({"notebook": meta.get("name", os.path.basename(book)), "notebook_id": os.path.basename(book), "kind": kind, "ref": ref,
                    "snippet": " ".join(text.split())[:300]})
        if len(out) >= limit:
            break
    return out


def search_all(user, query, limit=15, here=None):
    """Search the account's own notebooks. Shared notebooks, and notebooks private to another chat, are left out."""
    db = reindex(user)
    owner = safe_id(user, "local")
    words = [w for w in _word.findall(query.lower()) if len(w) > 1]
    if not words:
        return []
    match = " OR ".join(f'"{w}"' for w in words)
    rows = db.execute(
        "select book, kind, ref, snippet(docs, 4, '[', ']', ' … ', 18), bm25(docs) as rank "
        "from docs where docs match ? and owner = ? order by rank limit ?",
        (match, owner, limit * 5)).fetchall()
    out = []
    for book, kind, ref, snip, _ in rows:
        meta = glance(os.path.join(book, "meta.json"), {"private_to_chat": True})
        if meta.get("private_to_chat") and book != here:
            continue
        if len(out) >= limit:
            break
        out.append({"notebook": meta.get("name", os.path.basename(book)), "notebook_id": os.path.basename(book),
                    "kind": kind, "ref": ref, "snippet": snip})
    return out
