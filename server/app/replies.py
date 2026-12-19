"""An ordinary reply outlives the page it was asked in (cases: quality/CASES-1.10.0-replies.md).

The chat page runs a reply: it asks the model, runs the tools the model wants, and asks again. This module stands between:
the gateway reads the model's answer to its end also when nobody reads it any more, keeps it for a page that comes back,
and goes on with the reply by itself once the page has gone (closed, loaded again, asleep) or shows another chat: the chat page
ends its own work on a reply when another chat is opened. The finished answer is then written into the stored chat.

One run is one reply to one question. It has one way out, decided once under _lock: "page" (the page has read it to its
end), "chat" (written by the server) or "none"; "later" while the finished answer couldn't be written yet. Only requests with a page id (reach-replies.js) make a run.

Used by the gateway: setup(), proxy(), sent(), tool(), gone(), stopped(), busy(), api(), loop().
"""
import http.client
import json
import os
import re
import threading
import time
import urllib.parse
import uuid

import afterpage
import chatcontext
import citecheck
import depth
import leakguard
import nbcore
import oldresults
import paths

FILE = os.path.join(paths.DATA, "replies.json")     # replies that go on without their page: they outlive a restart
GONE = 90           # seconds without a sign of life until a page counts as gone
MOST = 1800         # seconds that a reply may go on after its page went
WATCH = 15          # a page that looked at the chat within this time can be asked something
STALL = 20          # seconds that one write to a page may take
TRIES, AGAIN = 6, 15            # when the model server is away
RETRY = 300         # seconds between two tries to write an answer that couldn't be written
EARLY = 3000        # ms: the chat page makes the answer's message just before its request
KEEP = 200          # ended runs that are remembered, so that a page that wakes up learns how its reply ended
ID = re.compile(r"[A-Za-z0-9-]{8,80}")
G = None            # the gateway module
RUNS = {}           # (user, chat) -> Run
LEFT = {}           # page id -> when it went
SEEN = {}           # user -> when a page of the account was last on the screen
_lock = threading.RLock()
_file = threading.Lock()

NOTES = {
    "user": "This reply was stopped before its end.",
    "time": "This reply ended half an hour after its chat was left. Write “go on” to continue.",
    "lost": "The model server couldn't go on, so this reply ended early. Write “go on” to continue.",
    "restart": "This reply was interrupted when Reach restarted. Write “go on” to continue.",
    "steps": "This reply ended without a final answer. Write “go on” to continue.",
    "app": "One step is waiting: {} needs the Reach App, and the chat wasn't open any more. Keep it open and write “go on”.",
    "ask": "One step is waiting: {} needs your OK, and the chat wasn't open any more. Keep it open and write “go on”.",
}
WAITS = ("Not run: this needs the chat open on the user's screen, and it isn't. Call no more tools. Write for the user now what you did and found so far, "
         "and what this step would have done. Don't claim that it was done.")
NO_ROOM = "Not run: there is no room left in this chat for another result."
NO_MORE = "Not run: no more tools in this reply. Write the answer now."


class Stopped(OSError):
    """The run was stopped while its answer was on the way to the page."""


class Elsewhere(Exception):
    """A deep search has this question: it brings its own answer."""


# ---------- one step of the model, and a tool call of the page ----------

class Turn:
    """What the model said in one request, read from its stream."""

    def __init__(self):
        self.content, self.reasoning, self.calls, self.finish, self.error, self.room, self.whole = "", "", [], None, None, 0, False
        self._rest, self._text, self._think = b"", [], []

    def feed(self, data):
        self._rest += data
        *lines, self._rest = self._rest.split(b"\n")
        for line in lines:
            self._line(line)

    def _line(self, line):
        if not line.startswith(b"data:"):
            return
        line = line[5:].strip()
        if line == b"[DONE]":
            self.whole = True
            return
        try:
            j = json.loads(line)
        except ValueError:
            return
        if not isinstance(j, dict):
            return
        self.error = j.get("error") or self.error
        for k, parts in (("timings", ("cache_n", "prompt_n", "predicted_n")), ("usage", ("prompt_tokens", "completion_tokens"))):
            if isinstance(j.get(k), dict):
                self.room = max(self.room, sum(int(j[k].get(x) or 0) for x in parts))
        c = (j.get("choices") or [None])[0]
        if not isinstance(c, dict):
            return
        d = c.get("delta") or {}
        if isinstance(d.get("content"), str):
            self._text.append(d["content"])
        if isinstance(d.get("reasoning_content"), str):
            self._think.append(d["reasoning_content"])
        for t in d.get("tool_calls") or []:
            i = t["index"] if isinstance(t.get("index"), int) else len(self.calls)
            while len(self.calls) <= i < 200:
                self.calls.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            mine, f = self.calls[i], t.get("function") or {}
            mine["id"] = t.get("id") or mine["id"]
            mine["function"]["name"] += f.get("name") or ""
            mine["function"]["arguments"] += f.get("arguments") or ""
        self.finish = c.get("finish_reason") or self.finish

    def far(self):
        return self.content or "".join(self._text)

    def thought(self):
        return self.reasoning or "".join(self._think)

    def end(self):
        self.content, self.reasoning = "".join(self._text), "".join(self._think)
        if self.error or self.finish == "length" or not self.whole:      # the page runs no calls of an answer that was cut off either
            self.calls = []
        return self

    def message(self):
        return {"role": "assistant", "content": self.content, **({"reasoning_content": self.reasoning} if self.reasoning else {}),
                **({"tool_calls": self.calls} if self.calls else {})}


class Call:
    """A tool call that the page makes. Its result is kept: for the page when the connection broke, and for the server."""

    def __init__(self, tool, params):
        self.tool, self.params, self.index = tool, _same(params), None
        self.status, self.ctype, self.raw, self.done = 0, "", b"", threading.Event()

    def text(self):
        raw = self.raw.decode("utf-8", "replace")
        if not raw.strip():         # nothing, or only the spaces that keep a waiting call open
            return "Error: the tool gave no answer."
        if "event-stream" in self.ctype:
            out, error = [], ""
            for line in raw.splitlines():
                try:
                    d = json.loads(line[5:]) if line.startswith("data:") else None
                except ValueError:
                    continue
                if isinstance(d, dict):
                    if d.get("chunk"):
                        out.append(d["chunk"] if isinstance(d["chunk"], str) else json.dumps(d["chunk"], ensure_ascii=False))
                    error = d.get("error") or error
            return "".join(out) + (f"\nError: {error}" if error else "")
        try:
            j = json.loads(raw)
        except ValueError:
            return raw if self.status == 200 else "Error: the tool gave no answer."
        if not isinstance(j, dict):
            return raw
        e = j.get("error")
        if e:
            return "Error: " + str(e.get("message") if isinstance(e, dict) else e)
        return j["plain_text_response"] if isinstance(j.get("plain_text_response"), str) else raw


def _same(params):
    return json.dumps(params or {}, sort_keys=True, ensure_ascii=False)


def _args(call):
    try:
        a = json.loads(call["function"]["arguments"] or "{}")
        return a if isinstance(a, dict) else {}
    except ValueError:
        return {}


# ---------- a run ----------

class Run:
    def __init__(self, user, chat, page, qid, question):
        self.user, self.chat, self.page, self.qid, self.question = user, chat, page, qid, question
        self.id = uuid.uuid4().hex
        self.seen = False                   # the question was in the stored chat: when it isn't any more, the user removed it
        self.body, self.asks = None, ()     # the last request as the model got it; the tools that the page would ask about
        self.parts, self.prefix = [], ""    # the texts of the steps before this one; what a "Continue" goes on from
        self.turn, self.calls = None, {}
        self.state, self.way, self.halt = "page", None, ""      # who drives: "page", "server", then "over"; halt: user, page, asked, deleted, time, lost
        self.relay = None                   # the newest request of the page to the model
        self.asking, self.attached = False, 0       # that request is under way; connections that carry something to the page
        self.life, self.left_at, self.watched_at = time.time(), None, 0
        self.step, self.lm = time.time(), 0         # when its last request came; the stored chat's time with the answer in it
        self.buffer, self.gen, self.whole, self.cond = bytearray(), 0, False, threading.Condition(_lock)
        self.since, self.before = 0, []     # the page's clock at its first request (ms); the answers that stood below the question then
        self.first = None                   # what the model thought in the first step: the page's message holds the beginning of it
        self.use = None                     # its place in the queue for the model
        self.now, self.unsent, self.text, self.reasoning = "", 0, None, ""

    @property
    def key(self):
        return self.user, self.chat

    def watched(self):
        return time.time() - self.watched_at < WATCH

    def expected(self, card=False):
        """Somebody looks at the chat, or the page went a moment ago and may only be loading again. card: a question about
        private text is shown on every page of the account, whatever chat is open there."""
        return self.watched() or max(self.left_at or 0, SEEN.get(self.user, 0) if card else 0) > time.time() - WATCH

    def nobody(self, card=False):
        """Nobody can answer a question of this run."""
        return bool(self.halt) or self.left_at is not None and not self.expected(card)

    def look(self):
        """Is the question in the stored chat by now?"""
        if not self.seen and self.qid:
            self.seen = bool(G.store.q("select 1 from convs where user=? and id=? and instr(data, ?)", (self.user, self.chat, json.dumps(self.qid)), one=True))

    def over(self, way):
        with _lock:
            self.state, self.way, self.now = "over", way, ""
            self.body, self.calls, self.buffer = None, {}, bytearray()
            self.cond.notify_all()

    def thinking(self):
        """What is stored with the answer. The first step's comes first: a device that has its beginning sees a longer version of its own."""
        first = self.first if self.first is not None else self.turn.thought() if self.turn else ""
        return "\n\n".join(x for x in dict.fromkeys((first, self.reasoning)) if x)

    def far(self):
        """The end of what is written so far, for a page that looks."""
        t = self.turn
        return ((t.far() if t else "").strip() or (self.parts[-1] if self.parts else ""))[-400:]


def _remember(run):
    """With _lock held."""
    RUNS.pop(run.key, None)
    RUNS[run.key] = run
    for k in [k for k, r in RUNS.items() if r.state == "over"][:max(0, len(RUNS) - KEEP)]:
        RUNS.pop(k, None)


# ---------- the page's requests ----------

def setup(gateway):
    global G
    G = gateway


def _page(h):
    p = h.headers.get("X-Reach-Page") or ""
    return p if ID.fullmatch(p) else None


def proxy(h, user):
    """Around Handler.proxy: the page's stream addresses, and what is left to do when a request of a run has ended."""
    h._reply = h._call = h._relay = None
    url = urllib.parse.urlsplit(h.path)
    if url.path == "/v1/stream" and h.command in ("GET", "DELETE"):
        q = urllib.parse.parse_qs(url.query)
        run = RUNS.get((user, (q.get("conv_id") or [""])[0]))
        if run and h.command == "DELETE":       # the chat page sends it for its Stop, never when it closes
            halt(run, "page" if _page(h) in (None, run.page) else "user")
            return h.send_json({"success": True})
        if run:
            at = (q.get("from") or ["0"])[0]
            return _again(h, run, int(at) if re.fullmatch(r"\d{1,12}", at) else 0)
    out = h.wfile
    try:
        return h.proxy(user)
    except Stopped:
        return None
    finally:
        r = h._relay
        if r:
            h.wfile = out
            if h._reply:
                _asked(h, h._reply, r)
            else:
                r.finish(True)
                h._call.status, h._call.ctype = r.status, r.ctype
                h._call.done.set()
            if not r.open:
                h.close_connection = True
            try:
                h.connection.settimeout(r.timeout)
            except OSError:
                pass
        h._reply = h._call = h._relay = None      # nothing of this request stays on a kept-alive connection


class Relay:
    """In place of the handler's wfile: what goes to the page is kept too, and a page that went doesn't end the reading."""

    def __init__(self, h, run, take, stops=False):
        self.out, self.run, self.take, self.stops = h.wfile, run, take, stops
        self.open, self.ended, self.headed = True, False, False
        self.status, self.ctype, self.chunked, self.raw = 0, "", False, bytearray()
        self.timeout = h.connection.gettimeout()
        h.connection.settimeout(STALL)
        h.wfile = h._relay = self
        run.attached += 1

    def write(self, data):
        if self.stops and self.run.halt:
            raise Stopped(self.run.halt)
        self.keep(bytes(data))
        self.send(data)
        return len(data)

    def send(self, data):
        try:
            if self.open:
                self.out.write(data)
                self.run.life = time.time()
        except OSError:
            self.finish()

    def flush(self):
        try:
            if self.open:
                self.out.flush()
        except OSError:
            self.finish()

    def finish(self, still_open=False):
        """This connection carries nothing more to the page."""
        with _lock:
            if self.open:
                self.run.attached -= 1
            self.open = self.open and still_open

    def keep(self, data):
        if not self.headed:
            self.raw += data
            head, end, data = bytes(self.raw).partition(b"\r\n\r\n")
            if not end:
                return
            self.raw, self.headed = bytearray(), True
            lines = head.decode("latin-1").split("\r\n")
            m = re.match(r"HTTP/\S+ (\d+)", lines[0])
            fields = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
            self.status, self.ctype, self.chunked = int(m.group(1)) if m else 0, fields.get("content-type", ""), "chunked" in fields.get("transfer-encoding", "").lower()
        if not self.chunked:
            if data:
                self.take(self, data)
            return
        self.raw += data
        while b"\r\n" in self.raw:
            at = self.raw.index(b"\r\n") + 2
            n = int(self.raw[:at - 2].split(b";")[0] or b"0", 16)
            if len(self.raw) < at + n + 2:
                return
            part = bytes(self.raw[at:at + n])
            del self.raw[:at + n + 2]
            self.ended = self.ended or not n
            self.take(self, part)

    def __getattr__(self, name):
        return getattr(self.out, name)


def _bad(h):
    """This page's reply goes on (or ended) without it: reach-replies.js lets the request wait and shows how it went on."""
    data = json.dumps({"error": {"code": 409, "message": "This reply goes on without its page.", "type": "invalid_request_error"}}).encode()
    h.send_bytes(409, data, "application/json", {"X-Reach-Elsewhere": "1"})
    return True


def sent(h, user, chat, body, headers, use):
    """Just before a request of the chat page goes to the model. True when it has been answered here."""
    page = _page(h)
    if not (page and chat and ID.fullmatch(chat) and body and h.command == "POST" and h.headers.get("X-Reach-Client") != "code"
            and urllib.parse.urlsplit(h.path).path in ("/v1/chat/completions", "/chat/completions")):
        return False
    try:
        obj = json.loads(body)
        msgs = [m for m in obj["messages"] if isinstance(m, dict)]
        role = msgs[-1].get("role")
    except (ValueError, KeyError, IndexError, TypeError):
        return False
    if not obj.get("stream") or G.wants_summary(msgs):
        return False
    qid = h.headers.get("X-Reach-Question") or ""
    qid = qid if ID.fullmatch(qid) else None
    asked = max((i for i, m in enumerate(msgs) if m.get("role") == "user"), default=-1)
    asks = h.headers.get("X-Reach-Asks") or ""
    with _lock:
        run = RUNS.get((user, chat))
        mine = run is not None and run.page == page
        # the next step of a reply; after a summary its request ends with the user's message again
        step = role == "tool" or mine and run.state == "page" and not run.asking and bool(run.turn and run.turn.calls) and bool(qid) and run.qid == qid
        if step and mine and (run.state == "server" or run.state == "over" and run.way in ("chat", "none", "later")):
            return _bad(h)
        if step and mine and run.state == "page":
            if run.turn:
                run.parts.append(run.turn.content)
                run.first = run.turn.reasoning if run.first is None else run.first
            run.calls, run.qid = {}, run.qid or qid
        else:
            if run and run.state != "over" and (mine or run.state == "server"):      # a new question: nothing of the old reply is written
                _halt(run, "asked")
            q = msgs[asked] if asked >= 0 else {}
            run = Run(user, chat, page, qid, depth._CODING.sub("", G._text_of(q.get("content")) or ""))
            run.parts = [m["content"] for m in msgs[asked + 1:] if m.get("role") == "assistant" and isinstance(m.get("content"), str)]
            if role == "assistant" and run.parts:
                run.prefix = run.parts.pop()
            at = h.headers.get("X-Reach-Time") or ""
            run.since = (int(at) if re.fullmatch(r"\d{12,14}", at) else int(time.time() * 1000)) - EARLY
            _remember(run)
        run.body, run.asks = obj, ("*",) if asks == "*" else tuple(x for x in asks.split(",") if x)
        run.turn, run.asking, run.whole = Turn(), True, False
        run.buffer, run.gen, run.now, run.life = bytearray(), run.gen + 1, "writing", time.time()
        run.step = run.life
        for k in [k for k in headers if k.lower() == "x-conversation-id"]:      # with it the model server would go on with a reply that was stopped
            del headers[k]
        h._reply, run.relay, run.use = run, Relay(h, run, _take, True), use
        if page in LEFT:
            _leave(run)
    run.look()
    if run.gen == 1 and run.seen:       # Regenerate: what is there already isn't this run's
        run.before = [m["id"] for m in _answers(_stored(user, chat), run.qid) if str(m.get("content") or m.get("reasoningContent") or "").strip()]
    if run.halt:        # stopped on another device while a tool ran
        raise Stopped(run.halt)
    return False


def _take(relay, data):
    """Bytes of the model's answer, as the page gets them."""
    run = relay.run
    with _lock:
        if run.relay is not relay or relay.status != 200 or not run.asking:
            return
        run.buffer += data
        run.turn.feed(data)
        if relay.ended and run.turn.whole:
            run.whole, run.asking, run.now = True, False, "between two steps"
            run.turn.end()
        run.cond.notify_all()


def _asked(h, run, relay):
    """The page's request to the model has ended, in whatever way."""
    if run.halt in ("user", "asked", "time") and run.asking and run.relay is relay and relay.status in (0, 200):
        # stopped from elsewhere (not after an error answer of the model server: these events would end up inside its body): for the page the answer ends here in good order, with what there is
        if not relay.headed:
            head = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
            relay.keep(head)
            relay.send(head)
        last = b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"%s"}]}\n\ndata: [DONE]\n\n' % (b"length" if run.turn.calls else b"stop")
        last = (b"\n\n" if run.turn._rest else b"") + last      # after an event that was cut in the middle
        last = b"%x\r\n" % len(last) + last + b"\r\n0\r\n\r\n"
        relay.raw.clear()
        relay.keep(last)
        relay.send(last)
        h.close_connection = True
    with _lock:
        there = relay.open
        relay.finish(True)
        if run.relay is not relay or run.state == "over":
            return
        if run.asking:          # the model server broke off, or refused
            refused = relay.status not in (0, 200)
            error = refused or bool(run.turn.error)
            run.asking, run.turn = False, run.turn.end() if run.halt else None
            run.cond.notify_all()
            if run.state == "page" and error and there:     # the page shows what was wrong, as always
                return run.over("page")
            if refused and 400 <= relay.status < 500:
                run.halt = run.halt or "lost"
        if run.state == "page" and run.halt in ("page", "asked", "deleted"):
            run.over("none")


def _again(h, run, at):
    """GET /v1/stream: the page goes on reading where its connection broke."""
    with _lock:
        gen, mine = run.gen, run.page == _page(h)
        if mine and (run.state == "server" or run.state == "over" and run.way in ("chat", "later")):
            return _bad(h)
        if not mine or run.state == "over" or at > len(run.buffer) or not (run.whole or run.asking and not run.halt):
            if mine and run.state == "page" and not run.whole and not run.asking:
                run.over("page")        # the model server broke off, and the page says so
            return h.send_json({"error": {"code": 404, "message": "There is no such reply any more.", "type": "not_found_error"}}, 404)
        run.attached += 1
        run.life = time.time()
    left, before = G.client_gone(h.connection), h.connection.gettimeout()
    try:
        h.connection.settimeout(STALL)
        h.send_response(200)
        for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("Transfer-Encoding", "chunked")):
            h.send_header(k, v)
        h.end_headers()
        while True:
            with _lock:
                if run.gen == gen and len(run.buffer) <= at and run.asking:
                    run.cond.wait(1)
                piece, more = bytes(run.buffer[at:]) if run.gen == gen else b"", run.gen == gen and run.asking
            if piece:
                h.chunk(piece)
                at += len(piece)
                run.life = time.time()
            elif not more:
                break
            elif left():
                raise OSError("the page went")
        h.wfile.write(b"0\r\n\r\n")
        h.wfile.flush()
    except OSError:
        h.close_connection = True
    finally:
        with _lock:
            run.attached -= 1
        try:
            h.connection.settimeout(before)
        except OSError:
            pass
    return None


def tool(h, user, chat, obj):
    """A tool call of the page, before anything is done with it. True when it has been answered here."""
    page, cid = _page(h), h.headers.get("X-Reach-Call") or ""
    with _lock:
        run = RUNS.get((user, chat))
        if not page or not run or run.page != page:
            return False
        if run.state == "server" or run.state == "over" and run.way in ("chat", "later"):
            return _bad(h)
        if run.state != "page" or not run.turn or not ID.fullmatch(cid):
            return False
        c = run.calls.get(cid)
        if not c:
            c = h._call = run.calls[cid] = Call(obj.get("tool"), obj.get("params"))
            taken = {x.index for x in run.calls.values()}
            fits = [i for i, t in enumerate(run.turn.calls) if i not in taken and t["function"]["name"] == c.tool]
            c.index = next((i for i in fits if _same(_args(run.turn.calls[i])) == c.params), fits[0] if fits else None)
            run.now, run.life = c.tool, time.time()

            def take(relay, data):
                c.raw += data
            Relay(h, run, take)
            return False
    left = G.client_gone(h.connection)      # the same call once more, after its connection broke: it isn't made twice
    while not c.done.wait(1):
        if left():
            h.close_connection = True
            return True
    h.send_bytes(c.status or 502, c.raw or b'{"error":"the tool gave no answer"}', c.ctype or "application/json")
    return True


def gone(h, left, card=False):
    """For what asks the user something during a tool call: nobody is there to answer."""
    return (lambda run=h._relay.run: run.nobody(card)) if h._call else left


def stopped(h, left):
    """For what only waits its turn: a page that went is no reason to give up the call."""
    return (lambda run=h._relay.run: bool(run.halt)) if h._call else left


def _label(user):
    return f"a reply ({user})"


def busy(user, s):
    """What the page shows while it waits for the model: the account's own reply with its chat, so that it can be stopped there."""
    using = str(s.get("using") or "")
    if using == _label(user):
        mine = [r for r in list(RUNS.values()) if r.user == user and r.state == "server" and r.use and r.use.key in G.BUSY]
        s["using"] = "your own reply"
        if mine:
            r = min(mine, key=lambda r: (not r.use.active, r.use.since))        # the order of the gateway's busy_status
            s["using"], s["reply_chat"] = f"your own reply in “{G.chat_name(user, r.chat) or 'a new chat'}”", r.chat
    elif using.startswith("a reply ("):
        s["using"] = "somebody's reply"
    return s


# ---------- leaving and stopping ----------

def _leave(run):
    """The page has gone: the server takes over. With _lock held."""
    if run.state != "page":
        return
    if run.halt in ("page", "asked"):
        if not run.asking:
            run.over("none")
        return
    run.left_at, run.state = time.time(), "server"
    if run.use:         # it isn't this page's request any more: a new question of the page waits behind it, and says so
        run.use.token, run.use.label = None, _label(run.user)
    G.SCHED_RUNNING[("reply", run.id)] = True      # updates and the backup wait
    threading.Thread(target=_work, args=(run,), daemon=True, name="reply").start()


def _halt(run, why):
    """With _lock held."""
    if run.state == "over" or run.halt and why == "user":
        return
    run.halt = why
    if run.state == "page" and why in ("page", "asked") and not run.asking:
        run.over("none")
    run.cond.notify_all()


def halt(run, why):
    with _lock:
        # Stop in a page whose reply goes on here: what there is goes into the chat
        _halt(run, "user" if why == "page" and run.state == "server" else why)


def _deleted(run):
    q = G.store.q
    return bool(not q("select 1 from users where name=?", (run.user,), one=True) or q("select 1 from deleted where user=? and id=?", run.key, one=True))


def _check():
    now = time.time()
    for run in list(RUNS.values()):
        if run.state == "page" and run.attached <= 0 and now - run.life > GONE:
            with _lock:
                if run.attached <= 0:
                    _leave(run)
        elif run.state == "server":
            if not run.halt and now - run.left_at > MOST:
                halt(run, "time")
            if run.halt not in ("deleted", "asked") and _deleted(run):
                halt(run, "deleted")
            run.look()
    with _lock:
        for p in [p for p, at in LEFT.items() if now - at > 600]:
            LEFT.pop(p, None)


def loop():
    """Started once by the gateway."""
    _restart()
    last = time.time()
    while True:
        time.sleep(2)
        try:
            _check()
            if time.time() - last > RETRY:
                last = time.time()
                _restart(True)
        except Exception as e:  # noqa: BLE001      this must go on
            G.log("replies:", type(e).__name__, e)


# ---------- going on without the page ----------

def _work(run):
    try:
        _save(run)
        way, note = "none", None
        try:
            note = _go_on(run)
        except Elsewhere:
            way = "deep"
        except Exception as e:  # noqa: BLE001      what there is must not get lost
            G.log("a reply without its page:", type(e).__name__, e)
            note = NOTES["lost"]
        with _lock:
            if run.first is None and run.turn:      # stopped in the first step
                run.first = run.turn.thought()
            if way == "none" and run.halt not in ("asked", "deleted"):
                run.way = way = "chat"          # from here on a new question or a Stop comes too late
                run.text = _compose(run, note)
        if way != "chat":
            run.over(way)
            return _forget(run)
        _save(run)
        for wait in (0, 2, 10, 30):
            time.sleep(wait)
            try:
                _told(run, _write(run))
                return _forget(run)
            except Exception as e:  # noqa: BLE001
                G.log("a reply isn't written yet:", type(e).__name__, e)
        run.over("later")           # it stays in replies.json: loop() tries again, and so does the next start
    finally:
        if run.state != "over":
            run.over("none")
        G.SCHED_RUNNING.pop(("reply", run.id), None)


def _told(run, how):
    row = G.store.q("select last_modified from convs where user=? and id=?", run.key, one=True)
    run.lm = row[0] if row else 0
    G.log("a reply that went on without its page, for", run.user, "in", run.chat, ":", how)
    if how == "written" and not run.watched():
        G.reachdata.notice_add(run.user, f"A reply was finished while you were away: “{G.chat_name(run.user, run.chat) or 'a chat'}”.", f"/#/chat/{run.chat}")
    run.over("none" if how == "gone" else "chat")


def _compose(run, note):
    """The whole reply as one text."""
    parts = run.parts + ([run.turn.far()] if run.turn else [])
    if run.prefix:
        parts = [run.prefix + (parts[0] if parts else "")] + parts[1:]
    parts = [p for p in (re.sub(r"(?s)<think>.*?</think>", "", p).strip() for p in parts) if p]
    notes = [note] if note else []
    if run.unsent:
        notes.append("1 search wasn't made because it held private text and nobody could be asked." if run.unsent == 1 else
                     f"{run.unsent} searches weren't made because they held private text and nobody could be asked.")
    if not parts and not notes:
        notes = [NOTES["steps"]]
    return "\n\n".join(parts + (["---"] if parts and notes else []) + [f"*{n}*" for n in notes])


def _go_on(run):
    """Takes the reply to its end. Returns a note for its end, or None. The request keeps its front: messages are only added."""
    with _lock:
        while run.asking:
            run.cond.wait(1)
    own, msgs, waits, last = None, run.body["messages"], None, False
    steps = fails = refused = 0
    while True:
        if run.halt:
            return NOTES.get(run.halt)
        if run.turn is None:
            _elsewhere(run)         # the call whose result was just taken over may have begun one
            turn = _ask(run)
            if turn is None:
                fails += 1
                for _ in range(AGAIN if fails < TRIES else 0):
                    if not run.halt:
                        time.sleep(1)
                if fails >= TRIES:
                    return NOTES.get(run.halt or "lost")
                continue
            fails, run.turn = 0, turn
            if run.halt:
                return NOTES.get(run.halt)
        turn = run.turn
        run.reasoning = turn.reasoning
        run.first = turn.reasoning if run.first is None else run.first
        _elsewhere(run)
        if not turn.calls:
            return waits
        refused += last
        if refused > 1:
            return waits or NOTES["steps"]
        own = own or _own()
        offered = {((t or {}).get("function") or {}).get("name") for t in run.body.get("tools") or []}
        steps, room = steps + 1, turn.room
        msgs.append(turn.message())
        made = {c.index: c for c in run.calls.values() if c.index is not None}
        for i, t in enumerate(turn.calls):
            name = t["function"]["name"]
            if i in made:
                run.now = name
                while not made[i].done.wait(1):
                    if run.halt:
                        return NOTES.get(run.halt)
                text = made[i].text()
                deep = (depth._turns.get(run.key) or {}).get("run") if not made[i].raw.strip() else None
                if deep is not None and deep.ended.is_set() and not deep.answer:
                    text = deep.result()        # the call that this question's deep search took over, and it failed: the model goes on itself
                run.unsent += text.startswith("Not sent:") and "chose not to" not in text
            elif last:
                text = NO_MORE
            elif waits:
                text = WAITS
            elif name not in own and name in offered:
                text, waits = WAITS, NOTES["app"].format(f"`{name}`")
            elif name not in own:
                text = f"Error: there is no tool {name}."
            elif run.asks == ("*",) or name in run.asks:
                text, waits = WAITS, NOTES["ask"].format(f"`{name}`")
            elif room > G.CTX_LIMIT * .8:
                text = NO_ROOM
            else:
                text = _tool(run, name, _args(t))
            if run.halt:
                return NOTES.get(run.halt)
            content = G.tool_content(text)
            room += len(G._text_of(content)) // 3 + (4000 * (len(content) - 1) if isinstance(content, list) else 0)
            msgs.append({"role": "tool", "content": content, "tool_call_id": t["id"]})
        if not last and (waits or steps >= G.SCHED_STEPS or room > G.CTX_LIMIT * .6):
            last = True
            if not waits:       # in the last result: a new message or fewer tools would change the front, and the model would read the whole chat again
                c = msgs[-1]["content"]
                if isinstance(c, list):
                    c[0]["text"] += "\n\n" + G.SCHED_FINISH
                else:
                    msgs[-1]["content"] = c + "\n\n" + G.SCHED_FINISH
        with _lock:
            run.parts.append(turn.content)
            run.turn, run.calls = None, {}
        _save(run)


def _own():
    """The names of the server's own tools."""
    for wait in (0, 5, 15, 30):
        time.sleep(wait)
        try:
            return {t["tool"] for t in G.upstream_json("GET", "/tools", timeout=30) if isinstance(t, dict) and t.get("tool")}
        except Exception as e:  # noqa: BLE001
            G.log("the tool list:", type(e).__name__, e)
    raise OSError("the model server didn't say which tools it has")


def _elsewhere(run):
    """From 1.9.0 a deep search writes its answer into the chat by itself."""
    r = (depth._turns.get(run.key) or {}).get("run")
    if r is None or not hasattr(G.deepwork, "claim") or r.delivery == "page" and not r.answer:
        return
    # one that couldn't be done is taken here: the model goes on by itself, and this run brings the answer
    if r.answer or not r.ended.is_set() or G.deepwork.claim(r, "page") == "chat":
        raise Elsewhere


def _tool(run, name, params):
    """One of the server's own tools, with everything that a call of the page goes through."""
    user, chat = run.user, run.chat
    run.now = name
    said = G.repeat_check(user, chat, name, params) or depth.spent(user, chat, name)
    if said:
        return said
    said, d = depth.before(user, chat, name, params, run.nobody)
    if said:
        return said
    if d and d["depth"] == "deep" and _deep(run, d, name, params):
        raise Elsewhere

    def given_up():
        if run.halt:
            return True
        with leakguard._lock:           # a question on the screen of a page that has gone since
            asked = any(p["user"] == user and p["chat"] == chat for p in leakguard._pending.values())
        return asked and not run.expected(True)
    text = G.run_tool(user, chat, name, params, background=not run.expected(True), gone=given_up)
    if text.startswith("Not sent:"):
        run.unsent += "chose not to" not in text
        if d:
            depth.give_back(d, name)
    elif d:
        note = depth.after(d, name in depth.PAGES and text.startswith("Error"))
        text += "\n\n" + note if note else ""
    if G.is_web_tool(name):
        G.remember(G.TAINT, (user, chat), True)
    return text


def _deep(run, d, name, params):
    """The user's way is Deep: the deep search does the question and brings its answer into the chat (1.9.0)."""
    deep = G.deepwork
    if not hasattr(G, "deliver_deep") or not deep.settings(run.user)["on"]:
        return False
    r, new = deep.begin(d, run.user, run.chat, params, G.upstream_json, G.run_tool, G.log, G.CTX_LIMIT)
    if not r or r.ended.is_set() and not r.answer:
        return False
    depth.give_back(d, name)
    if new:
        r.qid, r.seen, r.label, r.attached, r.polled = run.qid, run.seen, G.chat_name(run.user, run.chat) or "a new chat", False, 0
        r.save()
        r.start(lambda: "" if depth.current(run.user, run.chat, d) else "asked")
    return True


def _ask(run):
    """One request to the model, streamed like the page's. None when it failed; after a Stop what there is."""
    user, chat, obj = run.user, run.chat, run.body
    msgs, d = obj["messages"], None
    G.block_page_tool_results(obj)
    chatcontext.trim_reasoning(msgs, False)
    short = oldresults.shorten(user, chat, msgs, obj.get("tools"))      # the copy sent; run.body keeps every result whole
    if msgs[-1].get("role") == "tool":
        try:
            G.turn_seen(user, chat, msgs)
            leakguard.note(user, chat, msgs)
            d = depth.question(user, chat, msgs, G._text_of)
        except (ValueError, OSError) as e:
            G.log("answer checks:", type(e).__name__, e)
    live = Turn()
    run.now, run.turn = "writing", live         # for a page that looks
    conn = http.client.HTTPConnection(*G.UPSTREAM, timeout=6 * 3600)
    closer = G.UpstreamCloser(conn, lambda: bool(run.halt), f"a reply of {user} was stopped")
    try:
        with G.ModelUse(_label(user), None, "chat") as use:
            run.use = use
            conn.request("POST", "/v1/chat/completions", body=json.dumps({**obj, "messages": short} if short else obj, ensure_ascii=False).encode("utf-8", "replace"),
                         headers={"Content-Type": "application/json", "Origin": G.UPSTREAM_ORIGIN, **G.model_auth()})
            r = conn.getresponse()
            if r.status != 200:
                raise OSError(f"it said {r.status} {r.read(300)!r}")
            while data := r.read1(65536):
                use.active = use.active or b"data:" in data
                live.feed(data)
            if not live.whole or live.error:
                raise OSError(f"its answer ended early ({live.error})")
            oldresults.noted(user, chat, msgs, live.room)
    except (OSError, http.client.HTTPException, ValueError) as e:
        if not run.halt:
            G.log("a reply without its page: the model server:", type(e).__name__, e)
            run.turn = None
            return None
    finally:
        closer.end()
        conn.close()
        depth.answered(d)
    live.end()
    return live if run.halt else _marked(run, live, msgs)


def _marked(run, turn, msgs):
    """The same marks and additions that the page's answers get."""
    try:
        known = citecheck.Sources(nbcore.nb_dir(run.user, run.chat), msgs, G._text_of)
        extra = "" if turn.calls else G.code_fallback(msgs, re.sub(r"(?s)<think>.*?</think>", "", turn.content))
        if known.web and turn.content:
            turn.content = known.text(turn.content, {}) + ("" if turn.calls else known.footer())
        turn.content += extra or ""
        if not turn.calls and turn.content.strip():
            G.answer_marks(run.user, run.chat, msgs, turn.content, [])
    except Exception as e:  # noqa: BLE001      the answer matters more than its marks
        G.log("answer check:", type(e).__name__, e)
    return turn


# ---------- into the stored chat ----------

def _stored(user, chat):
    row = G.store.q("select data from convs where user=? and id=?", (user, chat), one=True)
    try:
        return {m["id"]: m for m in json.loads(row[0]).get("messages") or [] if isinstance(m, dict) and m.get("id")} if row else {}
    except (ValueError, AttributeError):
        return {}


def _answers(msgs, qid):
    """The answers right below the question."""
    return [m for m in (msgs.get(c) for c in (msgs.get(qid) or {}).get("children") or []) if m and m.get("role") == "assistant"]


def _fill(run):
    """The half reply that the chat page saved when it left this reply becomes the whole one, under its own id: no cut-off version
    stays beside it. So does one with only the beginning of the first step's thinking, or with nothing yet. Only an answer made for this
    run, right below the question; of several the newest."""
    row = G.store.q("select data, last_modified from convs where user=? and id=?", run.key, one=True)
    if not row or not run.since or _deleted(run):
        return False
    data = json.loads(row[0])
    msgs = {m["id"]: m for m in data.get("messages") or [] if isinstance(m, dict) and m.get("id")}
    thinking = run.thinking()

    def fits(m):
        said = str(m.get("content") or "").strip()
        return m["id"] not in run.before and (m.get("timestamp") or 0) >= run.since and not m.get("children") and m.get("toolCalls") in (None, "", "[]", []) \
            and (run.text.strip().startswith(said) if said else (run.first or "").startswith(str(m.get("reasoningContent") or "")))
    half = max(filter(fits, _answers(msgs, run.qid)), key=lambda m: m.get("timestamp") or 0, default=None)
    if not half:
        return False
    half["content"] = run.text
    if thinking:
        half["reasoningContent"] = thinking
    conv, ms = data.setdefault("conversation", {}), max(int(time.time() * 1000), int(row[1]) + 1)
    if conv.get("currNode") == run.qid:
        conv["currNode"] = half["id"]
    conv["lastModified"] = data["stamp"] = ms
    G.store.q("update convs set data=?, last_modified=? where user=? and id=?", (json.dumps(data, ensure_ascii=False), float(ms), *run.key))
    return True


def _there(msgs, qid, text):
    """The whole reply stands below the question already, perhaps spread over the messages of several steps."""
    todo = [(c, "") for c in (msgs.get(qid) or {}).get("children") or []]
    for _ in range(5000):
        if not todo:
            break
        mid, said = todo.pop()
        m = msgs.get(mid)
        if not m or m.get("role") == "user":
            continue
        if m.get("role") == "assistant":
            said += "\n\n" + str(m.get("content") or "")
            if afterpage._holds(said, text):
                return True
        todo += [(c, said) for c in m.get("children") or []]
    return False


def _write(run):
    with G.store.lock:
        msgs = _stored(run.user, run.chat)
        if not run.qid:         # the page didn't say which message it was: the newest with this text (an attached file's text follows it)
            same = [m for m in msgs.values() if m.get("role") == "user" and str(m.get("content") or "").strip()
                    and run.question.strip().startswith(str(m["content"]).strip())]
            run.qid = max(same, key=lambda m: m.get("timestamp") or 0)["id"] if same else None
        if run.qid and _there(msgs, run.qid, run.text):
            return "there"
        if run.qid and _fill(run):
            return "written"
        return afterpage.write_reply(run.user, run.chat, run.qid or "", run.text, run.reasoning, question=run.question, seen=run.seen)


# ---------- replies.json ----------

def _entries():
    d = nbcore.start_over(FILE, {})
    return d if isinstance(d, dict) else {}


def _save(run):
    if RUNS.get(run.key) is run or run.text:        # else a new question took its place
        _keep(run)


def _keep(run):
    try:
        with _file:
            d = _entries()
            d[run.id] = {"run": run.id, "user": run.user, "chat": run.chat, "page": run.page, "qid": run.qid, "question": run.question,
                         "since": run.since, "before": run.before, "first": run.first if run.first is not None or not run.turn else run.turn.thought(), "seen": run.seen, "parts": run.parts, "prefix": run.prefix,
                         "far": run.turn.far() if run.turn else "", "unsent": run.unsent, "text": run.text, "reasoning": run.reasoning if run.text else ""}
            nbcore.write_json(FILE, d)
    except (OSError, ValueError) as e:
        G.log("replies.json:", type(e).__name__, e)


def _forget(run):
    try:
        with _file:
            d = _entries()
            if d.pop(run.id, None) is not None:
                nbcore.write_json(FILE, d)
    except (OSError, ValueError, AttributeError) as e:
        G.log("replies.json:", type(e).__name__, e)


def _restart(again=False):
    """What was under way when the gateway ended is written now, as far as it got. again: later, the finished answers that couldn't
    be written; never one whose run is at work, nor into a chat where a reply is being written."""
    try:
        with _file:
            kept = list(_entries().values())
    except OSError as e:
        G.log("replies.json:", type(e).__name__, e)
        return
    for e in kept:
        try:
            run = Run(str(e["user"]), str(e["chat"]), e.get("page"), e.get("qid"), str(e.get("question") or ""))
            old = RUNS.get(run.key)
            if again:
                if not e.get("text") or ("reply", e["run"]) in G.SCHED_RUNNING or old and old.state != "over":
                    continue
                with _file:
                    if e["run"] not in _entries():      # its run has written it meanwhile: it does so before it counts as ended
                        continue
            run.since, run.before = int(e.get("since") or 0), e.get("before") or []
            run.first = e.get("first")
            run.id, run.seen, run.prefix, run.unsent = e.get("run"), bool(e.get("seen")), str(e.get("prefix") or ""), int(e.get("unsent") or 0)
            run.parts = [str(p) for p in e.get("parts") or []] + [str(e.get("far") or "")]
            run.text, run.reasoning = e.get("text") or _compose(run, NOTES["restart"]), str(e.get("reasoning") or "")
            if not e.get("text"):
                _keep(run)
            _told(run, "gone" if _deleted(run) else _write(run))
            with _lock:
                if RUNS.get(run.key) in (None, old):        # the page of this run learns that it is in the chat now
                    if not old or old.id == run.id:
                        _remember(run)
            _forget(run)
        except Exception as x:  # noqa: BLE001      one bad entry doesn't hold up the others
            G.log("a reply from before the restart:", type(x).__name__, x)


# ---------- what the pages ask and say ----------

def api(h, user):
    """POST /reach/api/reply {"do": here | leave | took | stop, "page", "chat"}. Every account sees only its own."""
    if h.command != "POST":
        return h.send_json({"error": "POST only"}, 405)
    try:
        obj = json.loads(h.body() or b"{}")
        do, page, chat = obj.get("do"), str(obj.get("page") or ""), str(obj.get("chat") or "")
    except (ValueError, AttributeError):
        return h.send_json({"error": "that isn't a request"}, 400)
    now, run = time.time(), RUNS.get((user, chat))
    mine = [r for r in list(RUNS.values()) if r.user == user]
    if do == "leave" and ID.fullmatch(page):        # chat: the page shows another chat and only ended this reply; q: the question it was about
        with _lock:
            if not chat:
                G.remember(LEFT, page, now, 2000)
            for r in mine:
                if r.page == page and (not chat or r.chat == chat and obj.get("q") in (None, r.qid)):
                    _leave(r)
        return h.send_json({"ok": True})
    if do == "took":
        return h.send_json(_took(run, page, obj.get("n")))
    if do == "stop":
        if run and run.qid and obj.get("q") not in (None, run.qid):     # it was about the reply before this one
            run = None
        if run:
            halt(run, "page" if page and page == run.page else "user")
        return h.send_json({"ok": bool(run)})
    drives = obj.get("drives") if isinstance(obj.get("drives"), list) else None
    with _lock:
        LEFT.pop(page, None)        # a page that the browser had kept came back
        for r in mine:
            if r.page == page and r.state == "page":
                if drives is None or r.chat in drives:
                    r.life = now
                elif now - r.step > 5:      # the page lives, and runs this reply no more
                    _leave(r)
            if r.chat == chat and r.state != "over":
                r.watched_at = now
        if obj.get("visible"):
            SEEN[user] = now
    for r in mine:
        if r.state == "page":
            r.look()
    return h.send_json({
        "runs": [{"chat": r.chat, "mine": r.page == page and r.state == "page", "by": r.state, "now": r.now, "stopping": bool(r.halt),
                  **({"far": r.far()} if r.chat == chat else {})} for r in mine if r.state != "over"],
        "card": any(p["user"] == user for p in list(leakguard._pending.values())),
        "ended": {r.chat: {"way": r.way, "lm": r.lm} for r in mine if r.state == "over"}})


def _took(run, page, n):
    """The page says that it has read the model's answer to its end. final: it was the last step, and the page saves it."""
    if not run or run.page != page:
        return {"ok": False}
    with _lock:
        end = time.time() + 5
        while run.asking and run.state == "page" and time.time() < end:
            run.cond.wait(.5)
        if run.state != "page":
            return {"ok": run.way == "page", "final": run.way == "page", "elsewhere": run.way != "page"}
        if not run.whole or not isinstance(n, int) or n < len(run.buffer):
            return {"ok": False}
        run.life = time.time()
        if run.turn.calls:
            return {"ok": True, "final": False}
        run.over("page")
        return {"ok": True, "final": True}
