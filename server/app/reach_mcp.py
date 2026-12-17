"""Reach tool servers (MCP over stdio, standard library only).

Run with one of:  notebook | files | image | archive | reddit | sources | assets | jobs
The gateway adds the chat's identity to every call as the hidden "_ctx" argument,
so each chat reads and writes only its own notebook.
"""
import base64, json, os, re, sys, time, traceback, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402
import nbcore  # noqa: E402
import officeconv  # noqa: E402

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
DATA_DIR = paths.DATA
PAGE = 12000


class ToolError(Exception):
    pass


def http_get(url, accept="application/json", limit=20_000_000, timeout=40, headers=None):
    # Every tool download goes through netguard.safe_get: public addresses only, each redirect checked, and the
    # connection made to the checked address (second layer behind the gateway's check).
    import netguard
    h = {"User-Agent": UA, "Accept": accept}
    h.update(headers or {})
    try:
        return netguard.safe_get(url, headers=h, limit=limit, timeout=timeout)
    except netguard.Refused as e:
        raise ToolError(str(e))
    except ValueError as e:
        raise ToolError(str(e))


def get_json(url, **kw):
    data, _, _ = http_get(url, **kw)
    return json.loads(data.decode("utf-8", "replace"))


def ctx_of(args):
    ctx = args.pop("_ctx", None) or {}
    if isinstance(ctx, str):
        try:
            ctx = json.loads(ctx)
        except ValueError:
            ctx = {}
    user = ctx.get("user") or "local"
    chat = ctx.get("chat") or "unsorted"
    path = nbcore.nb_dir(user, chat)
    nbcore.ensure(path, ctx.get("chat_name") or ("Unsorted" if chat == "unsorted" else None), chat)
    return user, chat, path


def page_text(text, offset=0, size=PAGE):
    offset = max(0, int(offset or 0))
    part = text[offset:offset + size]
    if offset + size < len(text):
        part += f"\n\n[Showing characters {offset}-{offset + len(part)} of {len(text)}. Call again with offset={offset + size} for more.]"
    return part


# ======================= notebook =======================

SEC_HELP = "lead, ruled_out, fact, next_step, tried, goal, details (user's words, verbatim), correction, answer, note"

NOTEBOOK_TOOLS = [
    ("read", "Read this chat's research notebook: goal, the user's details word for word, leads, ruled-out items, facts and next steps, each with an id like [L3]. Read it at the start of work and after every compaction.",
     {"section": {"type": "string", "description": "Optional: read only one section (" + SEC_HELP + ")"},
      "offset": {"type": "integer", "description": "Character offset for long notebooks"}}, []),
    ("add", "Save one item to this chat's notebook right away, as soon as you find it: a lead, a ruled-out candidate (with the reason), a fact, a next step, or the user's own words.",
     {"section": {"type": "string", "description": SEC_HELP},
      "text": {"type": "string", "description": "The item. For leads say what matches and what is unconfirmed; for ruled_out give the reason."},
      "link": {"type": "string", "description": "Optional source link"}}, ["section", "text"]),
    ("update", "Change an existing notebook item by its id: edit the text, add a link, or move it to another section (for example a lead that turned out wrong goes to ruled_out with a reason).",
     {"id": {"type": "string", "description": "Item id, like L3"}, "text": {"type": "string"},
      "section": {"type": "string", "description": "New section"}, "link": {"type": "string"},
      "reason": {"type": "string", "description": "Reason to append, for example why it was ruled out"}}, ["id"]),
    ("remove", "Delete a notebook item by id (only for mistakes; move wrong leads to ruled_out instead).",
     {"id": {"type": "string"}}, ["id"]),
    ("check_searched", "Check the automatic search log before searching or opening a link: shows similar searches already run in this chat (and their top results) and whether a link was already seen, opened or noted.",
     {"query": {"type": "string", "description": "The search you are about to run"},
      "url": {"type": "string", "description": "A link you are about to open"}}, []),
    ("search_all", "Search every notebook from all past chats and projects (leads, facts, searches, saved files) for a word or name. Use when something might have been found before in another chat.",
     {"query": {"type": "string"}}, ["query"]),
    ("list", "List all notebooks (one per chat, plus shared ones) with their names.", {}, []),
    ("continue_from", "Start this chat from an earlier notebook: copies its leads, ruled-out items, facts, search log and files into this chat's notebook (the earlier one is not changed). Use when the user asks to continue earlier work.",
     {"notebook": {"type": "string", "description": "Name (or part of it) or id from notebook_list"}}, ["notebook"]),
]


def notebook_call(name, args):
    user, chat, path = ctx_of(args)
    if name == "read":
        return page_text(nbcore.render(path, args.get("section") or None), args.get("offset", 0))
    if name == "add":
        if not (args.get("text") or "").strip():
            raise ToolError("text is empty")
        e = nbcore.add_entry(path, args.get("section"), args["text"], args.get("link"))
        return f"Saved as [{e['id']}] in {e['section']}."
    if name == "update":
        e = nbcore.update_entry(path, args["id"], args.get("text"), args.get("section"), args.get("link"), args.get("reason"))
        return f"Updated [{e['id']}] ({e['section']}): {e['text'][:200]}" if e else f"No item with id {args['id']}."
    if name == "remove":
        return "Removed." if nbcore.delete_entry(path, args["id"]) else f"No item with id {args['id']}."
    if name == "check_searched":
        return nbcore.check_searched(path, args.get("query"), args.get("url"))
    if name == "search_all":
        hits = nbcore.search_meaning(user, args["query"], near, here=path)
        if hits is None:
            hits = nbcore.search_all(user, args["query"], here=path)
        if not hits:
            return "Nothing found in any notebook."
        return "\n".join(f"- [{h['notebook']}] ({h['kind']} {h['ref']}): {h['snippet']}" for h in hits)
    if name == "list":
        books = nbcore.list_notebooks(user, here=path, hide_private=True)
        if not books:
            return "No notebooks yet."
        here = os.path.basename(path)
        return "\n".join(f"- {b['name']} (id {b['id']}{', shared' if b['shared'] else ''}{', THIS CHAT' if b['id'] == here and not b['shared'] else ''}): "
                         f"{b['entries']} items, {b['searches']} searches, updated {b['modified']}" for b in books)
    if name == "continue_from":
        found = nbcore.find_notebook(user, args["notebook"], exclude=path)
        if not found:
            raise ToolError("No notebook matches that name. Use notebook_list to see them.")
        if isinstance(found, list):
            return "Several notebooks match; use the id:\n" + "\n".join(f"- {b['name']} (id {b['id']})" for b in found)
        added, logged, copied = nbcore.continue_from(found["path"], path)
        return (f"Continued from '{found['name']}': copied {added} notebook items, {logged} logged searches and {copied} files. "
                "Read the notebook now with notebook_read.")
    raise ToolError(f"Unknown tool {name}")


# ======================= files =======================

FILES_TOOLS = [
    ("save", "Save a draft or other text file (story, script, outline, report, list) into this chat's project files, so it can be reread, revised and opened by the user on any device. Overwrites unless append is true.",
     {"name": {"type": "string", "description": "File name, for example chapter-1.md"},
      "content": {"type": "string"}, "append": {"type": "boolean", "description": "Add to the end instead of replacing"}},
     ["name", "content"]),
    ("read", "Read a saved file from this chat's project files.",
     {"name": {"type": "string"}, "offset": {"type": "integer", "description": "Character offset for long files"}}, ["name"]),
    ("list", "List the files saved in this chat's project (drafts, seeded files, pictures).", {}, []),
]


def file_text(fp):
    """The readable text of a file: Office files converted, other files that aren't text refused."""
    short = os.path.basename(fp)
    if fp.lower().endswith((".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm", ".doc", ".xls", ".ppt")):
        made = fp + ".reach.md"
        if os.path.isfile(made) and os.path.getmtime(made) >= os.path.getmtime(fp):
            fp = made
        else:
            with open(fp, "rb") as f:
                try:
                    return officeconv.to_markdown(f.read(), short)
                except officeconv.ConvertError as e:
                    raise ToolError(f"{short}: {e}")
    with open(fp, "rb") as f:
        data = f.read()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    if b"\0" in data[:8000] or data.startswith(b"%PDF"):
        raise ToolError(f"{short} isn't a text file. Work with it in code_run, with its name in \"files\".")
    return data.decode("utf-8-sig", "replace")


def files_call(name, args):
    user, chat, path = ctx_of(args)
    if name == "save":
        fp = nbcore.stored(os.path.join(path, "files"), args["name"])      # a file from before 1.6.9 may have another name on the disk
        mode = "a" if args.get("append") else "w"
        with open(fp, mode, encoding="utf-8") as f:
            f.write(args.get("content", ""))
        return f"Saved {os.path.basename(fp)} ({os.path.getsize(fp)} bytes)."
    if name == "read":
        fp = find_file(user, chat, path, args["name"])
        if not os.path.exists(fp):
            raise ToolError("No such file. Use files_list.")
        if fp.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")):
            return "That is a picture: look at it with image_view."
        return page_text(file_text(fp), args.get("offset", 0))
    if name == "list":
        files = nbcore.list_files(path)
        out = "\n".join(f"- {f['name']} ({f['size']} bytes, {f['modified']})" for f in files) or "No files in this chat yet."
        try:
            proj = reachdata.proj_for_chat(user, chat)
        except ValueError:
            proj = None
        if proj:
            pf = reachdata.proj_files(user, proj["id"])
            out += (f"\n\nKnowledge files of the project \"{proj['name']}\" (usable by name too):\n" +
                    ("\n".join(f"- {f['name']} ({f['size']} bytes)" for f in pf) or "(none)"))
        return out
    raise ToolError(f"Unknown tool {name}")


# ======================= image =======================

IMAGE_TOOLS = [
    ("view", "Look at a picture: a link to an image on the web (a cover, box art, photo), or the name of a picture in this chat's project files (see files_list). The picture is shown to you so you can describe it and compare it with what the user described.",
     {"source": {"type": "string", "description": "Image URL, or a file name from files_list"},
      "save_as": {"type": "string", "description": "Optional: also save the web image into the project files under this name"}},
     ["source"]),
]

MAGIC = [(b"\x89PNG", "image/png"), (b"\xff\xd8", "image/jpeg"), (b"GIF8", "image/gif"), (b"RIFF", "image/webp"), (b"BM", "image/bmp")]


def image_call(name, args):
    user, chat, path = ctx_of(args)
    src = (args.get("source") or "").strip()
    if not src:
        raise ToolError("Give a source.")
    if re.match(r"^https?://", src, re.I):
        data, ctype, final = http_get(src, accept="image/avif,image/webp,image/png,image/jpeg,*/*", limit=15_000_000)
    else:
        fp = find_file(user, chat, path, src)
        if not os.path.exists(fp):
            raise ToolError("No such file in this chat's project. Use files_list, or give an image link.")
        with open(fp, "rb") as f:
            data = f.read()
        ctype, final = "", src
    mime = next((m for sig, m in MAGIC if data.startswith(sig)), None)
    if not mime:
        if ctype.startswith("image/") and "svg" not in ctype:
            mime = ctype.split(";")[0]
        else:
            raise ToolError(f"That link did not return a picture (got {ctype or 'unknown type'}). If it is a web page, open it with the browser and use the picture's own link.")
    b64 = base64.b64encode(data).decode()
    if args.get("save_as") and re.match(r"^https?://", src, re.I):
        final += ", saved as " + nbcore.keep_file(path, args["save_as"], data)      # a different file with that name stays
    return f"Picture from {final} ({len(data)} bytes, {mime}):\ndata:{mime};base64,{b64}"


# ======================= archive =======================

ARCHIVE_TOOLS = [
    ("search", "Search the Internet Archive (archive.org) catalog: scanned magazines, catalogs, books, videos, old websites' collections, software, audio. Supports archive.org query syntax (title:, subject:, creator:, AND/OR, quotes).",
     {"query": {"type": "string"},
      "mediatype": {"type": "string", "description": "Optional: texts, movies, audio, image, software, collection"},
      "year_from": {"type": "integer"}, "year_to": {"type": "integer"},
      "page": {"type": "integer", "description": "Result page, 25 per page"}}, ["query"]),
    ("fulltext", "Search INSIDE the text of scanned books, magazines and catalogs on archive.org (the OCR text of every page), which normal search engines do not index. Use exact phrases in quotes.",
     {"query": {"type": "string"}, "page": {"type": "integer"}}, ["query"]),
    ("item", "Open one archive.org item by identifier: its details, its files (including page or cover images you can look at with image_view), and its scanned text. Give find to get only the passages that mention a word.",
     {"identifier": {"type": "string", "description": "The id from archive.org/details/<id>"},
      "find": {"type": "string", "description": "Optional words to find in the scanned text (comma-separated for several)"},
      "offset": {"type": "integer", "description": "Character offset into the text when not using find"}}, ["identifier"]),
]


def archive_call(name, args):
    ctx_of(args)
    if name == "search":
        q = args["query"]
        if args.get("mediatype"):
            q = f"({q}) AND mediatype:{args['mediatype']}"
        if args.get("year_from") or args.get("year_to"):
            q = f"({q}) AND year:[{args.get('year_from') or 1800} TO {args.get('year_to') or 2100}]"
        params = [("q", q), ("rows", "25"), ("page", str(args.get("page") or 1)), ("output", "json")]
        for fl in ("identifier", "title", "mediatype", "year", "creator", "description", "collection"):
            params.append(("fl[]", fl))
        d = get_json("https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params))
        docs = d.get("response", {}).get("docs", [])
        total = d.get("response", {}).get("numFound", 0)
        if not docs:
            return "No results."
        lines = [f"{total} results (page {args.get('page') or 1}):"]
        for x in docs:
            desc = x.get("description", "")
            desc = " ".join(desc) if isinstance(desc, list) else str(desc)
            desc = re.sub(r"<[^>]+>", " ", desc)
            desc = re.sub(r"\s+", " ", desc)[:220]
            lines.append(f"- {x.get('title', x['identifier'])} ({x.get('mediatype', '')}, {x.get('year', '')}) "
                         f"https://archive.org/details/{x['identifier']}\n  {desc}")
        return "\n".join(lines)
    if name == "fulltext":
        url = ("https://archive.org/services/search/beta/page_production/?" + urllib.parse.urlencode(
            {"user_query": args["query"], "hits_per_page": "20", "page": str(args.get("page") or 1),
             "service_backend": "fts"}))
        d = get_json(url)
        hits = (d.get("response", {}).get("body", {}).get("hits", {}) or {})
        items = hits.get("hits", [])
        if not items:
            return "No matches inside scanned texts."
        lines = [f"{hits.get('total', len(items))} texts mention it (page {args.get('page') or 1}):"]
        for h in items:
            f = h.get("fields", {})
            hl = (h.get("highlight", {}) or {}).get("text", "")
            snip = " … ".join(hl[:3]) if isinstance(hl, list) else str(hl)
            snip = re.sub(r"\s+", " ", snip.replace("{{{", "*").replace("}}}", "*"))[:600]
            ident = f.get("identifier", "")
            lines.append(f"- {f.get('title', ident)} ({f.get('year', '')}) https://archive.org/details/{ident}\n  {snip}")
        return "\n".join(lines)
    if name == "item":
        ident = args["identifier"].strip().split("/details/")[-1].strip("/")
        meta = get_json(f"https://archive.org/metadata/{urllib.parse.quote(ident)}")
        if not meta or "metadata" not in meta:
            raise ToolError("No such item.")
        m = meta["metadata"]
        files = meta.get("files", [])
        desc = m.get("description", "")
        desc = " ".join(desc) if isinstance(desc, list) else str(desc)
        desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", desc))[:1500]
        out = [f"{m.get('title', ident)} — https://archive.org/details/{ident}",
               f"Type: {m.get('mediatype', '')}  Date: {m.get('date', m.get('year', ''))}  Creator: {m.get('creator', '')}",
               f"Description: {desc}"]
        pics = [f for f in files if f.get("name", "").lower().endswith((".jpg", ".jpeg", ".png", ".gif")) and "thumb" not in f.get("name", "").lower()]
        if pics:
            out.append("Pictures (look with image_view): " + ", ".join(
                f"https://archive.org/download/{ident}/{urllib.parse.quote(p['name'])}" for p in pics[:15]))
        others = [f["name"] for f in files if f.get("source") == "original"][:20]
        if others:
            out.append("Original files: " + ", ".join(others))
        txt = next((f["name"] for f in files if f.get("name", "").endswith("_djvu.txt")), None) or \
            next((f["name"] for f in files if f.get("name", "").lower().endswith(".txt") and f.get("size") and int(f["size"]) > 500), None)
        if not txt:
            out.append("No scanned text in this item.")
            return "\n".join(out)
        try:
            data, _, _ = http_get(f"https://archive.org/download/{ident}/{urllib.parse.quote(txt)}", accept="text/plain", limit=60_000_000)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                out.append("The scanned text of this item is restricted (a borrow-only book). archive_fulltext snippets "
                           "still show the matching passages; the item page can be opened with the browser.")
                return "\n".join(out)
            raise
        text = data.decode("utf-8", "replace")
        if args.get("find"):
            terms = [t.strip() for t in args["find"].split(",") if t.strip()]
            snippets = []
            low = text.lower()
            for t in terms:
                start = 0
                while len(snippets) < 25:
                    i = low.find(t.lower(), start)
                    if i < 0:
                        break
                    a, b = max(0, i - 350), min(len(text), i + 350)
                    snippets.append(f"[{t} at {i}] …{re.sub(chr(10) + '+', ' / ', text[a:b])}…")
                    start = i + len(t)
            out.append(f"Scanned text: {len(text)} characters. Passages found: {len(snippets)}")
            out.extend(snippets or ["None of those words appear in the scanned text."])
            return "\n".join(out)
        out.append("Scanned text:")
        out.append(page_text(text, args.get("offset", 0)))
        return "\n".join(out)
    raise ToolError(f"Unknown tool {name}")


# ======================= reddit =======================

REDDIT_TOOLS = [
    ("search", "Search Reddit posts or comments, including old, archived and many deleted ones (from public Reddit archives), for example identification requests in r/tipofmytongue or questions in hobby and expert subreddits.",
     {"query": {"type": "string"}, "subreddit": {"type": "string", "description": "Optional, without r/"},
      "kind": {"type": "string", "description": "posts (default) or comments"},
      "limit": {"type": "integer", "description": "Up to 50"}}, ["query"]),
    ("thread", "Read a whole Reddit thread: the post and its comments (from the archive, so removed comments may still show).",
     {"link": {"type": "string", "description": "Thread link or post id"}}, ["link"]),
]


def _ts(t):
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(int(t)))
    except (TypeError, ValueError):
        return ""


def reddit_call(name, args):
    ctx_of(args)
    if name == "search":
        kind = "comment" if (args.get("kind") or "").startswith("comment") else "submission"
        limit = max(1, min(50, int(args.get("limit") or 25)))
        p = {"q": args["query"], "size": str(limit)}
        if args.get("subreddit"):
            p["subreddit"] = args["subreddit"].replace("r/", "").strip("/")
        items, source, pp_down = [], "pullpush", False
        try:   # 20 s: when the archive is overloaded it answers 503 only after a minute or more
            items = get_json(f"https://api.pullpush.io/reddit/search/{kind}/?" + urllib.parse.urlencode(p), timeout=20).get("data", [])
        except Exception as e:  # noqa: BLE001
            source, pp_down = f"pullpush failed ({e})", True
        if not items and p.get("subreddit"):
            ep = "comments" if kind == "comment" else "posts"
            q = {"query" if kind == "submission" else "body": args["query"], "subreddit": p["subreddit"], "limit": str(min(limit, 100))}
            for attempt in range(3):
                try:
                    items = get_json(f"https://arctic-shift.photon-reddit.com/api/{ep}/search?" + urllib.parse.urlencode(q)).get("data", []) or []
                    source = "arctic-shift"
                    break
                except urllib.error.HTTPError as e:
                    if e.code == 422 and attempt < 2:  # the archive asks to slow down
                        time.sleep(4)
                        continue
                    source += f"; arctic-shift failed ({e})"
                    break
                except Exception as e:  # noqa: BLE001
                    source += f"; arctic-shift failed ({e})"
                    break
        if not items and not pp_down and " " in args["query"].strip():   # no second try once the archive has failed
            p["q"] = " | ".join(args["query"].split())  # any of the words
            try:
                items = get_json(f"https://api.pullpush.io/reddit/search/{kind}/?" + urllib.parse.urlencode(p), timeout=20).get("data", [])
                source = "pullpush, any of the words"
            except Exception:  # noqa: BLE001
                pass
        if not items:
            return f"No Reddit results ({source}). Try other words, a subreddit, or web_search with site:reddit.com."
        lines = [f"{len(items)} Reddit {'comments' if kind == 'comment' else 'posts'} (source: {source}):"]
        for x in items:
            link = "https://www.reddit.com" + x["permalink"] if x.get("permalink") else ""
            if kind == "submission":
                body = re.sub(r"\s+", " ", x.get("selftext") or "")[:350]
                lines.append(f"- r/{x.get('subreddit')} {_ts(x.get('created_utc'))}: {x.get('title')} ({x.get('num_comments', '?')} comments) {link}\n  {body}")
            else:
                body = re.sub(r"\s+", " ", x.get("body") or "")[:450]
                lines.append(f"- r/{x.get('subreddit')} {_ts(x.get('created_utc'))} u/{x.get('author')}: {body} {link}")
        return "\n".join(lines)
    if name == "thread":
        m = re.search(r"comments/([a-z0-9]+)", args["link"]) or re.match(r"^(?:t3_)?([a-z0-9]{4,10})$", args["link"].strip())
        if not m:
            raise ToolError("Give a reddit thread link or post id.")
        pid = m.group(1)
        out = []
        post = None
        try:
            post = (get_json(f"https://api.pullpush.io/reddit/search/submission/?ids={pid}").get("data") or [None])[0]
        except Exception:  # noqa: BLE001
            pass
        comments = []
        try:
            comments = get_json(f"https://api.pullpush.io/reddit/search/comment/?link_id={pid}&size=100").get("data", [])
        except Exception:  # noqa: BLE001
            pass
        if not post and not comments:
            try:
                d = get_json(f"https://arctic-shift.photon-reddit.com/api/posts/ids?ids={pid}")
                post = (d.get("data") or [None])[0]
                comments = get_json(f"https://arctic-shift.photon-reddit.com/api/comments/tree?link_id={pid}&limit=200").get("data", [])
            except Exception as e:  # noqa: BLE001
                raise ToolError(f"Could not load that thread from the archives ({e}). Try page_fetch or the browser on the link.")
        if post:
            out.append(f"r/{post.get('subreddit')} {_ts(post.get('created_utc'))} u/{post.get('author')}: {post.get('title')}\n{post.get('selftext', '')}\n{post.get('url', '')}")
        flat = []

        def walk(c, depth=0):
            d = c.get("data", c) if isinstance(c, dict) else {}
            if d.get("body"):
                flat.append(("  " * depth) + f"- u/{d.get('author')} {_ts(d.get('created_utc'))}: {re.sub(chr(10) + '+', ' / ', d['body'])}")
            for ch in (d.get("children") or []):
                walk(ch, depth + 1)
            rep = d.get("replies")
            if isinstance(rep, dict):
                for ch in rep.get("data", {}).get("children", []):
                    walk(ch, depth + 1)
        for c in comments:
            walk(c)
        out.append(f"{len(flat)} comments:")
        out.extend(flat)
        return page_text("\n".join(out), 0, 20000)
    raise ToolError(f"Unknown tool {name}")


# ======================= jobs =======================

JOBS_TOOLS = [
    ("start", "Start a long research job that runs in the background (for example overnight) using this chat's notebook. Give clear instructions. The job saves everything it finds to this chat's notebook; while it runs, the chat is slower because the model is busy.",
     {"instructions": {"type": "string", "description": "What the job should research and what to look for"},
      "hours": {"type": "number", "description": "How long it may run, 0.5 to 12 hours (default 8)"}}, ["instructions"]),
    ("status", "Show the background research jobs: running or finished, time used, searches run, and the latest progress.", {}, []),
    ("stop", "Stop this chat's running background research job.", {}, []),
    ("watch", "Watch a web page or topic on a schedule; the user gets a notice only when something that matters changes.",
     {"what": {"type": "string", "description": "Page address or topic"},
      "matters": {"type": "string", "description": "What counts as a change (optional)"},
      "every": {"type": "string", "enum": ["6h", "daily", "weekdays", "weekly"]}}, ["what"]),
]


def internal(path, payload, timeout=30):
    with open(os.path.join(DATA_DIR, "internal.key"), encoding="utf-8") as f:
        key = f.read().strip()
    try:
        with open(os.path.join(DATA_DIR, "gateway.port"), encoding="utf-8") as f:
            port = int(f.read())
    except (OSError, ValueError):
        port = 8080
    req = urllib.request.Request(f"http://127.0.0.1:{port}/reach/internal/" + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "X-Reach-Internal": key}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def near(query, texts):
    """How near each text is in meaning, or None when that search is off or not answering (words still work)."""
    try:
        return internal("rank", {"query": query, "texts": texts}, 15).get("scores")
    except (OSError, ValueError):
        return None


def jobs_call(name, args):
    raw_ctx = args.get("_ctx") or {}
    user, chat, path = ctx_of(args)
    if name == "watch":
        import watch
        return watch.add_from_chat(user, args)
    payload = {"ctx": raw_ctx if isinstance(raw_ctx, dict) else {}, "user": user, "chat": chat}
    if name == "start":
        payload.update(instructions=args["instructions"], hours=args.get("hours") or 8)
    res = internal(f"jobs/{name}", payload)
    return res.get("message") or json.dumps(res, ensure_ascii=False)


# ======================= code sandbox =======================
# One Docker container per chat (image reach-sandbox:1, built by build-sandbox.ps1 when Reach starts and it isn't there):
# no network, no host folders, read-only system, memory/CPU/process limits, private /work that is
# wiped when the container is removed after an hour without use. Files the code writes are copied
# into the chat's files, so they can be shown (charts) or downloaded (documents).

import hashlib, shutil, subprocess, threading  # noqa: E402

DOCKER = paths.DOCKER
SB_IMAGE = "reach-sandbox:1"
SB_IDLE = 3600
SB_STOP_AT = 5_000_000      # bytes a run may print before it is stopped
SB_COPY_AT = 50_000_000     # bytes of one file copied out of the sandbox
SB_MAX_OUT = 15000
SB_STATE = os.path.join(DATA_DIR, "sandbox-last-use.json")
SB_SHOW = (".png", ".jpg", ".jpeg", ".gif", ".webp")
SB_CHECK = (".xlsx", ".xlsm", ".docx", ".pptx", ".csv")
_sb_lock = threading.RLock()     # over looking for, starting, marking and removing sandboxes

CODE_TOOLS = [
    ("run", "Run Python 3.13 in this chat's private sandbox (no internet, no access to the user's PC). "
            "Use it for maths, data analysis, charts and making files. Installed: numpy, pandas, matplotlib, pillow, "
            "python-docx, openpyxl, xlsxwriter, python-pptx, reportlab, lxml. The working folder /work keeps its files "
            "between runs in this chat (variables do not: each run is a fresh process). Print what you need to see. "
            "Charts: plt.show() or plt.savefig('name.png'). Documents: save .docx, .xlsx, .pptx, .pdf or .csv into /work. "
            "Every new or changed file is copied to the chat's files; the result gives a link for each one. "
            "To show a chart in your answer, put its markdown image line there; give documents as their markdown link. "
            "Check any file you made with: from reach_check import check; check('name.xlsx') (also .docx, .pptx, .pdf, .csv).",
     {"code": {"type": "string", "description": "The Python code to run"},
      "files": {"type": "array", "items": {"type": "string"},
                "description": "Optional: names of files from this chat's files (files_list) to copy into /work first"},
      "timeout": {"type": "integer", "description": "Seconds before the run is stopped (default 60, at most 300)"}},
     ["code"]),
]


class TooMuch(Exception):
    pass


def _docker(args, timeout=60, stdin=None, most=SB_STOP_AT):
    """(exit code, output, errors). More than `most` bytes of either ends the command with TooMuch, so no run can fill this PC's memory."""
    p = subprocess.Popen([DOCKER] + args, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    got, over = {1: bytearray(), 2: bytearray()}, []

    def read(n, pipe):
        while True:
            b = pipe.read1(1 << 16)
            if not b:
                return
            if len(got[n]) + len(b) > most:
                over.append(n)
                p.kill()
                return
            got[n] += b

    def write():
        try:
            p.stdin.write(stdin)
            p.stdin.close()
        except OSError:
            pass
    threads = [threading.Thread(target=read, args=x, daemon=True) for x in ((1, p.stdout), (2, p.stderr))]
    if stdin is not None:
        threads.append(threading.Thread(target=write, daemon=True))
    for t in threads:
        t.start()
    try:
        p.wait(timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        raise
    for t in threads:
        t.join(10)
    if over:
        raise TooMuch
    return p.returncode, bytes(got[1]), bytes(got[2])


def _sb_name(user, chat):
    return "reach-sb-" + hashlib.sha1(f"{user}/{chat}".encode()).hexdigest()[:16]


def _sb_touch(name):
    with _sb_lock:
        st = nbcore.start_over(SB_STATE, {})
        st[name] = time.time()
        nbcore.write_json(SB_STATE, st)


def _sb_janitor():
    while True:
        time.sleep(600)
        try:
            sb_cleanup()
        except Exception:  # noqa: BLE001  (Docker is busy or closed: the next round)
            traceback.print_exc(file=sys.stderr)


def sb_cleanup():
    """Remove sandbox containers that have not been used for an hour (their /work goes with them)."""
    with _sb_lock:
        try:
            code, out, _ = _docker(["ps", "-a", "--filter", "label=reach.sandbox=1", "--format", "{{.Names}}"], 30)
        except Exception:  # noqa: BLE001
            return
        if code != 0:
            return
        st = nbcore.start_over(SB_STATE, {})
        now_t = time.time()
        for name in out.decode().split():
            if now_t - st.setdefault(name, now_t) > SB_IDLE:
                _docker(["rm", "-f", name], 60)
                st.pop(name, None)
        nbcore.write_json(SB_STATE, st)


def _sb_ensure(name):
    code, out, _ = _docker(["inspect", "-f", "{{.State.Running}}", name], 30)
    if code == 0 and out.strip() == b"true":
        return
    if code == 0:
        _docker(["rm", "-f", name], 60)
    code, _, err = _docker([
        "run", "-d", "--name", name, "--label", "reach.sandbox=1",
        "--network", "none", "--read-only",
        "--tmpfs", "/work:rw,exec,size=512m,uid=1000,gid=1000,mode=0755",
        "--tmpfs", "/tmp:rw,exec,size=256m,uid=1000,gid=1000,mode=1777",
        "--memory", "1536m", "--memory-swap", "1536m", "--cpus", "2", "--pids-limit", "256",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "1000:1000",
        SB_IMAGE], 120)
    if code != 0:
        msg = err.decode(errors="replace").strip()
        if "No such image" in msg or "Unable to find image" in msg or "pull access denied" in msg:
            raise ToolError("The code sandbox isn't built yet. Reach builds it in the background when it starts (this needs the internet and some minutes): ask the user to restart Reach, then try again later.")
        if "docker daemon" in msg.lower() or "pipe" in msg.lower():
            raise ToolError("Docker is not running, so the sandbox can't start. Ask the user to start Reach again.")
        raise ToolError("Could not start the sandbox: " + msg[:400])


def _clip(text, limit=None):
    limit = limit or SB_MAX_OUT
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n\n[... {len(text) - limit} characters cut ...]\n\n" + text[-half:]


def code_call(name, args):
    user, chat, path = ctx_of(args)
    if name != "run":
        raise ToolError(f"Unknown tool {name}")
    src = args.get("code") or ""
    if not src.strip():
        raise ToolError("Give some code to run.")
    timeout = max(5, min(int(args.get("timeout") or 60), 300))
    box = _sb_name(user, chat)
    with _sb_lock:
        _sb_ensure(box)
        _sb_touch(box)
    given = []
    for fname in args.get("files") or []:
        fp = find_file(user, chat, path, fname)   # chat files, project files, or a fresh upload
        if not os.path.isfile(fp):
            raise ToolError(f"No file named {fname} in this chat's files (see files_list).")
        # /work is a memory folder, which docker cp can't see: stream the bytes through cat instead
        with open(fp, "rb") as fh:
            code, _, err = _docker(["exec", "-i", box, "sh", "-c", 'cat > "$1"', "sh", "/work/" + os.path.basename(fp)],
                                   120, stdin=fh.read())
        if code != 0:
            raise ToolError(f"Could not copy {fname} into the sandbox: {err.decode(errors='replace')[:300]}")
        given.append(os.path.basename(fp))
    t0 = time.time()
    try:
        code, out, err = _docker(["exec", "-i", box, "timeout", "-k", "5", str(timeout), "python", "/opt/reach/runner.py", json.dumps(given)],
                                 timeout + 30, stdin=src.encode("utf-8"))
    except subprocess.TimeoutExpired:
        _docker(["rm", "-f", box], 60)
        raise ToolError(f"The code did not finish within {timeout} s; the sandbox was reset (its files are gone).")
    except TooMuch:
        _docker(["exec", box, "sh", "-c", "trap '' TERM; kill -TERM -1; sleep 1; kill -KILL -1"], 30)
        raise ToolError(f"Stopped: the code printed more than {SB_STOP_AT // 1_000_000} MB. Print less, or write it to a file. Files in /work are kept.")
    _sb_touch(box)
    secs = time.time() - t0
    out_t = out.decode("utf-8", "replace")
    err_t = err.decode("utf-8", "replace")
    files = []
    m = re.search(r"\n?@@REACH-FILES@@ (\[.*\])\s*$", out_t)
    if m:
        out_t = out_t[:m.start()]
        try:
            files = json.loads(m.group(1))
        except ValueError:
            files = []
    lines = []
    if code == 124 or (code == 137 and secs >= timeout):
        lines.append(f"Stopped: the code ran longer than {timeout} s. Files in /work are kept.")
    elif code == 137:
        lines.append("Stopped: the code ran out of memory (the sandbox has 1.5 GB). Work in smaller pieces. Files in /work are kept.")
    else:
        lines.append(f"Exit code {code} after {secs:.1f} s.")
    if out_t.strip():
        lines.append("--- output ---\n" + _clip(out_t.rstrip()))
    if err_t.strip():
        lines.append("--- errors ---\n" + _clip(err_t.rstrip()))
    pics = []
    saved = []
    to_check = []
    used = set()
    base = "/reach/notebook/" + urllib.parse.quote(os.path.basename(path)) + "/file/"
    for f in files:
        if f.get("more"):
            saved.append(f"- and {f['more']} more new files that were not copied. Put many files into one .zip, then it is copied.")
            continue
        if f.get("size", 0) > SB_COPY_AT:
            saved.append(f"- {f['name']}: too large to copy ({f['size'] // 1_000_000} MB)")
            continue
        target = nbcore.file_path(path, f["name"])
        if target.lower() in used:                   # a/x.csv and b/x.csv
            target = nbcore.file_path(path, f["name"].replace("/", "-"))
        used.add(target.lower())
        try:
            c2, data2, e2 = _docker(["exec", box, "cat", "--", "/work/" + f["name"]], 120, most=SB_COPY_AT)
        except TooMuch:
            saved.append(f"- {f['name']}: too large to copy")
            continue
        if c2 != 0:
            saved.append(f"- {f['name']}: could not copy ({e2.decode(errors='replace')[:200]})")
            continue
        with open(target, "wb") as fh:
            fh.write(data2)
        fname = os.path.basename(target)
        link = base + urllib.parse.quote(fname)
        shown = fname.replace("[", "(").replace("]", ")")
        if fname.lower().endswith(SB_SHOW):
            saved.append(f"- {fname} ({f['size']:,} bytes). Show it with: ![{shown}]({link})")
            if len(pics) < 2 and f["size"] < 3_000_000:
                with open(target, "rb") as fh:
                    data = fh.read()
                mime = next((mm for sig, mm in MAGIC if data.startswith(sig)), "image/png")
                pics.append(f"data:{mime};base64," + base64.b64encode(data).decode())
        else:
            saved.append(f"- {fname} ({f['size']:,} bytes). Link: [{shown}]({link})")
            if fname.lower().endswith(SB_CHECK) and len(to_check) < 4:
                to_check.append(f["name"])
    if saved:
        lines.append("--- files saved to this chat's files ---\n" + "\n".join(saved))
    if to_check:
        # Read every document back, so the model sees what it really made (formulas computed) and can compare
        # it with what the user asked, instead of describing what it meant to make.
        probe = "from reach_check import check\nfor n in %r:\n    check(n, max_rows=40)\n" % (to_check,)
        c3, o3, e3 = _docker(["exec", "-i", "-w", "/work", box, "timeout", "-k", "5", "60", "python", "-"], 90, stdin=probe.encode())
        report = (o3 or b"").decode("utf-8", "replace").strip()
        if c3 == 0 and report:
            lines.append("--- what these files really contain (read back from the files) ---\n" + _clip(report, 6000) +
                         "\nCompare this with what the user asked, item by item (every row there? totals right?). "
                         "If anything is missing or wrong, fix it and run again before answering. "
                         "Describe the files only as shown here.")
    if pics:
        lines.append("Pictures you made (check them before showing them):\n" + "\n".join(pics))
    return "\n".join(lines)


# ======================= live pages, memory, past chats =======================
import reachdata  # noqa: E402

PAGES_TOOLS = [
    ("save", "Make or update a live page: a complete, self-contained HTML document (an interactive chart, a small app, "
             "a calculator, a diagram, a styled report) that the chat shows working in a side panel. It is saved in the "
             "user's account with a version history and gets its own link. Put CSS and JavaScript inline; libraries may be "
             "loaded from https://cdn.jsdelivr.net, https://unpkg.com or https://cdnjs.cloudflare.com. The page runs walled "
             "off: it cannot reach the user's account, other pages or Reach's tools, and it can't keep data between visits "
             "except in the page itself. To change an existing page, pass its page_id: that saves a new version. "
             "After saving, put the link line the result gives into your answer.",
     {"title": {"type": "string", "description": "Short title shown on the page's card"},
      "html": {"type": "string", "description": "The whole HTML document, starting with <!DOCTYPE html>"},
      "page_id": {"type": "string", "description": "Optional: id of a page to update (saves a new version)"},
      "note": {"type": "string", "description": "Optional: what changed in this version"}}, ["title", "html"]),
    ("read", "Read the HTML of one of the user's live pages (the newest version, or an older one), to change it.",
     {"page_id": {"type": "string"}, "version": {"type": "integer", "description": "Optional version number"}}, ["page_id"]),
    ("list", "List the user's live pages (title, id, versions, last change).", {}, []),
]


def _page_line(meta):
    return (f"[▶ {meta['title']} (live page, version {len(meta['versions'])})](/reach/pages/{meta['id']})")


def pages_call(name, args):
    user, chat, path = ctx_of(args)
    try:
        if name == "save":
            meta = reachdata.page_save(user, chat, args.get("title"), args.get("html"), args.get("page_id") or None,
                                       args.get("note", ""))
            return (f"Saved \"{meta['title']}\" as version {len(meta['versions'])} (page_id {meta['id']}).\n"
                    f"Put this line in your answer, on its own line, so the chat shows the page:\n{_page_line(meta)}")
        if name == "read":
            text, n, meta = reachdata.page_html(user, args.get("page_id"), args.get("version"))
            return f"\"{meta['title']}\" version {n} of {len(meta['versions'])}:\n\n" + text
        if name == "list":
            pages = reachdata.page_list(user)
            if not pages:
                return "No live pages yet."
            return "\n".join(f"- {p['title']} (page_id {p['id']}, {len(p['versions'])} versions, changed {p.get('updated', '')})"
                             for p in pages)
    except ValueError as e:
        raise ToolError(str(e))
    raise ToolError("unknown tool")


MEMORY_TOOLS = [
    ("add", "Remember something about the user for future chats: a lasting fact, preference or ongoing project "
            "(one short sentence per item). What you remember is shown to you at the start of every chat. "
            "Don't save secrets, passwords, or things only relevant to this one chat.",
     {"text": {"type": "string", "description": "One short sentence, for example: Prefers answers in metric units."}}, ["text"]),
    ("update", "Correct or update a remembered item by its id (like m3).",
     {"id": {"type": "string"}, "text": {"type": "string"}}, ["id", "text"]),
    ("delete", "Forget a remembered item by its id (like m3), for example when it is wrong or the user asks you to forget it.",
     {"id": {"type": "string"}}, ["id"]),
    ("search", "Look through everything you remember about the user, also older items that no longer fit in the list shown at the start of the chat.",
     {"query": {"type": "string"}}, ["query"]),
]


def memory_call(name, args):
    raw_ctx = args.get("_ctx") or {}
    if isinstance(raw_ctx, str):
        try:
            raw_ctx = json.loads(raw_ctx)
        except ValueError:
            raw_ctx = {}
    untrusted = bool(raw_ctx.get("untrusted"))   # set by the gateway, never by the model
    user, chat, path = ctx_of(args)
    waiting = (" It is NOT remembered yet: this turn read web content, so the user must click Keep first "
               "(the chat shows them a Keep / Discard card). Tell the user it is waiting for their OK.")
    try:
        if name == "add":
            it = reachdata.mem_add(user, args.get("text"), pending=untrusted)
            if it.get("pending"):
                return f"Waiting for the user's OK as [{it['id']}]: {it['text'].rstrip('.')}." + waiting
            return f"Remembered as [{it['id']}]: {it['text']}"
        if name == "update":
            it = reachdata.mem_update(user, args.get("id"), args.get("text"), pending=untrusted)
            if it.get("pending_text") or it.get("pending"):
                return f"Change to [{it['id']}] is waiting for the user's OK." + waiting
            return f"Updated [{it['id']}]: {it['text']}"
        if name == "delete":
            reachdata.mem_delete(user, args.get("id"))
            return f"Forgot [{args.get('id')}]."
        if name == "search":
            found = reachdata.mem_search(user, args.get("query"), near)
            return "\n".join(f"- [{it['id']}] {it['text']}" for it in found) or "Nothing remembered about that."
    except ValueError as e:
        raise ToolError(str(e))
    raise ToolError("unknown tool")


CHATS_TOOLS = [
    ("search", "Search the user's earlier chats (not this one) for words or names, for example when they ask "
               "\"what did we decide about X last week?\". Returns matching chats with dates, ids and snippets.",
     {"query": {"type": "string", "description": "Words to look for"}}, ["query"]),
    ("read", "Read an earlier chat's messages by its id (from chats_search). Long chats come in parts: call again with start.",
     {"id": {"type": "string"}, "start": {"type": "integer", "description": "Message number to start at (default 0)"}}, ["id"]),
]


def chats_call(name, args):
    user, chat, path = ctx_of(args)
    try:
        if name == "search":
            hits = reachdata.chats_meaning(user, args.get("query"), near, exclude=chat)
            if hits is None:
                hits = reachdata.chats_search(user, args.get("query"), exclude=chat)
            if not hits:
                return "No earlier chat matches. Try other words (names, synonyms)."
            return "\n\n".join(f"- \"{h['title']}\" ({h['date']}, {h['messages']} messages, id {h['id']})\n  " +
                               "\n  ".join(h["snippets"]) for h in hits)
        if name == "read":
            r = reachdata.chats_read(user, args.get("id"), args.get("start", 0), here=chat)
            more = (f"\n\n[{r['total'] - r['next']} more messages: call again with start={r['next']}]" if r["next"] is not None else "")
            return f"\"{r['title']}\" ({r['total']} messages):\n\n" + "\n\n".join(r["messages"]) + more
    except ValueError as e:
        raise ToolError(str(e))
    raise ToolError("unknown tool")


def find_file(user, chat, path, name):
    """A file a tool was asked for: this chat's files, then its project's knowledge files, then fresh uploads."""
    fp = nbcore.stored(os.path.join(path, "files"), name)
    if os.path.isfile(fp):
        return fp
    try:
        pf = reachdata.proj_file_for_chat(user, chat, name)
    except ValueError:
        pf = None
    if pf:
        return pf
    up = nbcore.stored(os.path.join(nbcore.nb_dir(user, "_uploads"), "files"), name)
    if os.path.isfile(up):
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        shutil.copyfile(up, fp)
        return fp
    return fp


TOOLS_TOOLS = [
    ("search", "Bring in more tools. To save room, only the most-used tools are loaded at first; many more exist: "
               "browser control (open pages that need JavaScript, click, type, screenshots, reverse image search), "
               "Internet Archive (catalog, full text inside scanned books and magazines, items), Reddit (search, threads), "
               "long research runs and reports, background research jobs (start, status, stop), watching a page or topic for changes, notebook extras "
               "(update, remove, search all notebooks, list, continue from an earlier notebook), live page read and list, "
               "memory update and delete, reading earlier chats, search engine lists and settings. "
               "Describe what you need (or give exact tool names); the matching tools become available for the rest of "
               "this chat, starting with your next step.",
     {"query": {"type": "string", "description": "What you need, e.g. \"browser click and type\" or \"reddit\" or \"memory_delete\""}},
     ["query"]),
]


def _tool_words(s):
    return set(re.findall(r"[a-z0-9]+", s.lower().replace("_", " ")))


def tools_call(name, args):
    ctx = args.get("_ctx") or {}
    if isinstance(ctx, str):
        try:
            ctx = json.loads(ctx)
        except ValueError:
            ctx = {}
    client = ctx.get("client") or "chat"
    if name != "search":
        raise ToolError("unknown tool")
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolError("Say what kind of tool you need.")
    cat = [t for t in reachdata.catalog_load(client) if not t["name"].startswith("tools_")]
    by_name = {t["name"]: t for t in cat}
    picked = [by_name[w] for w in re.split(r"[\s,;]+", q) if w in by_name]
    if not picked:
        words = _tool_words(q)
        scored = []
        for t in cat:
            nw = _tool_words(t["name"])
            dw = _tool_words(t["description"])
            s = 3 * len(words & nw) + len(words & dw)
            if s:
                scored.append((s, t["name"]))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if scored:
            top = scored[0][0]
            picked = [by_name[n] for s, n in scored if s >= max(1, top // 2)][:10]
    if not picked:
        return ("No tool matches \"" + q + "\". All tools: " + ", ".join(t["name"] for t in cat))
    lines = "\n".join(f"- {t['name']}: {t['description'][:200]}" for t in picked)
    return ("These tools are now loaded; call them directly from your next step:\n" + lines +
            "\nLOADED: " + ", ".join(t["name"] for t in picked))


SKILLS_TOOLS = [
    ("load", "Load one of the user's skills (instruction packs listed at the end of your instructions) by name, "
             "then follow its instructions for the task.",
     {"name": {"type": "string", "description": "The skill's name, e.g. plain-writing"}}, ["name"]),
]


def skills_call(name, args):
    ctx = args.pop("_ctx", None) or {}
    if isinstance(ctx, str):
        try:
            ctx = json.loads(ctx)
        except ValueError:
            ctx = {}
    user = ctx.get("user") or "local"
    if name != "load":
        raise ToolError("unknown tool")
    try:
        s = reachdata.skill_get(user, args.get("name"))
    except ValueError as e:
        raise ToolError(str(e))
    return f"Skill \"{s['name']}\" ({s['description']}). Follow these instructions for this task:\n\n{s['body']}"

# ======================= MCP plumbing =======================

import sources  # noqa: E402

SERVERS = {
    "notebook": (NOTEBOOK_TOOLS, notebook_call),
    "files": (FILES_TOOLS, files_call),
    "image": (IMAGE_TOOLS, image_call),
    "archive": (ARCHIVE_TOOLS, archive_call),
    "reddit": (REDDIT_TOOLS, reddit_call),
    "sources": (sources.SOURCES_TOOLS, sources.sources_call),
    "assets": (sources.ASSETS_TOOLS, sources.assets_call),
    "jobs": (JOBS_TOOLS, jobs_call),
    "code": (CODE_TOOLS, code_call),
    "pages": (PAGES_TOOLS, pages_call),
    "memory": (MEMORY_TOOLS, memory_call),
    "chats": (CHATS_TOOLS, chats_call),
    "tools": (TOOLS_TOOLS, tools_call),
    "skills": (SKILLS_TOOLS, skills_call),
}


def tool_list(tools):
    out = []
    for name, desc, props, req in tools:
        out.append({"name": name, "description": desc,
                    "inputSchema": {"type": "object", "properties": props, "required": req}})
    return out


def main():
    server = sys.argv[1]
    tools, handler = SERVERS[server]
    if server == "code":
        threading.Thread(target=_sb_janitor, daemon=True).start()
    out = sys.stdout.buffer

    def send(msg):
        out.write(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n")
        out.flush()

    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue
        try:
            if method == "initialize":
                pv = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
                send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": pv, "capabilities": {"tools": {"listChanged": False}},
                                                              "serverInfo": {"name": f"reach-{server}", "version": "1.0"}}})
            elif method == "ping":
                send({"jsonrpc": "2.0", "id": mid, "result": {}})
            elif method == "tools/list":
                send({"jsonrpc": "2.0", "id": mid, "result": {"tools": tool_list(tools)}})
            elif method == "tools/call":
                p = msg.get("params") or {}
                args = dict(p.get("arguments") or {})
                try:
                    text, err = handler(p.get("name"), args), False
                except (ToolError, ValueError, KeyError) as e:
                    text, err = f"Error: {e}", True
                except Exception as e:  # noqa: BLE001
                    text, err = f"Error: {type(e).__name__}: {e}", True
                    traceback.print_exc(file=sys.stderr)
                send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": err}})
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}})
        except Exception as e:  # noqa: BLE001
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})


if __name__ == "__main__":
    main()
