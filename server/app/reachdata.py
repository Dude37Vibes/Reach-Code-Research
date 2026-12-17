"""Per-account data shared by the gateway and the tool servers: live pages, memory, projects, and chat search.

Everything lives under <data>\\reach-data, one folder per account. Writes go through a temporary file and a rename,
so a half-written file is never read.
"""
import paths  # noqa: E402
import functools, json, os, re, secrets, sqlite3, threading, time

import nbcore

DATA = paths.DATA
DB = os.path.join(DATA, "reach.db")
_lock = nbcore.SharedLock("accounts")


def _whole(change):
    """The function's load, change and save are one step for the gateway and all tool servers."""
    @functools.wraps(change)
    def run(*a, **k):
        with _lock:
            return change(*a, **k)
    return run


def now():
    return time.strftime("%Y-%m-%d %H:%M")


def _uid(user):
    u = re.sub(r"[^A-Za-z0-9._-]+", "-", str(user or "")).strip("-.")
    if not u:
        raise ValueError("no account")
    return u[:40]


def _pid(pid):
    if not re.fullmatch(r"[a-z0-9]{6,24}", str(pid or "")):
        raise ValueError("No such item.")
    return pid


def _read(path, default):
    return nbcore.read_json(path, default)


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    nbcore.write_json(path, obj)


def _newid():
    return secrets.token_hex(5)


# ======================= memory =======================
MEM_MAX_ITEMS = 200
MEM_MAX_TEXT = 500
MEM_BLOCK_MAX = 6000


def _mem_path(user):
    return os.path.join(DATA, "memory", _uid(user) + ".json")


def mem_load(user):
    m = _read(_mem_path(user), None) or {}
    m.setdefault("enabled", True)
    m.setdefault("items", [])
    m.setdefault("next", len(m["items"]) + 1)
    return m


def mem_save(user, m, changed=False):
    """changed: something chats were told before is gone or different, so their saved copy of it is made again."""
    if changed:
        m["rev"] = int(m.get("rev") or 0) + 1
    with _lock:
        _write(_mem_path(user), m)


@_whole
def mem_add(user, text, source="chat", pending=False):
    """pending: the turn had web content, so the item waits for the user's Keep."""
    text = " ".join(str(text or "").split())[:MEM_MAX_TEXT]
    if not text:
        raise ValueError("Give the thing to remember.")
    m = mem_load(user)
    if not m["enabled"]:
        raise ValueError("Memory is turned off for this account (the user can turn it on in the account page).")
    for it in m["items"]:
        if it["text"].lower() == text.lower():
            return it
    if len(m["items"]) >= MEM_MAX_ITEMS:
        raise ValueError(f"Memory is full ({MEM_MAX_ITEMS} items): delete or merge old items first.")
    it = {"id": f"m{m['next']}", "text": text, "added": now(), "updated": now(), "source": source}
    if pending:
        it["pending"] = True
    m["next"] += 1
    m["items"].append(it)
    mem_save(user, m)
    return it


@_whole
def mem_update(user, mid, text, pending=False):
    """pending: the new text waits for the user's Keep; the old text stays in use until then."""
    text = " ".join(str(text or "").split())[:MEM_MAX_TEXT]
    m = mem_load(user)
    for it in m["items"]:
        if it["id"] == mid:
            if not text:
                raise ValueError("Give the new text (or delete the item).")
            if pending and not it.get("pending"):
                it["pending_text"] = text
            else:
                it["text"], it["updated"] = text, now()
            mem_save(user, m, changed=not pending)
            return it
    raise ValueError(f"No memory item {mid}.")


def mem_pending(user):
    """Items and changes waiting for the user's Keep or Discard."""
    out = []
    for it in mem_load(user)["items"]:
        if it.get("pending"):
            out.append({"id": it["id"], "text": it["text"], "kind": "new"})
        elif it.get("pending_text"):
            out.append({"id": it["id"], "text": it["pending_text"], "old": it["text"], "kind": "change"})
    return out


@_whole
def mem_resolve(user, mid, keep):
    m = mem_load(user)
    for it in m["items"]:
        if it["id"] != mid:
            continue
        if it.get("pending"):
            if keep:
                it.pop("pending", None)
                it["updated"] = now()
            else:
                m["items"] = [x for x in m["items"] if x["id"] != mid]
        elif it.get("pending_text"):
            new = it.pop("pending_text")
            if keep:
                it["text"], it["updated"] = new, now()
                m["rev"] = int(m.get("rev") or 0) + 1
        else:
            raise ValueError("Nothing is waiting for that item.")
        mem_save(user, m)
        return True
    raise ValueError(f"No memory item {mid}.")


@_whole
def mem_delete(user, mid):
    m = mem_load(user)
    before = len(m["items"])
    m["items"] = [it for it in m["items"] if it["id"] != mid]
    if len(m["items"]) == before:
        raise ValueError(f"No memory item {mid}.")
    mem_save(user, m, changed=True)


@_whole
def mem_set_enabled(user, on):
    m = mem_load(user)
    m["enabled"] = bool(on)
    mem_save(user, m, changed=True)


@_whole
def mem_clear(user):
    try:
        m = mem_load(user)
    except ValueError:      # damaged (a copy is kept): this is the way out. One that is only in use raises OSError and stays.
        m = {"enabled": True, "next": 1, "rev": int(time.time())}
    m["items"] = []
    mem_save(user, m, changed=True)


def mem_block(user):
    m = mem_load(user)
    if not m["enabled"]:
        return ""
    lines, size = [], 0
    for it in reversed(m["items"]):           # newest first if it has to be cut
        if it.get("pending"):
            continue                           # waiting for the user's Keep
        line = f"- [{it['id']}] {it['text']}"
        if size + len(line) > MEM_BLOCK_MAX:
            break
        lines.append(line)
        size += len(line) + 1
    lines.reverse()
    head = ("What you remember about this user from earlier chats (their memory; they can see and edit it on their account "
            "page). Use it naturally where it helps; don't recite it. When the user tells you something worth keeping for "
            "future chats (a lasting fact, preference, or ongoing project), save it with memory_add; correct outdated items "
            "with memory_update and remove wrong ones with memory_delete. Never save passwords, keys or other secrets. "
            "If the user asks you to forget something, delete it.")
    return head + ("\n" + "\n".join(lines) if lines else "\n(nothing saved yet)")


# ======================= live pages =======================
PAGE_MAX = 2_000_000


def _pages_dir(user):
    return os.path.join(DATA, "pages", _uid(user))


def page_meta(user, pid):
    meta = _read(os.path.join(_pages_dir(user), _pid(pid), "meta.json"), None)
    if not meta:
        raise ValueError("No such page.")
    return meta


def page_save(user, chat, title, html_text, page_id=None, note=""):
    html_text = str(html_text or "")
    if not html_text.strip():
        raise ValueError("Give the page's HTML.")
    if len(html_text.encode("utf-8")) > PAGE_MAX:
        raise ValueError("The page is too big (over 2 MB). Make it smaller.")
    with _lock:
        if page_id:
            meta = page_meta(user, page_id)
        else:
            page_id = _newid()
            meta = {"id": page_id, "title": "", "chat": chat, "created": now(), "versions": []}
        meta["title"] = (str(title or "").strip() or meta.get("title") or "Untitled page")[:120]
        n = len(meta["versions"]) + 1
        d = os.path.join(_pages_dir(user), page_id)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"v{n}.html"), "w", encoding="utf-8") as f:
            f.write(html_text)
        meta["versions"].append({"n": n, "time": now(), "note": str(note or "")[:200], "size": len(html_text), "chat": chat})
        meta["updated"] = now()
        _write(os.path.join(d, "meta.json"), meta)
    return meta


def page_html(user, pid, n=None):
    meta = page_meta(user, pid)
    n = int(n or len(meta["versions"]))
    if not 1 <= n <= len(meta["versions"]):
        raise ValueError("No such version.")
    with open(os.path.join(_pages_dir(user), pid, f"v{n}.html"), encoding="utf-8") as f:
        return f.read(), n, meta


def page_list(user):
    d = _pages_dir(user)
    out = []
    for pid in (os.listdir(d) if os.path.isdir(d) else []):
        meta = nbcore.glance(os.path.join(d, pid, "meta.json"), None)
        if meta:
            out.append(meta)
    out.sort(key=lambda m: m.get("updated", ""), reverse=True)
    return out


def page_delete(user, pid):
    import shutil
    d = os.path.join(_pages_dir(user), _pid(pid))
    if not os.path.isdir(d):
        raise ValueError("No such page.")
    shutil.rmtree(d)


# ======================= projects =======================
PROJ_KNOWLEDGE_MAX = 40_000
TEXT_EXT = (".md", ".txt", ".csv", ".json", ".html", ".xml", ".yaml", ".yml", ".py", ".js", ".ts", ".css", ".sql", ".log")


def _proj_dir(user):
    return os.path.join(DATA, "projects", _uid(user))


def proj_list(user):
    d = _proj_dir(user)
    out = []
    for pid in (os.listdir(d) if os.path.isdir(d) else []):
        meta = nbcore.glance(os.path.join(d, pid, "meta.json"), None)
        if meta:
            out.append(meta)
    out.sort(key=lambda m: m.get("name", "").lower())
    return out


def proj_get(user, pid):
    meta = _read(os.path.join(_proj_dir(user), _pid(pid), "meta.json"), None)
    if not meta:
        raise ValueError("No such project.")
    return meta


def proj_save(user, meta):
    meta["updated"] = now()
    with _lock:
        _write(os.path.join(_proj_dir(user), _pid(meta["id"]), "meta.json"), meta)
    return meta


@_whole
def proj_change(user, pid, change):
    """change(meta) alters the project as it is now."""
    meta = proj_get(user, pid)
    change(meta)
    return proj_save(user, meta)


def proj_create(user, name):
    name = " ".join(str(name or "").split())[:80]
    if not name:
        raise ValueError("Give the project a name.")
    meta = {"id": _newid(), "name": name, "instructions": "", "chats": [], "created": now()}
    os.makedirs(os.path.join(_proj_dir(user), meta["id"], "files"), exist_ok=True)
    return proj_save(user, meta)


def proj_delete(user, pid):
    import shutil
    d = os.path.join(_proj_dir(user), _pid(pid))
    if os.path.isdir(d):
        shutil.rmtree(d)


def proj_for_chat(user, chat):
    if not chat:
        return None
    for p in proj_list(user):
        if chat in p.get("chats", []):
            return p
    return None


@_whole
def proj_set_chat(user, chat, pid):
    if not re.fullmatch(r"[A-Za-z0-9-]{8,80}", str(chat or "")):
        raise ValueError("No chat open.")
    for p in proj_list(user):
        if chat in p.get("chats", []) and p["id"] != pid:
            p["chats"].remove(chat)
            proj_save(user, p)
    if pid:
        p = proj_get(user, pid)
        if chat not in p["chats"]:
            p["chats"].append(chat)
            proj_save(user, p)
        return p
    return None


def proj_files_dir(user, pid):
    return os.path.join(_proj_dir(user), _pid(pid), "files")


def proj_files(user, pid):
    d = proj_files_dir(user, pid)
    out = []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        fp = os.path.join(d, n)
        if os.path.isfile(fp) and not n.endswith(".reach.md"):
            out.append({"name": n, "size": os.path.getsize(fp), "text": _proj_text_path(fp)})
    return out


def _proj_text_path(fp):
    """The readable text of a knowledge file: itself if it is text, else its converted copy (name.reach.md)."""
    if fp.lower().endswith(TEXT_EXT):
        return fp
    conv = fp + ".reach.md"
    return conv if os.path.exists(conv) else None


@_whole
def proj_add_file(user, pid, name, data, to_markdown=None):
    d = proj_files_dir(user, pid)
    os.makedirs(d, exist_ok=True)
    given = os.path.basename(str(name or "").replace("\\", "/"))
    name = nbcore.safe_name(given)
    if name != given:               # another file can end up with the same name; only the same name replaces a file
        stem, ext = os.path.splitext(name)
        for n in range(2, 1000):
            if not os.path.exists(os.path.join(d, name)) or _same(os.path.join(d, name), data):
                break
            tail = f" ({n})" + ext
            name = stem[:120 - len(tail)] + tail
    fp = os.path.join(d, name)
    if os.path.exists(fp + ".reach.md"):
        os.remove(fp + ".reach.md")     # the text of the version before
    with open(fp, "wb") as f:
        f.write(data)
    if to_markdown and not name.lower().endswith(TEXT_EXT):
        try:
            md = to_markdown(data, name)
            with open(fp + ".reach.md", "w", encoding="utf-8") as f:
                f.write(md)
        except Exception:  # noqa: BLE001  (pictures, PDFs and other files are kept for tools, not inlined)
            pass
    return name


def _same(fp, data):
    if os.path.getsize(fp) != len(data):
        return False
    with open(fp, "rb") as f:
        return f.read() == data


def proj_delete_file(user, pid, name):
    fp = os.path.join(proj_files_dir(user, pid), os.path.basename(name))
    for p in (fp, fp + ".reach.md"):
        if os.path.isfile(p):
            os.remove(p)


def proj_block(user, p):
    parts = [f'This chat belongs to the user\'s project "{p["name"]}".']
    if p.get("instructions", "").strip():
        parts.append("Project instructions (follow them in this chat):\n" + p["instructions"].strip())
    files = proj_files(user, p["id"])
    if files:
        budget = PROJ_KNOWLEDGE_MAX
        inlined, listed = [], []
        for f in files:
            text = None
            if f["text"]:
                try:
                    with open(f["text"], encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    text = None
            if text is not None and len(text) <= budget:
                inlined.append(f"=== {f['name']} ===\n{text.strip()}")
                budget -= len(text)
            else:
                listed.append(f"- {f['name']} ({f['size']:,} bytes)")
        parts.append("Project knowledge files. To calculate with one, pass its name in code_run's \"files\"; "
                     "files_read and image_view can open them by name too.")
        if inlined:
            parts.append("\n\n".join(inlined))
        if listed:
            parts.append("Not shown here (too big, or not text):\n" + "\n".join(listed))
    return "\n\n".join(parts)


def proj_file_for_chat(user, chat, name):
    """Path of a project knowledge file for this chat, or None."""
    p = proj_for_chat(user, chat)
    if not p:
        return None
    fp = nbcore.stored(proj_files_dir(user, p["id"]), name)
    return fp if os.path.isfile(fp) else None


# ======================= past chats =======================
def _db():
    con = sqlite3.connect("file:" + DB.replace("\\", "/") + "?mode=ro", uri=True, timeout=10)
    return con


def _msg_text(m):
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return str(c or "")


def _branch(obj):
    """The messages of the chat's current branch, oldest first, without the system message."""
    msgs = {m.get("id"): m for m in obj.get("messages") or []}
    node = (obj.get("conversation") or {}).get("currNode")
    out, seen = [], set()
    while node and node in msgs and node not in seen:
        seen.add(node)
        out.append(msgs[node])
        node = msgs[node].get("parent")
    out.reverse()
    if not out:
        out = sorted(msgs.values(), key=lambda m: int(m.get("timestamp") or 0))
    return [m for m in out if m.get("role") in ("user", "assistant") and _msg_text(m).strip()]


def chat_is_private(user, cid):
    """A chat whose notebook was imported from a .reachnb file is not shown to other chats, nor one whose notebook can't be read."""
    try:
        return nbcore.is_private(nbcore.nb_dir(user, cid))
    except (OSError, ValueError):
        return True


def chat_texts(user, exclude=None):
    """[(id, title, date, messages, role, text)] of the user's earlier chats, long messages in pieces, for search by meaning."""
    import meaning
    con = _db()
    try:
        rows = con.execute("select id, name, last_modified, data from convs where user=? collate nocase", (user,)).fetchall()
    finally:
        con.close()
    out = []
    for cid, name, lm, data in rows:
        if cid == exclude or chat_is_private(user, cid):
            continue
        try:
            obj = json.loads(data)
        except ValueError:
            continue
        msgs = _branch(obj)
        title = name or (obj.get("conversation") or {}).get("name") or "Untitled chat"
        when = time.strftime("%Y-%m-%d", time.localtime((lm or 0) / (1000 if (lm or 0) > 1e11 else 1)))
        parts = [(m["role"], c) for m in msgs for c in meaning.chunks(_msg_text(m), most=12)]
        out += [(cid, title, when, len(msgs), role, f"{title}: {c}") for role, c in parts[:120]]
    return out


def chats_meaning(user, query, rank, exclude=None, limit=8):
    """chats_search by words and meaning together; None when search by meaning is off."""
    import meaning
    rows = chat_texts(user, exclude)
    near = rank(query, [r[5] for r in rows]) if rows else None
    if near is None:
        return None
    hits = {}
    for _, i in meaning.best(query, [r[5] for r in rows], near):
        cid, title, when, n, role, text = rows[i]
        if cid not in hits and len(hits) >= limit:
            continue
        h = hits.setdefault(cid, {"id": cid, "title": title, "date": when, "messages": n, "snippets": []})
        if len(h["snippets"]) < 3:
            h["snippets"].append(f"{role}: {' '.join(text[len(title) + 2:].split())[:340]}")
    return list(hits.values())


def mem_search(user, query, rank, limit=12):
    import meaning
    items = [it for it in mem_load(user)["items"] if not it.get("pending")]
    texts = [it["text"] for it in items]
    return [items[i] for _, i in meaning.best(query, texts, rank(query, texts) if texts else None)[:limit]]


def chats_search(user, query, exclude=None, limit=8):
    words = [w for w in re.findall(r"\w+", str(query or "").lower()) if len(w) > 1]
    if not words:
        raise ValueError("Give words to search for.")
    con = _db()
    try:
        rows = con.execute("select id, name, last_modified, data from convs where user=? collate nocase", (user,)).fetchall()
    finally:
        con.close()
    hits = []
    for cid, name, lm, data in rows:
        if cid == exclude or chat_is_private(user, cid):
            continue
        try:
            obj = json.loads(data)
        except ValueError:
            continue
        msgs = _branch(obj)
        title = name or (obj.get("conversation") or {}).get("name") or "Untitled chat"
        score, snippets = 0, []
        tl = title.lower()
        score += sum(3 for w in words if w in tl)
        for m in msgs:
            t = _msg_text(m)
            tl2 = t.lower()
            found = [w for w in words if w in tl2]
            if not found:
                continue
            score += len(found) + (len(found) == len(words)) * 2
            if len(snippets) < 3:
                i = tl2.find(found[0])
                s = t[max(0, i - 120): i + 220].replace("\n", " ")
                snippets.append(f"{m['role']}: …{s}…")
        if score:
            when = time.strftime("%Y-%m-%d", time.localtime((lm or 0) / (1000 if (lm or 0) > 1e11 else 1)))
            hits.append((score, lm or 0, cid, title, when, len(msgs), snippets))
    hits.sort(key=lambda h: (-h[0], -h[1]))
    return [{"id": h[2], "title": h[3], "date": h[4], "messages": h[5], "snippets": h[6]} for h in hits[:limit]]


def chats_read(user, cid, start=0, count=30, max_chars=24000, here=None):
    if cid != here and chat_is_private(user, cid):
        raise ValueError("No such chat (use chats_search to find its id).")
    con = _db()
    try:
        row = con.execute("select name, last_modified, data from convs where user=? collate nocase and id=?", (user, cid)).fetchone()
    finally:
        con.close()
    if not row:
        raise ValueError("No such chat (use chats_search to find its id).")
    obj = json.loads(row[2])
    msgs = _branch(obj)
    out, size = [], 0
    i = max(0, int(start or 0))
    while i < len(msgs) and len(out) < count:
        m = msgs[i]
        t = _msg_text(m)
        if m["role"] == "assistant":
            t = re.sub(r"(?s)<think>.*?</think>", "", t).strip()
        if size + len(t) > max_chars and out:
            break
        out.append(f"[{i}] {m['role']}: {t[:max_chars]}")
        size += len(t)
        i += 1
    return {"title": row[0] or "Untitled chat", "total": len(msgs), "next": i if i < len(msgs) else None, "messages": out}


# ======================= tool catalog (for tools_search) =======================
# The gateway sends the model a short core set of tools; the rest are listed here and brought in on demand.
def _catalog_path(client):
    return os.path.join(DATA, "tool-catalog-" + ("code" if client == "code" else "chat") + ".json")


def catalog_save(tools, client="chat"):
    """tools: list of OpenAI tool definitions (the full list the page or app sent)."""
    out = []
    for t in tools:
        f = (t or {}).get("function") or {}
        if f.get("name"):
            desc = " ".join(str(f.get("description") or "").split())
            out.append({"name": f["name"], "description": desc[:400]})
    out.sort(key=lambda t: t["name"])
    if nbcore.glance(_catalog_path(client), None) != out:
        with _lock:
            _write(_catalog_path(client), out)


def catalog_load(client="chat"):
    return nbcore.glance(_catalog_path(client), [])


# ======================= skills =======================
# Reusable instruction packs. Each account has its own set (seeded with the starter skills on first use).
SKILL_MAX = 20_000
STARTER_SKILLS = [
    {"name": "plain-writing", "description": "House writing style: use for any text the user will send or publish "
     "(emails, letters, reports, posts, summaries).",
     "body": """# Plain writing
Write so a busy reader understands it on the first read.
- Lead with the point: the answer, request or decision comes in the first sentence.
- Short sentences (aim for under 20 words) and short paragraphs (2-4 sentences).
- Everyday words: "use" not "utilise", "help" not "facilitate", "about" not "approximately".
- Active voice: "We sent the invoice", not "The invoice was sent".
- One idea per paragraph. Lists for three or more parallel items.
- Cut filler: "in order to", "it should be noted that", "basically", "very".
- Be specific: numbers, dates, names and amounts instead of "soon", "some" or "a lot".
- Match the reader: formal for officials and customers, relaxed for friends; never stiff.
- End with the next step when there is one (what, who, by when).
Before giving the text, reread it once and cut anything the reader doesn't need."""},
    {"name": "careful-research", "description": "Research method for questions that need facts from the web: "
     "comparisons, buying decisions, fact checks, 'find out' tasks.",
     "body": """# Careful research
1. Restate the question in one line and list what a complete answer must contain.
2. Save the goal and the user's exact words to the notebook.
3. Plan 3-6 searches from different angles (official sources, independent reviews, forums, recent news).
4. For each claim you will rely on, open the page itself (page_fetch) rather than trusting a snippet.
5. Prefer primary sources: the maker, the law, the paper, the official statistics. Note each source's date.
6. Cross-check every important fact in two independent sources; when sources disagree, say so and explain which you trust and why.
7. Save leads, facts and ruled-out options to the notebook as you go.
8. Answer: the conclusion first, then the supporting facts, each with a numbered source link, then what is still uncertain.
9. Say how confident you are and what would change the answer."""},
    {"name": "review-checklist", "description": "Checklist for reviewing a document, plan, contract, spreadsheet "
     "or piece of code the user gives you.",
     "body": """# Review checklist
Work through every point and report findings, most important first.
1. Purpose: what is it for, and does it achieve that? Anything missing for that purpose?
2. Correctness: wrong facts, numbers that don't add up (recalculate with code_run), broken logic, contradictions.
3. Risks: costs, deadlines, obligations, notice periods, penalties, security or privacy problems.
4. Clarity: unclear wording, undefined terms, ambiguous dates or amounts.
5. Consistency: names, numbers, dates and terms used the same way throughout.
6. Completeness: missing sections, signatures, attachments, error handling, edge cases.
For each finding give: where (section, row, line), what is wrong, why it matters, and a concrete fix.
Finish with a short verdict: ready, ready after small fixes, or needs rework."""},
    {"name": "meeting-notes", "description": "Turn a transcript, rough notes or a long thread into clear meeting "
     "notes with decisions and action items.",
     "body": """# Meeting notes
Produce, in this order:
1. **Summary**: 2-4 sentences on what the meeting was about and its outcome.
2. **Decisions**: each decision as one line.
3. **Action items**: a table with Task, Owner, Due date (write "not set" when unknown; never invent one).
4. **Open questions**: what still needs an answer, and who raised it.
5. **Details**: short bullets per topic, only what someone who missed the meeting needs.
Keep names exactly as written. Don't add anything that isn't in the source."""},
]


def _skills_path(user):
    return os.path.join(DATA, "skills", _uid(user) + ".json")


def _skill_name(name):
    n = re.sub(r"[^a-z0-9-]+", "-", str(name or "").strip().lower()).strip("-")[:40]
    if not n:
        raise ValueError("Give the skill a name (letters, digits and dashes).")
    return n


@_whole
def skills_list(user):
    s = _read(_skills_path(user), None)
    if s is None:
        s = {"items": [dict(x, enabled=True, added=now(), starter=True) for x in STARTER_SKILLS]}
        with _lock:
            _write(_skills_path(user), s)
    return s["items"]


def _skills_write(user, items):
    with _lock:
        _write(_skills_path(user), {"items": items})


def skill_get(user, name):
    n = _skill_name(name)
    for it in skills_list(user):
        if it["name"] == n:
            return it
    raise ValueError(f"No skill called {n}. Skills: " + ", ".join(i["name"] for i in skills_list(user) if i.get("enabled", True)))


@_whole
def skill_save(user, name, description, body, old_name=None, enabled=True):
    n = _skill_name(name)
    description = " ".join(str(description or "").split())[:300]
    body = str(body or "").replace("\r\n", "\n").strip()
    if not description:
        raise ValueError("Give a short description: it tells the model when to use the skill.")
    if not body:
        raise ValueError("The skill has no instructions.")
    if len(body) > SKILL_MAX:
        raise ValueError(f"The instructions are too long (limit {SKILL_MAX:,} characters).")
    items = skills_list(user)
    old = _skill_name(old_name) if old_name else n
    for it in items:
        if it["name"] == n and n != old:
            raise ValueError(f"There is already a skill called {n}.")
    for it in items:
        if it["name"] == old:
            it.update(name=n, description=description, body=body, enabled=bool(enabled), updated=now())
            break
    else:
        if len(items) >= 100:
            raise ValueError("You have 100 skills: delete some first.")
        items.append({"name": n, "description": description, "body": body, "enabled": bool(enabled), "added": now()})
    _skills_write(user, items)
    return n


@_whole
def skill_delete(user, name):
    n = _skill_name(name)
    items = [it for it in skills_list(user) if it["name"] != n]
    _skills_write(user, items)


def skills_block(user):
    items = [it for it in skills_list(user) if it.get("enabled", True)]
    if not items:
        return ""
    lines = "\n".join(f"- {it['name']}: {it['description']}" for it in items)
    return ("Skills (the user's instruction packs). When a task matches a skill's description, call skills_load with its "
            "name FIRST and follow those instructions for the task:\n" + lines)


# ======================= scheduled tasks =======================
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _sched_path(user):
    return os.path.join(DATA, "schedules", _uid(user) + ".json")


def sched_list(user):
    return (_read(_sched_path(user), None) or {"items": []})["items"]


_skipped = set()      # schedule files that were named in the log


def sched_all():
    """Every account's tasks: [(user, task)]. One account's damaged file doesn't stop the others' tasks; nothing read here is written back."""
    out = []
    d = os.path.join(DATA, "schedules")
    if os.path.isdir(d):
        for fn in os.listdir(d):
            if fn.endswith(".json"):
                try:
                    items = (_read(os.path.join(d, fn), None) or {"items": []})["items"]
                    _skipped.discard(fn)
                except (OSError, ValueError, KeyError, TypeError) as e:
                    if fn not in _skipped:
                        print(f"scheduled tasks: {fn} is left out: {e}", flush=True)
                        _skipped.add(fn)
                    continue
                out += [(fn[:-5], t) for t in items]
    return out


def _sched_write(user, items):
    with _lock:
        _write(_sched_path(user), {"items": items})


def sched_next(t, after=None):
    """Next run time (epoch seconds) for a task, or None when it will not run again."""
    after = after or time.time()
    try:
        hh, mm = [int(x) for x in str(t.get("time") or "08:00").split(":")[:2]]
    except ValueError:
        hh, mm = 8, 0
    kind = t.get("repeat")
    if kind == "once":
        try:
            ts = time.mktime(time.strptime(f"{t.get('date')} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M"))
        except (ValueError, OverflowError):
            return None
        return None if t.get("last_run") else ts      # a one-time task missed while Reach was off runs at start
    lt = time.localtime(after)
    if kind == "6h":            # a watch: at the time given and every 6 hours from it, by the wall clock (also on the day it changes)
        for k in range(0, 12):
            ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - 1, hh + 6 * k, mm, 0, 0, 0, -1))
            if ts > after:
                return ts
        return after + 6 * 3600
    for add in range(0, 8):
        day = time.localtime(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + add, hh, mm, 0, 0, 0, -1)))
        ts = time.mktime(day)
        if ts <= after:
            continue
        if kind == "weekly" and day.tm_wday != int(t.get("day") or 0):
            continue
        if kind == "weekdays" and day.tm_wday > 4:
            continue
        return ts
    return None


@_whole
def sched_save(user, task):
    items = sched_list(user)
    name = " ".join(str(task.get("name") or "").split())[:80]
    prompt = str(task.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("Write what Reach should do.")
    if len(prompt) > 8000:
        raise ValueError("The instructions are too long (limit 8,000 characters).")
    repeat = task.get("repeat")
    if repeat not in ("once", "daily", "weekdays", "weekly"):
        raise ValueError("Choose when it runs.")
    if not re.fullmatch(r"\d{1,2}:\d{2}", str(task.get("time") or "")):
        raise ValueError("Give a time like 07:30.")
    if repeat == "once" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(task.get("date") or "")):
        raise ValueError("Give the date for a one-time task.")
    kind = task.get("kind") if task.get("kind") in ("chat", "research") else "chat"
    t = {"id": task.get("id") or _newid(), "name": name or prompt[:60], "prompt": prompt, "kind": kind,
         "repeat": repeat, "time": task["time"], "day": int(task.get("day") or 0), "date": task.get("date") or "",
         "hours": max(0.25, min(12.0, float(task.get("hours") or 1))), "enabled": bool(task.get("enabled", True))}
    old = next((x for x in items if x["id"] == t["id"]), None)
    if old and old.get("kind") == "watch":
        raise ValueError("Change a watch in its own form.")
    if old:
        for k in ("last_run", "last_status", "last_chat", "runs"):
            if k in old:
                t[k] = old[k]
        if repeat == "once" and (old.get("date"), old.get("time")) != (t["date"], t["time"]):
            t.pop("last_run", None)
        items[items.index(old)] = t
    else:
        if len(items) >= 50:
            raise ValueError("You have 50 scheduled tasks: delete some first.")
        items.append(t)
    t["next_run"] = sched_next(t) if t["enabled"] else None
    if repeat == "once" and t["enabled"] and not t.get("last_run") and (t["next_run"] or 0) < time.time() - 60:
        raise ValueError("That date and time has already passed.")
    _sched_write(user, items)
    return t


@_whole
def sched_update(user, tid, **changes):
    items = sched_list(user)
    for t in items:
        if t["id"] == tid:
            t.update(changes)
            t["next_run"] = sched_next(t) if t.get("enabled", True) else None
            _sched_write(user, items)
            return t
    raise ValueError("No such scheduled task.")


@_whole
def sched_delete(user, tid):
    _sched_write(user, [t for t in sched_list(user) if t["id"] != tid])


# ======================= notices (shown on the chat page) =======================
def _notice_path(user):
    return os.path.join(DATA, "notices", _uid(user) + ".json")


def notice_add(user, text, link=""):
    with _lock:
        items = (_read(_notice_path(user), None) or {"items": []})["items"][-49:]
        items.append({"id": _newid(), "text": str(text)[:300], "link": link, "time": now(), "seen": False})
        _write(_notice_path(user), {"items": items})


def notices(user, unseen_only=True):
    items = (_read(_notice_path(user), None) or {"items": []})["items"]
    return [n for n in items if not (unseen_only and n.get("seen"))]


def notice_seen(user, nid):
    with _lock:
        items = (_read(_notice_path(user), None) or {"items": []})["items"]
        for n in items:
            if nid in (n["id"], "all"):
                n["seen"] = True
        _write(_notice_path(user), {"items": items})