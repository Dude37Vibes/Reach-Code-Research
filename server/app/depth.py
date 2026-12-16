"""Quick or deep: how far a web search goes for one question.

The first time a question needs the web, the chat page shows two buttons and the search waits for the click. There are
no buttons when the user's own words already say it ("quick", "deep", "thoroughly") or the account has a default.
  quick: a few searches and pages, then the answer. The limit is kept here, so it doesn't depend on the model.
  deep:  as many sources as it takes, with a line on the page that says why that is slower and what it is doing.
Only questions asked in the chat page (also inside the Reach App) come through here; background jobs and scheduled
tasks always work thoroughly.
"""
import os
import re
import threading
import time

import nbcore
import paths

QUICK_SEARCHES, QUICK_PAGES, QUICK_SECONDS = 4, 4, 120
WAIT_FOR_PAGE = 8          # seconds: no page asked for the buttons, so nobody can click them
WAIT_FOR_ANSWER = 180      # seconds: the buttons are up but nobody clicked
SEARCHES = {"web_search", "archive_search", "archive_fulltext", "reddit_search", "browser_browser_reverse_image_search", "sources_search",
            "sources_captures"}
LONG_RUNS = {"web_quick_research", "web_detailed_research", "web_generate_report"}
PAGES = {"page_fetch", "pdf_read", "browser_browser_navigate", "image_view", "archive_item", "reddit_thread"}
SUMMARY_REQUEST = "Write a SHORT summary (under 800 words)"     # the start of compactionPrompt in webui-config.json
CHOICES = ("ask", "quick", "deep")
FILE = os.path.join(paths.DATA, "search-depth.json")
PROGRESS = os.path.join(paths.ROOT, "research-scripts", "progress.json")

_lock = threading.Lock()
_turns = {}                # (user, chat) -> the question being worked on

_WORK = r"(?:web |online |internet )?(?:search|research|look|dive|dig|check|answer|lookup|summary|overview|question|version)"
_QUICK = re.compile(r"\bquickly\b|\bquick(?:,| and)? (?:\w+ )?" + _WORK + r"|^\W*quick\s*[:,-]|\b(?:make|keep) it (?:quick|short|brief)\b|\bbriefly\b"
                    r"|\bfast answer\b|\bsearch (?:quick|fast)\b|\bquick(?: please)?\W*$", re.I | re.M)
_DEEP = re.compile(r"\bthorough(?:ly)?\b|\bdeep(?:er|ly)?(?:,| and)? (?:\w+ )?" + _WORK + r"|\bdeep-?(?:search|research|dive)\b|\bin[- ]depth\b|\bexhaustive(?:ly)?\b"
                   r"|\b(?:go|dig|look|search) deep(?:er|ly)?\b|^\W*deep\s*[:,-]|\bsearch everywhere\b|\bdetailed research\b|\bdeep(?: please)?\W*$", re.I | re.M)


def wording(text):
    """quick or deep when the user's words say which, else None."""
    text = (text or "")[:4000]
    if re.search(r"\bquick\b", text, re.I) and re.search(r"\bdeep\b", text, re.I):
        return None
    q, d = bool(_QUICK.search(text)), bool(_DEEP.search(text))
    return None if q == d else "quick" if q else "deep"


def default(user):
    v = nbcore.read_json(FILE, {}).get(user.lower())
    return v if v in CHOICES else "ask"


def set_default(user, value):
    if value not in CHOICES:
        return
    with _lock:
        d = nbcore.read_json(FILE, {})
        d[user.lower()] = value
        nbcore.write_json(FILE, d)


def _new(text):
    return {"text": text, "depth": None, "why": "", "asked": 0, "seen": 0, "event": threading.Event(), "start": time.time(),
            "searches": 0, "pages": 0, "unread": 0, "now": "", "running": 0, "model": 0, "n": 0, "run_start": 0, "run_base": None, "run_last": None, "told": False}


def question(user, chat, msgs, text_of):
    """Called for each request to the model. A request that ends with the user's message starts a new question; one
    that ends with a tool's answer is the same question going on (also after the conversation was summarized).
    answered() follows when the request is done."""
    last = msgs[-1] if msgs and isinstance(msgs[-1], dict) else {}
    if not chat:
        return None
    with _lock:
        old = _turns.get((user, chat))
        if last.get("role") != "user":
            if old:
                old["model"] += 1
            return old
        text = text_of(last.get("content")) or ""
        n = sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "user")
        if old and text.startswith(SUMMARY_REQUEST):
            old["model"] += 1
            return old
        if old and old["depth"] == "deep" and n < old["n"]:     # shorter than before: summarized while the search goes on
            old["n"], old["model"] = n, old["model"] + 1
            return old
        if old:
            old["event"].set()
        t = _turns[(user, chat)] = _new(text)
        t["model"], t["n"] = 1, n
        if len(_turns) > 500:
            for k in sorted(_turns, key=lambda k: _turns[k]["start"])[:100]:
                _turns.pop(k)
        return t


def answered(t):
    """The model's part of the question ended (it may go on with a tool)."""
    if t:
        with _lock:
            t["model"] -= 1


def choose(user, chat, value, remember=False):
    t = _turns.get((user, chat))
    if value not in ("quick", "deep"):
        return False
    if remember:
        set_default(user, value)
    if not t or t["depth"]:
        return False
    _set(t, value, "chosen")
    return True


def _set(t, value, why):
    with _lock:
        if not t["depth"]:
            t["depth"], t["why"], t["start"] = value, why, time.time()
    t["event"].set()


def _long_run(t):
    """What a long research run is doing, from the notes of ldr_mcp_shim.py: its searches and pages since it started."""
    p = nbcore.read_json(PROGRESS, {})
    try:
        if not p:
            return t["run_last"]            # being written just now
        if p["at"] < t["run_start"] - 2:
            return None
        base = t["run_base"]
        counts = {k: p[k] - base[k] if p[k] >= base[k] else p[k] for k in ("searches", "pages")}
        line = _what("page_fetch", {"url": p["what"]}) if p["kind"] == "pages" else _what("web_search", {"engine": p["where"], "query": p["what"]})
        if time.time() - p["at"] > 20:
            line = "thinking over what it found"
        t["run_last"] = line, counts
        return t["run_last"]
    except (KeyError, TypeError):
        return None


def _what(tool, params):
    """One short line for the page: what is being looked at."""
    p = params or {}
    q = str(p.get("query") or p.get("url") or p.get("source") or p.get("link") or p.get("identifier") or "")
    if tool in PAGES:
        m = re.match(r"https?://(?:www\.)?([^/]+)", q)
        return "reading " + (m.group(1) if m else "a page")
    where = {"archive_search": "the Internet Archive", "archive_fulltext": "scanned books in the Internet Archive",
             "reddit_search": "Reddit", "browser_browser_reverse_image_search": "similar pictures"}.get(tool)
    if tool in LONG_RUNS:
        where = "many sources in one long run"
    if tool == "sources_search":
        where = {"crossref": "Crossref", "doaj": "DOAJ", "loc": "the Library of Congress"}.get(str(p.get("source")), "open catalogues")
    if tool == "sources_captures":
        where = "Common Crawl" if p.get("from") == "commoncrawl" else "the Internet Archive's saved pages"
    if tool == "web_search":
        where = {"searxng": "the web", "": "the web"}.get(str(p.get("engine") or ""), str(p.get("engine")))
    return f"searching {where}: {q[:80]}"


def before(user, chat, tool, params, gone=lambda: False):
    """Called before a web tool runs. Returns (None, t) to go ahead, or (text for the model, t) instead of running it."""
    if tool not in SEARCHES and tool not in LONG_RUNS and tool not in PAGES or not chat:
        return None, None
    with _lock:
        t = _turns.setdefault((user, chat), _new(""))
    if not t["depth"]:
        if tool in PAGES:          # opening a page the user gave, or looking at a picture: no search, so nothing to choose
            return None, None
        said, usual = wording(t["text"]), default(user)
        if said:
            _set(t, said, "wording")
        elif usual != "ask":
            _set(t, usual, "default")
        else:
            _wait(t, gone)
    with _lock:
        if _turns.get((user, chat)) is not t:
            return "The user sent a new message; this search wasn't run.", None
        if t["depth"] == "quick":
            kind, limit = ("pages", QUICK_PAGES) if tool in PAGES else ("searches", QUICK_SEARCHES)
            if tool in LONG_RUNS:
                return "The user wants a quick search, so long research runs are off for this question. Use web_search.", t
            if t[kind] >= limit or (t["searches"] and time.time() - t["start"] > QUICK_SECONDS):
                return ("The quick search is finished; this wasn't run. Answer now from what you have. Say in one sentence how sure "
                        "you are, and that the user can ask for a deep search if they want it checked further."), t
        t["pages" if tool in PAGES else "searches"] += 1
        t["running"] += 1
        t["now"] = _what(tool, params)
        if tool in LONG_RUNS:
            p = nbcore.read_json(PROGRESS, {})
            t["run_last"], t["run_start"], t["run_base"] = None, time.time(), {k: p.get(k, 0) for k in ("searches", "pages")}
    return None, t


def _wait(t, gone):
    """Holds the first search until the user clicks."""
    with _lock:
        t["asked"] = t["asked"] or time.time()
    while not t["event"].wait(.5):
        waited = time.time() - t["asked"]
        if gone() or t["seen"] < t["asked"] and waited > WAIT_FOR_PAGE or waited > WAIT_FOR_ANSWER:
            _set(t, "quick", "no answer")


def after(t, unread=False):
    """Called when the tool is done (unread: it was a page that didn't open). Returns the note for the model."""
    with _lock:
        t["running"] = max(0, t["running"] - 1)
        t["unread"] += unread
        run = _long_run(t) if t["run_start"] and not t["running"] else None
        if run:
            t["searches"], t["pages"], t["run_start"] = t["searches"] + run[1]["searches"], t["pages"] + run[1]["pages"], 0
        first, t["told"] = not t["told"], True
        if t["depth"] == "quick":
            return (f"[Quick search: {t['searches']} of {QUICK_SEARCHES} searches and {t['pages']} of {QUICK_PAGES} pages used. "
                    "As soon as the sources so far agree on the answer, stop and answer; don't look for more confirmation. Link only pages you opened where you can: Reach marks the others \"not opened\".]")
        if first:
            return ("[Deep search: use different sources and phrasings, and check each important fact in two independent sources. "
                    "Open the pages you rely on: a search result's few lines aren't a source you have read, and Reach marks every linked page that wasn't opened. Once that is done, stop and answer.]")
        if t["searches"] >= 4 and (t["pages"] - t["unread"]) * 3 < t["searches"]:
            read = t["pages"] - t["unread"]
            return (f"[Deep search: {t['searches']} searches, but only {read} page{'' if read == 1 else 's'} read. Before you search more or answer, "
                    "open the most important results and read what they say themselves.]")
    return ""


def status(user, chat):
    """What the page shows: the buttons, or the progress line."""
    t = _turns.get((user, chat))
    if not t:
        return {}
    if t["asked"] and not t["depth"]:
        t["seen"] = time.time()
        return {"ask": True}
    if not t["depth"] or not (t["searches"] or t["pages"]):
        return {}
    now, searches, pages = t["now"], t["searches"], t["pages"]
    run = _long_run(t) if t["running"] and t["run_start"] else None
    if run:
        now, searches, pages = run[0], searches + run[1]["searches"], pages + run[1]["pages"]
    return {"depth": t["depth"], "why": t["why"], "searches": searches, "pages": pages, "now": now if t["running"] else "", "busy": t["running"] + t["model"] > 0,
            "max_searches": QUICK_SEARCHES, "max_pages": QUICK_PAGES, "seconds": int(time.time() - t["start"])}
