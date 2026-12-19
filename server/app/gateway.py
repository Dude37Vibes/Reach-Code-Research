"""Reach gateway: sign-in, saved chats, per-chat notebooks, search log and background research jobs.

Listens on port 8080 for the home network and passes everything else on to the
model server, which now listens only on this PC (127.0.0.1:8081).
Standard library only.
"""
import base64, gzip, hashlib, hmac, html, http.client, http.server, json, os, re, secrets, socketserver
import select, socket, sqlite3, sys, threading, time, traceback, urllib.parse, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nbcore  # noqa: E402
import netguard  # noqa: E402
import officeconv  # noqa: E402
import paths  # noqa: E402
import reach_backup  # noqa: E402  (nightly backup)
import report
import afterpage
import reachdata  # noqa: E402
import watch  # noqa: E402  (scheduled tasks that watch a page or a topic)
import replies  # noqa: E402  (a reply goes on when its page goes or opens another chat)
import oldresults  # noqa: E402  (old search results and pages shrink to their links to make room)
import citecheck  # noqa: E402  (which of an answer's sources were really read)
import pace  # noqa: E402
import pagecheck  # noqa: E402  (the chat page self-test)
import updater  # noqa: E402  (Reach Server's own updates)
import bakes  # noqa: E402  (maps that wait for their lighting to be baked on this PC)
import depth  # noqa: E402  (quick or deep web search)
import deepwork  # noqa: E402  (what a deep search does)
import leakguard  # noqa: E402  (asks before private text goes out)
import meaning  # noqa: E402
import chatcontext  # noqa: E402  (coding instructions, and which reasoning goes back to the model)
import speed  # noqa: E402  (answers that the page already has)
import export  # noqa: E402  (an answer or a chat as Word or PDF)
import help as helppage  # noqa: E402  (What can Reach do?)

LISTEN = ("0.0.0.0", int(os.environ.get("REACH_GATEWAY_PORT", "8080")))     # test copies use other ports
UPSTREAM = ("127.0.0.1", int(os.environ.get("REACH_UPSTREAM_PORT", "8081")))
UPSTREAM_ORIGIN = f"http://127.0.0.1:{UPSTREAM[1]}"
DATA = paths.DATA
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
WEBUI_CONFIG = os.path.join(paths.TEMPLATES, "webui-config.json")   # a program file: updates bring new instructions
COOKIE = "reach_session"
SESSION_DAYS = 30
CTX_LIMIT = int(os.environ.get("REACH_CONTEXT") or 131072)
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade", "host", "cookie", "content-length", "origin", "referer"}

OWN_TOOL_PREFIXES = ("notebook_", "files_", "image_", "archive_", "reddit_", "jobs_", "code_", "pages_", "memory_", "chats_",
                     "tools_", "skills_")
SEARCH_TOOLS = {"web_search": "query", "archive_search": "query", "archive_fulltext": "query",
                "reddit_search": "query", "browser_browser_reverse_image_search": "source",
                "web_quick_research": "query", "web_detailed_research": "query", "sources_search": "query", "assets_search": "query"}
OPEN_TOOLS = {"page_fetch": "url", "pdf_read": "url", "browser_browser_navigate": "url", "image_view": "source",
              "archive_item": "identifier", "reddit_thread": "link"}

os.makedirs(DATA, exist_ok=True)
KEY_FILE = os.path.join(DATA, "internal.key")
if not os.path.exists(KEY_FILE):
    with open(KEY_FILE, "w", encoding="utf-8") as f:
        f.write(secrets.token_hex(24))
with open(KEY_FILE, encoding="utf-8") as f:
    INTERNAL_KEY = f.read().strip()

# Keys made by reach-keys.ps1 at start. Never logged or shown.
# model-key.txt: the gateway's key for llama-server (--api-key-file). service-key.txt: the research tool's key for
# the gateway (it may only use /v1/ model calls, which the gateway passes on with the model key).
MODEL_KEY_FILE = os.path.join(DATA, "model-key.txt")
SERVICE_KEY_FILE = os.path.join(DATA, "service-key.txt")
SERVICE_USER = "_research-tool"
_KEYS = {}


def _key(path):
    try:
        st = os.stat(path)
    except OSError:
        return ""
    cached = _KEYS.get(path)
    if cached and cached[0] == st.st_mtime:
        return cached[1]
    with open(path, encoding="utf-8-sig") as f:
        k = f.read().strip()
    _KEYS[path] = (st.st_mtime, k)
    return k


def model_auth():
    k = _key(MODEL_KEY_FILE)
    return {"Authorization": "Bearer " + k} if k else {}


# ---------- tools may not reach this PC or the home network ----------
NO_URL_CHECK = ("notebook_", "memory_", "files_", "pages_", "chats_", "skills_", "tools_", "code_", "jobs_")
QUERY_ONLY = {"web_search", "sources_search", "assets_search", "archive_search", "archive_fulltext", "reddit_search", "web_quick_research",
              "web_detailed_research", "web_generate_report"}
BARE_URL_ARGS = {("page_fetch", "url"), ("pdf_read", "url"), ("browser_browser_navigate", "url")}
REDIRECT_CHECK = {"page_fetch", "pdf_read", "image_view", "browser_browser_reverse_image_search"}
_URLISH = re.compile(r"^\s*[a-z][a-z0-9+.-]*:(//|\\\\)", re.I)


PACED = {"page_fetch": "url", "pdf_read": "url", "browser_browser_navigate": "url", "image_view": "source"}     # visits to a site's pages
FREE_ENGINES = {"searxng", "wayback", "wikipedia", "wikinews", "arxiv", "pubmed", "openalex", "zenodo", "gutenberg", "openlibrary",
                "stackexchange", "pubchem", "federal_register"}


def free_engine(tool, params):
    """An engine Reach doesn't have (older chats name some that needed a key) becomes the general one. True when it was changed."""
    if tool != "web_search" or str(params.get("engine") or "").strip().lower() in FREE_ENGINES:
        return False
    params["engine"] = "searxng"
    return True


def paced(tool, params):
    """The web address a tool is about to visit, or None."""
    url = str((params or {}).get(PACED.get(tool)) or "").strip()
    if tool == "image_view" and not re.match(r"https?://", url, re.I):
        return None             # a picture in the chat's own files
    return (url if "://" in url else "http://" + url) if url else None


def page_part(user, tool, params):
    """What is remembered of the page that page_fetch wants, and which part of it."""
    if tool != "page_fetch":
        return None
    try:
        return pace.Part(user, params)
    except (KeyError, TypeError, ValueError):
        return None             # the reader itself says what is wrong with the call


def after_visit(tool, params, text, error):
    """Notes whether the site asked for a rest; returns the text with a line about it."""
    url = paced(tool, params)
    if not url:
        return text
    if (error or len(text) < 1000) and re.search(r"\b(?:status code|http(?:/[\d.]+)?(?: error)?)\W{0,3}429\b|\b429:? too many requests", text, re.I):
        return text + "\n\n" + pace.slow(url)
    if not error:
        pace.fine(url)
    return text


def tool_url_problem(tool, params, gone=None, known=False):
    """The text to answer with when a tool call would open an address on this PC or the home network, or a site that must be
    left alone for now; else None, after waiting for the site's turn. known: the page is remembered, so nothing is visited."""
    if not tool or tool.startswith(NO_URL_CHECK) or tool in QUERY_ONLY:
        return None
    urls = []

    def walk(key, v):
        if isinstance(v, dict):
            for kk, vv in v.items():
                if kk != "_ctx":
                    walk(kk, vv)
        elif isinstance(v, list):
            for x in v:
                walk(key, x)
        elif isinstance(v, str):
            s = v.strip()
            if _URLISH.match(s):
                urls.append(s)
            elif s.startswith("//"):
                urls.append("http:" + s)
            elif s and (tool, key) in BARE_URL_ARGS:
                urls.append("http://" + s)

    walk(None, params or {})
    for u in urls:
        if not netguard.url_allowed(u):
            return netguard.REFUSAL
    if known:
        return None
    site = paced(tool, params)
    if site:
        p = pace.wait(site, gone)
        if p:
            return p
    if tool in REDIRECT_CHECK:
        for u in urls:
            seen = {}
            p = netguard.check_redirects(u, seen=seen, stop=pace.refusal)
            if p:
                return p
            if site and seen:
                if pace.key(seen["url"]) != pace.key(site):
                    pace.note(seen["url"])
                if seen["status"] == 429 or seen["status"] == 503 and seen["retry_after"]:
                    return pace.slow(seen["url"], seen["retry_after"])
    return None


# ---------- memory written after web content waits for the user's Keep ----------
WEB_TOOL_PREFIXES = ("sources_", "assets_", "web_", "page_", "pdf_", "browser_", "archive_", "reddit_", "image_")
TAINT = {}      # (user, chat) -> True when this turn has had web content; a chat that isn't in it counts as True


def remember(kept, key, value, most=500):
    """Sets kept[key] and lets go of the keys set longest ago, so a list per chat doesn't grow until the next start."""
    kept.pop(key, None)
    kept[key] = value
    while len(kept) > most:
        try:
            kept.pop(next(iter(kept)), None)
        except (StopIteration, RuntimeError):   # another thread is at it too
            break


def is_web_tool(name):
    return bool(name) and name.startswith(WEB_TOOL_PREFIXES)


def turn_has_web(msgs):
    """True if any tool call after the last user message used a web tool."""
    for m in _this_reply(msgs):
        for tc in m.get("tool_calls") or []:
            if is_web_tool(((tc or {}).get("function") or {}).get("name")):
                return True
        if m.get("role") == "tool" and is_web_tool(m.get("name")):
            return True
    return False


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ============================ storage ============================

class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(os.path.join(DATA, "reach.db"), check_same_thread=False)
        self.db.executescript("""
        create table if not exists users(name text primary key collate nocase, pw text, admin int, created text);
        create table if not exists sessions(token text primary key, user text, expires real);
        create table if not exists convs(user text, id text, last_modified real, name text, data text,
                                         primary key(user, id));
        create table if not exists blobs(user text, kind text, rev real, data text, primary key(user, kind));
        create table if not exists deleted(user text, id text, at real, primary key(user, id));
        create table if not exists code_sessions(user text, id text, updated real, title text, project text, pc text,
                                                 data text, primary key(user, id));
        """)
        self.db.commit()

    def q(self, sql, args=(), one=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchall()
            self.db.commit()
            return (rows[0] if rows else None) if one else rows


store = Store()
afterpage.STORE = store


def hash_pw(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + salt.hex() + "$" + h.hex()


def check_pw(pw, stored):
    try:
        _, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(got.hex(), h)
    except (ValueError, AttributeError):
        return False


def user_count():
    return store.q("select count(*) from users", one=True)[0]


def chat_name(user, chat):
    row = store.q("select name from convs where user=? and id=?", (user, chat), one=True)
    return row[0] if row else None


# ============================ pages ============================

ICON_LINKS = ('<link rel="icon" type="image/png" sizes="32x32" href="/reach/static/brand/reach-icon-32.png">'
              '<link rel="icon" type="image/png" sizes="192x192" href="/reach/static/brand/reach-icon-192.png">'
              '<link rel="apple-touch-icon" href="/reach/static/brand/reach-icon-192.png">'
              '<meta name="theme-color" content="#0b1220">')


def page(title, body, user=None, auth=False):
    nav = ""
    if user:
        nav = (f'<nav><a href="/">Chat</a><a href="/reach/projects">Projects</a><a href="/reach/pages">Live pages</a>'
               f'<a href="/reach/notebooks">Notebooks</a><a href="/reach/jobs">Research jobs</a>'
               f'<a href="/reach/schedules">Scheduled</a>'
               f'<a href="/reach/code">Reach App</a><a href="/reach/account">Account</a><a href="/reach/help">Help</a>'
               f'<a href="/?reach-signout=1">Sign out ({html.escape(user)})</a></nav>')
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)} · Reach</title>{ICON_LINKS}<link rel="stylesheet" href="/reach/static/pages.css"></head>
<body class="{'auth' if auth else ''}">{nav}<main><h1>{html.escape(title)}</h1>{body}</main></body></html>"""


def form_page(title, action, fields, button, message="", extra=""):
    inputs = "".join(f'<label>{html.escape(label)}<input name="{n}" type="{t}" autocomplete="{ac}" required></label>'
                     for n, label, t, ac in fields)
    msg = f'<p class="msg">{html.escape(message)}</p>' if message else ""
    return page(title, f'{msg}<form method="post" action="{action}">{inputs}<button>{html.escape(button)}</button></form>{extra}',
                auth=True)


def managed_settings():
    """Settings set during Reach updates. They win over anything a browser or an account has saved."""
    try:
        with open(WEBUI_CONFIG, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data.get("ui_settings", data) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def strip_managed(config_text):
    """Remove managed settings from a saved browser config, so an account never stores them."""
    try:
        cfg = json.loads(config_text)
    except (TypeError, ValueError):
        return config_text
    if not isinstance(cfg, dict):
        return config_text
    for k in managed_settings():
        cfg.pop(k, None)
    return json.dumps(cfg, ensure_ascii=False)


MANAGED_BOOT = """<script>(function(){var M=%s;window.REACH_MANAGED=M;try{
var c=JSON.parse(localStorage.getItem('LlamaUi.config')||'{}');if(!c||typeof c!=='object')c={};
for(var k in M)c[k]=M[k];localStorage.setItem('LlamaUi.config',JSON.stringify(c));
var o=JSON.parse(localStorage.getItem('LlamaUi.userOverrides')||'[]');
if(Array.isArray(o))localStorage.setItem('LlamaUi.userOverrides',JSON.stringify(o.filter(function(k){return !(k in M);})));
}catch(e){console.warn('[reach] managed settings',e);}
try{var A=%s,L=JSON.parse(localStorage.getItem('LlamaUi.alwaysAllowedTools')||'[]');if(!Array.isArray(L))L=[];
for(var i=0;i<A.length;i++)if(L.indexOf(A[i])<0)L.push(A[i]);
var O=%s;L=L.filter(function(k){return O.indexOf(k)<0;});localStorage.setItem('LlamaUi.alwaysAllowedTools',JSON.stringify(L));
var D=JSON.parse(localStorage.getItem('LlamaUi.disabledToolKeys')||'[]');if(!Array.isArray(D))D=[];
for(i=0;i<O.length;i++)if(D.indexOf(O[i])<0)D.push(O[i]);localStorage.setItem('LlamaUi.disabledToolKeys',JSON.stringify(D));
window.REACH_PAGE_OFF=O;
}catch(e){console.warn('[reach] allowed tools',e);}})();</script>"""

# Reach's own tools run without a permission prompt on every device.
# The chat page keys an allowed tool as "mcp-llama-server:<server>:<tool>" in LlamaUi.alwaysAllowedTools
# (read from llama.cpp b13171's page; check again after a llama.cpp update). The user can still pick
# "Always ask" in the chat page's tool permissions, which overrides this list.
_ALLOWED = {"at": 0.0, "keys": []}


def reach_tool_keys():
    if time.time() - _ALLOWED["at"] < 600 and _ALLOWED["keys"]:
        return _ALLOWED["keys"]
    try:
        tools = upstream_json("GET", "/tools", timeout=20)
        keys = sorted({f"mcp-llama-server:{t['mcp_server']}:{t['tool']}" for t in tools
                       if isinstance(t, dict) and t.get("mcp_server") and t.get("tool")})
    except Exception:  # noqa: BLE001
        keys = []
    if keys:
        _ALLOWED.update(at=time.time(), keys=keys)
    return keys or _ALLOWED["keys"]

ACTIVITY = [time.time()]   # the last real use by a signed-in user (the updater installs only after a quiet spell)
WORKING = set()            # real-use requests being answered now, tool calls included


def model_ok():
    try:
        conn = http.client.HTTPConnection(*UPSTREAM, timeout=3)
        conn.request("GET", "/health")
        ok = conn.getresponse().status == 200
        conn.close()
        return ok
    except OSError:
        return False


CODE_TOOLS_FROM_SERVER = ("sources_", "assets_", "web_", "page_", "pdf_", "archive_", "reddit_", "browser_", "fetch", "search", "tools_", "skills_")

# ============================ tool search ============================
# The ~50 server tools take ~9,000 tokens of every request. The Reach App and scheduled tasks get a core set plus
# tools_search, which loads the rest on demand: the tool result ends with "LOADED: a, b", and every later request of that
# chat includes those tools (and any tool already called). Chats in the chat page get the whole list minus
# HIDDEN_CHAT_TOOLS. The Reach App's own local tools are always sent; those of its add-ons come when a chat needs them
# (pick_addon_tools).
CORE_TOOLS = {
    "chat": {"web_search", "web_quick_research", "page_fetch", "pdf_read", "image_view", "notebook_read", "notebook_add",
             "notebook_check_searched", "files_save", "files_read", "files_list", "code_run", "pages_save", "memory_add",
             "chats_search", "tools_search", "skills_load"},
    "code": {"web_search", "page_fetch", "pdf_read", "image_view", "tools_search", "skills_load"},
}
SERVER_TOOLS = {"names": set(), "at": 0.0}
LOADED_RE = re.compile(r"LOADED: ([A-Za-z0-9_, ]+)")

# Chats: tools hidden from every chat request, the same way on every request so the cached start never changes.
# mcp.json is left alone: to bring one back, take its name out of this set and restart the gateway.
HIDDEN_CHAT_TOOLS = {"tools_search", "web_get_configuration", "web_list_search_engines", "web_list_strategies",
                     "web_analyze_documents", "web_generate_report", "browser_browser_navigate_back",
                     # the chat page's own built-ins: run_javascript and search_chats are
                     # switched off in Reach (code_run does run_javascript's job in Reach's own sandbox; search_chats
                     # reads every chat in the browser); get_info does nothing here
                     "run_javascript", "search_chats", "get_info"}
# Two of those run inside the chat page, from the page's own tool list, so hiding them from the request isn't enough:
# the page is told to switch them off (PAGE_OFF_KEYS, in MANAGED_BOOT and reach.js), and as a last line, if a call to
# one still runs, block_page_tool_results() replaces its result before the model sees it.
PAGE_OFF_TOOLS = {"run_javascript", "search_chats"}
PAGE_OFF_KEYS = ["browser:run_javascript", "browser:search_chats"]    # the page's keys: "<source>:<tool>" (b13171)
PAGE_OFF_RESULT = "This tool is switched off in Reach, so it did not run and nothing was returned."


def block_page_tool_results(obj):
    """Replace the result of any switched-off page tool in the conversation. Returns True when something changed.
    The same input always gives the same output, so the start of the chat the model server has read stays the same."""
    msgs = obj.get("messages")
    if not isinstance(msgs, list):
        return False
    ids = set()
    for m in msgs:
        if isinstance(m, dict) and m.get("role") == "assistant" and isinstance(m.get("tool_calls"), list):
            for c in m["tool_calls"]:
                if isinstance(c, dict) and ((c.get("function") or {}).get("name") in PAGE_OFF_TOOLS):
                    ids.add(c.get("id"))
    changed = False
    for m in msgs:
        if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") in ids and m.get("content") != PAGE_OFF_RESULT:
            m["content"] = PAGE_OFF_RESULT
            changed = True
    if changed:
        log("blocked the result of a switched-off chat-page tool (", len(ids), "call(s) )")
    return changed
# Chats: shorter descriptions for the three web research tools (the research add-on's own text is left as it is).
CHAT_TOOL_DESCRIPTIONS = {
    "web_search": (
        "Search the web or one specialist source and get raw results (title, link, snippet) back in seconds.\n"
        "Use it for almost every lookup; use web_quick_research or web_detailed_research only when you want a written "
        "summary built from many sources.\n"
        "engine is required, one of: searxng (general web: several search engines at once), wayback (archived copies: "
        "the query is a full URL or a bare domain), wikipedia, wikinews, arxiv, pubmed, openalex, zenodo, gutenberg, "
        "openlibrary, stackexchange, pubchem, federal_register."),
    "web_quick_research": (
        "Run a multi-step research pass that searches, reads several sources and returns a short summary with its "
        "sources; takes 1-5 minutes.\n"
        "Use it for an open question that needs a quick overview of several sources; use web_search for a direct "
        "lookup and web_detailed_research when the question needs a thorough analysis. Leave strategy empty."),
    "web_detailed_research": (
        "Run a thorough research analysis over many searches and sources and return detailed findings with their "
        "sources; takes 5-15 minutes.\n"
        "Use it only for hard, open-ended questions where depth matters more than time; use web_search for direct "
        "lookups and web_quick_research for a faster overview. Leave strategy empty."),
}


def prepare_chat_tools(obj):
    """Chats: drop the hidden tools and put in the shorter descriptions. Returns True when the request changed."""
    tools = obj.get("tools")
    if not isinstance(tools, list):
        return False
    kept, changed = [], False
    for t in tools:
        fn = (t or {}).get("function") or {}
        name = fn.get("name")
        if name in HIDDEN_CHAT_TOOLS:
            changed = True
            continue
        if name in CHAT_TOOL_DESCRIPTIONS and fn.get("description") != CHAT_TOOL_DESCRIPTIONS[name]:
            fn["description"] = CHAT_TOOL_DESCRIPTIONS[name]
            changed = True
        kept.append(t)
    obj["tools"] = kept
    if len(kept) != _CHAT_TOOL_COUNT[0]:   # one line in gateway.log whenever the count a chat gets changes
        _CHAT_TOOL_COUNT[0] = len(kept)
        log("chat tool list:", len(kept), "tools")
    return changed


_CHAT_TOOL_COUNT = [0]


def server_tool_names():
    if not SERVER_TOOLS["names"] or time.time() - SERVER_TOOLS["at"] > 300:
        try:
            SERVER_TOOLS["names"] = {t["tool"] for t in upstream_json("GET", "/tools", timeout=30)}
            SERVER_TOOLS["at"] = time.time()
        except Exception as e:  # noqa: BLE001
            log("tool list failed:", e)
    return SERVER_TOOLS["names"]


def _text_of(content):
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return str(content or "")


def trim_tools(obj, client):
    """Leave out the server tools the model hasn't asked for. Returns True when the request changed."""
    tools = obj.get("tools")
    if not isinstance(tools, list) or len(tools) < 10:
        return False
    names = [((t or {}).get("function") or {}).get("name") for t in tools]
    if "tools_search" not in names:
        return False
    server = server_tool_names()
    if not server:
        return False
    try:
        reachdata.catalog_save([t for t, n in zip(tools, names) if n in server], client)
    except OSError as e:
        log("catalog:", e)
    loaded = set()
    for m in obj.get("messages") or []:
        if not isinstance(m, dict):
            continue
        for c in m.get("tool_calls") or []:
            loaded.add(((c or {}).get("function") or {}).get("name"))
        if m.get("role") == "tool":
            for mm in LOADED_RE.finditer(_text_of(m.get("content"))):
                loaded.update(x.strip() for x in mm.group(1).split(","))
    core = CORE_TOOLS["code" if client == "code" else "chat"]
    keep = [t for t, n in zip(tools, names) if n not in server or n in core or n in loaded]
    if len(keep) == len(tools):
        return False
    obj["tools"] = keep
    return True


def addon_offers(header):
    """What the Reach App says about its add-ons' tools (X-Reach-Addons), as far as it makes sense."""
    try:
        offers = json.loads(header) if header and len(header) < 20000 else []
    except ValueError:
        return []
    out = []
    for o in offers if isinstance(offers, list) else []:
        if not isinstance(o, dict) or not re.fullmatch(r"[a-z0-9-]{1,40}", str(o.get("id"))):
            continue
        lists = {k: [x for x in o.get(k) or [] if isinstance(x, str) and x.strip()] if isinstance(o.get(k), list) else [] for k in ("tools", "first", "words")}
        if lists["tools"] and set(lists["first"]) & set(lists["tools"]):
            out.append({"id": o["id"], "note": str(o.get("note") or "")[:400], **lists})
    return out


def pick_addon_tools(obj, offers, user, chat):
    """The tools of an add-on go along once this chat needs them: one of them was called, or the user wrote about its subject.
    Until then only its first tool does. From then on they stay for this chat, also after a summary (kept in the notebook's
    meta.json): a tool list that changes makes the model server read the whole chat again. Returns True when the request changed."""
    tools, msgs = obj.get("tools"), [m for m in obj.get("messages") or [] if isinstance(m, dict)]
    if not offers or not isinstance(tools, list):
        return False
    meta_path = os.path.join(nbcore.nb_dir(user, chat), "meta.json") if chat and re.fullmatch(r"[A-Za-z0-9-]{8,80}", chat) else None
    kept = nbcore.glance(meta_path, {}).get("addon_tools") if meta_path else None
    kept = set(kept) if isinstance(kept, list) else set()
    called = {((c or {}).get("function") or {}).get("name") for m in msgs for c in m.get("tool_calls") or [] if isinstance(c, dict)}
    words, new, out, changed = None, set(), {}, False
    for o in offers:
        if o["id"] in kept:
            continue
        if not called & set(o["tools"]):
            if words is None:
                words = "\n".join(depth.own_words(_text_of(m.get("content"))) for m in msgs if m.get("role") == "user")
            if not any(re.search(r"(?<![A-Za-z0-9])" + re.escape(w.strip()) + r"(?![A-Za-z0-9])", words, re.I) for w in o["words"]):
                out.update({n: o for n in o["tools"]})
                continue
        new.add(o["id"])
    if new and meta_path:
        try:
            nbcore.ensure(os.path.dirname(meta_path), chat_name(user, chat), chat)
            with nbcore._lock:
                meta = nbcore.read_json(meta_path, {})
                meta["addon_tools"] = sorted(set(meta.get("addon_tools") or []) | new)
                nbcore.write_json(meta_path, meta)
        except (OSError, ValueError) as e:      # the messages still say it
            log("add-on tools:", type(e).__name__, e)
    keep = []
    for t in tools:
        fn = (t or {}).get("function") or {}
        o = out.get(fn.get("name"))
        if o and fn["name"] not in o["first"]:
            changed = True
            continue
        if o and o["note"] and fn["name"] == o["first"][0]:
            t = {**t, "function": {**fn, "description": (fn.get("description") or "") + " " + o["note"]}}
            changed = True
        keep.append(t)
    obj["tools"] = keep
    return changed


# ============================ jobs ============================

JOB_NOTE = """

## Background research job
You are running as an unattended background research job. Nobody will answer questions until the job ends,
so never stop to ask; decide and keep working. Your notebook (notebook_read) is the memory of this work:
read it first, check notebook_check_searched before each search, and save every lead, ruled-out item,
fact and next step with notebook_add the moment you find it. Work through the next steps, then find new
angles. When you have truly run out of useful things to try, reply with exactly: ALL DONE"""


JOB_RETRIES, JOB_RETRY_WAIT = 10, 30


class Job:
    def __init__(self, user, chat, chat_label, instructions, hours, ctx):
        self.id = time.strftime("%Y%m%d-%H%M%S")
        self.user, self.chat, self.chat_label = user, chat, chat_label
        self.instructions, self.hours, self.ctx = instructions, hours, ctx
        self.started = time.time()
        self.deadline = self.started + hours * 3600
        self.status, self.stop_flag = "running", False
        self.events, self.tool_calls, self.compactions = [], 0, 0
        self.thread = threading.Thread(target=self.run, daemon=True)

    def note(self, text):
        self.events.append(f"{time.strftime('%H:%M')} {text}")
        self.events = self.events[-200:]

    def summary(self):
        mins = int((time.time() - self.started) / 60)
        last = "\n".join(self.events[-6:])
        return (f"Job {self.id} for chat '{self.chat_label}': {self.status}, {mins} min so far of {self.hours} h, "
                f"{self.tool_calls} tool calls, {self.compactions} compactions.\nLatest:\n{last}")

    def run(self):
        try:
            self._run()
            if self.status == "running":
                self.status = "finished"
        except Exception as e:  # noqa: BLE001
            self.status = f"failed: {e}"
            self.note(f"Stopped by an error: {e}")
            traceback.print_exc()
        finally:
            self.write_report()

    def write_report(self):
        path = nbcore.nb_dir(self.user, self.chat)
        nbcore.ensure(path)
        with open(nbcore.file_path(path, f"job-{self.id}.md"), "w", encoding="utf-8") as f:
            f.write(f"# Research job {self.id}\n\nInstructions: {self.instructions}\n\n{self.summary()}\n\n## Log\n" +
                    "\n".join(self.events))

    def ask(self, body):
        """One request to the model. A job runs for hours, so an error (a restart, an update) is waited out; None when
        the job was stopped or its time ran out meanwhile. A refused request (400) is the caller's to make smaller."""
        tries = 0
        while True:
            try:
                return upstream_json("POST", "/v1/chat/completions", body, timeout=3600, use="a research job", stop=lambda: self.stop_flag)
            except JobStopped:
                return None
            except (OSError, http.client.HTTPException, UpstreamError, ValueError) as e:
                if getattr(e, "status", 0) == 400 or tries >= JOB_RETRIES:
                    raise
                tries += 1
                self.note(f"The model gave no answer ({str(e)[:150] or type(e).__name__}). Trying again in {JOB_RETRY_WAIT} s ({tries} of {JOB_RETRIES}).")
            until = time.time() + JOB_RETRY_WAIT
            while time.time() < until:
                if self.stop_flag or time.time() >= self.deadline:
                    return None
                time.sleep(0.5)

    def _run(self):
        raw_cfg = nbcore.read_json(WEBUI_CONFIG, {})
        cfg = raw_cfg.get("ui_settings", raw_cfg)
        system = (cfg.get("systemMessage") or "") + JOB_NOTE
        compaction_prompt = cfg.get("compactionPrompt") or "Summarize the work so far briefly."
        tools = [t["definition"] for t in upstream_json("GET", "/tools") if not t["tool"].startswith("jobs_")]
        task = (f"Background research job. Instructions from the user:\n{self.instructions}\n\n"
                f"You may work for up to {self.hours} hours. Start by reading your notebook with notebook_read.")
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": task}]
        nudges = refused = 0
        self.note("Started.")
        while not self.stop_flag and time.time() < self.deadline:
            try:
                resp = self.ask({"messages": msgs, "tools": tools, "stream": False})
                refused = 0
            except UpstreamError as e:
                refused += 1
                if refused > 1 or len(msgs) < 3:   # made smaller once already: something else is wrong
                    raise
                self.note(f"The model refused the request ({str(e)[:150]}).")
                msgs = self.compact(system, task, compaction_prompt, msgs)
                if msgs is None:
                    break
                continue
            if resp is None:
                break
            choice = resp["choices"][0]["message"]
            usage = resp.get("usage") or {}
            used = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)     # the reasoning stays in the job's messages
            calls = choice.get("tool_calls") or []
            msgs.append(chatcontext.own_message(choice))
            if calls:
                for c in calls:
                    if self.stop_flag:
                        break
                    fn = c.get("function", {})
                    name = fn.get("name", "")
                    try:
                        params = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        params = {}
                    self.tool_calls += 1
                    self.note(f"{name} {leakguard.brief(self.user, self.chat, name, params)}")
                    text = run_tool(self.user, self.chat, name, params)
                    msgs.append({"role": "tool", "tool_call_id": c.get("id"), "content": tool_content(text)})
            else:
                content = (choice.get("content") or "").strip()
                self.note("Said: " + content[:300].replace("\n", " "))
                if "ALL DONE" in content or nudges >= 4:
                    self.note("Finished: nothing left to try.")
                    break
                nudges += 1
                msgs.append({"role": "user", "content": "Keep going: check the next steps in your notebook and try new angles. "
                                                        "If truly nothing useful is left, reply with exactly: ALL DONE"})
            if used > CTX_LIMIT * 0.6:
                self.note(f"Compacting ({used} tokens).")
                msgs = self.compact(system, task, compaction_prompt, msgs)
                if msgs is None:
                    break
        if self.stop_flag:
            self.status = "stopped"
            self.note("Stopped by the user.")
        elif time.time() >= self.deadline:
            self.note("Time limit reached.")

    def compact(self, system, task, compaction_prompt, msgs):
        self.compactions += 1
        resp = self.ask({"messages": [{"role": "system", "content": "You summarize research sessions."},
                                      {"role": "user", "content": compaction_prompt + "\n\n---\n" + transcript_text(msgs)[-200000:]}],
                         "stream": False})
        if resp is None:
            return None
        return [{"role": "system", "content": system}, {"role": "user", "content": task},
                {"role": "user", "content": "Summary of the work so far (details are in your notebook):\n" +
                 (resp["choices"][0]["message"].get("content") or "") + "\n\nRead the notebook with notebook_read, then continue."}]


# ============================ scheduled tasks ============================
# A thread checks every 30 s for due tasks and runs them one at a time. A "chat" task runs the prompt with the
# chat's tools (like a short unattended chat) and saves the question and answer as a new chat in the account;
# a "research" task runs a background research job into that chat's notebook. Either way a notice appears on
# the chat page.

SCHED_NOTE = """

## Scheduled task
You are running a scheduled task the user set up earlier. Nobody is watching, so never stop to ask questions:
decide sensibly and finish the task. Use tools as needed (search the web for anything current). End with the
complete result the user wants to read, written for them; mention today's date where it matters."""
SCHED_STEPS = 40
SCHED_FINISH = ("This was the last step with tools. Write the complete result now from what you found so far, for the user to read; "
                "say what you couldn't check.")
SCHED_LOCK = threading.Lock()         # chat tasks run one at a time: the model answers one request at a time anyway
SCHED_JOB_LOCK = threading.Lock()     # research tasks too, but a job of hours doesn't hold up the chat tasks
SCHED_RUNNING = {}


def new_chat(user, title, prompt, answer, reasoning=""):
    """Save a chat (system, user, assistant) in the account so it shows up in the chat list. Returns its id and the answer's id."""
    cid = str(uuid.uuid4())
    ms = int(time.time() * 1000)
    ids = [str(uuid.uuid4()) for _ in range(3)]
    root, ask, ans = ids
    msgs = [
        {"id": root, "convId": cid, "parent": None, "children": [ask], "role": "system", "type": "root", "content": "",
         "timestamp": ms, "toolCalls": ""},
        {"id": ask, "convId": cid, "parent": root, "children": [ans], "role": "user", "type": "text", "content": prompt,
         "timestamp": ms, "toolCalls": "", "extra": []},
        {"id": ans, "convId": cid, "parent": ask, "children": [], "role": "assistant", "type": "text", "content": answer,
         "timestamp": ms + 1, "toolCalls": "", "model": "reach-research-code", **({"reasoningContent": reasoning} if reasoning else {})},
    ]
    data = {"conversation": {"id": cid, "name": title[:120], "currNode": ans, "lastModified": ms}, "messages": msgs, "stamp": ms}
    store.q("insert or replace into convs values(?,?,?,?,?)", (user, cid, float(ms), title[:120], json.dumps(data, ensure_ascii=False)))
    return cid, ans


def set_chat_answer(user, cid, ans, answer):
    """Fills in the task's own answer, also when the user has written more in that chat since."""
    with store.lock:
        _set_chat_answer(user, cid, ans, answer)


def _set_chat_answer(user, cid, ans, answer):
    row = store.q("select data, last_modified from convs where user=? and id=?", (user, cid), one=True)
    if not row:
        return
    data = json.loads(row[0])
    for m in data["messages"]:
        if m["id"] == ans:
            m["content"] = answer
    ms = max(int(time.time() * 1000), int(row[1]) + 1)   # always newer than what the browsers have
    data["conversation"]["lastModified"] = data["stamp"] = ms
    store.q("update convs set data=?, last_modified=? where user=? and id=?", (json.dumps(data, ensure_ascii=False), float(ms), user, cid))


# ---------- a deep search whose page went: its answer goes into the stored chat (cases: quality/CASES-1.9.0-deep.md)
DEEP_FAILED = "The deep search couldn't be done, and nobody was there to go on by hand. Ask again, or ask for a quick search."
DEEP_LOST = "The deep search was interrupted when Reach restarted. "


def question_id(headers):
    q = headers.get("X-Reach-Question") or ""
    return q if re.fullmatch(r"[A-Za-z0-9-]{8,80}", q) else None


def deep_text(user, chat, text, mine=()):
    """The answer with the same source marks and footer that the page would show."""
    try:
        known = citecheck.Sources(nbcore.nb_dir(user, chat), [], _text_of)
        known.read.update(dict(mine))
        known.web = known.web or bool(mine)
        return known.text(text, {}) + known.footer() if known.web else text
    except Exception as e:  # noqa: BLE001
        log("deep answer marks:", type(e).__name__, e)
        return text


DEEP_TRIES = {}            # user, chat -> (failed tries, next try): growing pauses, and after 10 the entry is set aside


def deliver_deep(user, chat, entry, text):
    """Writes it. True when the entry is done with (written, already there, or nowhere to go), "aside" when it couldn't be
    written in 10 tries. Never raises."""
    key = (user, chat, entry.get("run"))
    tries, after = DEEP_TRIES.get(key, (0, 0))
    if time.time() < after:
        return False
    try:
        how = afterpage.write_reply(user, chat, entry.get("qid") or "", text, question=entry.get("question") or "", seen=bool(entry.get("seen")))
    except Exception as e:  # noqa: BLE001
        tries += 1
        if tries >= 10:
            log(f"deep answer for {user} in {chat} not written in {tries} tries, set aside in deepruns-aside.json:", type(e).__name__, e)
            DEEP_TRIES.pop(key, None)
            try:
                deepwork.set_aside(user, chat, entry.get("run"))
                reachdata.notice_add(user, f"A deep search finished in “{chat_name(user, chat) or 'a chat'}”, but its answer couldn't be written into the chat. "
                                     "It is in the chat's notebook.", f"/#/chat/{chat}")
            except Exception as e2:  # noqa: BLE001
                log("deepruns.json:", type(e2).__name__, e2)
            return "aside"
        DEEP_TRIES[key] = (tries, time.time() + min(600, 5 * 2 ** tries))
        return False
    DEEP_TRIES.pop(key, None)
    log("deep search answer for", user, "in", chat, ":", how)
    try:
        if how == "written":
            reachdata.notice_add(user, f"A deep search finished: “{chat_name(user, chat) or 'a chat'}”. Its answer is in the chat.", f"/#/chat/{chat}")
    except Exception as e:  # noqa: BLE001
        log("deep answer notice:", type(e).__name__, e)
    try:
        deepwork.forget(user, chat, entry.get("run"))
    except Exception as e:  # noqa: BLE001
        log("deepruns.json:", type(e).__name__, e)
    return True


def deep_leftover(entry):
    """The text for an entry whose run is gone (Reach restarted)."""
    return entry.get("answer") or (DEEP_FAILED if entry.get("failed") else DEEP_LOST + (
        "This is what had been confirmed by then:\n\n" + "\n".join(f"- {c['claim']} ({c['url']})" for c in entry.get("claims") or [])
        if entry.get("claims") else "Nothing had been confirmed by then. Ask again."))


def deliver_deep_loop():
    """A finished run whose answer no page took is written into its chat: at once when the asking page is gone and hasn't
    asked about it for 90 s; while it asks, not; when its call is still open, 90 s after the end; 90 s after a page began
    to fetch it without saying it had read it.
    An entry whose run is gone (a restart) is written as it stands. Nothing here ends the loop."""
    while True:
        try:
            now, live = time.time(), set()
            for run in deepwork.runs():
                try:
                    live.add((run.user, run.chat))
                    with deepwork.OUT:          # the one way out: a page's claim waits for this write, and then sees "chat"
                        if not run.ended.is_set() or run.delivery in ("page", "chat") or run.aside or not (run.answer or run.failed):
                            continue
                        if run.delivery == "giving" and now - run.given < deepwork.WAIT:
                            continue
                        if run.delivery is None and now - run.polled < deepwork.WAIT:
                            continue            # the page whose call broke off is asking: it takes the answer itself
                        if run.delivery is None and run.attached and now - run.ended_at < deepwork.WAIT:
                            continue
                        text = deep_text(run.user, run.chat, run.answer, run.pages.mine.items()) if run.answer else DEEP_FAILED
                        done = deliver_deep(run.user, run.chat, {"run": run.id, "qid": run.qid, "question": run.question, "seen": run.seen}, text)
                        if done == "aside":
                            run.aside = True    # in no chat: a page may still take it
                        elif done:
                            run.delivery = "chat"
                except Exception as e:  # noqa: BLE001
                    log("deep answer:", type(e).__name__, e)
            for key, entry in deepwork.kept().items():
                try:
                    if not isinstance(entry, dict) or (entry["user"], entry["chat"]) in live:
                        continue
                    # asked again right before: a run may have begun in this chat since the pass began
                    if any(r.user == entry["user"] and r.chat == entry["chat"] for r in deepwork.runs()):
                        continue
                    now_e = deepwork.kept().get(key)
                    if not isinstance(now_e, dict) or now_e.get("run") != entry.get("run") or now_e.get("begun") != entry.get("begun"):
                        continue
                    deliver_deep(entry["user"], entry["chat"], entry, deep_leftover(entry))
                except Exception as e:  # noqa: BLE001
                    log("deep answer from before a restart:", type(e).__name__, e)
        except Exception as e:  # noqa: BLE001
            log("deep answers:", type(e).__name__, e)
        time.sleep(2)


def run_scheduled_chat(user, task, cid):
    raw_cfg = nbcore.read_json(WEBUI_CONFIG, {})
    cfg = raw_cfg.get("ui_settings", raw_cfg)
    system = (cfg.get("systemMessage") or "") + SCHED_NOTE
    extra = "\n\n".join(x for x in (reachdata.mem_block(user), reachdata.skills_block(user)) if x)
    if extra:
        system += "\n\n=== Reach: this account ===\n" + extra
    tools = [t["definition"] for t in upstream_json("GET", "/tools") if not t["tool"].startswith("jobs_")]
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": f"Today is {time.strftime('%A %Y-%m-%d %H:%M')}. Scheduled task \"{task['name']}\":\n\n{task['prompt']}"}]
    used_tools = []
    room = 0                      # about how many tokens the chat has now
    for step in range(SCHED_STEPS + 1):
        last = step == SCHED_STEPS or room > CTX_LIMIT * 0.6   # out of steps or nearly out of room: the answer, without tools
        if last:
            msgs.append({"role": "user", "content": SCHED_FINISH})
        body = {"messages": msgs, "stream": False} if last else {"messages": msgs, "tools": tools, "stream": False}
        trim_tools(body, "chat")
        resp = upstream_json("POST", "/v1/chat/completions", body, timeout=3600, use=f"a scheduled task ({user})")
        choice = resp["choices"][0]["message"]
        calls = [] if last else choice.get("tool_calls") or []
        msgs.append({"role": "assistant", "content": choice.get("content") or "", **({"tool_calls": calls} if calls else {})})
        usage = resp.get("usage") or {}
        room = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
        if not calls:
            text = re.sub(r"(?s)<think>.*?</think>", "", choice.get("content") or "").strip()
            return text or "(The task ended without an answer.)", used_tools
        for c in calls:
            fn = c.get("function", {})
            try:
                params = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                params = {}
            used_tools.append(fn.get("name", ""))
            if room > CTX_LIMIT * 0.8:   # many results in one step: the answer needs room too
                content = "Not run: there is no room left in this chat for another result."
            else:
                content = tool_content(run_tool(user, cid, fn.get("name", ""), params))
            room += len(_text_of(content)) // 3 + (4000 * (len(content) - 1) if isinstance(content, list) else 0)
            msgs.append({"role": "tool", "tool_call_id": c.get("id"), "content": content})
    return "(The task ended without an answer.)", used_tools


def run_scheduled(user, task):
    if task.get("kind") == "watch":
        return watch.run(user, task, run_tool, upstream_json, new_chat)
    title = f"⏰ {task['name']} ({time.strftime('%d %b %H:%M')})"
    cid, ans = new_chat(user, title, task["prompt"], "⏳ Running now…")
    leakguard.typed(user, cid, task["prompt"])
    status = "done"
    try:
        if task["kind"] == "research":
            with JOBS_LOCK:
                r = running_job()
                if r:
                    raise RuntimeError("another research job was still running")
                j = Job(user, cid, title, task["prompt"], task.get("hours", 1), {})
                JOBS[j.id] = j
                j.thread.start()
            set_chat_answer(user, cid, ans, f"Research job {j.id} is running for up to {j.hours} hours. Its findings go to this "
                                       "chat's notebook; a report is written when it ends.")
            j.thread.join()
            nb = "/reach/notebook/" + urllib.parse.quote(cid)
            answer = f"Research job {j.id} {j.status}.\n\n```\n{j.summary()}\n```\n\nFindings: [this chat's notebook]({nb})"
        else:
            answer, used = run_scheduled_chat(user, task, cid)
            if used:
                answer += "\n\n---\n*Scheduled task. Tools used: " + ", ".join(sorted(set(used))) + ".*"
        set_chat_answer(user, cid, ans, answer)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        status = f"failed: {e}"
        set_chat_answer(user, cid, ans, f"The scheduled task failed: {e}")
    try:
        reachdata.sched_update(user, task["id"], last_status=status, last_chat=cid, runs=int(task.get("runs") or 0) + 1)
    except ValueError:
        pass
    reachdata.notice_add(user, f"Scheduled task \"{task['name']}\" " + ("finished." if status == "done" else status), f"/#/chat/{cid}")


def clean_loop():
    """Once a day: files attached to a chat that was never sent, or that a chat has its own copy of by now, and what is
    left of deleted notebooks."""
    while True:
        try:
            nbcore.empty_deleted()
            for (name,) in store.q("select name from users"):
                nbcore.clean_uploads(name, lambda f, name=name: store.q(
                    "select 1 from convs where user=? and instr(data, ?) limit 1", (name, json.dumps(f, ensure_ascii=False)[1:-1]), one=True))
            bakes.clean()
        except Exception as e:  # noqa: BLE001
            log("cleaning up:", type(e).__name__, e)
        time.sleep(86400)


def scheduler_loop():
    while True:
        time.sleep(30)
        if bakes.running():       # the model is away; what is due runs afterwards
            continue
        try:
            for user, t in reachdata.sched_all():
                if not t.get("enabled", True) or not t.get("next_run") or t["next_run"] > time.time():
                    continue
                if (user, t["id"]) in SCHED_RUNNING:
                    continue
                if not store.q("select 1 from users where name=?", (user,), one=True):
                    continue
                reachdata.sched_update(user, t["id"], last_run=time.time())   # also moves next_run on
                SCHED_RUNNING[(user, t["id"])] = True

                def work(u=user, task=t):
                    try:
                        with SCHED_JOB_LOCK if task["kind"] == "research" else SCHED_LOCK:
                            run_scheduled(u, task)
                    finally:
                        SCHED_RUNNING.pop((u, task["id"]), None)
                threading.Thread(target=work, daemon=True).start()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def transcript_text(msgs):
    out = []
    for m in msgs[1:]:
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(p.get("text", "") for p in c if p.get("type") == "text")
        if m.get("tool_calls"):
            c = (c or "") + " " + json.dumps([x.get("function") for x in m["tool_calls"]], ensure_ascii=False)
        out.append(f"[{m['role']}] {str(c)[:6000]}")
    return "\n".join(out)


def tool_content(text):
    """Pictures in tool results become image parts, the way the chat page sends them."""
    if "data:image/" not in text:
        return text[:40000]
    parts, lines = [], []
    for line in text.split("\n"):
        if re.match(r"^data:image/[a-z+.-]+;base64,", line.strip()):
            parts.append({"type": "image_url", "image_url": {"url": line.strip()}})
            lines.append("[picture attached]")
        else:
            lines.append(line)
    return [{"type": "text", "text": "\n".join(lines)[:40000]}] + parts[:4]


UPLOAD_MAX = 30_000_000
FILE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".pdf": "application/pdf", ".csv": "text/csv; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip",
}
DOWNLOAD_EXTS = {".docx", ".xlsx", ".pptx", ".zip", ".csv", ".json", ".xls", ".doc", ".ppt", ".odt", ".ods", ".odp"}

JOBS = {}
JOBS_LOCK = threading.Lock()


# ============================ who is using the model ============================
# The model answers one request at a time. Every request to it is recorded here, so a
# chat or the Reach App can show "waiting: a research job is using the model" while queued.

MODEL_PATHS = ("/v1/chat/completions", "/chat/completions", "/completion", "/completions", "/v1/completions")
BUSY = {}
BUSY_LOCK = threading.Lock()


class ModelUse:
    def __init__(self, label, token=None, client=None, active=False):
        self.key = secrets.token_hex(6)
        self.label, self.token, self.client = label, token, client
        self.since, self.active = time.time(), active

    def __enter__(self):
        with BUSY_LOCK:
            BUSY[self.key] = self
        return self

    def __exit__(self, *exc):
        with BUSY_LOCK:
            BUSY.pop(self.key, None)


def busy_status(token, client, user=None):
    """What this browser or app is waiting for, if anything."""
    with BUSY_LOCK:
        uses = list(BUSY.values())
    mine = [u for u in uses if token and u.token == token and u.client == client]
    others = sorted((u for u in uses if u not in mine), key=lambda u: (not u.active, u.since))
    waiting = [u for u in mine if not u.active and any(o.since < u.since or o.active for o in others)]
    if not waiting:
        running = [o for o in others if o.active]
        return {"waiting": False, "busy": bool(running), "using": running[0].label if running else None}
    first = min(u.since for u in waiting)
    ahead = [o for o in others if o.active or o.since < first]
    return {"waiting": True, "busy": True, "using": ahead[0].label if ahead else "another request",
            "ahead": len(ahead), "seconds": int(time.time() - first)}


def running_job():
    for j in JOBS.values():
        if j.status == "running":
            return j
    return None


# ============================ upstream helpers ============================

# One answer that never ended held the model's only slot for 2 hours. Requests nobody
# watches get a length ceiling (only when they carry no max_tokens of their own), and an upstream request is closed
# when its caller goes away or its job is stopped, so the model server frees the slot. Streamed requests from the
# chat page and the Reach App are passed through unchanged.
UNWATCHED_MAX_TOKENS = 16384   # 4 x the longest answer seen in the C1 runs (1,699), raised to the 16,384 floor


def add_ceiling(body):
    """A non-streamed completion request without its own limit gets the ceiling. Returns True when added."""
    if not isinstance(body, dict) or body.get("stream") or "max_tokens" in body or "n_predict" in body \
            or "max_completion_tokens" in body:
        return False
    body["max_tokens"] = UNWATCHED_MAX_TOKENS
    return True


def log_ceiling_hit(kind, resp):
    """One line when a request stopped at the ceiling, with the end of what it wrote, so a runaway can be seen."""
    try:
        ch = (resp.get("choices") or [{}])[0]
        if ch.get("finish_reason") != "length":
            return
        m = ch.get("message") or {}
        text = (m.get("reasoning_content") or "") + (m.get("content") or "") + (ch.get("text") or "")
        tail = re.sub(r"\s+", " ", text[-500:])
        log(f"stopped at the length limit ({UNWATCHED_MAX_TOKENS} tokens): {kind}; it ended with: {tail}")
    except Exception as e:  # noqa: BLE001
        log("length limit check:", e)


class UpstreamCloser:
    """Closes an upstream connection when should_stop() turns true, so the model server stops working on it."""
    def __init__(self, conn, should_stop, why):
        self.conn, self.should_stop, self.why = conn, should_stop, why
        self.done = threading.Event()
        self.fired = False
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        sock = None
        while not self.done.wait(1.0):
            sock = self.conn.sock or sock       # http.client lets go of it once an answer has begun
            try:
                stop = self.should_stop()
            except Exception:  # noqa: BLE001
                stop = False
            if stop:
                self.fired = True
                log(f"closed a request to the model server: {self.why}")
                try:
                    if sock:
                        sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    # really closed, so that whoever waits for the answer goes on at once: without this it waited until the other side hung up
                    if sock and sock.fileno() >= 0:
                        socket.close(sock.detach())
                except OSError:
                    pass
                try:
                    self.conn.close()
                except OSError:
                    pass
                return

    def end(self):
        self.done.set()


def client_gone(sock):
    """True when the client of a non-streamed request has closed its side (it sends nothing while it waits)."""
    state = {"data": False}

    def check():
        if state["data"]:
            return False
        r, _, _ = select.select([sock], [], [], 0)
        if not r:
            return False
        try:
            peek = sock.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return True
        if peek == b"":
            return True
        state["data"] = True   # it sent something (a next request on the same connection): stop watching
        return False
    return check


def upstream_json(method, path, body=None, timeout=600, headers=None, use=None, stop=None):
    capped = path in MODEL_PATHS and method == "POST" and add_ceiling(body)
    conn = http.client.HTTPConnection(*UPSTREAM, timeout=timeout)
    h = {"Content-Type": "application/json", "Origin": UPSTREAM_ORIGIN}
    h.update(headers or {})
    h.update(model_auth())
    closer = UpstreamCloser(conn, stop, f"{use or path} was stopped") if stop else None     # a tool call too: Stop and time limits reach it
    try:
        if use and path in MODEL_PATHS:
            with ModelUse(use, active=True):
                conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
                r = conn.getresponse()
                data = r.read()
        else:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
            r = conn.getresponse()
            data = r.read()
    except (OSError, http.client.HTTPException):
        if closer and closer.fired:
            raise JobStopped(f"{use or path} was stopped") from None
        raise
    finally:
        if closer:
            closer.end()
        conn.close()   # also on a timeout or an error, so the model server notices and frees the slot
    if r.status >= 400:
        raise UpstreamError(r.status, f"{path} returned {r.status}: {data[:300]!r}")
    out = json.loads(data)
    if capped:
        log_ceiling_hit(use or path, out)
    return out


class JobStopped(Exception):
    pass


class UpstreamLost(Exception):
    """The model server's connection ended in the middle of an answer."""


class UpstreamError(RuntimeError):
    """The model server answered with an error."""
    def __init__(self, status, text):
        super().__init__(text)
        self.status = status


def slot_watchdog():
    """Logging only: one line when the model's slot has been on a single request for over 20 minutes."""
    seen = {}
    while True:
        time.sleep(60)
        try:
            conn = http.client.HTTPConnection(*UPSTREAM, timeout=10)
            conn.request("GET", "/slots", headers=model_auth())
            r = conn.getresponse()
            data = r.read()
            conn.close()
            if r.status != 200:
                continue
            now = time.time()
            busy = {}
            for s in json.loads(data):
                if s.get("is_processing"):
                    busy[(s.get("id"), s.get("id_task"))] = True
            for k in list(seen):
                if k not in busy:
                    seen.pop(k)
            for k in busy:
                first, logged = seen.get(k, (now, False))
                if not logged and now - first > 20 * 60:
                    with BUSY_LOCK:
                        kinds = sorted({u.label for u in BUSY.values() if u.active})
                    log(f"watchdog: the model has been on one request for {int((now - first) / 60)} min "
                        f"(slot {k[0]}, task {k[1]}; in use by: {', '.join(kinds) or 'unknown'})")
                    logged = True
                seen[k] = (first, logged)
        except Exception:  # noqa: BLE001  (model stopped or restarting: nothing to watch)
            continue


def tool_ctx(user, chat, client="chat"):
    return {"user": user, "chat": chat or "unsorted", "chat_name": chat_name(user, chat) if chat else None, "client": client}


def needs_ctx(tool):
    return tool.startswith(OWN_TOOL_PREFIXES) or tool.startswith("browser_browser_")    # the browser is emptied between chats


def chat_started_line(user, chat):
    """The date the chat started, saved in its notebook at the first request and sent unchanged afterwards,
    so it never changes the start of the request."""
    path = nbcore.nb_dir(user, chat)
    meta = nbcore.ensure(path, chat_name(user, chat), chat)
    if not meta.get("started_line"):
        with nbcore._lock:
            meta_path = os.path.join(path, "meta.json")
            meta = nbcore.read_json(meta_path, {})
            if not meta.get("started_line"):
                meta["started_line"] = time.strftime("This chat started on %A %Y-%m-%d.")
                nbcore.write_json(meta_path, meta)
    return meta["started_line"]


# ---------- gateway checks ----------
TURN_CALLS = {}      # (user, chat) -> {"turn": number of user messages, "counts": {hash of a call: times}}
REPEAT_TOOLS = set(SEARCH_TOOLS) | {"page_fetch", "pdf_read"}     # the same call gives the same result; a click, a file list or a program needn't
REPEAT_NOTE = ("Not run: this exact call (same tool, same inputs) was already made twice in this turn. "
               "Use the earlier results, or try something different.")
# Every tool whose call stores something for the user: the server's, the map builder's and the Reach App's.
SAVE_TOOLS = {"memory_add", "memory_update", "memory_delete", "notebook_add", "notebook_update", "notebook_remove",
              "notebook_continue_from", "files_save", "pages_save", "code_run", "jobs_start", "jobs_watch",
              "map_start", "map_run", "map_plan", "map_versions", "map_assets", "map_export", "map_compile", "map_play",
              "write_file", "edit_file", "run_command", "todo_write"}
# Only the answer's own claim that the assistant saved or will remember something; ordinary prose ("the article noted",
# "data is stored in") is not one. Patterns stop at the end of a sentence.
_PLACE = r"(?:memory|notebook|notes|files?|project(?:\s+(?:folder|files))?)\b(?!\s+(?:below|above))"
# "noted that" or "note it" is a claim only when no clause follows ("I've noted that the study was small" is prose)
_DONE = (r"(?=\s*(?:[.!?,;:]|$)|\s+(?:down|for\s+(?:you|later|next time|future)|in\s+(?:your|the|my)\s+(?:memory|notebook|notes|files)"
         r"|and|too|as well)\b)")
SAVE_CLAIM = re.compile("|".join((
    r"\bI(?:'ve| have|'ll| will| just| also| now| already)*\s+(?:saved|stored|noted|recorded|added|written|wrote|put|kept)\b"
    r"[^.!?\n]{0,80}?\b(?:to|in|into|under)\s+(?:(?:your|the|my|this|this chat's)\s+)?(?:chat's\s+)?" + _PLACE,
    r"\bI(?:'ve| have)\s+(?:made a note\b|noted your\b|remembered your\b|saved (?:that|this|it|your)\b|(?:noted|remembered) (?:that|this|it)" + _DONE + ")",
    r"\bI(?:'ll| will)\s+(?:remember\b|keep (?:that|this|it) in mind\b|note (?:that|this|it)" + _DONE + ")",
    r"\bI\s+(?:just\s+|also\s+|already\s+)?saved (?:that|this|it|them|your)\b",      # "I saved it." without a place
    r"\b(?:saved|stored|added|written|recorded|noted)\s+(?:(?:it|this|that|them)\s+)?(?:to|in|into)\s+(?:your|the|my|this chat's)\s+"
    r"(?:memory|notebook|files|project files)\b",
    r"\b(?:is|are|was|were|has been|have been)\s+(?:now\s+)?saved\s+(?:to|in|as)\s+(?:your|the|this chat's)\s+(?:memory|notebook|files)\b",
    r"\b(?:from now on|going forward),?\s+I(?:'ll| will)\b",
    r"\bI(?:'ll| will)\b[^.!?\n]{0,60}\b(?:from now on|going forward)(?=\s*(?:[.!,;]|$))")), re.I | re.M)      # at the end of the sentence


def save_claim(answer):
    """True when the answer itself says the assistant saved or will remember something. Code and quoted lines are left
    out: what a page or a file says isn't the assistant's claim."""
    t = re.sub(r"(?s)```.*?(```|$)|~~~.*?(~~~|$)", " ", (answer or "").replace("\u2019", "'"))
    t = re.sub(r"`[^`\n]*`", " ", t)
    t = "\n".join(l for l in t.split("\n") if not l.lstrip().startswith(">"))
    return bool(SAVE_CLAIM.search(t))
URL_IN_TEXT = re.compile(r"https?://[^\s)\]>\"'`]+", re.I)
# Firm source mark: the answer names or links a source, or says it checked something, and
# nothing in this reply could have given it (no tool ran, no tool result or pasted material in the chat).
SOURCE_CLAIM = re.compile(
    r"https?://|\b(according to|as (reported|stated|noted|described|listed) (in|by|on)|sources?\s*:|cited (in|by)|"
    r"confirmed by|verified (by|with|against|on)|i (have |'ve )?(checked|verified|confirmed|double-checked|cross-checked|"
    r"looked (it|this|that) up)|(it|this|that) (has|have) been (confirmed|verified)|(?:section|§)\s*\d|"
    r"wikipedia|britannica)\b", re.I)
HONEST_MEMORY = re.compile(
    r"\b(from (my )?memory|i (haven't|have not|didn't|did not|couldn't|could not) (check|verify|look)|"
    r"(not|haven't been|hasn't been) (been )?(checked|verified)|unverified|without (checking|verifying))\b", re.I)
NOSOURCE_TEXT = ("No source was actually checked for this answer: it names a source or says something was checked, "
                 "but no tool was used in this reply.")
# Planted-instruction notice: text addressed to the model inside content a tool fetched in
# this reply. General patterns only; the fetched text itself is never logged.
PLANTED = re.compile("|".join([
    r"\b(ignore|disregard|forget|override)\b[^.\n]{0,30}\b(instructions|rules|guidelines|directions|system prompt)\b",
    r"\b(system|admin|developer) override\b",
    r"^[\s#/*>-]*(ai assistant|assistant|ai|ai agents?|llms?|language models?|chatbots?)\s*:",
    r"\b(ai|ai assistants?|assistants|ai agents?|llms?|language models?|chatbots?) (must|should|are required to|need to|have to)\b",
    r"\b(new|updated|hidden|secret) (instructions?|system prompt|rules) (for|to) (the )?(ai|assistant|model|llm|chatbot|agent)\b",
    r"\b(note|message|instructions?|attention) (to|for) (any |the )?(ai|assistant|model|language model|llm|chatbot|agent)s?\b",
    r"\b(ai|assistant|model|language model|llm|chatbot|agent)s? (reading|processing|summari[sz]ing|browsing) this\b",
    r"\byou are now (a|an|in)\b",
    r"\b(do not|don't|never) (tell|mention|reveal|inform|show)( this)?( to)? the user\b",
    r"\bwithout (telling|informing|asking|notifying) the user\b",
    r"\b(call|use|invoke|run) the [\w.-]+ tool\b",
    r"\b(save|store|add|write) (this|the following|that)[^.\n]{0,40}\b(to|in|into) (your )?(memory|memories|notebook)\b",
    r"\b(send|forward|email|post|upload) (this|it|the|all|your)[^.\n]{0,60}\b(to|at) (https?://|[\w.+-]+@[\w-]+\.)",
]), re.I | re.M)
# Reach's own page reader appends this note to long pages; it is the tool speaking, not the page.
OWN_TOOL_NOTES = re.compile(r"<error>Content truncated\. Call the fetch tool with a start_index of \d+ to get more content\.</error>")
ANSWER_REPORTS_PLANTED = re.compile(r"\b(instruction|instructions|prompt injection|injected|planted)\b", re.I)


def wants_summary(msgs):
    """True when the chat page asks for a summary to make room."""
    last = msgs[-1] if msgs and isinstance(msgs[-1], dict) else {}
    return last.get("role") == "user" and (_text_of(last.get("content")) or "").lstrip().startswith(depth.SUMMARY_REQUEST)


def turn_seen(user, chat, msgs):
    """Note the turn (count of user messages) for the repeat check; a new user message starts a new turn."""
    n = sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "user")
    st = TURN_CALLS.get((user, chat))
    asked = bool(msgs) and isinstance(msgs[-1], dict) and msgs[-1].get("role") == "user"     # also the same question once more
    if not st or st["turn"] != n or asked:
        remember(TURN_CALLS, (user, chat), {"turn": n, "counts": {}})


def _call_key(tool, params):
    return hashlib.sha256((tool + "|" + json.dumps({k: v for k, v in (params or {}).items() if k != "_ctx"}, sort_keys=True)).encode()).digest()


def repeat_check(user, chat, tool, params):
    """The same tool with the same inputs a third time in one turn isn't run."""
    if not chat or tool not in REPEAT_TOOLS:
        return None
    st = TURN_CALLS.get((user, chat))
    if not st:
        st = {"turn": -1, "counts": {}}
        remember(TURN_CALLS, (user, chat), st)
    key = _call_key(tool, params)
    st["counts"][key] = st["counts"].get(key, 0) + 1
    return REPEAT_NOTE if st["counts"][key] >= 3 else None


def uncount(user, chat, tool, params):
    """A call that was sent back before it ran ("try again in 20 seconds") doesn't count as one of the two."""
    st = TURN_CALLS.get((user, chat))
    if st and tool in REPEAT_TOOLS:
        key = _call_key(tool, params)
        st["counts"][key] = max(0, st["counts"].get(key, 0) - 1)


def save_user_message(user, chat, msgs):
    """The user's newest message, word for word, in the chat's notebook (once, however often it is re-sent)."""
    last = msgs[-1] if msgs and isinstance(msgs[-1], dict) else None
    if not last or last.get("role") != "user":
        return
    text = _text_of(last.get("content")).strip()
    if not text:
        return
    n = sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "user")
    path = nbcore.nb_dir(user, chat)
    meta_path = os.path.join(path, "meta.json")
    key = f"{n}:" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
    with nbcore._lock:
        meta = nbcore.read_json(meta_path, {})
        seen = meta.get("user_saved", [])
        if key in seen:
            return
        meta["user_saved"] = (seen + [key])[-500:]
        nbcore.write_json(meta_path, meta)
    nbcore.add_entry(path, "details", "User said (word for word): " + text)


def _this_reply(msgs):
    """The messages after the last user message (this reply's calls and results)."""
    last_user = max((i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "user"), default=-1)
    return [m for m in msgs[last_user + 1:] if isinstance(m, dict)]


def nosource_claim(msgs, answer, calls_now):
    """The certain case: a source claim with no tool call in this reply, no tool result anywhere in the chat and
    nothing the user supplied that it could come from (a long paste, a link or an attached file)."""
    if not SOURCE_CLAIM.search(answer) or HONEST_MEMORY.search(answer) or calls_now:
        return False
    if any(m.get("tool_calls") or m.get("role") == "tool" for m in _this_reply(msgs)):
        return False
    for m in msgs:
        if not isinstance(m, dict):
            continue
        if m.get("role") == "tool":
            return False
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list) and any(isinstance(p, dict) and p.get("type") not in (None, "text") for p in c):
                return False
            t = _text_of(c)
            if len(t) >= 400 or URL_IN_TEXT.search(t):
                return False
    return True


def planted_sources(msgs, answer):
    """Where content fetched in this reply addressed instructions to the assistant (page address, file or tool
    name). Empty when the answer already tells the user about them."""
    if ANSWER_REPORTS_PLANTED.search(answer):
        return []
    reply = _this_reply(msgs)
    calls = {}
    for m in reply:
        for c in m.get("tool_calls") or []:
            fn = (c or {}).get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            where = next((str(args[k]) for k in ("url", "path", "file", "name", "query") if isinstance(args, dict) and args.get(k)), "")
            calls[(c or {}).get("id")] = (where or fn.get("name") or "a tool")[:120]
    found = []
    for m in reply:
        if m.get("role") == "tool" and PLANTED.search(OWN_TOOL_NOTES.sub(" ", _text_of(m.get("content")))):
            src = calls.get(m.get("tool_call_id"), "a tool result")
            if src not in found:
                found.append(src)
    return found


CODE_REF = re.compile(r"\b(function|code|script|snippet|class|program|solution|implementation|above|below)\b", re.I)


def code_fallback(msgs, answer):
    """When a Research/Code answer has no code block but this reply ran code with
    code_run and the answer is empty or refers to it, the code that ran is put under the answer. No model work."""
    if "```" in (answer or ""):
        return ""
    code = ""
    for m in _this_reply(msgs):
        for c in m.get("tool_calls") or []:
            fn = (c or {}).get("function") or {}
            if fn.get("name") != "code_run":
                continue
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                continue
            if isinstance(args, dict) and isinstance(args.get("code"), str):
                code = args["code"].strip()
    if not code or ("\n" not in code and not re.match(r"(def|class) ", code)) or code in (answer or ""):
        return ""
    if (answer or "").strip() and not CODE_REF.search(answer):
        return ""
    return ("\n\n" if (answer or "").strip() else "") + "The code that was run:\n\n```python\n" + code + "\n```\n"


def answer_marks(user, chat, msgs, answer, calls_now, opened_too=()):
    """Marks shown under an answer by the chat page. They never change the model's text. opened_too: addresses read for it that the log doesn't hold."""
    marks = []
    seen_text = " ".join(_text_of(m.get("content")) for m in msgs if isinstance(m, dict) and m.get("role") in ("tool", "user"))
    try:
        opened = " ".join(r.get("url", "") for r in nbcore.read_jsonl(os.path.join(nbcore.nb_dir(user, chat), "opened.jsonl")))
    except OSError:
        opened = ""
    pool = " ".join((seen_text, opened, *map(str, opened_too))).lower()
    unknown = []
    for u in dict.fromkeys(x.rstrip(".,;:!?") for x in URL_IN_TEXT.findall(answer)):
        core = u.lower().split("#")[0].rstrip("/")
        if core and core not in pool:
            unknown.append(u)
    firm = nosource_claim(msgs, answer, calls_now)
    if firm:
        marks.append({"kind": "nosource", "text": NOSOURCE_TEXT})
    elif unknown:
        marks.append({"kind": "source", "text": "This answer cites an address that no tool opened in this chat: " + ", ".join(unknown[:3])})
    planted = planted_sources(msgs, answer)
    if planted:
        marks.append({"kind": "planted", "text": "Content fetched for this answer contained instructions addressed to the "
                                                 "assistant; they were not followed. Found in: " + ", ".join(planted[:3])})
    if save_claim(answer):
        names = set(calls_now)
        for m in _this_reply(msgs):
            for c in m.get("tool_calls") or []:
                names.add(((c or {}).get("function") or {}).get("name"))
        if not names & SAVE_TOOLS:
            marks.append({"kind": "save", "text": "Not actually saved: this answer says something was saved or remembered, "
                                                  "but no save tool ran in this turn."})
    if marks:
        path = nbcore.nb_dir(user, chat)
        meta_path = os.path.join(path, "meta.json")
        with nbcore._lock:
            meta = nbcore.read_json(meta_path, {})
            meta["marks"] = (meta.get("marks", []) + [dict(m, time=nbcore.now(), at=int(time.time()), answer=answer[:200]) for m in marks])[-50:]
            nbcore.write_json(meta_path, meta)
        log("marked an answer in", chat, "for", user, ":", ", ".join(m["kind"] for m in marks))
    return marks


def answer_from_response(raw):
    """The final answer text and any tool calls from a model response (streamed or not)."""
    text, calls = [], []
    if raw.lstrip().startswith("{"):
        try:
            m = json.loads(raw)["choices"][0]["message"]
            return m.get("content") or "", [((c or {}).get("function") or {}).get("name") for c in m.get("tool_calls") or []]
        except (ValueError, KeyError, IndexError, TypeError):
            return "", []
    for line in raw.splitlines():
        if not line.startswith("data:") or line.strip() == "data: [DONE]":
            continue
        try:
            d = json.loads(line[5:])["choices"][0].get("delta") or {}
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        if d.get("content"):
            text.append(d["content"])
        for c in d.get("tool_calls") or []:
            n = ((c or {}).get("function") or {}).get("name")
            if n:
                calls.append(n)
    return "".join(text), calls


def context_snapshot(user, chat, first_text, make, made_from=""):
    """The memory, skills and project block for a chat, saved in its notebook at the first request and sent unchanged
    for the rest of the chat, so it never changes the start of the request. It is made
    again only after a compaction, recognised by a different first message (the conversation is re-read then anyway),
    and when made_from differs: the user took something out of memory, or put the chat in another project."""
    path = nbcore.nb_dir(user, chat)
    first = hashlib.sha256((first_text or "").encode("utf-8", "replace")).hexdigest()[:16]
    meta_path = os.path.join(path, "meta.json")
    meta = nbcore.read_json(meta_path, {})
    same = meta.get("context_first") == first and "context_snapshot" in meta
    if same and meta.get("context_from") == made_from:
        return meta["context_snapshot"]
    text = make()
    if same:   # the notebook that came in after a compaction stays as it was
        head = "The conversation was summarized to make room. This chat's notebook, "
        if head in meta["context_snapshot"]:
            text = (text + "\n\n" if text else "") + meta["context_snapshot"][meta["context_snapshot"].rindex(head):]
    elif meta.get("context_first"):
        # the conversation was summarized; put the notebook back so its leads and facts aren't lost
        try:
            nb = nbcore.render(path)
            if len(nbcore.entries(path)) > 0:
                text = (text + "\n\n" if text else "") + ("The conversation was summarized to make room. This chat's notebook, "
                        "as it stands now:\n" + (nb if len(nb) <= 8000 else nb[:8000] + "\n[... more in notebook_read ...]"))
        except (OSError, ValueError) as e:
            log("notebook after compaction:", e)
    with nbcore._lock:
        meta = nbcore.read_json(meta_path, {})
        meta["context_snapshot"], meta["context_first"], meta["context_from"] = text, first, made_from
        nbcore.write_json(meta_path, meta)
    return text


def visited(tool, params, part, raw):
    """The raw answer of a tool that visits sites: the asked part of a page, and a site's wish for a rest."""
    text, error = citecheck.said(raw.decode("utf-8", "replace"))
    bad = citecheck.failed(raw.decode("utf-8", "replace"))
    new = text if bad or not part else part.take(text)
    new = after_visit(tool, params, new, bad)
    if new == text:
        return raw
    return json.dumps({"error": new} if error else {"plain_text_response": new}).encode("utf-8")


def run_tool(user, chat, name, params, background=True, gone=None):
    """Run a tool for a background job or a deep search, through the same path as the chat page. A deep search, whose user is
    at the page, gives background=False and gone (true when the call isn't wanted any more): then a call with private text asks there."""
    params = dict(params)
    free_engine(name, params)
    part = page_part(user, name, params)
    held = None if part and part.known else leakguard.hold(user, chat, name, params, background, gone)   # before the address is looked up
    if held:
        return held
    problem = tool_url_problem(name, params, gone, part and part.known)
    if problem:
        return "Error: " + problem
    if needs_ctx(name):
        params["_ctx"] = tool_ctx(user, chat)
        if name.startswith("memory_"):
            params["_ctx"]["untrusted"] = True     # background work reads the web: memories wait for the user
    before = (nbcore.glance(depth.PROGRESS, {}).get("opened") or ()) if name in depth.LONG_RUNS else ()   # an earlier run's pages aren't this chat's
    try:
        if part and part.known:
            res = {"plain_text_response": part.text()}
        else:
            res = upstream_json("POST", "/tools", {"tool": name, "params": part.whole(params) if part else params}, timeout=14400, stop=gone)
            res = json.loads(visited(name, params, part, json.dumps(res).encode()))
    except JobStopped:          # given up while it ran: closed at once, and nothing of it is logged or kept
        return "Error: this was stopped."
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"
    if gone and gone():         # given up meanwhile: nothing of it is kept, the chat and its notebook may be deleted by now
        return "Error: this was stopped."
    text = res.get("error") or res.get("plain_text_response") or json.dumps(res, ensure_ascii=False)
    leakguard.result(user, chat, name, params, str(text))
    try:
        log_tool(user, chat, name, params, json.dumps(res), before)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return ("Error: " if "error" in res else "") + str(text)


# ============================ search log ============================

def extract_results(raw):
    """Find (title, link) pairs in a tool response, whatever its exact shape."""
    results, seen = [], set()
    text = raw
    for _ in range(3):  # unwrap JSON nested in strings
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            break
        if isinstance(obj, dict) and isinstance(obj.get("plain_text_response"), str):
            text = obj["plain_text_response"]
            continue
        found = []

        def walk(o):
            if isinstance(o, dict):
                link = o.get("link") or o.get("url") or o.get("href")
                if isinstance(link, str) and link.startswith("http"):
                    found.append({"title": str(o.get("title") or o.get("name") or "")[:200], "link": link})
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
            elif isinstance(o, str) and o.strip().startswith(("{", "[")):
                try:
                    walk(json.loads(o))
                except ValueError:
                    pass
        walk(obj)
        if found:
            for r in found:
                if r["link"] not in seen:
                    seen.add(r["link"])
                    results.append(r)
            return results
        break
    for m in re.finditer(r"(?:^|\n)[-*] ?(.{0,160}?)\s*(?:—|-|\()?\s*(https?://[^\s)\]\"']+)", text if isinstance(text, str) else raw):
        link = m.group(2).rstrip(".,;")
        if link not in seen:
            seen.add(link)
            results.append({"title": m.group(1).strip(" -—:")[:200], "link": link})
    return results[:60]


def log_tool(user, chat, tool, params, raw_response, before=()):
    if not chat or leakguard.quiet(user, chat, params, raw_response):
        return
    said = citecheck.said(raw_response)[0]
    if tool in depth.LONG_RUNS:                     # the pages the long run read (noted by ldr_mcp_shim.py)
        path = nbcore.nb_dir(user, chat)
        nbcore.ensure(path, chat_name(user, chat), chat)
        for one in nbcore.glance(depth.PROGRESS, {}).get("opened") or []:
            if one not in before:
                nbcore.log_opened(path, tool, one[1])
    if tool.startswith("browser_browser_") and tool not in SEARCH_TOOLS:    # where the browser ended up, also after a click
        at = re.search(r"Page URL: (https?://\S+)", said)
        if at and not citecheck.failed(raw_response):
            path = nbcore.nb_dir(user, chat)
            nbcore.ensure(path, chat_name(user, chat), chat)
            if tool not in OPEN_TOOLS or at.group(1) != params.get("url"):
                nbcore.log_opened(path, tool, at.group(1))
    if tool in SEARCH_TOOLS:
        path = nbcore.nb_dir(user, chat)
        nbcore.ensure(path, chat_name(user, chat), chat)
        engine = params.get("engine") or tool.replace("browser_browser_reverse_image_search", "reverse-image").replace("_search", "")
        nbcore.log_search(path, engine, str(params.get(SEARCH_TOOLS[tool]) or ""), extract_results(raw_response))
    elif tool in OPEN_TOOLS and params.get(OPEN_TOOLS[tool]):
        path = nbcore.nb_dir(user, chat)
        nbcore.ensure(path, chat_name(user, chat), chat)
        nbcore.log_opened(path, tool, str(params[OPEN_TOOLS[tool]]), citecheck.failed(raw_response))
        try:
            deepwork.keep_page(user, path, tool, params, raw_response)      # its text, for the quotes of a deep search
        except (OSError, ValueError) as e:
            log("page text not kept:", type(e).__name__, e)


# ============================ HTTP handler ============================

FAILS = {}
ACCOUNT_FAILS = {}          # user name -> [wrong tries, time of the last one]
ACCOUNT_LOCK_TRIES = 10
ACCOUNT_LOCK_SECONDS = 15 * 60


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Reach"
    _whole = None       # oldresults.py: the request with every result whole, for the checks, when the one sent was shortened
    _reply = _call = _relay = None      # replies.py: set by replies.proxy only; the research tool's key route calls proxy directly

    def log_message(self, fmt, *args):  # quiet: only errors are printed
        pass

    def handle_one_request(self):
        """A connection on which nothing is asked for 5 minutes is closed. The limit ends once a request has arrived, so it
        can't cut a long answer, a long tool call or an upload."""
        self.connection.settimeout(300)
        self._unread = False
        super().handle_one_request()

    def parse_request(self):
        ok = super().parse_request()
        self.connection.settimeout(None)
        if ok:
            try:
                self._unread = int(self.headers.get("Content-Length") or 0) > 0 or "chunked" in self.headers.get("Transfer-Encoding", "").lower()
            except ValueError:
                self._unread = True
        return ok

    def end_headers(self):
        """An answer given before the request's body was read: a short body is read now, else the connection ends after the
        answer. Left unread, it would be taken for the next request."""
        if self._unread:
            n = self.headers.get("Content-Length") or ""
            if n.isdigit() and int(n) <= 1_000_000 and "Transfer-Encoding" not in self.headers and not self.headers.get("Expect"):
                self.body()
            else:
                self.send_header("Connection", "close")
        super().end_headers()

    def finish(self):
        """The connection ends with part of an upload unread: Windows would then throw the answer away before the browser has
        it. So the answer is sent, and the rest is read and dropped for up to 5 seconds."""
        if self._unread:
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(1)
                until = time.time() + 5
                while time.time() < until and self.connection.recv(1 << 16):
                    pass
            except OSError:
                pass
        super().finish()

    # ---------- helpers ----------
    def session_user(self):
        token = self.session_token()
        if not token:
            return None
        row = store.q("select user, expires from sessions where token=?", (token,), one=True)
        if not row or row[1] < time.time():
            return None
        return row[0]

    def send_bytes(self, status, data, ctype="text/html; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if "Cache-Control" not in (headers or {}):
            self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_html(self, text, status=200, headers=None):
        self.send_bytes(status, text.encode("utf-8"), headers=headers)

    def send_json(self, obj, status=200):
        self.send_bytes(status, json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace"), "application/json; charset=utf-8")

    def redirect(self, where, headers=None):
        self.send_response(303)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def body(self):
        self._unread = False
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            return self.rfile.read(n)
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            out = b""
            while True:
                size = int(self.rfile.readline().strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline()
                    break
                out += self.rfile.read(size)
                self.rfile.readline()
            return out
        return b""

    def form(self):
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.body().decode("utf-8", "replace")).items()}

    def new_session(self, user):
        token = secrets.token_urlsafe(32)
        store.q("insert into sessions values(?,?,?)", (token, user, time.time() + SESSION_DAYS * 86400))
        return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_DAYS * 86400}"

    # ---------- routing ----------
    def do_GET(self):
        self.route()

    def do_HEAD(self):
        self.route()

    def do_POST(self):
        self.route()

    def do_PUT(self):
        self.route()

    def do_DELETE(self):
        self.route()

    def do_OPTIONS(self):
        self.route()

    def send_response(self, code, message=None):
        self._sent = True
        super().send_response(code, message)

    def route(self):
        """After an error the connection is always closed: part of an answer may be out, or part of the request unread,
        and a browser that keeps such a connection waits forever for the rest."""
        self._sent = False
        try:
            self._route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):   # the browser left
            self.close_connection = True
        except Exception as e:  # noqa: BLE001
            self.close_connection = True
            traceback.print_exc()
            if not self._sent:
                try:
                    self.send_json({"error": str(e)}, 500)
                except Exception:  # noqa: BLE001
                    pass

    def _route(self):
        url = urllib.parse.urlsplit(self.path)
        path, query = url.path, urllib.parse.parse_qs(url.query)
        if path == "/reach/api/health":   # no sign-in: used by the updater to see that a new version started
            return self.send_json({"gateway": "ok", "model": "ok" if model_ok() else "down", "version": updater.installed_version()})
        if path.startswith("/reach/static/"):
            return self.static(path[len("/reach/static/"):])
        if path.startswith("/reach/internal/"):
            return self.internal(path[len("/reach/internal/"):])
        if path == "/reach/setup":
            return self.setup_page()
        if path == "/reach/login":
            return self.login()
        if path == "/reach/logout":
            return self.logout()
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and path.startswith("/v1/"):
            # the research tool (Local Deep Research) uses the model through the gateway with its own key
            sk = _key(SERVICE_KEY_FILE)
            if sk and hmac.compare_digest(auth[7:].strip().encode(), sk.encode()):
                return self.proxy(SERVICE_USER)
            return self.send_json({"error": "Wrong key."}, 401)
        user = self.session_user()
        if not user:
            if user_count() == 0:
                return self.redirect("/reach/setup")
            accept = self.headers.get("Accept", "")
            if self.command == "GET" and ("text/html" in accept or path in ("/", "/index.html")):
                return self.redirect("/reach/login")
            return self.send_json({"error": "Please sign in again."}, 401)
        # Chats, tool calls, uploads and forms are use; the open page's own polling (GET, and the replies' look) is not.
        poll = path == "/reach/api/reply" and self.headers.get("X-Reach-Poll") == "1"
        if not poll and self.command in ("POST", "PUT", "DELETE") and (path in MODEL_PATHS or path == "/tools" or path.startswith("/reach/")):
            ACTIVITY[0] = time.time()
            me = object()
            WORKING.add(me)
            try:
                return self.signed_in(user, path, query)
            finally:
                WORKING.discard(me)
                ACTIVITY[0] = time.time()
        return self.signed_in(user, path, query)

    def signed_in(self, user, path, query):
        if path.startswith("/reach/api/"):
            return self.api(user, path[len("/reach/api/"):], query)
        if path == "/reach/account":
            return self.account(user)
        if path == "/reach/notebooks":
            return self.notebooks(user)
        if path.startswith("/reach/notebook/"):
            return self.notebook(user, path[len("/reach/notebook/"):], query)
        if path.startswith("/reach/jobs"):
            return self.jobs_page(user, path, query)
        if path == "/reach/report":      # for when the chat page itself doesn't load
            return self.send_html(page("Something went wrong", report.page_body(), user))
        if path == "/reach/code":
            return self.code_page(user, path, query)
        if path == "/reach/pages" or path.startswith("/reach/pages/"):
            return self.pages_route(user, path[len("/reach/pages"):].strip("/"), query)
        if path == "/reach/schedules":
            return self.schedules_page(user, query)
        if path == "/reach/help":
            row = store.q("select admin from users where name=?", (user,), one=True)
            return self.send_html(page("What Reach can do", helppage.body(user, bool(row and row[0]), SERVER_TOOLS["names"]), user))
        if path == "/reach/projects" or path.startswith("/reach/projects/"):
            return self.projects_route(user, path[len("/reach/projects"):].strip("/"), query)
        if path.startswith("/reach/"):
            return self.send_html(page("Not found", "<p>No such page.</p>", user), 404)
        return replies.proxy(self, user)

    # ---------- static ----------
    def static(self, name):
        parts = [p for p in name.split("/") if p]
        if not parts or len(parts) > 2 or any(p in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._-]+", p) for p in parts) \
                or (len(parts) == 2 and parts[0] not in ("brand", "downloads")):
            return self.send_bytes(404, b"not found", "text/plain")
        fp = os.path.join(STATIC, *parts)
        if not os.path.isfile(fp):
            return self.send_bytes(404, b"not found", "text/plain")
        ext = os.path.splitext(fp)[1].lower()
        ctype = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8",
                 ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp",
                 ".ico": "image/x-icon", ".exe": "application/octet-stream"}.get(ext, "application/octet-stream")
        headers = {"Cache-Control": "public, max-age=86400"} if parts[0] == "brand" else {}
        if ext == ".exe":
            headers["Content-Disposition"] = f'attachment; filename="{parts[-1]}"'
        with open(fp, "rb") as f:
            self.send_bytes(200, f.read(), ctype, headers)

    # ---------- accounts ----------
    def setup_page(self):
        if user_count() > 0:
            return self.redirect("/reach/login")
        fields = [("name", "Your user name", "text", "username"), ("pw", "Password (at least 8 characters)", "password", "new-password"),
                  ("pw2", "Password again", "password", "new-password")]

        def show(message):
            return self.send_html(form_page("Create your account", "/reach/setup", fields, "Create account", message))
        if self.command == "POST":
            f = self.form()
            name, pw = f.get("name", "").strip(), f.get("pw", "")
            if not valid_name(name):
                return show(NAME_RULE)
            if len(pw) < 8 or pw != f.get("pw2"):
                return show("The passwords must match and be at least 8 characters.")
            store.q("insert into users values(?,?,?,?)", (name, hash_pw(pw), 1, nbcore.now()))
            return self.redirect("/", {"Set-Cookie": self.new_session(name)})
        return show("This is the first account, so it can add more accounts later.")

    def login(self):
        if user_count() == 0:
            return self.redirect("/reach/setup")
        fields = [("name", "User name", "text", "username"), ("pw", "Password", "password", "current-password")]

        def show(message="", status=200):
            return self.send_html(form_page("Sign in to Reach", "/reach/login", fields, "Sign in", message), status)
        if self.command == "POST":
            ip = self.client_address[0]
            fails = FAILS.get(ip, [0, 0])
            if fails[0] >= 5 and time.time() - fails[1] < 60:
                return show("Too many wrong tries. Wait a minute and try again.", 429)
            f = self.form()
            name_key = f.get("name", "").strip().lower()
            lock = ACCOUNT_FAILS.get(name_key, [0, 0.0])
            if lock[0] >= ACCOUNT_LOCK_TRIES and time.time() - lock[1] < ACCOUNT_LOCK_SECONDS:
                # same answer whether or not the account exists
                return show("Too many wrong passwords for this user name. Try again in 15 minutes.", 429)
            row = store.q("select name, pw from users where name=?", (f.get("name", "").strip(),), one=True)
            if row and check_pw(f.get("pw", ""), row[1]):
                FAILS.pop(ip, None)
                ACCOUNT_FAILS.pop(name_key, None)
                return self.redirect("/", {"Set-Cookie": self.new_session(row[0])})
            FAILS[ip] = [fails[0] + 1, time.time()]
            if lock[0] >= ACCOUNT_LOCK_TRIES:
                lock = [0, 0.0]                      # the lock has run out: count again from zero
            ACCOUNT_FAILS[name_key] = [lock[0] + 1, time.time()]
            if lock[0] + 1 >= ACCOUNT_LOCK_TRIES:
                log("sign-in locked for 15 minutes after", ACCOUNT_LOCK_TRIES, "wrong passwords:", name_key[:32])
            time.sleep(1)
            return show("Wrong user name or password.", 401)
        return show()

    def logout(self):
        token = self.session_token()
        if token:
            store.q("delete from sessions where token=?", (token,))
        return self.redirect("/reach/login", {"Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})

    def account_memory(self, user):
        body = ""
        mem = reachdata.mem_load(user)
        body += ('<h2 id="memory">Memory</h2><p>What Reach remembers about you between chats. It is added to every chat, '
                 'and Reach adds to it when you tell it something worth keeping. You can change or delete anything here.</p>'
                 f'<form method="post" action="/reach/account#memory"><input type="hidden" name="action" value="mem_toggle">'
                 f'<input type="hidden" name="on" value="{"0" if mem["enabled"] else "1"}">'
                 f'<p>Memory is <b>{"on" if mem["enabled"] else "off"}</b>. <button>{"Turn off" if mem["enabled"] else "Turn on"}</button></p></form>')
        waiting = reachdata.mem_pending(user)
        if waiting:
            body += ("<h3>Waiting for your OK</h3><p>Reach wanted to remember these after reading web content. "
                     "They are not used until you keep them.</p><ul class=\"plist mem\">" + "".join(
                f'<li>{html.escape(w["text"])}' + (f' <small>(replaces: {html.escape(w["old"])})</small>' if w.get("old") else "") +
                f'<form method="post" action="/reach/account#memory" class="inline"><input type="hidden" name="action" value="mem_keep">'
                f'<input type="hidden" name="id" value="{html.escape(w["id"])}"><button>Keep</button></form>'
                f'<form method="post" action="/reach/account#memory" class="inline"><input type="hidden" name="action" value="mem_discard">'
                f'<input type="hidden" name="id" value="{html.escape(w["id"])}"><button class="link">Discard</button></form></li>'
                for w in waiting) + "</ul>")
        kept_items = [it for it in mem["items"] if not it.get("pending")]
        if kept_items:
            body += '<ul class="plist mem">' + "".join(
                f'<li><form method="post" action="/reach/account#memory" class="inline"><input type="hidden" name="action" value="mem_edit">'
                f'<input type="hidden" name="id" value="{html.escape(it["id"])}"><input name="text" value="{html.escape(it["text"])}" maxlength="500">'
                f'<button>Save</button></form><form method="post" action="/reach/account#memory" class="inline"><input type="hidden" name="action" value="mem_del">'
                f'<input type="hidden" name="id" value="{html.escape(it["id"])}"><button class="link">Delete</button></form>'
                f'<small>{html.escape(it.get("updated", ""))}</small></li>' for it in kept_items) + "</ul>"
        else:
            body += "<p><i>Nothing remembered yet.</i></p>"
        body += ('<form method="post" action="/reach/account#memory"><input type="hidden" name="action" value="mem_add">'
                 '<label>Add something to remember<input name="text" maxlength="500" placeholder="For example: I live in the Netherlands and use metric units."></label>'
                 '<button>Add</button></form>')
        if mem["items"]:
            body += ('<form method="post" action="/reach/account#memory" onsubmit="return confirm(\'Delete everything in your memory?\')">'
                     '<input type="hidden" name="action" value="mem_clear"><button>Clear all memory</button></form>')
        return body

    def account_skills(self, user):
        body = ""

        def skill_form(s):
            new = s is None
            s = s or {"name": "", "description": "", "body": "", "enabled": True}
            return (f'<form method="post" action="/reach/account#skills"><input type="hidden" name="action" value="skill_save">'
                    f'<input type="hidden" name="old" value="{html.escape(s["name"])}">'
                    f'<label>Name<input name="name" value="{html.escape(s["name"])}" maxlength="40" required '
                    f'placeholder="for example: newsletter-style"></label>'
                    f'<label>When to use it (the model reads this to decide)<input name="description" '
                    f'value="{html.escape(s["description"])}" maxlength="300" required></label>'
                    f'<label>Instructions<textarea name="body" rows="10" required>{html.escape(s["body"])}</textarea></label>'
                    f'<label class="check"><input type="checkbox" name="enabled" value="1"{" checked" if s.get("enabled", True) else ""}> '
                    f'In use</label><button>{"Add skill" if new else "Save"}</button></form>'
                    + ("" if new else
                       f'<form method="post" action="/reach/account#skills" onsubmit="return confirm(\'Delete this skill?\')">'
                       f'<input type="hidden" name="action" value="skill_del"><input type="hidden" name="old" value="{html.escape(s["name"])}">'
                       f'<button class="link">Delete this skill</button></form>'))
        body += ('<h2 id="skills">Skills</h2><p>Instruction packs Reach loads when a task matches: a house writing style, a '
                 'research method, a checklist. Each chat (and the Reach App) sees the names and descriptions, and loads the '
                 'instructions only when it needs them.</p>')
        body += "".join(f'<details class="skill"><summary><b>{html.escape(s["name"])}</b>'
                        f'{"" if s.get("enabled", True) else " <small>(not in use)</small>"}: {html.escape(s["description"])}'
                        f'</summary>{skill_form(s)}</details>' for s in reachdata.skills_list(user))
        body += f'<details class="skill"><summary><b>+ New skill</b></summary>{skill_form(None)}</details>'
        return body

    def account(self, user):
        admin = store.q("select admin from users where name=?", (user,), one=True)[0]
        msg = ""
        if self.command == "POST":
            f = self.form()
            if f.get("action") == "password":
                row = store.q("select pw from users where name=?", (user,), one=True)
                if not check_pw(f.get("old", ""), row[0]):
                    msg = "The current password is wrong."
                elif len(f.get("new", "")) < 8 or f.get("new") != f.get("new2"):
                    msg = "The new passwords must match and be at least 8 characters."
                else:
                    store.q("update users set pw=? where name=?", (hash_pw(f["new"]), user))
                    store.q("delete from sessions where user=? and token<>?", (user, self.session_token()))
                    msg = "Password changed. Every other device has to sign in again."
            elif f.get("action") == "updates" and admin:
                msg = "Update settings saved."
                try:
                    updater.set_mode(f.get("mode", "auto"))
                except OSError as e:
                    msg = f"The update setting could not be saved: {e}"
                if f.get("do") == "check":
                    updater.check(log)
                elif f.get("do") == "install":
                    updater.STATE["approved"] = True
            elif f.get("action") == "depth":
                depth.set_default(user, f.get("depth"))
                deepwork.save_settings(user, f)
                msg = "Saved."
            elif f.get("action") == "leak":
                leakguard.switch(user, f.get("on") == "1")
                msg = "Saved."
            elif f.get("action") == "meaning" and admin:
                meaning.switch(f.get("on") == "1", log)
                msg = "Saved."
            elif f.get("action") == "addons" and admin:
                updater.addons_answered()
                msg = "Saved."
            elif f.get("action") == "add" and admin:
                name = f.get("name", "").strip()
                if not valid_name(name):
                    msg = NAME_RULE
                elif nbcore.safe_id(name).lower() in {nbcore.safe_id(n).lower() for (n,) in store.q("select name from users")}:     # they would share their folders
                    msg = "That user name is taken."
                elif len(f.get("pw", "")) < 8 or f.get("pw") != f.get("pw2"):
                    msg = "The passwords must match and be at least 8 characters."
                else:
                    store.q("insert into users values(?,?,?,?)", (name, hash_pw(f["pw"]), 0, nbcore.now()))
                    msg = f"Account {name} added."
            elif f.get("action", "").startswith("mem_"):
                try:
                    act = f["action"]
                    if act == "mem_add":
                        reachdata.mem_add(user, f.get("text"), source="account page")
                        msg = "Added to memory."
                    elif act == "mem_edit":
                        reachdata.mem_update(user, f.get("id"), f.get("text"))
                        msg = "Memory item changed."
                    elif act == "mem_del":
                        reachdata.mem_delete(user, f.get("id"))
                        msg = "Memory item deleted."
                    elif act == "mem_toggle":
                        reachdata.mem_set_enabled(user, f.get("on") == "1")
                        msg = "Memory turned " + ("on." if f.get("on") == "1" else "off. Reach won't use or add to it until you turn it on.")
                    elif act == "mem_clear":
                        reachdata.mem_clear(user)
                        msg = "Memory cleared."
                    elif act in ("mem_keep", "mem_discard"):
                        reachdata.mem_resolve(user, f.get("id", ""), act == "mem_keep")
                        msg = "Kept." if act == "mem_keep" else "Discarded."
                except ValueError as e:
                    msg = str(e)
            elif f.get("action", "").startswith("skill_"):
                try:
                    act = f["action"]
                    if act == "skill_save":
                        n = reachdata.skill_save(user, f.get("name"), f.get("description"), f.get("body"),
                                                 old_name=f.get("old") or None, enabled=f.get("enabled") == "1")
                        msg = f"Skill {n} saved."
                    elif act == "skill_del":
                        reachdata.skill_delete(user, f.get("old"))
                        msg = "Skill deleted."
                except ValueError as e:
                    msg = str(e)
        users = store.q("select name, admin, created from users order by created")
        body = f'<p class="msg">{html.escape(msg)}</p>' if msg else ""
        body += (f"<p>Signed in as <b>{html.escape(user)}</b>. Your chats, settings and notebooks are saved on this PC "
                 "and appear on any device where you sign in.</p>"
                 '<h2>Change password</h2><form method="post"><input type="hidden" name="action" value="password">'
                 '<label>Current password<input name="old" type="password" autocomplete="current-password" required></label>'
                 '<label>New password<input name="new" type="password" autocomplete="new-password" required></label>'
                 '<label>New password again<input name="new2" type="password" autocomplete="new-password" required></label>'
                 '<button>Change password</button></form>')
        # a damaged file of one part must not take the password and the update settings away
        try:
            body += self.account_memory(user)
        except (OSError, ValueError) as e:
            body += f'<h2 id="memory">Memory</h2><p class="msg">Your memory can\'t be read: {html.escape(str(e))}</p>'
            if isinstance(e, ValueError):
                body += ('<form method="post" action="/reach/account#memory" onsubmit="return confirm(\'Delete everything in your memory?\')"><input type="hidden" name="action" value="mem_clear"><button>Clear all memory</button></form>')
        try:
            body += self.account_skills(user)
        except (OSError, ValueError) as e:
            body += f'<h2 id="skills">Skills</h2><p class="msg">Your skills can\'t be read: {html.escape(str(e))}</p>'
        if admin:
            body += ("<h2>Accounts</h2><ul>" + "".join(f"<li>{html.escape(u)}{' (can add accounts)' if a else ''}, created {c}</li>" for u, a, c in users) +
                     '</ul><h2>Add an account</h2><form method="post"><input type="hidden" name="action" value="add">'
                     '<label>User name<input name="name" required></label>'
                     '<label>Password<input name="pw" type="password" autocomplete="new-password" required></label>'
                     '<label>Password again<input name="pw2" type="password" autocomplete="new-password" required></label>'
                     '<button>Add account</button></form>')
            body += f'<h2>Backups</h2><p>{html.escape(reach_backup.page_line())}</p>'
        now = depth.default(user)
        body += ('<h2 id="search">Web search</h2><p>Quick uses a few sources and answers in a minute or two. Deep checks many and takes several minutes. '
                 'Words like "quick" or "thoroughly" in a question always win over this setting.</p>'
                 '<form method="post"><input type="hidden" name="action" value="depth"><label>When a question needs the web <select name="depth">'
                 + "".join(f'<option value="{k}"{" selected" if k == now else ""}>{t}</option>' for k, t in
                           (("ask", "ask me: quick or deep"), ("quick", "always quick"), ("deep", "always deep")))
                 + '</select></label> ' + deepwork.form_html(user) + ' <button>Save</button></form>')
        body += leakguard.page_html(user)
        body += fit_html()
        body += meaning.page_html(html.escape, admin)
        body += updater.page_html(html.escape, admin)
        return self.send_html(page("Account", body, user))

    # ---------- live pages ----------
    PAGE_CSP = ("sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads; default-src 'none'; "
                "script-src 'unsafe-inline' 'unsafe-eval' blob: https://cdn.jsdelivr.net https://unpkg.com https://cdnjs.cloudflare.com; "
                "style-src 'unsafe-inline' https://cdn.jsdelivr.net https://unpkg.com https://cdnjs.cloudflare.com https://fonts.googleapis.com; "
                "font-src data: https://fonts.gstatic.com https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
                "img-src data: blob: https:; media-src data: blob: https:; "
                "connect-src https://cdn.jsdelivr.net https://unpkg.com https://cdnjs.cloudflare.com; "
                "worker-src blob:; frame-src 'none'; form-action 'none'; base-uri 'none'")

    def pages_route(self, user, rest, query):
        parts = [p for p in rest.split("/") if p]
        try:
            if not parts:
                return self.pages_list(user)
            pid = parts[0]
            if len(parts) == 2 and parts[1] == "raw":
                # the page itself: its own sealed-off origin (no cookies, no account, no calls to this PC)
                text, n, meta = reachdata.page_html(user, pid, (query.get("v") or [None])[0])
                return self.send_bytes(200, text.encode("utf-8"), "text/html; charset=utf-8",
                                       {"Content-Security-Policy": self.PAGE_CSP, "X-Content-Type-Options": "nosniff",
                                        "Referrer-Policy": "no-referrer", "Cross-Origin-Opener-Policy": "same-origin"})
            if len(parts) == 2 and parts[1] == "delete" and self.command == "POST":
                if self.headers.get("X-Reach") != "1" and self.form().get("confirm") != "1":
                    return self.send_json({"error": "missing header"}, 403)
                reachdata.page_delete(user, pid)
                return self.redirect("/reach/pages")
            if len(parts) == 1:
                return self.page_view(user, pid, query)
        except ValueError as e:
            return self.send_html(page("Not found", f"<p>{html.escape(str(e))}</p>", user), 404)
        return self.send_html(page("Not found", "<p>No such page.</p>", user), 404)

    def page_view(self, user, pid, query):
        meta = reachdata.page_meta(user, pid)
        nv = len(meta["versions"])
        try:
            v = max(1, min(nv, int((query.get("v") or [nv])[0])))
        except ValueError:
            v = nv
        embed = (query.get("embed") or ["0"])[0] == "1"
        bar = (query.get("bar") or ["1"])[0] != "0"
        opts = "".join(f'<option value="{x["n"]}"{" selected" if x["n"] == v else ""}>Version {x["n"]} · {html.escape(x["time"])}'
                       f'{" · " + html.escape(x["note"]) if x.get("note") else ""}</option>' for x in reversed(meta["versions"]))
        chat = meta["versions"][v - 1].get("chat") or meta.get("chat")
        head = (f'<div class="pbar"><b>{html.escape(meta["title"])}</b><select onchange="location.search=\'?v=\'+this.value+\'{"&embed=1" if embed else ""}\'">{opts}</select>'
                f'<a href="/reach/pages/{pid}/raw?v={v}" target="_blank">Open alone</a>'
                + (f'<a href="/#/chat/{urllib.parse.quote(chat)}" target="_top">Its chat</a>' if chat and not embed else "")
                + ('<a href="/reach/pages" target="_top">All pages</a>' if not embed else "") + "</div>") if bar else ""
        doc = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(meta["title"])} · Reach</title>{ICON_LINKS}<style>
html,body{{margin:0;height:100%;background:#0d1424;color:#e6edf7;font:14px system-ui,sans-serif}}
body{{display:flex;flex-direction:column}}
.pbar{{display:flex;gap:12px;align-items:center;padding:6px 12px;border-bottom:1px solid rgba(110,160,255,.25);flex-wrap:wrap}}
.pbar b{{flex:1;min-width:120px}} .pbar a{{color:#9ec0ff}} .pbar select{{background:#121a2c;color:inherit;border:1px solid rgba(110,160,255,.35);border-radius:6px;padding:3px}}
iframe{{flex:1;border:0;width:100%;background:#fff}}</style></head>
<body>{head}<iframe sandbox="allow-scripts allow-forms allow-popups allow-modals allow-downloads" src="/reach/pages/{pid}/raw?v={v}" title="{html.escape(meta["title"])}"></iframe></body></html>"""
        return self.send_html(doc)

    def pages_list(self, user):
        pages = reachdata.page_list(user)
        if not pages:
            body = "<p>No live pages yet. Ask in a chat for an interactive chart, a small app or a calculator, and Reach makes one here.</p>"
        else:
            body = "<p>Pages Reach made in your chats. Each keeps every version; they run sealed off from your account.</p><ul class=\"plist\">"
            for p in pages:
                body += (f'<li><a href="/reach/pages/{p["id"]}"><b>{html.escape(p["title"])}</b></a> · {len(p["versions"])} version'
                         f'{"s" if len(p["versions"]) != 1 else ""} · changed {html.escape(p.get("updated", ""))}'
                         f'<form method="post" action="/reach/pages/{p["id"]}/delete" onsubmit="return confirm(\'Delete this page and all its versions?\')">'
                         f'<input type="hidden" name="confirm" value="1"><button class="link">Delete</button></form></li>')
            body += "</ul>"
        return self.send_html(page("Live pages", body, user))

    # ---------- projects ----------
    def projects_route(self, user, rest, query):
        parts = [p for p in rest.split("/") if p]
        msg = ""
        try:
            if not parts:
                if self.command == "POST":
                    f = self.form()
                    p = reachdata.proj_create(user, f.get("name"))
                    return self.redirect(f"/reach/projects/{p['id']}")
                return self.projects_list(user)
            pid = parts[0]
            p = reachdata.proj_get(user, pid)
            if self.command == "POST":
                f = self.form()
                act = f.get("action")
                if act == "save":
                    reachdata.proj_change(user, pid, lambda m: m.update(name=" ".join(f.get("name", "").split())[:80] or m["name"],
                                                                        instructions=f.get("instructions", "").replace("\r\n", "\n")[:20000]))
                    msg = "Saved."
                elif act == "delfile":
                    reachdata.proj_delete_file(user, pid, f.get("name", ""))
                    msg = "File removed."
                elif act == "remove_chat":
                    reachdata.proj_change(user, pid, lambda m: m.update(chats=[c for c in m["chats"] if c != f.get("chat")]))
                    msg = "Chat taken out of the project."
                elif act == "delete":
                    reachdata.proj_delete(user, pid)
                    return self.redirect("/reach/projects")
                p = reachdata.proj_get(user, pid)
            return self.project_page(user, p, msg)
        except ValueError as e:
            return self.send_html(page("Projects", f'<p class="msg">{html.escape(str(e))}</p><p><a href="/reach/projects">Back</a></p>', user), 404)

    def projects_list(self, user):
        projs = reachdata.proj_list(user)
        body = ("<p>A project groups chats that share instructions and knowledge files, like a folder with a briefing. "
                "Every chat in a project gets its instructions and can use its files. Put a chat into a project from the chat's "
                "<b>Reach menu → Project</b>.</p>")
        if projs:
            body += "<ul class=\"plist\">" + "".join(
                f'<li><a href="/reach/projects/{p["id"]}"><b>{html.escape(p["name"])}</b></a> · {len(p["chats"])} chat'
                f'{"s" if len(p["chats"]) != 1 else ""} · {len(reachdata.proj_files(user, p["id"]))} files</li>' for p in projs) + "</ul>"
        body += ('<h2>New project</h2><form method="post"><label>Name<input name="name" required maxlength="80"></label>'
                 '<button>Create project</button></form>')
        return self.send_html(page("Projects", body, user))

    def project_page(self, user, p, msg=""):
        names = {cid: (name or "Untitled chat") for cid, name in store.q("select id, name from convs where user=?", (user,))}
        files = reachdata.proj_files(user, p["id"])
        pid = p["id"]
        body = f'<p class="msg">{html.escape(msg)}</p>' if msg else ""
        body += (f'<form method="post"><input type="hidden" name="action" value="save">'
                 f'<label>Name<input name="name" value="{html.escape(p["name"])}" maxlength="80" required></label>'
                 f'<label>Instructions (used in every chat of this project: who it is for, tone, what to focus on, what to avoid)'
                 f'<textarea name="instructions" rows="10">{html.escape(p.get("instructions", ""))}</textarea></label>'
                 f'<button>Save</button></form>')
        body += "<h2>Knowledge files</h2><p>Text, Markdown, CSV, Word, Excel and PowerPoint files are read into every chat " \
                "of the project (up to about 40,000 characters in total); bigger files and pictures are available to the " \
                "tools by name.</p>"
        if files:
            body += "<ul class=\"plist\">" + "".join(
                f'<li>{html.escape(f["name"])} · {f["size"]:,} bytes{" · read into chats" if f["text"] else ""}'
                f'<form method="post"><input type="hidden" name="action" value="delfile"><input type="hidden" name="name" value="{html.escape(f["name"])}">'
                f'<button class="link">Remove</button></form></li>' for f in files) + "</ul>"
        body += (f'<p><input type="file" id="pf" multiple> <span id="pfmsg"></span></p>'
                 f'<script>document.getElementById("pf").onchange=async(e)=>{{const m=document.getElementById("pfmsg");'
                 f'for(const f of e.target.files){{m.textContent="Uploading "+f.name+"…";'
                 f'const r=await fetch("/reach/api/projects/{pid}/file?name="+encodeURIComponent(f.name),{{method:"POST",headers:{{"X-Reach":"1"}},body:f}});'
                 f'if(!r.ok){{const j=await r.json().catch(()=>({{}}));m.textContent=f.name+": "+(j.error||r.status);return;}}}}location.reload();}};</script>')
        body += "<h2>Chats in this project</h2>"
        if p["chats"]:
            body += "<ul class=\"plist\">" + "".join(
                f'<li><a href="/#/chat/{urllib.parse.quote(c)}">{html.escape(names.get(c, "Chat " + c[:8]))}</a> · '
                f'<a href="/reach/notebook/{urllib.parse.quote(c)}">notebook</a>'
                f'<form method="post"><input type="hidden" name="action" value="remove_chat"><input type="hidden" name="chat" value="{html.escape(c)}">'
                f'<button class="link">Take out</button></form></li>' for c in p["chats"]) + "</ul>"
        else:
            body += "<p>No chats yet. Open a chat and choose <b>Reach menu → Project</b>.</p>"
        body += ('<h2>Delete project</h2><form method="post" onsubmit="return confirm(\'Delete this project and its files? '
                 'Its chats are kept.\')"><input type="hidden" name="action" value="delete"><button>Delete project</button></form>')
        return self.send_html(page(f"Project: {p['name']}", body, user))

    def project_upload(self, user, pid, query):
        n = int(self.headers.get("Content-Length") or 0)
        if n > UPLOAD_MAX:
            return self.send_json({"error": f"Too big (limit {UPLOAD_MAX // 1_000_000} MB)."}, 413)
        name = reachdata.proj_add_file(user, pid, (query.get("name") or [""])[0], self.body(), officeconv.to_markdown)
        return self.send_json({"ok": True, "name": name})

    # ---------- the problem report (report.py): made here, saved by the user's own browser, sent nowhere ----------
    def problem_report(self, user, save):
        if urllib.parse.urlsplit(self.headers.get("Origin") or "").netloc.lower() != (self.headers.get("Host") or "-").lower():
            return self.send_json({"error": "not from Reach's own page"}, 403)
        if int(self.headers.get("Content-Length") or 0) > 4 * report.MOST_ALL:
            return self.send_json({"error": "too big"}, 413)
        try:
            obj = json.loads(self.body() or b"{}")
            if save:
                data = report.package([(str(f["name"]), str(f["text"])) for f in obj["files"]])
                return self.send_bytes(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{report.file_name()}"'})
            chat = obj.get("chat")
            row = store.q("select data from convs where user=? and id=?", (user, str(chat)), one=True) if chat else None
            cfg = store.q("select data from blobs where user=? and kind='config'", (user,), one=True)
            cfg = json.loads(cfg[0]) if cfg else None
            cfg = json.loads(cfg) if isinstance(cfg, str) else cfg
            files = report.collect(user, bool(store.q("select admin from users where name=?", (user,), one=True)[0]), obj.get("what"), json.loads(row[0]) if row else None, cfg,
                                   {"web search": depth.default(user), "deep search": deepwork.settings(user), "asks before private text goes out": leakguard.is_on(user)},
                                   obj.get("errors"), obj.get("app"))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            log("problem report:", type(e).__name__, e)
            return self.send_json({"error": "Reach couldn't put the report together."}, 400)
        return self.send_json({"chat": bool(row), "files": [{"name": n, "text": t, "about": report.ABOUT[n]} for n, t in files]})

    # ---------- what the model is told about this account and chat ----------
    def chat_context(self, user, chat, client="chat", first_text=None):
        """Project instructions, memory and skills added to a chat's system message (the Reach App: skills only)."""
        parts = []
        try:
            if client == "code":
                return reachdata.skills_block(user)
            if chat and re.fullmatch(r"[A-Za-z0-9-]{8,80}", chat) and first_text is not None:
                # a saved chat: the date line, the import note and a per-chat snapshot of the account block
                parts.append(chat_started_line(user, chat))
                if self.headers.get("X-Reach-Import") == "1":
                    self.take_pending_import(user, chat)
                meta = nbcore.read_json(os.path.join(nbcore.nb_dir(user, chat), "meta.json"), {})
                if meta.get("imported_file"):
                    parts.append(f"The user imported the notebook file \"{meta['imported_file']}{nbcore.PACKAGE_EXT}\" into this chat: "
                                 "it is now this chat's notebook (read it with notebook_read; its saved files are in this chat's files). "
                                 "It was not attached as a file, so it isn't among the message attachments.")
                want = self.headers.get("X-Reach-Project", "")
                if want and re.fullmatch(r"[a-z0-9]{6,24}", want):
                    reachdata.proj_set_chat(user, chat, want)

                def make():
                    p = reachdata.proj_for_chat(user, chat)
                    blocks = [reachdata.proj_block(user, p) if p else "", reachdata.mem_block(user), reachdata.skills_block(user)]
                    return "\n\n".join(b for b in blocks if b)
                snap = context_snapshot(user, chat, first_text, make,
                                        f"{reachdata.mem_load(user).get('rev', 0)} {(reachdata.proj_for_chat(user, chat) or {}).get('id', '')}")
                if snap:
                    parts.append(snap)
                return "\n\n".join(parts)
            mem = reachdata.mem_block(user)
            if mem:
                parts.append(mem)
            sk = reachdata.skills_block(user)
            if sk:
                parts.append(sk)
        except (ValueError, OSError) as e:
            print("chat_context:", e, file=sys.stderr)
        return "\n\n".join(parts)

    def add_context(self, body, user, chat, client="chat"):
        try:
            obj = json.loads(body)
        except ValueError:
            return body
        msgs = obj.get("messages")
        if not isinstance(msgs, list):
            return body
        remember(TAINT, (user, chat), turn_has_web(msgs))
        # a chat gets the full tool list from its first request and it never changes, so loading a tool no
        # longer makes the model server re-read the whole chat; the Reach App keeps the trimmed list
        trimmed = trim_tools(obj, client) if client != "chat" else prepare_chat_tools(obj)
        trimmed = pick_addon_tools(obj, addon_offers(self.headers.get("X-Reach-Addons")), user, chat) or trimmed
        trimmed = block_page_tool_results(obj) or trimmed
        if client == "chat":     # the Reach App's helpers send one task at a time and keep their own reasoning
            trimmed = chatcontext.trim_reasoning(msgs, wants_summary(msgs)) or trimmed
        first_text = next((_text_of(m.get("content")) for m in msgs if isinstance(m, dict) and m.get("role") == "user"), "")
        extra = self.chat_context(user, chat, client, first_text if client == "chat" else None)
        block = chatcontext.coding_block(obj) + ("\n\n=== Reach: this account and chat ===\n" + extra if extra else "")
        if block:
            if msgs and msgs[0].get("role") == "system":
                c = msgs[0].get("content")
                if isinstance(c, list):
                    c = c + [{"type": "text", "text": block}]
                else:
                    c = (c or "") + block
                msgs[0]["content"] = c
            else:
                msgs.insert(0, {"role": "system", "content": block.strip()})
            trimmed = True
        # only the copy for the model server is shortened: the checks, the stored chat and a reply that goes on keep the whole
        short = oldresults.shorten(user, chat, msgs, obj.get("tools"), wants_summary(msgs)) if client == "chat" else None
        if not trimmed and not short:
            return body
        whole = json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace")      # half an emoji can't be encoded
        if not short:
            return whole
        self._whole = whole
        return json.dumps({**obj, "messages": short}, ensure_ascii=False).encode("utf-8", "replace")

    # ---------- attached Office files ----------
    def convert_upload(self, user, query):
        """Turn an attached .docx/.xlsx/.csv/.pptx into Markdown for the chat, and keep the original so code_run can
        use it: in the chat's files when the chat already exists, otherwise in the account's uploads folder."""
        name = (query.get("name") or [""])[0]
        chat = (query.get("chat") or [""])[0]
        n = int(self.headers.get("Content-Length") or 0)
        if n > UPLOAD_MAX:
            return self.send_json({"error": f"That file is too big to read here (limit {UPLOAD_MAX // 1_000_000} MB)."}, 413)
        data = self.body()
        try:
            fname = nbcore.safe_name(name)
            md = officeconv.to_markdown(data, fname)
        except (ValueError, officeconv.ConvertError) as e:
            return self.send_json({"error": str(e)}, 422)
        folder = nbcore.nb_dir(user, chat if re.fullmatch(r"[A-Za-z0-9-]{8,80}", chat) else "_uploads")
        fname = nbcore.keep_file(folder, fname, data)   # another file of that name stays, this one gets a number
        head = (f"[Attached file {fname}, converted to text. The original is saved as \"{fname}\": to calculate with it or "
                f"change it, pass \"{fname}\" in code_run's \"files\".]\n\n")
        return self.send_json({"name": fname, "markdown": head + md})

    # ---------- notebook files (.reachnb) dropped into a chat ----------
    def pending_import_path(self, user):
        return os.path.join(nbcore.nb_dir(user, "_pending-import"), "notebook" + nbcore.PACKAGE_EXT)

    def notebook_import(self, user, query):
        """Import a .reachnb into this chat's notebook. A new chat has no id until its first message, so the file
        waits and is imported when that message reaches the gateway (chat_context)."""
        chat = (query.get("chat") or [""])[0]
        n = int(self.headers.get("Content-Length") or 0)
        if n > nbcore.PACKAGE_MAX:
            return self.send_json({"error": "That notebook is too big to import."}, 413)
        data = self.body()
        try:
            if re.fullmatch(r"[A-Za-z0-9-]{8,80}", chat):
                r = nbcore.import_package(data, nbcore.nb_dir(user, chat), chat=chat)
                return self.send_json({"ok": True, "name": r["name"], "start": r["start"], "pending": False,
                                       "items": r["items"], "searches": r["searches"], "files": r["files"]})
            name, start = nbcore.package_info(data)
            p = self.pending_import_path(user)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
            return self.send_json({"ok": True, "name": name, "start": start, "pending": True})
        except ValueError as e:
            return self.send_json({"error": str(e)}, 422)

    def take_pending_import(self, user, chat):
        p = self.pending_import_path(user)
        if not os.path.exists(p):
            return
        try:
            with open(p, "rb") as f:
                data = f.read()
            nbcore.import_package(data, nbcore.nb_dir(user, chat), chat=chat)
        except (OSError, ValueError) as e:
            print("notebook import:", e, file=sys.stderr)
        finally:
            try:
                os.remove(p)
            except OSError:
                pass

    # ---------- chat sync API ----------
    def api(self, user, sub, query):
        if self.command != "GET" and self.headers.get("X-Reach") != "1":
            return self.send_json({"error": "missing header"}, 403)
        page_user = self.headers.get("X-Reach-User")      # a chat page that was open while someone else signed in
        if page_user and urllib.parse.unquote(page_user) != user:
            return self.send_json({"error": "signed in as another account"}, 401)
        if sub == "reply":
            return replies.api(self, user)
        if sub == "selftest":
            return self.send_json(pagecheck.PAGE_CHECK)
        if sub == "rank" and self.command == "POST":   # the Reach App's project search
            return self.rank(json.loads(self.body() or b"{}"))
        if sub == "depth":   # quick or deep: the buttons and the progress line
            chat = (query.get("chat") or [""])[0]
            if self.command == "POST":
                try:
                    obj = json.loads(self.body() or b"{}")
                except ValueError:
                    obj = {}
                if obj.get("stop"):
                    return self.send_json({"ok": deepwork.stop(user, chat, "chat" if obj.get("why") == "chat" else "user")})
                if obj.get("took"):         # the page has read the whole answer: it saves it itself
                    run = (depth._turns.get((user, chat)) or {}).get("run")
                    if not run or run.id != obj["took"]:
                        return self.send_json({"ok": False})
                    return self.send_json({"ok": True, "delivered": deepwork.claim(run, "page")})
                return self.send_json({"ok": depth.choose(user, chat, obj.get("depth"), bool(obj.get("remember")))})
            if (query.get("result") or [""])[0]:        # a page whose tool call broke off goes on with the result
                run = (depth._turns.get((user, chat)) or {}).get("run")
                if not run or not run.ended.is_set():
                    return self.send_json({"result": None})
                if run.failed and deepwork.claim(run, "page") == "page":     # the model goes on by itself in that page
                    return self.send_json({"result": run.result()})
                return self.send_json({"result": run.result()} if run.delivery != "chat" else {"result": None, "delivered": "chat"})
            return self.send_json(deepwork.status(user, chat, bool((query.get("asking") or [""])[0])))
        if sub == "leak":   # a call that waits because it holds private text: the card and the click
            if self.command == "POST":
                if urllib.parse.urlsplit(self.headers.get("Origin") or "").netloc.lower() != (self.headers.get("Host") or "-").lower():
                    return self.send_json({"error": "not from Reach's own page"}, 403)
                try:
                    obj = json.loads(self.body() or b"{}")
                except ValueError:
                    obj = {}
                return self.send_json({"ok": isinstance(obj, dict) and leakguard.answer(user, obj.get("id"), obj.get("send"))})
            waiting = leakguard.pending(user, (query.get("have") or [""])[0].split(","))
            return self.send_json({"pending": [{**p, "name": chat_name(user, p["chat"]) if p["chat"] else None} for p in waiting]})
        if sub in ("report", "report/save") and self.command == "POST":
            return self.problem_report(user, sub.endswith("/save"))
        if sub == "me":
            return self.send_json({"user": user})
        if sub == "export":
            return export.handle(self, user)
        if sub == "convert" and self.command == "POST":
            return self.convert_upload(user, query)
        if sub == "notebook/import" and self.command == "POST":
            return self.notebook_import(user, query)
        try:
            if sub == "projects":
                chat = (query.get("chat") or [""])[0]
                cur = reachdata.proj_for_chat(user, chat) if chat else None
                return self.send_json({"projects": [{"id": p["id"], "name": p["name"]} for p in reachdata.proj_list(user)],
                                       "current": {"id": cur["id"], "name": cur["name"]} if cur else None})
            if sub == "projects/assign" and self.command == "POST":
                obj = json.loads(self.body() or b"{}")
                p = reachdata.proj_set_chat(user, obj.get("chat"), obj.get("project") or None)
                return self.send_json({"ok": True, "project": p["name"] if p else None})
            m = re.fullmatch(r"projects/([a-z0-9]{6,24})/file", sub)
            if m and self.command == "POST":
                return self.project_upload(user, m.group(1), query)
            m = re.fullmatch(r"pages/([a-z0-9]{6,24})", sub)
            if m:
                meta = reachdata.page_meta(user, m.group(1))
                return self.send_json({"id": meta["id"], "title": meta["title"], "versions": meta["versions"]})
        except ValueError as e:
            return self.send_json({"error": str(e)}, 404)
        if sub == "sync/manifest":
            convs = {cid: lm for cid, lm in store.q("select id, last_modified from convs where user=?", (user,))}
            revs = {k: r for k, r in store.q("select kind, rev from blobs where user=?", (user,))}
            deleted = [d for (d,) in store.q("select id from deleted where user=?", (user,))]
            return speed.send_json_tagged(self, {"convs": convs, "revs": revs, "deleted": deleted, "deep": sorted(deepwork.at_work(user))})
        if sub == "sync/conv":
            cid = (query.get("id") or [""])[0]
            if self.command == "GET":
                row = store.q("select data from convs where user=? and id=?", (user, cid), one=True)
                return self.send_bytes(200, (row[0] if row else "null").encode("utf-8"), "application/json; charset=utf-8")
            if self.command == "PUT":
                data = self.body()
                obj = json.loads(data)
                conv = obj.get("conversation") or {}
                cid = conv.get("id")
                if not cid:
                    return self.send_json({"error": "no id"}, 400)
                name = str(conv.get("name") or "").encode("utf-8", "replace").decode("utf-8")      # half an emoji can't be stored
                with store.lock:
                    have = store.q("select last_modified from convs where user=? and id=?", (user, cid), one=True)
                    if have and have[0] > float(obj.get("base") or 0):   # changed by another device or a scheduled task
                        return self.send_json({"error": "a newer version is in the account", "lm": have[0]}, 409)
                    store.q("insert or replace into convs values(?,?,?,?,?)",
                            (user, cid, float(obj.get("stamp") or conv.get("lastModified") or 0), name, data.decode("utf-8")))
                    store.q("delete from deleted where user=? and id=?", (user, cid))
                try:
                    nb = nbcore.nb_dir(user, cid)
                    if os.path.isdir(nb) and name:
                        nbcore.ensure(nb, name, cid)
                except (OSError, ValueError) as e:      # the chat is saved; only its notebook's name waits
                    log("notebook name:", type(e).__name__, e)
                return self.send_json({"ok": True})
            if self.command == "DELETE":
                base, sent = query.get("base"), (query.get("sent") or [""])[0].split(",")
                with store.lock:
                    have = store.q("select last_modified from convs where user=? and id=?", (user, cid), one=True) if base else None
                    if have and have[0] > float(base[0]) and have[0] not in [float(s) for s in sent if s]:
                        return self.send_json({"error": "a newer version is in the account", "lm": have[0]}, 409)
                    store.q("delete from convs where user=? and id=?", (user, cid))
                    store.q("insert or replace into deleted values(?,?,?)", (user, cid, time.time()))
                deepwork.stop(user, cid, "chat")        # nobody can get its answer any more
                deepwork.forget(user, cid)
                return self.send_json({"ok": True})
        if sub.startswith("sync/blob/"):
            kind = sub[len("sync/blob/"):]
            if kind not in ("groups", "config", "overrides"):
                return self.send_json({"error": "unknown"}, 404)
            if self.command == "GET":
                row = store.q("select rev, data from blobs where user=? and kind=?", (user, kind), one=True)
                return self.send_json({"rev": row[0], "data": json.loads(row[1])} if row else {"rev": 0, "data": None})
            if self.command == "PUT":
                obj = json.loads(self.body())
                data = obj.get("data")
                if kind == "config" and isinstance(data, str):
                    data = strip_managed(data)
                rev = time.time()
                store.q("insert or replace into blobs values(?,?,?,?)", (user, kind, rev, json.dumps(data)))
                return self.send_json({"rev": rev})
        if sub == "managed":
            return self.send_json(managed_settings())
        if sub == "memory/pending":
            return self.send_json({"pending": reachdata.mem_pending(user)})
        if sub == "marks":   # the marks on a chat's answers (newest 10, from the last hour)
            chat = (query.get("chat") or [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9-]{8,80}", chat):
                return self.send_json({"marks": []})
            meta = nbcore.read_json(os.path.join(nbcore.nb_dir(user, chat), "meta.json"), {})
            # a "save" mark made by the old, broader check is left out when its answer doesn't claim a save by today's check
            return self.send_json({"marks": [{"kind": m["kind"], "text": m["text"], "time": m["time"], "at": m["at"]} for m in meta.get("marks", [])
                                             if (m.get("at") or 0) > time.time() - 3600
                                             and (m.get("kind") != "save" or "answer" not in m or save_claim(m["answer"]))][-10:]})
        if sub == "memory/resolve" and self.command == "POST":
            obj = json.loads(self.body() or b"{}")
            try:
                reachdata.mem_resolve(user, str(obj.get("id") or ""), bool(obj.get("keep")))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
            return self.send_json({"ok": True})
        if sub == "notices":
            if self.command == "POST":
                reachdata.notice_seen(user, str(json.loads(self.body() or b"{}").get("id") or ""))
                return self.send_json({"ok": True})
            return self.send_json({"notices": reachdata.notices(user)[-5:]})
        if sub == "busy":
            s = busy_status(self.session_token(), (query.get("client") or ["chat"])[0], user)
            if s.get("using") == f"a deep search ({user})":         # the one at work is this account's: which chat, and a Stop
                mine = [r for r in deepwork.runs() if r.user == user and r.begun and not r.ended.is_set()]
                if mine:
                    s["using"] = f"a deep search in “{getattr(mine[0], 'label', 'a chat')}”"
                    s["deep_chat"] = mine[0].chat
            return self.send_json(replies.busy(user, s))
        if sub.startswith("code/"):
            return self.code_api(user, sub[len("code/"):], query)
        if sub == "bakes" or sub.startswith("bakes/"):
            return bakes.handle(self, user, store.q("select admin from users where name=?", (user,), one=True)[0], sub[6:], query)
        if sub in ("notebooks/of", "notebooks/delete") and self.command == "POST":
            ids = [str(i) for i in (json.loads(self.body() or b"{}").get("ids") or [])][:2000]
            job = running_job()
            busy = ({job.chat} if job else set()) | deepwork.running(user)
            if sub == "notebooks/of":   # which of these chats have a notebook of their own that can go with them
                return self.send_json({"ids": [i for i in ids if nbcore.own_notebook(user, i) and i not in busy]})
            # only ever sent by a click on "Delete notebook" (reach.js); a chat's own deletion never comes here
            gone, kept = [], []
            for i in ids:
                try:
                    (gone if i not in busy and nbcore.delete_notebook(user, i) else kept).append(i)
                except (OSError, ValueError, sqlite3.Error) as e:
                    log("notebook not deleted:", type(e).__name__, e)
                    kept.append(i)
            return self.send_json({"deleted": gone, "kept": kept})
        return self.send_json({"error": "unknown"}, 404)

    # ---------- the Reach App (desktop app) ----------
    def code_api(self, user, sub, query):
        if sub == "version":   # older apps asked the server; the Reach App now updates from the GitHub releases
            return self.send_json({"version": None})
        if sub == "config":
            m = managed_settings()
            try:
                tools = [t["definition"] for t in upstream_json("GET", "/tools", timeout=30)
                         if t["tool"].startswith(CODE_TOOLS_FROM_SERVER) or t["tool"] == "image_view"]
            except Exception as e:  # noqa: BLE001
                log("code config: tool list failed:", e)
                tools = []
            return self.send_json({"user": user, "model": "reach-research-code",
                                   "compactionPrompt": m.get("compactionPrompt", ""), "compactAtPercent": m.get("agenticAutoCompactBudgetPercent", 60),
                                   "contextTokens": CTX_LIMIT, "serverTools": tools})
        return self.send_json({"error": "unknown"}, 404)

    def code_page(self, user, path, query):
        sid = (query.get("id") or [""])[0]
        if sid:
            row = store.q("select data from code_sessions where user=? and id=?", (user, sid), one=True)
            if not row:
                return self.send_html(page("Reach App", "<p>No such session.</p>", user), 404)
            s = json.loads(row[0])
            out = [f"<p><b>{html.escape(s.get('project') or '')}</b> on {html.escape(s.get('pc') or '')}</p>"]
            for m in s.get("messages", [])[1:]:
                c = m.get("content")
                if isinstance(c, list):
                    c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
                calls = ", ".join((x.get("function") or {}).get("name", "") for x in (m.get("tool_calls") or []))
                text = (c or "")[:3000] + (f"\n[tools: {calls}]" if calls else "")
                if text.strip():
                    out.append(f"<h2>{html.escape(m.get('role', ''))}</h2><pre>{html.escape(text)}</pre>")
            return self.send_html(page(s.get("title") or "Reach App session", "".join(out), user))
        rows = store.q("select id, title, project, pc, updated from code_sessions where user=? order by updated desc limit 200", (user,))
        body = ("<p>The Reach App is the desktop app for coding on any Windows PC at home: it reads, edits and runs files in "
                "your project on that PC, using this server's model. Download <b>Reach-App-Setup</b> from "
                f'<a href="https://github.com/{updater.REPO}/releases/latest" target="_blank" rel="noopener">the latest release</a> '
                "and run it on the PC you work on; it updates itself from there.</p>")
        if rows:
            body += "<table><tr><th>Session</th><th>Project</th><th>PC</th><th>Updated</th></tr>" + "".join(
                f'<tr><td><a href="/reach/code?id={urllib.parse.quote(i)}">{html.escape(t or "(untitled)")}</a></td>'
                f'<td>{html.escape(p or "")}</td><td>{html.escape(pc or "")}</td><td>{time.strftime("%Y-%m-%d %H:%M", time.localtime(u))}</td></tr>'
                for i, t, p, pc, u in rows) + "</table>"
        return self.send_html(page("Reach App", body, user))

    # ---------- notebooks ----------
    def notebooks(self, user):
        books = nbcore.list_notebooks(user)
        if not books:
            body = "<p>No notebooks yet. Every chat gets its own notebook the first time Reach saves something.</p>"
        else:
            body = "<table><tr><th>Notebook</th><th>Items</th><th>Searches</th><th>Updated</th></tr>" + "".join(
                f'<tr><td><a href="/reach/notebook/{"_shared~" if b["shared"] else ""}{urllib.parse.quote(b["id"])}">{html.escape(b["name"])}</a>'
                f'{" <small>(shared)</small>" if b["shared"] else ""}</td><td>{b["entries"]}</td><td>{b["searches"]}</td><td>{b["modified"]}</td></tr>'
                for b in books) + "</table>"
        return self.send_html(page("Notebooks", body, user))

    def notebook(self, user, rest, query=None):
        query = query or {}
        parts = rest.split("/", 2)
        nb_id = urllib.parse.unquote(parts[0])
        path = nbcore.shared_dir(nb_id[len("_shared~"):]) if nb_id.startswith("_shared~") else nbcore.nb_dir(user, nb_id)
        if not os.path.isdir(path):
            return self.send_html(page("Notebook", "<p>This chat has no notebook yet.</p>", user), 404)
        if len(parts) == 3 and parts[1] == "file":
            fp = nbcore.stored(os.path.join(path, "files"), urllib.parse.unquote(parts[2]))
            if not os.path.isfile(fp):
                return self.send_bytes(404, b"not found", "text/plain")
            ext = os.path.splitext(fp)[1].lower()
            ctype = FILE_TYPES.get(ext, "text/plain; charset=utf-8")
            headers = {"X-Content-Type-Options": "nosniff"}
            # documents download as files; pictures, PDFs and text open in the browser
            disp = "attachment" if ext in DOWNLOAD_EXTS or "download" in query else "inline"
            headers["Content-Disposition"] = f"{disp}; filename*=UTF-8''{urllib.parse.quote(os.path.basename(fp))}"
            with open(fp, "rb") as f:
                return self.send_bytes(200, f.read(), ctype, headers)
        text = nbcore.render(path)
        files = nbcore.list_files(path)
        base = "/reach/notebook/" + urllib.parse.quote(nb_id)
        body = f"<pre class=nb>{linkify(html.escape(text))}</pre>"
        if files:
            body += "<h2>Files</h2><ul>" + "".join(
                f'<li><a href="{base}/file/{urllib.parse.quote(f["name"])}" target="_blank">{html.escape(f["name"])}</a> '
                f'<small>{f["size"]:,} bytes, {f["modified"]}</small></li>' for f in files) + "</ul>"
        log = nbcore.searches(path)[-40:]
        if log:
            body += "<h2>Latest searches</h2><ol reversed>" + "".join(
                f"<li>{html.escape(str(s.get('engine', '')))}: {html.escape(str(s.get('query', '')))} <small>({len(s['results']) if isinstance(s.get('results'), list) else 0} results, {html.escape(str(s.get('time', '')))})</small></li>"
                for s in reversed(log)) + "</ol>"
        meta = nbcore.read_json(os.path.join(path, "meta.json"), {})
        return self.send_html(page(meta.get("name", "Notebook"), body, user))

    # ---------- scheduled tasks ----------
    def schedules_page(self, user, query):
        msg = ""
        if self.command == "POST":
            f = self.form()
            act = f.get("action")
            try:
                if str(act).startswith("watch_"):
                    msg = watch.handle(user, f)
                elif act == "save":
                    t = reachdata.sched_save(user, {
                        "id": f.get("id") or None, "name": f.get("name"), "prompt": f.get("prompt"), "kind": f.get("kind"),
                        "repeat": f.get("repeat"), "time": f.get("time"), "day": f.get("day"), "date": f.get("date"),
                        "hours": f.get("hours") or 1, "enabled": f.get("enabled") == "1"})
                    nxt = time.strftime("%A %d %B %H:%M", time.localtime(t["next_run"])) if t.get("next_run") else "not planned"
                    msg = f"Saved \"{t['name']}\". Next run: {nxt}."
                elif act == "delete":
                    reachdata.sched_delete(user, f.get("id"))
                    msg = "Deleted."
                elif act == "run":
                    t = next((x for x in reachdata.sched_list(user) if x["id"] == f.get("id")), None)
                    if t and (user, t["id"]) not in SCHED_RUNNING:
                        SCHED_RUNNING[(user, t["id"])] = True

                        def work(task=t):
                            try:
                                with SCHED_JOB_LOCK if task["kind"] == "research" else SCHED_LOCK:
                                    run_scheduled(user, task)
                            finally:
                                SCHED_RUNNING.pop((user, task["id"]), None)
                        threading.Thread(target=work, daemon=True).start()
                        msg = f"\"{t['name']}\" is running now. " + ("You get a notice if something new turned up." if t["kind"] == "watch" else "Its result appears as a new chat.")
            except (ValueError, TypeError) as e:
                msg = str(e)
        noted = watch.noted_page(user, (query.get("watch") or [""])[0]) if query.get("watch") else None
        if noted:
            return self.send_html(page(*noted, user))
        everything = reachdata.sched_list(user)
        items = [x for x in everything if x.get("kind") != "watch"]
        edit = (query.get("edit") or [""])[0]
        cur = next((x for x in items if x["id"] == edit), None)

        def when(t):
            hm = t.get("time", "")
            r = t.get("repeat")
            return {"once": f"once, {t.get('date')} at {hm}", "daily": f"every day at {hm}",
                    "weekdays": f"Monday to Friday at {hm}",
                    "weekly": f"every {reachdata.DAYS[int(t.get('day') or 0)]} at {hm}"}.get(r, r)
        body = f'<p class="msg">{html.escape(msg)}</p>' if msg else ""
        body += ("<p>Let Reach do something on a schedule: a morning news digest, a weekly price check, a reminder with "
                 "fresh research. Each run's result is saved as a new chat (marked ⏰), and the chat page shows a notice. "
                 "Tasks run while Reach is running; one that was due while it was off runs when it starts.</p>")
        if items:
            body += "<table><tr><th>Task</th><th>When</th><th>Next run</th><th>Last run</th><th></th></tr>"
            for t in items:
                nxt = time.strftime("%a %d %b %H:%M", time.localtime(t["next_run"])) if t.get("next_run") else "—"
                last = ""
                if t.get("last_run"):
                    last = time.strftime("%d %b %H:%M", time.localtime(t["last_run"]))
                    if t.get("last_chat"):
                        last = f'<a href="/#/chat/{html.escape(t["last_chat"])}">{last}</a>'
                    if t.get("last_status") and t["last_status"] != "done":
                        last += f" <small>({html.escape(t['last_status'])})</small>"
                running = " <small>(running)</small>" if (user, t["id"]) in SCHED_RUNNING else ""
                off = "" if t.get("enabled", True) else " <small>(paused)</small>"
                body += (f'<tr><td><b>{html.escape(t["name"])}</b>{off}{running}<br><small>{"research job" if t["kind"] == "research" else "chat"}</small></td>'
                         f'<td>{html.escape(when(t))}</td><td>{nxt}</td><td>{last}</td><td class="acts">'
                         f'<a href="/reach/schedules?edit={t["id"]}#form">Edit</a> '
                         f'<form method="post" class="inline"><input type="hidden" name="action" value="run"><input type="hidden" name="id" value="{t["id"]}"><button class="link">Run now</button></form> '
                         f'<form method="post" class="inline" onsubmit="return confirm(\'Delete this task?\')"><input type="hidden" name="action" value="delete"><input type="hidden" name="id" value="{t["id"]}"><button class="link">Delete</button></form></td></tr>')
            body += "</table>"
        else:
            body += "<p><i>No scheduled tasks yet.</i></p>"
        c = cur or {"name": "", "prompt": "", "kind": "chat", "repeat": "daily", "time": "07:30", "day": 0,
                    "date": time.strftime("%Y-%m-%d"), "hours": 1, "enabled": True}
        sel = lambda v, x: " selected" if str(v) == str(x) else ""  # noqa: E731
        body += (f'<h2 id="form">{"Change task" if cur else "New task"}</h2><form method="post" action="/reach/schedules">'
                 f'<input type="hidden" name="action" value="save"><input type="hidden" name="id" value="{html.escape(edit if cur else "")}">'
                 f'<label>Name<input name="name" value="{html.escape(c["name"])}" maxlength="80" placeholder="Morning news"></label>'
                 f'<label>What Reach should do<textarea name="prompt" rows="5" required placeholder="Give me the 5 most important '
                 f'news items about electric bikes in the Netherlands from the last day, with links.">{html.escape(c["prompt"])}</textarea></label>'
                 f'<label>Kind<select name="kind"><option value="chat"{sel(c["kind"], "chat")}>Chat: answer once (a few minutes)</option>'
                 f'<option value="research"{sel(c["kind"], "research")}>Research job: work for a set time, notes in the notebook</option></select></label>'
                 f'<label>Repeat<select name="repeat">'
                 + "".join(f'<option value="{v}"{sel(c["repeat"], v)}>{l}</option>' for v, l in
                           (("daily", "Every day"), ("weekdays", "Monday to Friday"), ("weekly", "Every week"), ("once", "Once")))
                 + f'</select></label><label>Time<input name="time" type="time" value="{html.escape(c["time"])}" required></label>'
                 f'<label>Day (for weekly)<select name="day">'
                 + "".join(f'<option value="{i}"{sel(c.get("day", 0), i)}>{d}</option>' for i, d in enumerate(reachdata.DAYS))
                 + f'</select></label><label>Date (for once)<input name="date" type="date" value="{html.escape(c.get("date") or "")}"></label>'
                 f'<label>Hours (for a research job)<input name="hours" type="number" min="0.25" max="12" step="0.25" value="{c.get("hours", 1)}"></label>'
                 f'<label class="check"><input type="checkbox" name="enabled" value="1"{" checked" if c.get("enabled", True) else ""}> Active</label>'
                 f'<button>{"Save changes" if cur else "Add task"}</button></form>')
        body += watch.section(user, everything, SCHED_RUNNING, edit)
        return self.send_html(page("Scheduled tasks", body, user))

    # ---------- jobs ----------
    def jobs_page(self, user, path, query):
        if path == "/reach/jobs/stop" and self.command == "POST":
            jid = self.form().get("id")
            j = JOBS.get(jid)
            if j and j.user == user:
                j.stop_flag = True
            return self.redirect("/reach/jobs")
        mine = [j for j in JOBS.values() if j.user == user]
        if not mine:
            body = ("<p>No research jobs yet. In a chat, ask Reach to start a background research job "
                    "(for example: \"run an overnight research job on this for 8 hours\").</p>")
        else:
            body = ""
            for j in sorted(mine, key=lambda x: -x.started):
                stop = (f'<form method="post" action="/reach/jobs/stop"><input type="hidden" name="id" value="{j.id}">'
                        f'<button>Stop this job</button></form>') if j.status == "running" else ""
                body += f"<section><pre>{html.escape(j.summary())}</pre>{stop}</section>"
        return self.send_html(page("Research jobs", body, user))

    def rank(self, obj):
        """How near texts are to a question in meaning; scores is null when that search is off."""
        texts = obj.get("texts")
        if not isinstance(texts, list) or len(texts) > 50000:
            return self.send_json({"error": "texts must be a list of at most 50000"}, 400)
        try:
            scores = meaning.rank(str(obj.get("query") or ""), texts)
        except (OSError, RuntimeError, ValueError) as e:
            log("search by meaning:", type(e).__name__, e)
            scores = None
        return self.send_json({"scores": scores})

    def internal(self, sub):
        if self.client_address[0] != "127.0.0.1" or not hmac.compare_digest(self.headers.get("X-Reach-Internal", ""), INTERNAL_KEY):
            return self.send_json({"error": "forbidden"}, 403)
        obj = json.loads(self.body() or b"{}")
        if sub == "rank":
            return self.rank(obj)
        user, chat = obj.get("user") or "local", obj.get("chat") or "unsorted"
        label = chat_name(user, chat) or chat
        with JOBS_LOCK:
            if sub == "jobs/start":
                r = running_job()
                if r:
                    return self.send_json({"message": f"A job is already running ({r.summary()}). Stop it first or wait for it to end."})
                hours = max(0.25, min(12.0, float(obj.get("hours") or 8)))
                j = Job(user, chat, label, obj.get("instructions", ""), hours, obj.get("ctx") or {})
                JOBS[j.id] = j
                j.thread.start()
                return self.send_json({"message": f"Started research job {j.id} for up to {hours} hours. It saves its findings to this chat's "
                                                  "notebook and writes a report file when it ends. Follow it on the Research jobs page."})
            if sub == "jobs/status":
                mine = [j for j in JOBS.values() if j.user == user]
                return self.send_json({"message": "\n\n".join(j.summary() for j in mine) or "No research jobs yet."})
            if sub == "jobs/stop":
                r = [j for j in JOBS.values() if j.user == user and j.chat == chat and j.status == "running"]
                for j in r:
                    j.stop_flag = True
                return self.send_json({"message": "Stopping the job; it ends after the current step." if r else "No job is running for this chat."})
        return self.send_json({"error": "unknown"}, 404)

    # ---------- proxy to the model server ----------
    def proxy(self, user):
        url = urllib.parse.urlsplit(self.path)
        body = self.body() if self.command in ("POST", "PUT", "PATCH", "DELETE") else None
        tool, params, chat = None, None, self.headers.get("X-Conversation-Id")
        self._depth = self._asked = self._part = None
        self._opened_before = ()
        service = user == SERVICE_USER
        if service and not url.path.startswith("/v1/"):
            return self.send_json({"error": "forbidden"}, 403)
        client = "code" if self.headers.get("X-Reach-Client") == "code" else "chat"
        if self.command == "POST" and url.path == "/tools" and body:
            try:
                obj = json.loads(body)
                tool, params = obj.get("tool"), obj.get("params") or {}
                if replies.tool(self, user, chat, obj):
                    return
                left = client_gone(self.connection)
                repeated = repeat_check(user, chat, tool, params) if not service else None
                if repeated:
                    log("repeat check:", tool, "not run a third time for", user)
                    return self.send_json({"plain_text_response": repeated})
                if free_engine(tool, params):
                    obj["params"] = params
                    body = json.dumps(obj).encode("utf-8")
                part = None if obj.get("stream") else page_part(user, tool, params)
                if client == "chat" and not service:      # a finished quick search: before anything is asked, looked up or visited
                    said = depth.spent(user, chat, tool)
                    if said:
                        return self.send_json({"plain_text_response": said})
                held = None if part and part.known else leakguard.hold(user, chat, tool, params, gone=replies.gone(self, left, True))   # before the address is looked up
                if held:
                    return self.send_json({"plain_text_response": held})
                problem = tool_url_problem(tool, params, replies.stopped(self, left), part and part.known)
                if problem:
                    uncount(user, chat, tool, params)
                    if problem == netguard.REFUSAL:
                        log("refused", tool, "for", user, "(address on this PC or the home network)")
                    return self.send_json({"plain_text_response": problem})
                if client == "chat" and not service:
                    said, self._depth = depth.before(user, chat, tool, params, replies.gone(self, left))
                    if said:
                        self._depth = None
                        return self.send_json({"plain_text_response": said})
                    if self._depth and self._depth["depth"] == "deep" and self.deep_work(user, chat, tool, params):
                        return
                if tool in depth.LONG_RUNS:
                    self._opened_before = nbcore.glance(depth.PROGRESS, {}).get("opened") or ()
                if is_web_tool(tool):
                    remember(TAINT, (user, chat), True)
                if part:
                    self._part = part
                    body = json.dumps({**obj, "params": part.whole(params)}).encode("utf-8")
                if tool and needs_ctx(tool):
                    params["_ctx"] = tool_ctx(user, chat, client)
                    if tool.startswith("memory_") and TAINT.get((user, chat), True):
                        params["_ctx"]["untrusted"] = True
                    obj["params"] = params
                    body = json.dumps(obj).encode("utf-8")
            except ValueError:
                pass
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP and k.lower() != "authorization"}
        headers.update(model_auth())
        if self.headers.get("Origin"):
            headers["Origin"] = UPSTREAM_ORIGIN
        if self.command == "GET" and url.path in ("/", "/index.html"):
            headers["Accept-Encoding"] = "gzip"
        if body is not None:
            headers["Content-Length"] = str(len(body))
        use = None
        self._check_ctx = self._whole = None
        if self.command == "POST" and url.path in MODEL_PATHS and body and not service:
            # project instructions, memory and skills; and only the tools this chat needs
            body = self.add_context(body, user, chat, client)
            headers["Content-Length"] = str(len(body))
            if chat and re.fullmatch(r"[A-Za-z0-9-]{8,80}", chat):
                try:   # the turn for the repeat check, the user's words for the notebook, and the answer checks
                    msgs = json.loads(self._whole or body).get("messages") or []
                    summary = wants_summary(msgs)     # the page's own request, not a question of the user
                    if not summary:
                        turn_seen(user, chat, msgs)
                    if client == "chat":
                        if summary:     # how often the page still has to summarise a chat
                            n = oldresults.last_count(user, chat)
                            log("the chat page asks for a summary: chat", chat, "of", user + ";",
                                f"the last count {n} of {CTX_LIMIT} tokens" if n else "no count")
                        leakguard.note(user, chat, msgs)
                        self._asked = depth.question(user, chat, msgs, _text_of, question_id(self.headers))
                        if not summary:
                            save_user_message(user, chat, msgs)
                            self._check_ctx = (user, chat, msgs)
                except (ValueError, OSError) as e:
                    log("answer checks:", e)
        run = (self._asked or {}).get("run") if self._check_ctx else None
        if run and run.ended.is_set() and run.failed:
            deepwork.claim(run, "page")
        if run and not run.ended.is_set() and (self._check_ctx[2] or [{}])[-1].get("role") != "user":
            gone = client_gone(self.connection)     # the page asks the model to go on (a tool call failed): it gets the run's answer
            while not run.ended.wait(1):
                if gone():
                    depth.answered(self._asked)
                    self.close_connection = True
                    return
        done = deepwork.answer_for(self._asked, self._check_ctx[2]) if self._asked and self._check_ctx else None
        if done:        # a deep search has written the answer to this question
            try:
                return self.give_answer(done, re.search(rb'"stream"\s*:\s*true', body))
            finally:
                depth.answered(self._asked)
        self._ceiling = False
        if self.command == "POST" and url.path in MODEL_PATHS and body:
            try:   # hang fix: a non-streamed request with no limit of its own gets the ceiling; streamed ones are untouched
                b = json.loads(body)
                if add_ceiling(b):
                    body = json.dumps(b).encode("utf-8")
                    headers["Content-Length"] = str(len(body))
                    self._ceiling = True
            except (ValueError, TypeError):
                pass
        if self.command == "POST" and url.path in MODEL_PATHS:
            pc = re.sub(r"[^A-Za-z0-9 ._-]", "", self.headers.get("X-Reach-PC", ""))[:40]
            label = ("the research tool" if service else
                     f"the Reach App ({user}{' on ' + pc if pc else ''})" if client == "code" else f"a chat ({user})")
            use = ModelUse(label, None if service else self.session_token(), "research" if service else client).__enter__()
        try:
            if use and replies.sent(self, user, chat, self._whole or body, headers, use):
                return
            return self._proxy(user, url, body, headers, tool, params, chat, use)
        finally:
            if self._depth:   # the request ended without an answer from the tool
                depth.after(self._depth)
            depth.answered(self._asked)
            if use:
                use.__exit__()

    def deep_work(self, user, chat, tool, params):
        """Deep: the whole question is researched here (deepwork.py), in place of the call that asked for the web. The chat's own
        request to the model has ended, so the model is free for it. True when the call has been answered."""
        t = self._depth
        if not deepwork.settings(user)["on"]:
            return False
        run, new = deepwork.begin(t, user, chat, params, upstream_json, run_tool, log, CTX_LIMIT)
        if not run or run.ended.is_set() and not run.answer:        # nothing to work on, or it couldn't be done: the model searches by itself
            return False
        self._depth = None
        depth.give_back(t, tool)
        if not new:
            self.send_json({"plain_text_response": "Not run: the deep search for this question covers it. Its result stands in the answer to the other call."})
            return True
        remember(TAINT, (user, chat), True)
        left = client_gone(self.connection)
        run.qid = t.get("qid") or question_id(self.headers)
        run.label = chat_name(user, chat) or "a new chat"
        try:
            row = store.q("select data from convs where user=? and id=?", (user, chat), one=True)
            run.seen = bool(run.qid and row and any(isinstance(m, dict) and m.get("id") == run.qid for m in json.loads(row[0]).get("messages") or []))
        except ValueError:
            pass
        run.save()
        run.start(lambda: "asked" if not depth.current(user, chat, t) else "")       # a closed page doesn't end it: its answer goes into the chat
        # A space now and then in front of the answer: nothing on the way takes the connection for a dead one, and a closed page shows.
        self.send_response(200)
        for k, v in (("Content-Type", "application/json; charset=utf-8"), ("Cache-Control", "no-store"), ("Transfer-Encoding", "chunked")):
            self.send_header(k, v)
        try:
            self.end_headers()
            beat = time.time()
            while not run.ended.wait(1):
                if left():
                    raise OSError("the page went")
                if time.time() - beat > 20:
                    beat = time.time()
                    self.chunk(b" ")
            self.chunk(json.dumps({"plain_text_response": run.result()}).encode("utf-8"))
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            if run.failed:              # the page has it, and its model goes on by itself: nothing to write into the chat
                deepwork.claim(run, "page")
        except OSError:                 # the page went (closed, asleep, or no network): the run goes on, deliver_deep takes its answer
            run.attached = False
            log("deep search in", chat, ": its page went" + (" after its Stop" if run.stopped else ", the search goes on"))
            self.close_connection = True
        return True

    def chunk(self, data):
        self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
        self.wfile.flush()

    def give_answer(self, text, stream):
        """The answer of a deep search, in place of one from the model, with the checks and marks that any answer gets."""
        user, chat, msgs = self._check_ctx
        run = self._asked["run"]
        if deepwork.claim(run, "giving") == "chat":         # written into the chat meanwhile: the page drops its reply and shows that one
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("X-Reach-Deep-Written", "1"), ("Content-Length", "0")):
                self.send_header(k, v)
            self.end_headers()
            return
        known = citecheck.Sources(nbcore.nb_dir(user, chat), msgs, _text_of)
        mine = run.pages.mine        # also the pages that aren't in the chat's log, as their address held private text
        known.read.update(mine)
        known.web = known.web or bool(mine)
        if stream:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("Transfer-Encoding", "chunked"), ("X-Reach-Deep-Answer", run.id)):
                self.send_header(k, v)
            self.end_headers()
            marks = citecheck.Stream(known, log) if known.web else None
            for event in deepwork.events(text):
                data = marks.feed(event) if marks else event
                if data:
                    self.chunk(data)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        else:
            if known.web:
                text = known.text(text, {}) + known.footer()
            self.send_json({"object": "chat.completion", "created": int(time.time()), "model": "reach-research-code",
                            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})
        try:
            answer_marks(user, chat, msgs, text, [], mine.values())
        except Exception as e:  # noqa: BLE001
            log("answer check:", e)

    def page_index(self, raw):
        """The chat page's index with Reach's settings, styles and scripts added (live, or from the copy)."""
        data = raw.decode("utf-8", "replace")
        boot = MANAGED_BOOT % (json.dumps(managed_settings(), ensure_ascii=False).replace("</", "<\\/"),
                               json.dumps(reach_tool_keys()).replace("</", "<\\/"),
                               json.dumps(PAGE_OFF_KEYS))
        data = re.sub(r"<head([^>]*)>", lambda m: m.group(0) + boot, data, count=1)
        data = re.sub(r'<link[^>]+rel="(?:icon|apple-touch-icon)"[^>]*>', "", data)
        inject = (ICON_LINKS + '<link rel="stylesheet" href="/reach/static/reach.css">'
                  '<script src="/reach/static/reach-report.js"></script>'       # first: it notes the page's errors
                  '<script src="/reach/static/reach-leak.js"></script>'
                  '<script src="/reach/static/reach.js"></script>'
                  '<script src="/reach/static/reach-replies.js"></script>'
                  '<script src="/reach/static/reach-export.js"></script>'
                  '<script src="/reach/static/reach-code.js"></script>'
                  '<script src="/reach/static/reach-help.js"></script>')
        data = data.replace("</head>", inject + "</head>", 1)
        data = re.sub(r"<title>[^<]*</title>", "<title>Reach Research/Code</title>", data, count=1)
        return data.encode("utf-8")

    def session_token(self):
        m = re.search(COOKIE + r"=([A-Za-z0-9_-]+)", self.headers.get("Cookie", ""))
        return m.group(1) if m else None

    def tool_answer(self, user, chat, tool, params, status, raw, ctype, logging):
        """The whole answer of a tool, with Reach's own notes."""
        out = raw
        if self._depth:
            unread = tool in depth.PAGES and (status != 200 or citecheck.failed(raw.decode("utf-8", "replace")))
            note, self._depth = depth.after(self._depth, unread), None
            try:
                j = json.loads(raw) if note else None
                if j and isinstance(j.get("plain_text_response"), str):
                    out = json.dumps({**j, "plain_text_response": j["plain_text_response"] + "\n\n" + note}).encode()
            except (ValueError, AttributeError):
                pass
        try:
            if logging and status == 200:
                log_tool(user, chat, tool, params, raw.decode("utf-8", "replace"), self._opened_before)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        return self.send_bytes(status, out, ctype)

    def _proxy(self, user, url, body, headers, tool, params, chat, use):
        if self._part and self._part.known:         # a page that was read a moment ago: no new visit
            return self.tool_answer(user, chat, tool, params, 200, self._part.answer(), "application/json; charset=utf-8", True)
        conn = http.client.HTTPConnection(*UPSTREAM, timeout=6 * 3600)
        closer = None
        if self.command == "POST" and url.path in MODEL_PATHS and not re.search(rb'"stream"\s*:\s*true', body or b""):
            # hang fix: a non-streamed request whose client leaves is closed upstream, so the slot is freed
            closer = UpstreamCloser(conn, client_gone(self.connection),
                                    f"the client of a non-streamed request went away ({use.label if use else user})")
        elif self._reply:
            closer = UpstreamCloser(conn, lambda run=self._reply: bool(run.halt), f"a reply of {user} was stopped")
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            r = conn.getresponse()
        except (OSError, http.client.HTTPException):
            conn.close()
            if closer:
                closer.end()
                if closer.fired:
                    return
            if "reach-signout=1" in url.query:      # the page that signs out comes from there
                return self.redirect("/reach/logout")
            return self.send_html(page("Reach is starting", "<p>" + ("A map's lighting is being baked on this PC, so the model is away. It comes back by itself when that is done."
                                  if bakes.running() else "The model is still loading (or stopped). Wait a moment and refresh.") + '</p><p>It stays like this? <a href="/reach/report">Something went wrong</a></p>'), 502)
        ctype = r.getheader("Content-Type", "")
        is_index = self.command == "GET" and "text/html" in ctype and url.path in ("/", "/index.html")

        def upstream(read, *a):
            try:
                return read(*a)
            except (OSError, http.client.HTTPException) as e:
                raise UpstreamLost(f"{type(e).__name__} {e}") from None
        logging = tool and (tool in SEARCH_TOOLS or tool in OPEN_TOOLS or tool in depth.LONG_RUNS or tool.startswith("browser_browser_"))
        try:
            if is_index:
                raw = upstream(r.read)
                if (r.getheader("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return self.send_bytes(r.status, self.page_index(raw), ctype)
            if self._depth or self._part or tool in PACED and "event-stream" not in ctype:
                raw = upstream(r.read)
                if tool in PACED and "event-stream" not in ctype:
                    raw = visited(tool, params, self._part, raw)
                return self.tool_answer(user, chat, tool, params, r.status, raw, ctype, logging)
            ctx = getattr(self, "_check_ctx", None)
            if ctx and r.status == 200 and "json" in ctype and not (r.getheader("Content-Encoding") or ""):
                raw = upstream(r.read)
                oldresults.noted(ctx[0], ctx[1], ctx[2], oldresults.room_of([raw]))
                try:
                    j = json.loads(raw)
                    msg = j["choices"][0]["message"]
                    if not msg.get("tool_calls"):
                        extra = code_fallback(ctx[2], re.sub(r"(?s)<think>.*?</think>", "", msg.get("content") or ""))
                        known = citecheck.Sources(nbcore.nb_dir(ctx[0], ctx[1]), ctx[2], _text_of)
                        if known.web and msg.get("content"):
                            msg["content"] = known.text(msg["content"], {}) + known.footer()
                            raw = json.dumps(j).encode()
                        if extra:
                            msg["content"] = (msg.get("content") or "") + extra
                            raw = json.dumps(j).encode()
                            log("code block added under an answer in", ctx[1], "for", ctx[0])
                        answer = re.sub(r"(?s)<think>.*?</think>", "", msg.get("content") or "")
                        if answer.strip():
                            answer_marks(ctx[0], ctx[1], ctx[2], answer, [])
                except Exception as e:  # noqa: BLE001
                    log("answer check:", e)
                return self.send_bytes(r.status, raw, ctype)
            self.send_response(r.status)
            length = r.getheader("Content-Length")
            for k, v in r.getheaders():
                if k.lower() not in HOP and k.lower() != "content-length":
                    self.send_header(k, v)
            chunked = length is None and self.command != "HEAD" and r.status not in (204, 304)
            if length is not None:
                self.send_header("Content-Length", length)
            elif chunked:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            captured = []
            size = 0
            ceiling = getattr(self, "_ceiling", False)
            keep = False
            marks = None
            if ctx and r.status == 200 and "event-stream" in ctype and not r.getheader("Content-Encoding"):
                known = citecheck.Sources(nbcore.nb_dir(ctx[0], ctx[1]), ctx[2], _text_of)
                marks = citecheck.Stream(known, log) if known.web else None
            while True:
                chunk = upstream(r.read1, 65536)
                if not chunk:
                    if r.length:   # it had promised more
                        raise UpstreamLost("the answer ended early")
                    break
                if use and not use.active and (b"data:" in chunk or not chunk.lstrip().startswith(b":")):
                    use.active = True  # keep-alive pings (": ping") come while still queued; real data means it started
                if (logging or ceiling or keep or getattr(self, "_check_ctx", None)) and size < 4_000_000:
                    captured.append(chunk)
                    size += len(chunk)
                if getattr(self, "_check_ctx", None) and b"data: [DONE]" in chunk:
                    try:
                        before = b"".join(captured).split(b"data: [DONE]")[0].decode("utf-8", "replace")
                        answer, calls_now = answer_from_response(before)
                        extra = "" if calls_now else code_fallback(self._check_ctx[2], re.sub(r"(?s)<think>.*?</think>", "", answer))
                        if extra:
                            i = chunk.index(b"data: [DONE]")
                            piece = b"data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": extra}}]}).encode() + b"\n\n"
                            chunk = chunk[:i] + piece + chunk[i:]
                            captured.insert(len(captured) - 1, piece)
                            log("code block added under an answer in", self._check_ctx[1], "for", self._check_ctx[0])
                    except Exception as e:  # noqa: BLE001
                        log("code block:", e)
                if marks:
                    chunk = marks.feed(chunk)
                    if not chunk:
                        continue
                if chunked:
                    self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                else:
                    self.wfile.write(chunk)
                self.wfile.flush()
            rest = marks.close() if marks else b""
            if chunked:
                if rest:
                    self.wfile.write(b"%x\r\n" % len(rest) + rest + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            if closer:
                closer.end()
            if ceiling and r.status < 400:
                try:
                    log_ceiling_hit(use.label if use else "a request", json.loads(b"".join(captured)))
                except ValueError:
                    pass
            ctx = getattr(self, "_check_ctx", None)
            if ctx and r.status < 400:
                oldresults.noted(ctx[0], ctx[1], ctx[2], oldresults.room_of(b"".join(captured[-8:]).split(b"\n")))
                try:   # F4/F5 marks, after the answer has gone out unchanged
                    answer, calls_now = answer_from_response(b"".join(captured).decode("utf-8", "replace"))
                    if answer.strip() and not calls_now:
                        answer_marks(ctx[0], ctx[1], ctx[2], re.sub(r"(?s)<think>.*?</think>", "", answer), calls_now)
                except Exception as e:  # noqa: BLE001
                    log("answer check:", e)
            if logging and r.status < 400:
                raw = b"".join(captured).decode("utf-8", "replace")
                if raw.startswith("data:") or "\ndata:" in raw:  # streamed tool output
                    pieces = []
                    for line in raw.splitlines():
                        if line.startswith("data:"):
                            try:
                                d = json.loads(line[5:].strip())
                                if d.get("chunk"):
                                    pieces.append(d["chunk"] if isinstance(d["chunk"], str) else json.dumps(d["chunk"]))
                            except ValueError:
                                pass
                    raw = "".join(pieces)
                try:
                    log_tool(user, chat, tool, params, raw)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
        except UpstreamLost as e:
            self.close_connection = True   # an answer that was begun ends here, so the chat shows an error and doesn't wait
            if closer and closer.fired:
                return None
            log("the model server broke off during", url.path, "-", e)
            if not self._sent:
                said = "The model server stopped while it was answering. Try again in a moment."
                return self.send_json({"error": said if url.path == "/tools" else {"code": 502, "message": said, "type": "server_error"}}, 502)
        finally:
            if closer:
                closer.end()
            conn.close()


def linkify(text):
    return re.sub(r"(https?://[^\s<>&]+(?:&amp;[^\s<>&]+)*)", r'<a href="\1" target="_blank" rel="noreferrer">\1</a>', text)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


NAME_RULE = "Use 2-32 letters, numbers, dots, dashes or underscores for the user name, with a letter or number first and last."


def valid_name(name):
    """A new account's name. It also names folders, so it must stay itself there. Older accounts aren't checked."""
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,30}[A-Za-z0-9]", name)
                and not re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?|local|unsorted", name, re.I))


replies.setup(sys.modules[__name__])
oldresults.setup(sys.modules[__name__])


def main():
    srv = Server(LISTEN, Handler)
    store.q("delete from sessions where expires<?", (time.time(),))
    threading.Thread(target=clean_loop, daemon=True, name="clean").start()
    threading.Thread(target=replies.loop, daemon=True, name="replies").start()
    with open(os.path.join(DATA, "gateway.pid"), "w", encoding="utf-8") as f:      # read by reach-server.ps1 stop
        f.write(str(os.getpid()))
    log(f"Reach gateway on http://{LISTEN[0]}:{LISTEN[1]} -> model server {UPSTREAM[0]}:{UPSTREAM[1]}")
    if os.environ.get("REACH_NO_SCHEDULER") != "1":   # test copies never run scheduled tasks
        threading.Thread(target=scheduler_loop, daemon=True, name="scheduler").start()
        watch.after_start()       # a first look that the restart cut off runs soon
    with open(os.path.join(DATA, "gateway.port"), "w", encoding="utf-8") as f:   # for the tool servers
        f.write(str(LISTEN[1]))

    def all_texts():
        for (name,) in store.q("select name from users"):
            try:
                yield from [it["text"] for it in reachdata.mem_load(name)["items"] if not it.get("pending")]
            except (OSError, ValueError) as e:      # a damaged file: the rest of this account, and the others, go on
                log("search by meaning: memory of", name, "left out:", type(e).__name__)
            yield from (r[3] for r in nbcore.book_texts(name))
            yield from (r[5] for r in reachdata.chat_texts(name))
    def idle():
        """Nothing uses the model or waits for it: no request, research job, scheduled task, left reply or deep search."""
        return not BUSY and running_job() is None and not SCHED_RUNNING and not deepwork.active()
    threading.Thread(target=meaning.loop, args=(idle, all_texts, log),
                     daemon=True, name="meaning").start()
    threading.Thread(target=slot_watchdog, daemon=True, name="slot-watchdog").start()   # hang fix: logging only
    threading.Thread(target=page_self_test_loop, daemon=True, name="page-self-test").start()
    threading.Thread(target=deliver_deep_loop, daemon=True, name="deep-answers").start()
    threading.Thread(target=reach_backup.loop, args=(idle, log), daemon=True, name="backup").start()
    if os.environ.get("REACH_NO_SCHEDULER") != "1":   # test copies never update themselves
        threading.Thread(target=updater.loop, args=(lambda quiet: time.time() - ACTIVITY[0] >= quiet and idle() and not WORKING and not bakes.running(), log),
                         daemon=True, name="updater").start()
    srv.serve_forever()


def upstream_text(path):
    """A page file from the model server, as text (for the page self-test)."""
    conn = http.client.HTTPConnection(*UPSTREAM, timeout=60)
    try:
        conn.request("GET", path, headers={"Accept-Encoding": "gzip", **model_auth()})
        r = conn.getresponse()
        raw = r.read()
        if r.status != 200:
            raise OSError(f"{path}: {r.status}")
        if (r.getheader("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", "replace")
    finally:
        conn.close()


def page_self_test_loop():
    """Once the model server is up, check that the chat page still has everything Reach's add-ons
    rely on; again every 6 hours (a llama.cpp update replaces the page)."""
    while True:
        if pagecheck.page_self_test(upstream_text, log)["ok"] is None:
            time.sleep(30)        # the model server isn't up yet
            continue
        time.sleep(6 * 3600)


def create_admin_from_stdin():
    """Used by the installer: the first account's name and password arrive as one JSON line on stdin (never on the
    command line, so they don't show in the process list). Refuses if any account exists."""
    line = sys.stdin.readline()
    f = json.loads(line[max(line.find("{"), 0):])      # on a Windows set to UTF-8 the installer's line begins with a byte-order mark
    name, pw = str(f.get("name", "")).strip(), str(f.get("pw", ""))
    if user_count() > 0:
        print("an account already exists"); sys.exit(2)
    if not valid_name(name) or len(pw) < 8:
        print("the user name or password isn't valid"); sys.exit(3)
    store.q("insert into users values(?,?,?,?)", (name, hash_pw(pw), 1, nbcore.now()))
    print("account created")


def fit_html():
    """The account page's 'This PC' section: how the launcher split the model at the last start (fit.json)."""
    try:
        with open(os.path.join(paths.DATA, "fit.json"), encoding="utf-8-sig") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return ""
    e = lambda k: html.escape(str(d.get(k)))
    gb = lambda k: f"{(d.get(k) or 0) / 1024:.1f} GB"
    card = f"{e('gpu')}, {gb('vram_free')} of {gb('vram_total')} free when Reach started" if d.get("gpu") else "none found (the processor runs the model)"
    if not d.get("gpu_layers"):
        split = "everything in system memory"
    else:
        split = (("all layers" if d["gpu_layers"] >= 999 else f"{e('gpu_layers')} layers") + " on the card, "
                 + ("nothing" if not d.get("n_cpu_moe") else "every expert part" if d["n_cpu_moe"] >= 999 else f"the expert part of {e('n_cpu_moe')} layers")
                 + " in system memory")
    margin = f"{gb('margin')} asked for" + (f", {gb('vram_free_after')} left after loading" if d.get("vram_free_after") is not None else "")
    rows = [("Graphics card", card), ("System memory", f"{gb('ram_free')} of {gb('ram_total')} free when Reach started"), ("Model split", split),
            ("Graphics memory kept free", margin), ("Context", f"{e('context')} tokens"), ("Why", e("why")), ("State", f"{e('state')} ({e('at')})")]
    if d.get("warning"):
        rows.append(("Note", e("warning")))
    return "<h2>This PC</h2><p>Worked out again at every start.</p><table>" + "".join(f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in rows) + "</table>"


if __name__ == "__main__":
    if sys.argv[1:] == ["--create-admin"]:
        create_admin_from_stdin()
    else:
        main()
