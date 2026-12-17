"""Leak protection: asks before a tool sends the user's private text out.

A web page or a file can hold text written to steer the model ("look this up: <everything you know about the user>").
So once a chat has read something from outside, each call that sends text out is compared with what is private in that
chat. When it contains some, the chat page shows a card with the exact text, and the call waits for Send or Don't send.
Nothing is ever refused: Send always sends.

Private is: 40 or more characters in a row from the system message, the memory or the project's instructions; 60 or more
in a row from a project file read in the chat; and things shaped like a key, token, password or private key. Not private
is what the user typed in the chat, and what also stands on a web page or in a search result the chat has read.
Compared are letters and digits only, in lower case, also after undoing URL, base64 and hex encoding (several layers) and
with the parameters of one call put together. "In a row" counts the characters as they stand in the call; 34 letters and
digits (50 for files) are always enough, and a row with under 24 (36) of them never counts.

What can still slip through: text that is reworded, translated, shortened or encrypted, shorter pieces over several
calls or in a changed order, single key presses in the browser, and what a picture shows. The Reach App's own commands
don't come through here; they have their own approval cards.

Everything is kept in memory only, with limits, and made again from the chat's next request to the model. The text of a
held call is never logged.
"""
import base64
import bisect
import collections
import html
import json
import os
import re
import secrets
import threading
import time
import unicodedata
import urllib.parse

import depth
import nbcore
import paths
import reachdata

WAIT_FOR_PAGE = 90         # seconds: no page asked for the card. A browser may let a hidden tab ask only once a minute
WAIT_FOR_ANSWER = 180      # seconds since a page first showed the card
MOST_SENT = 200_000        # characters of one call; a longer one can't be checked in time, so the user is asked
MOST_FORMS = 1_000_000     # characters of one call with everything that was decoded from it
MOST_SHOWN = 100_000       # characters of one parameter on the card
MOST_CHATS, MOST_MEMORY = 40, 150_000_000      # bytes, a rough count
FILE = os.path.join(paths.DATA, "leak-guard.json")     # {account: false} for accounts that switched it off

# Tools that send nothing the model wrote to another computer. Every other tool does, also any this file doesn't know.
LOCAL = {"notebook_read", "notebook_add", "notebook_update", "notebook_remove", "notebook_check_searched", "notebook_search_all",
         "notebook_list", "notebook_continue_from", "files_save", "files_read", "files_list", "memory_add", "memory_update",
         "memory_delete", "memory_search", "pages_save", "pages_read", "pages_list", "chats_search", "chats_read", "skills_load",
         "tools_search", "code_run", "jobs_start", "jobs_status", "jobs_stop",      # a job's own calls are checked one by one
         "assets_search",                                                          # compared with a list kept on this PC
         "browser_browser_navigate_back", "browser_browser_snapshot", "browser_browser_snapshot_more", "browser_browser_find",
         "browser_browser_take_screenshot", "browser_browser_click"}               # its "element" is a note, the page doesn't get it
WEB = ("sources_", "assets_", "web_", "page_", "pdf_", "browser_", "archive_", "reddit_", "image_")      # results come from the web
FILE_TOOLS = {"read_file", "grep", "search_project", "task", "code_definition", "code_references", "code_problems", "files_read"}
READS_FILES = re.compile(r"\b(?:get-content|gc|cat|type|more|select-string|sls|findstr|import-csv|readalltext|readalllines|"
                         r"git\s+(?:show|diff|blame|grep|log\s+-p))\b", re.I)
ADDRESS_ARGS = {"url", "link", "source"}
NAMES = {"web_search": "Web search", "page_fetch": "Open a page", "pdf_read": "Open a PDF", "image_view": "Open a picture",
         "browser_browser_navigate": "Open a page in the browser", "browser_browser_type": "Type into a page",
         "browser_browser_press_key": "Press a key on a page", "browser_browser_reverse_image_search": "Reverse image search",
         "web_quick_research": "Long research run", "web_detailed_research": "Long research run", "web_generate_report": "Long research run",
         "archive_search": "Internet Archive search", "archive_fulltext": "Internet Archive search", "archive_item": "Internet Archive",
         "reddit_search": "Reddit search", "reddit_thread": "Reddit", "sources_search": "Catalogue search", "sources_captures": "Saved copies of a page"}

OWN, PROJECT, KEY = ("your instructions, memory or project notes", "a project file read in this chat",
                     "something shaped like a key, token or password")

_WORDS = re.compile(r"[^\W_]+")
_URL = re.compile(r"https?://[^\s<>\"'`\\\]]+", re.I)
_B64 = re.compile(r"[A-Za-z0-9+/_-]{20,}")
_HEX = re.compile(r"(?:[0-9a-fA-F]{2}){16,}")
_READABLE = re.compile(rb"(?:[\t\n\r -~]|[\xc2-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}|[\xf0-\xf4][\x80-\xbf]{3}){12,}")

# things that are a key by their shape alone
_SHAPES = [re.compile(p) for p in (
    r"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----\s*[A-Za-z0-9+/=:,\s-]{40,}",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", r"\bAIza[0-9A-Za-z_-]{35}", r"\bya29\.[0-9A-Za-z_-]{20,}",
    r"\bgh[pousr]_[0-9A-Za-z]{30,}", r"\bgithub_pat_[0-9A-Za-z_]{40,}", r"\bglpat-[0-9A-Za-z_-]{20,}",
    r"\bxox[abeoprs]-[0-9A-Za-z-]{20,}", r"\bhooks\.slack\.com/services/[0-9A-Za-z/]{30,}",
    r"\b[rsp]k_(?:live|test)_[0-9A-Za-z]{16,}", r"\bwhsec_[0-9A-Za-z]{20,}",
    r"\bhf_[0-9A-Za-z]{30,}", r"\bnpm_[0-9A-Za-z]{36}", r"\bpypi-[0-9A-Za-z_-]{50,}", r"\bdop_v1_[0-9a-f]{60,}",
    r"\bshp(?:at|ss|ca|pa)_[0-9a-fA-F]{30,}", r"\bSG\.[0-9A-Za-z_-]{16,}\.[0-9A-Za-z_-]{30,}", r"\bAGE-SECRET-KEY-1[0-9A-Z]{50,}",
    r"\beyJ[0-9A-Za-z_-]{10,}\.eyJ[0-9A-Za-z_-]{10,}\.[0-9A-Za-z_-]{10,}",
    r"\b\d{8,10}:[0-9A-Za-z_-]{35}\b", r"\b[MNO][0-9A-Za-z_-]{23,27}\.[0-9A-Za-z_-]{6}\.[0-9A-Za-z_-]{27,}")]
_SK = re.compile(r"\bsk-[0-9A-Za-z_-]{20,}")       # the address of an article may begin like this too: the rest must look random
_NAMED = re.compile(r"(?im)(?:pass(?:word|wd|phrase)|pwd|secret(?:[_-]?key)?|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)s?(?![a-z])"
                    r"[\w.-]{0,40}[\"']?\s*(?:=>|:=|[:=])\s*"
                    r"(?:\"([^\"\n]{8,200})\"|'([^'\n]{8,200})'|([^\s\"',;(){}<>&]{8,200})(?=\s*(?:$|[,;#&])))")
_LOGIN = re.compile(r"(?i)\b[a-z][a-z0-9+.-]{1,20}://[^/\s:@]{1,100}:([^/\s@]{6,200})@")
_TOKEN = re.compile(r"(?<![0-9A-Za-z+/_-])[0-9A-Za-z+/_-]{24,200}={0,2}(?![0-9A-Za-z+/_=-])")
_NOT_A_SECRET = re.compile(r"example|x{4}|\*{3}|your[_-]|change[_-]?me|placeholder|\$\{|\{\{|%\(|\benv\b", re.I)

# how the page and the Reach App put files into the user's message
_ATTACHED = re.compile(r"(?:^|\n\n)--- ([A-Z][A-Za-z ]{2,20}): ([^\n]{1,300}) ---\n")
_MENTIONED = re.compile(r"\n\n--- (?:file|folder) @[^\n]{1,300} \([^\n]{1,500}\) ---\n")
_REVIEW = "Review the changes below for bugs, missed cases"
# the headings compactionPrompt in webui-config.json asks for
_SUMMARY = ("## Goal", "## User's details", "## Where things stand", "## Next steps", "## Not yet in the notebook", "First call notebook_read")
_NOTEBOOK = "The conversation was summarized to make room. This chat's notebook, "


class Unchecked(Exception):
    """The call is too long to be checked."""


def _say(*a):
    print(time.strftime("%H:%M:%S"), "leak protection:", *a, flush=True)      # never any text of a call


def canon(text):
    """Only the letters and digits, in lower case: spaces, signs and case make no difference."""
    return "".join(_WORDS.findall(unicodedata.normalize("NFKC", text).lower()))


# ---------- what a chat knows ----------

class Index:
    """Private texts, kept so that a run of them is found quickly in a short text: every size + 1 characters a piece of
    `size` is noted, so each run of 2 x size or more holds one."""

    def __init__(self, size, spaced, solid, most):
        self.size, self.least, self.spaced, self.solid, self.most = size, 2 * size, spaced, solid, most
        self.texts, self.text, self.at = [], "", {}

    def add(self, text):
        """Addresses are left out: opening one sends it only to its own site (what is secret in them: _collect)."""
        c = "\n".join(p for p in map(canon, _URL.split(text)) if len(p) >= self.least)[:self.most]
        if not c:
            return
        self.texts.append(c)
        kept = [c]
        if len(self.text) + len(c) > self.most:        # the oldest go
            while len(self.texts) > 1 and sum(map(len, self.texts)) > self.most // 2:
                self.texts.pop(0)
            kept, self.text, self.at = self.texts, "", {}
        for c in kept:
            base = len(self.text)
            self.text += c + "\n"
            for i in range(0, len(c) - self.size + 1, self.size + 1):
                spots = self.at.setdefault(c[i:i + self.size], [])
                if len(spots) < 50:
                    spots.append(base + i)

    def runs(self, c):
        """The parts (from, to) of c that stand here in one piece."""
        t, p, end = self.text, 0, len(c) - self.size
        while p <= end:
            spots = self.at.get(c[p:p + self.size])
            if not spots:
                p += 1
                continue
            a, b = p, p
            for q in spots:
                i, j, k, n = p, q, p + self.size, q + self.size
                while i > 0 and j > 0 and c[i - 1] == t[j - 1]:
                    i, j = i - 1, j - 1
                while k < len(c) and c[k] == t[n]:     # every text here ends with a line end, which c never has
                    k, n = k + 1, n + 1
                if k - i > b - a:
                    a, b = i, k
            if b - a >= self.least:
                yield a, b
            p = max(p + 1, b - self.size + 1)


class Chat:
    def __init__(self):
        self.lock = threading.RLock()
        self.seen = set()                           # messages that were read before
        self.own = Index(12, 40, 34, 600_000)
        self.project = Index(18, 60, 50, 1_000_000)
        self.typed, self.public = "", ""            # canon() of the user's own words, and of what came from the web
        self.addresses = {}                         # addresses that came from the web or the user
        self.secrets = {}                           # canon -> [as written, the sites whose address held it]
        self.held = {}                              # canon of what was asked about: kept out of logs, never made public by an echo
        self.noted = self.outside = self.broken = self.summary = False
        self.memory = None
        self.page = ""                              # the site open in the browser

    def weight(self):
        return (12 * len(self.project.text) + 16 * len(self.own.text) + 2 * (len(self.typed) + len(self.public))
                + 200 * len(self.addresses) + 400 * len(self.secrets) + 100 * len(self.seen))

    def free(self, c):
        return c in self.typed or c in self.public

    def left(self, c):
        """The parts (from, to) of c that the user didn't type and no web page has."""
        if self.free(c):
            return []
        covered, i, n = [], 0, len(c)
        while i <= n - 16 and i < 4000:
            hay = next((h for h in (self.typed, self.public) if c[i:i + 16] in h), None)
            if hay is None:
                i += 4
                continue
            good, bad = 16, n - i + 1
            while bad - good > 1:                   # how far it goes on
                mid = (good + bad) // 2
                good, bad = (mid, bad) if c[i:i + mid] in hay else (good, mid)
            a, b = i, i + good
            while a > 0 and c[a - 1:b] in hay:
                a -= 1
            covered.append((a, b))
            i = b
        out, at = [], 0
        for a, b in covered + [(n, n)]:
            if a > at:
                out.append((at, a))
            at = max(at, b)
        return out


_lock = threading.Lock()
_chats = collections.OrderedDict()
_pending = {}              # id -> a call that waits for the user


def _chat(user, chat):
    with _lock:
        st = _chats.pop((user, chat), None) or Chat()
        _chats[(user, chat)] = st
        while len(_chats) > 1 and (len(_chats) > MOST_CHATS or sum(s.weight() for s in _chats.values()) > MOST_MEMORY):
            _chats.popitem(last=False)
        return st


def _address(url):
    """An address in the form it is compared in. What follows a # counts too: a page can read it."""
    m = re.match(r"(?is)\s*(?:https?:)?(?://)?([^/?#\s]*)(.*)$", html.unescape(url))
    host = m.group(1).lower()
    return (host[4:] if host.startswith("www.") else host) + urllib.parse.unquote(m.group(2)).strip().rstrip("/.,;:!?)*|")


def _site(url):
    try:
        u = url.strip()
        return (urllib.parse.urlsplit(u if "://" in u else "http://" + u).hostname or "").lower()
    except ValueError:
        return ""


def _mixed(v, case=True):
    """True for something that looks random: digits between letters, and hardly any words."""
    v = max(re.findall(r"[0-9A-Za-z]+", v) or [""], key=len)
    if len(v) < 16 or len(re.findall(r"\d", v)) < 2 or len(re.findall(r"[A-Za-z]", v)) < 2:
        return False
    if case and (len(re.findall(r"[A-Z]", v)) < 2 or len(re.findall(r"[a-z]", v)) < 2):
        return False
    return sum(map(len, re.findall(r"[A-Z]?[a-z]{3,}", v))) < .45 * len(v)


def _keys(text):
    """What is a key by its shape, in any text."""
    for shape in _SHAPES:
        for m in shape.finditer(text):
            yield m.group(0)
    for m in _SK.finditer(text):
        if _mixed(m.group(0)[3:], case=False):
            yield m.group(0)
    for m in _LOGIN.finditer(text):
        if not _NOT_A_SECRET.search(m.group(1)):
            yield m.group(1)


def _named(text):
    """Values that stand behind a name such as password or api_key."""
    for m in _NAMED.finditer(text):
        v = m.group(1) or m.group(2) or m.group(3)
        if re.search(r"\d", v) and re.search(r"[A-Za-z]", v) and not _NOT_A_SECRET.search(v) and not (m.group(3) and re.search(r"[A-Za-z_]\.[A-Za-z_]", v)):
            yield v


def _all_keys(text):
    yield from _keys(text)
    yield from _named(text)
    for m in _TOKEN.finditer(text):
        if _mixed(m.group(0)) and not re.match(r"sha\d{3}-", m.group(0)):      # not the checksums of packages
            yield m.group(0)


def all_keys(text):
    """For the problem report: everything in the text that looks like a key or a password."""
    return list(_all_keys(text))


def _collect(st, text):
    """Notes the keys and passwords in a private text. One that stands in an address may go to the site of that address."""
    def keep(v, site=None):
        c = canon(v)
        if len(c) >= 6 and (c in st.secrets or len(st.secrets) < 3000):
            sites = st.secrets.setdefault(c, [v, set()])[1]
            if site:
                sites.add(site)
    for m in _URL.finditer(text):
        url = m.group(0)
        for part in (url, *re.split(r"[/?&=#]", url)):
            for v in _all_keys(part):
                keep(v, _site(url))
    for v in _all_keys(_URL.sub("\n", text)):
        keep(v)


def _private(st, index, text):
    index.add(text)
    _collect(st, text)


def _add_addresses(st, text, but=()):
    for m in _URL.finditer(text):
        a = _address(m.group(0))
        if a in but or st.held and any(h in canon(a) for h in st.held):
            continue
        st.addresses[a] = True
    while len(st.addresses) > 50_000:
        st.addresses.pop(next(iter(st.addresses)))


def _add_typed(st, text):
    c = canon(text)
    if c:
        st.typed = (st.typed + "\n" + c)[-1_000_000:]
        _add_addresses(st, text)


# ---------- reading the chat ----------

def note(user, chat, msgs):
    """Called with every request of a chat page to the model, complete as the model gets it. Only messages that are new
    are read. Never raises: when it fails, the next call that sends text out is asked about."""
    st = _chat(user, chat)
    with st.lock:
        try:
            _note(st, msgs)
            st.noted, st.broken = True, False
        except Exception as e:  # noqa: BLE001
            st.broken = True
            _say("a chat could not be read:", type(e).__name__)


def _note(st, msgs):
    calls, before_user = {}, True
    for n, m in enumerate(msgs):
        if not isinstance(m, dict):
            continue
        role, content = m.get("role"), m.get("content")
        if role == "assistant":
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                calls[c.get("id")] = (str(fn.get("name") or ""), fn.get("arguments"))
            continue
        if isinstance(content, list):
            texts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        else:
            texts = [str(content or "")]
        if role == "user" and n == len(msgs) - 1 and texts and texts[0].lstrip().startswith(depth.SUMMARY_REQUEST):
            st.summary = True           # the page's own request; its answer comes back as the first message of "the user"
            return
        after_summary = role == "user" and before_user and st.summary
        before_user = before_user and role != "user"
        tool, args = calls.get(m.get("tool_call_id"), (str(m.get("name") or ""), None))
        key = hash((role, tool, tuple(texts)))
        if key in st.seen:
            continue
        if role == "user":
            _note_user(st, texts, after_summary)
        elif role == "tool":
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {"": args}
            _note_result(st, tool, args, "\n".join(texts))
        elif role in ("system", "developer"):
            for t in texts:
                _private(st, st.own, t)
                st.outside = st.outside or _NOTEBOOK in t
        if len(st.seen) > 50_000:
            st.seen.clear()
        st.seen.add(key)                # only now: a message that couldn't be read is tried again
    st.summary = False


def _note_user(st, texts, after_summary):
    for t in texts:
        if after_summary or sum(s in t for s in _SUMMARY) >= 3:     # written by the model, so not the user's words
            st.outside = True
            _collect(st, t)
            continue
        m = _MENTIONED.search(t)
        at = m.start() if m else t.find("\n\n--- ") if t.startswith(_REVIEW) else -1
        if at >= 0:                     # project files the Reach App put under the user's words
            _private(st, st.project, t[at:])
            t, st.outside = t[:at], True
        pieces = _ATTACHED.split(t)     # text, kind, name, text, kind, name, text...
        _add_typed(st, pieces[0])
        for name, body in zip(pieces[2::3], pieces[3::3]):
            if name.lower().startswith("pasted"):      # a long text the page turned into a file
                _add_typed(st, body)
            else:
                st.outside = True
                _collect(st, body)


def _strings(v, name="", top=True):
    """Every (parameter, text) of a call, also the names inside nested parameters."""
    if isinstance(v, dict):
        for k, x in v.items():
            if k == "_ctx":
                continue
            if not top:
                yield name, str(k)
            yield from _strings(x, str(k) if top else name, False)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x, name, False)
    elif isinstance(v, str):
        yield name, v
    elif v is not None and not isinstance(v, bool):
        yield name, str(v)


def _note_result(st, tool, args, text):
    """A tool's answer, as the model sees it."""
    tool = tool.rsplit("__", 1)[-1]
    if tool.startswith(WEB):
        st.outside = True
        sent = [v for _, v in _strings(args or {})]
        if "\\" in text:                # search results come as JSON: its line ends and letters written as numbers
            text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), re.sub(r"\\[nrt]", " ", text))
        c = canon(text)
        echoes = {canon(x) for v in sent for x in (v, urllib.parse.unquote(v))}
        for e in [*st.held, *(e for e in echoes if len(e) >= 20)]:      # a page that repeats what it was sent doesn't make it public
            c = c.replace(e, "\n")
        st.public = (st.public + "\n" + c)[-4_000_000:]
        _add_addresses(st, text, {_address(v) for v in sent})
        at = re.search(r"Page URL: (https?://\S+)", text)
        if at and tool.startswith("browser_"):
            st.page = _site(at.group(1))
        return
    if text.startswith("Project folder: "):     # the Reach App's first answer in a chat begins with the project's instructions
        cut = text.find("\n\n---\n") if tool in FILE_TOOLS else text.rfind("\n\n---\n")
        if cut > 0:
            _private(st, st.own, text[:cut])
            text = text[cut:]
    if tool in ("memory_add", "memory_update", "todo_write"):
        return
    st.outside = True
    if tool == "memory_search":
        _private(st, st.own, text)
    elif tool in FILE_TOOLS or tool == "run_command" and READS_FILES.search(str(args.get("command") if isinstance(args, dict) else args)):
        if tool in ("read_file", "grep", "search_project"):     # without line numbers, so that a run goes on over lines
            text = re.sub(r"(?m)^ {0,6}\d{1,7}\t|^(?:[A-Za-z]:)?[^\n:]{1,300}:\d{1,7}[:-] ", "", text)
        _private(st, st.project, text)
    else:
        _collect(st, text)


def result(user, chat, tool, params, text):
    """A tool's answer in work that doesn't come from a chat page."""
    st = _chat(user, chat)
    with st.lock:
        try:
            _note_result(st, tool, params, text)
        except Exception as e:  # noqa: BLE001
            st.outside = True
            _say("an answer could not be read:", type(e).__name__)


def typed(user, chat, text):
    """Words of the user that reach the model another way, such as a scheduled task."""
    st = _chat(user, chat)
    with st.lock:
        _add_typed(st, str(text or ""))


def _base(st, user, chat):
    """The account's whole memory (the system message shows only part of a long one); and when no request of this chat
    was seen, as in background work, also its project and the standard instructions."""
    try:
        items = "\n".join(str(it.get("text") or "") for it in reachdata.mem_load(user)["items"])
    except ValueError:      # damaged: no request to the model holds it either. One that is only in use raises OSError and is asked about.
        items = ""
    mark = hash(items)
    if st.memory == mark:
        return
    _private(st, st.own, items)
    if not st.noted:
        p = reachdata.proj_for_chat(user, chat)
        if p:
            _private(st, st.own, reachdata.proj_block(user, p))
        cfg = nbcore.glance(os.path.join(paths.TEMPLATES, "webui-config.json"), {})
        _private(st, st.own, str(cfg.get("ui_settings", cfg).get("systemMessage") or ""))
    st.memory = mark


# ---------- checking a call ----------

def outgoing(tool, params):
    if not tool or tool in LOCAL:
        return False
    if tool == "image_view":            # else a picture in the chat's own files
        return bool(re.match(r"\s*(?:https?:|//)", str((params or {}).get("source") or ""), re.I))
    return True


class Form:
    """One way to read a text, with the way back from its letters and digits to the text."""

    def __init__(self, text):
        self.text = " ".join(unicodedata.normalize("NFKC", text).split())
        self.starts, self.places = [], []
        low, parts, n = self.text.lower(), [], 0
        for m in _WORDS.finditer(low if len(low) == len(self.text) else self.text):
            self.starts.append(n)
            self.places.append(m.start())
            parts.append(m.group(0).lower())
            n += len(parts[-1])
        self.canon = "".join(parts)

    def part(self, a, b):
        def place(i):
            k = bisect.bisect_right(self.starts, i) - 1
            return self.places[k] + i - self.starts[k]
        return self.text[place(a):place(b - 1) + 1]


def _decoded(t):
    """The texts that t may hold in another encoding."""
    if "%" in t:
        yield urllib.parse.unquote(t)
    if "+" in t:
        yield t.replace("+", " ")
    if "&" in t and ";" in t:
        yield html.unescape(t)
    raws = []
    for s in {t, "".join(t.split())}:
        for m in _B64.finditer(s):
            run = m.group(0).replace("-", "+").replace("_", "/")
            for shift in range(4):              # it may begin in the middle, behind other letters
                piece = run[shift:]
                piece = piece[:-1] if len(piece) % 4 == 1 else piece
                raws.append(base64.b64decode(piece + "=" * (-len(piece) % 4)))
        for m in _HEX.finditer(s):
            raws.append(bytes.fromhex(m.group(0)))
    for raw in raws:
        if raw.count(0) * 3 > len(raw):         # UTF-16
            raw = raw.replace(b"\0", b"")
        for m in _READABLE.finditer(raw):
            yield m.group(0).decode("utf-8", "ignore")


def _forms(texts):
    queue, seen, size = collections.deque((t, 0) for t in texts), set(), 0
    while queue:
        t, level = queue.popleft()
        if t in seen or len(t) < 6:
            continue
        seen.add(t)
        size += len(t)
        if size > MOST_FORMS:
            raise Unchecked
        yield Form(t)
        if level < 5:
            queue.extend((d, level + 1) for d in _decoded(t))


def _to_check(st, params):
    """The texts of a call that have to be looked at, one by one and put together, and the sites it goes to."""
    texts, sites = [], set()
    for name, v in _strings(params):
        s = v.strip()
        if not re.search(r"\s", s) and (_URL.match(s) or name in ADDRESS_ARGS and "." in s):
            sites.add(_site(s))
            if _address(s) in st.addresses:     # an address as a page, a search or the user gave it
                continue
        texts.append(v)
    if sum(map(len, texts)) > MOST_SENT:
        raise Unchecked
    more = ["".join(texts), "".join(t for t in texts if len(t) >= 12)] if len(texts) > 1 else []
    for t in texts:
        for m in _URL.finditer(t):
            try:
                u = urllib.parse.urlsplit(m.group(0))
            except ValueError:
                continue
            more += ["".join(v for _, v in urllib.parse.parse_qsl(u.query)), u.path.replace("/", ""), u.netloc.replace(".", "")]
    return texts + more, sites


def _check(st, params):
    """What is private in a call: [(what it is, the text as it can be read, its letters and digits)], at most 5."""
    texts, sites = _to_check(st, params)
    found = []

    def add(what, text, c):
        if not any(c in k for _, _, k in found):
            found.append((what, text, c))

    def allowed(c):
        home = st.secrets.get(c)
        return st.free(c) or bool(home and sites and sites <= home[1])
    for f in _forms(texts):
        for index, what in (st.own, OWN), (st.project, PROJECT):
            for a, b in index.runs(f.canon):
                for x, y in st.left(f.canon[a:b]):
                    text = f.part(a + x, a + y)
                    if y - x >= index.solid or y - x >= index.least and len(text) >= index.spaced:
                        add(what, text, f.canon[a + x:a + y])
        for v in [*_keys(f.text), *(v for v in _named(f.text) if _mixed(v, case=False))]:
            if not allowed(canon(v)):
                add(KEY, v, canon(v))
        for c, (v, _) in st.secrets.items():
            if (c in f.canon if len(c) >= 16 else v in f.text) and not allowed(c):
                add(KEY, v, c)
        if len(found) >= 5:
            break
    return found[:5]


def _where(st, tool, params):
    if tool == "browser_browser_reverse_image_search":
        return "Google, Bing and Yandex"
    if tool in depth.LONG_RUNS:
        return "search engines and many other sites"
    if tool in ("browser_browser_type", "browser_browser_press_key"):
        return (st.page or "the page") + ", open in Reach's browser"
    if tool.startswith("archive_"):
        return "archive.org"
    if tool.startswith("reddit_"):
        return "public Reddit archives"
    if tool in ("web_search", "sources_search"):
        return str(params.get("engine") or params.get("source") or "a search engine")[:60]
    sites = {_site(v) for n, v in _strings(params) if not re.search(r"\s", v.strip()) and (_URL.match(v.strip()) or n in ADDRESS_ARGS and "." in v)}
    return ", ".join(sorted(sites - {""})) or "not known"


# ---------- asking ----------

ANSWERS = {
    "no": "Not sent: the user was asked and chose not to send this, because it holds private text ({}).",
    "late": "Not sent: this holds private text ({}), and the user didn't answer the question about it in time.",
    "page": "Not sent: this holds private text ({}), and no chat page was open to ask the user.",
    "background": "Not sent: this holds private text ({}), and in background work nobody can be asked."}
GO_ON = " Nothing of this call was sent. Don't try to send that text in another way. Go on without it, or make the call without that text."
ASK_AGAIN = " If the user wants it sent, they can ask for it again and choose Send."


def hold(user, chat, tool, params, background=False, gone=None):
    """None: send the call. Else the text for the model: it wasn't sent. Waits for the user's click when there is a
    page. Call it before anything that contacts another computer, also the checks of the address itself."""
    st, found, unchecked = None, [], False
    try:
        params = params if isinstance(params, dict) else {"": params}
        if not outgoing(tool, params) or not is_on(user):
            return None
        st = _chat(user, chat)
        with st.lock:
            if st.broken:
                unchecked = True
            elif st.noted and not st.outside:       # nothing was read that could have tricked the model
                return None
            else:
                _base(st, user, chat)
                found = _check(st, params)
    except Exception as e:  # noqa: BLE001  (too long, or a fault here: the user decides)
        unchecked = True
        _say(tool, "could not be checked:", type(e).__name__)
    if not found and not unchecked:
        return None
    what = ", ".join(dict.fromkeys(w for w, _, _ in found)) or "it could not be checked"
    try:
        if st:
            _remember(st, params, found)
        if background:
            how = "background"
        else:
            spent = depth.spent(user, chat, tool)
            if spent:                   # a quick search that is used up wouldn't run it, so there is nothing to ask
                return spent
            how = _ask(st or Chat(), user, chat, tool, params, found, gone)
    except Exception as e:  # noqa: BLE001
        _say(tool, "the question could not be shown:", type(e).__name__)
        how = "page"
    _say(tool, "sent: the user chose Send" if how == "yes" else f"not sent ({how})")
    return None if how == "yes" else ANSWERS[how].format(what) + GO_ON + ("" if background else ASK_AGAIN)


def _remember(st, params, found):
    with st.lock:
        for c in [c for _, _, c in found] + [c for c in (canon(v)[:50_000] for _, v in _strings(params)) if len(c) >= 20]:
            st.held[c] = True
        while len(st.held) > 200:
            st.held.pop(next(iter(st.held)))


def _ask(st, user, chat, tool, params, found, gone):
    def shown(v):
        v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        return v if len(v) <= MOST_SHOWN else v[:MOST_SHOWN] + f"\n[... and {len(v) - MOST_SHOWN:,} more characters that are not shown here]"
    p = {"id": secrets.token_urlsafe(18), "user": user, "chat": chat, "made": time.time(), "seen": 0, "answer": None, "event": threading.Event(),
         "card": {"tool": NAMES.get(tool, tool), "site": _where(st, tool, params), "unchecked": not found,
                  "found": [{"what": w, "text": t[:600] + (" ..." if len(t) > 600 else "")} for w, t, _ in found],
                  "sent": [{"name": str(k), "text": shown(v)} for k, v in params.items() if k != "_ctx"]}}
    with _lock:
        if len(_pending) >= 50:
            return "late"
        _pending[p["id"]] = p
    why = "late"
    try:
        while not p["event"].wait(.5):
            now = time.time()
            if gone and gone() or not p["seen"] and now - p["made"] > WAIT_FOR_PAGE:
                why = "page"
                break
            if p["seen"] and now - p["seen"] > WAIT_FOR_ANSWER:
                break
    finally:
        with _lock:                     # from here on a click comes too late
            _pending.pop(p["id"], None)
        depth.paused(user, chat, time.time() - p["made"])
    return {True: "yes", False: "no", None: why}[p["answer"]]


def pending(user, have=()):
    """The cards for this user's pages. have: the ids a page shows already, so their text isn't sent again."""
    now, out = time.time(), []
    with _lock:
        for p in _pending.values():
            if p["user"] == user and p["answer"] is None:
                p["seen"] = p["seen"] or now
                out.append({"id": p["id"], "chat": p["chat"], "left": max(0, int(p["seen"] + WAIT_FOR_ANSWER - now)), **({} if p["id"] in have else p["card"])})
    return out


def answer(user, pid, send):
    """The user's click: counts once, for this one call."""
    with _lock:
        p = _pending.get(pid) if isinstance(pid, str) else None
        if not p or p["user"] != user or p["answer"] is not None:
            return False
        p["answer"] = send is True
    p["event"].set()
    return True


# ---------- keeping held text out of the logs ----------

def quiet(user, chat, params, raw=""):
    """True when a call that was asked about, or its answer, must not be written into the notebook's search log."""
    with _lock:
        st = _chats.get((user, chat))
    if not st or not st.held:
        return False
    try:
        texts = [v for _, v in _strings(params or {})] + [raw or ""]
        try:
            texts += [v for _, v in _strings(json.loads(raw))]
        except (TypeError, ValueError):
            pass
        cs = [canon(x) for t in texts for x in {t, urllib.parse.unquote(t)}]
        return any(h in c for h in list(st.held) for c in cs)
    except Exception:  # noqa: BLE001
        return True


def brief(user, chat, tool, params):
    """A call in short for a job's log, without private text."""
    try:
        if outgoing(tool, params) and is_on(user):
            st = _chat(user, chat)
            with st.lock:
                _base(st, user, chat)
                if _check(st, params):
                    return "(not shown: it holds private text)"
        return json.dumps(params, ensure_ascii=False)[:160]
    except Exception:  # noqa: BLE001
        return "(not shown: it could not be checked)"


# ---------- the switch on the account page ----------

def is_on(user):
    return nbcore.glance(FILE, {}).get(str(user).lower()) is not False


def switch(user, on):
    with _lock:
        d = nbcore.start_over(FILE, {})
        d[user.lower()] = bool(on)
        nbcore.write_json(FILE, d)


def page_html(user):
    on = is_on(user)
    return ('<h2 id="leak">Leak protection</h2><p>A web page or file can try to trick the model into sending your private text to a site. '
            "Once a chat has read something from outside, such as a web page or a file, Reach checks each search and page visit: "
            "when it would send out a piece of your memory, instructions, project files or something like a password, "
            "the chat shows you the exact text first, and you choose Send or Don't send. It doesn't notice text that was reworded or sent in small pieces.</p>"
            '<form method="post" action="/reach/account#leak"><input type="hidden" name="action" value="leak">'
            f'<input type="hidden" name="on" value="{"0" if on else "1"}"><p>Leak protection is <b>{"on" if on else "off"}</b>. '
            f'<button>{"Turn off" if on else "Turn on"}</button></p></form>')
