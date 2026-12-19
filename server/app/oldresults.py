"""Old search results and pages in a chat shrink to their links and what was saved from them (cases: quality/CASES-1.10.1-room.md).

Every search and every page a chat reads stays whole in the chat page's requests until the page summarises the chat, and in
web research that came at nearly every reply. Here, when a chat's request grows past HIGH of the model's room, the oldest
search results and pages in it become a short text: a search keeps its query and one line per result (title and link), a
page keeps its address and the notebook entries that name it. The newest results stay whole. The model opens a link again
when it needs more; the page's own summary stays as the last resort.

Only the copy that goes to the model server is shortened. The checks of an answer (sources, planted instructions, the web
taint), what the page stores and what the server writes into a chat all keep the whole text.

The short texts are kept per chat in its notebook folder (shrunk.json) and given again unchanged, so the same chat always
sends the same bytes and the model server can go on from what it has read. No model call is made for it.

Used by the gateway (add_context, the relay's end) and by replies.py (_ask): setup(), shorten(), noted(), room_of().
"""
import json
import os
import re

import nbcore

# A batch starts above HIGH of the room and shortens until the estimate is at or below LOW. They are apart on purpose: each
# batch changes the chat from the first shortened message on, so the model server reads it again from there; a wide gap
# makes batches rare and large instead of one small change at every step.
HIGH, LOW = .45, .30
SMALL = 800             # characters: results this short are left alone
CUT, CUT_TO = 1200, 600     # other tools: results over CUT characters keep their first CUT_TO
SAVED_MAX = 1200        # characters of notebook entries under a shortened page
ADDRESSES_MAX = 30
PICTURE = 4000          # tokens a picture takes (as replies.py counts them)
PER_TOKEN = 3           # characters per token, for an estimate
MARK = "[Shortened to make room.]"
FILE = "shrunk.json"

EXTRA_SEARCH = {"archive_search": "query", "archive_fulltext": "query", "sources_search": "query", "reddit_search": "query",
                "assets_search": "query"}
EXTRA_OPEN = {"browser_browser_snapshot": None, "browser_browser_snapshot_more": None, "browser_browser_find": None,
              "archive_item": "identifier", "reddit_thread": "link", "sources_captures": "url"}
WRITTEN = {"web_quick_research", "web_detailed_research"}      # these write a summary: its start stays with the links
PART_KEYS = ("start_index", "offset", "pages", "page", "find")
URL = re.compile(r"https?://[^\s<>\"'\])}]+")

G = None


def setup(gateway):
    global G
    G = gateway


def _search_tools():
    return {**EXTRA_SEARCH, **G.SEARCH_TOOLS}


def _open_tools():
    return {**EXTRA_OPEN, **G.OPEN_TOOLS}


# ---------- sizes ----------

def _pictures(content):
    return sum(1 for p in content if isinstance(p, dict) and p.get("type") == "image_url") if isinstance(content, list) else 0


def _chars(m):
    n = len(G._text_of(m.get("content")))
    if m.get("tool_calls"):
        n += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    if isinstance(m.get("reasoning_content"), str):
        n += len(m["reasoning_content"])
    return n


def _tokens(m):
    return _chars(m) / PER_TOKEN + PICTURE * _pictures(m.get("content"))


def _mark(msgs, at):
    """What the message before `at` looks like, to know later that the chat is still the one the room was counted for."""
    if not 0 < at <= len(msgs) or not isinstance(msgs[at - 1], dict):
        return ""
    m = msgs[at - 1]
    return f"{m.get('role')}|{m.get('tool_call_id') or ''}|{len(G._text_of(m.get('content'))) if m.get('role') != 'tool' else ''}"


def room_of(lines):
    """The model server's own count of a finished answer, from its stream or its JSON: tokens of the request and the answer."""
    room = 0
    for line in lines:
        line = (line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)).strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        try:
            j = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(j, dict):
            continue
        for k, parts in (("timings", ("cache_n", "prompt_n", "predicted_n")), ("usage", ("prompt_tokens", "completion_tokens"))):
            if isinstance(j.get(k), dict):
                try:
                    room = max(room, sum(int(j[k].get(x) or 0) for x in parts))
                except (TypeError, ValueError):
                    pass
    return room


# ---------- the state of one chat ----------

def _path(user, chat):
    return os.path.join(nbcore.nb_dir(user, chat), FILE)


def _ok(chat):
    return bool(chat) and bool(re.fullmatch(r"[A-Za-z0-9-]{8,80}", chat))


def _read(user, chat):
    st = nbcore.read_json(_path(user, chat), {})
    if not isinstance(st, dict):
        st = {}
    st.setdefault("short", {})
    return st


def last_count(user, chat):
    """The chat's last known count of tokens (from the model server's answer), or None."""
    try:
        return int(_read(user, chat).get("room") or 0) or None if _ok(chat) else None
    except (OSError, ValueError, TypeError):
        return None


def _has_notebook(user, chat):
    return os.path.isfile(os.path.join(nbcore.nb_dir(user, chat), "meta.json"))


def _write(user, chat, st):
    """Into the chat's notebook folder, which is made the usual way when it isn't there yet: deleting the chat deletes it."""
    if not _has_notebook(user, chat):
        nbcore.ensure(nbcore.nb_dir(user, chat), G.chat_name(user, chat), chat)
    nbcore.write_json(_path(user, chat), st)


def noted(user, chat, msgs, room):
    """The model server's count at the end of an answer to a request with these messages."""
    if not _ok(chat) or not room or not isinstance(msgs, list) or not _has_notebook(user, chat):
        return      # a chat without a notebook has read nothing to shorten yet: its size is estimated
    try:
        with nbcore._lock:
            st = _read(user, chat)
            st.update(room=int(room), at=len(msgs), mark=_mark(msgs, len(msgs)), n=len(st["short"]))      # n: short texts it was counted with
            _write(user, chat, st)
    except (OSError, ValueError) as e:
        G.log("old results: the room wasn't noted:", type(e).__name__, e)


# ---------- what a shortened result says ----------

def _calls(msgs):
    """tool_call_id -> (index of the assistant message, tool name, arguments)."""
    out = {}
    for i, m in enumerate(msgs):
        if isinstance(m, dict) and m.get("role") == "assistant" and isinstance(m.get("tool_calls"), list):
            for c in m["tool_calls"]:
                if not isinstance(c, dict):
                    continue
                f = c.get("function") or {}
                args = f.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args or "{}")
                    except ValueError:
                        args = {}
                out[c.get("id")] = (i, f.get("name") or "", args if isinstance(args, dict) else {})
    return out


def _left_out(n):
    return f"\n({n} picture{'s' if n != 1 else ''} left out)" if n else ""


def _search_text(name, args, text, pictures):
    key = _search_tools().get(name) or "query"
    query = args.get(key)
    engine = f" (engine {args['engine']})" if args.get("engine") else ""
    lines = [MARK, f"{name}{engine}: {json.dumps(str(query or ''), ensure_ascii=False)}"]
    found = G.extract_results(text)
    if name in WRITTEN:
        lines.append(text[:CUT_TO].strip() + " [...]")
    if found:
        lines += [f"- {r.get('title') or '(no title)'} {r['link']}" for r in found]
    elif name not in WRITTEN:
        lines.append(text[:300].strip())
        addresses = list(dict.fromkeys(u.rstrip(".,;") for u in URL.findall(text)))[:ADDRESSES_MAX]
        lines += [f"- {u}" for u in addresses]
    return "\n".join(lines) + _left_out(pictures) + "\nSearch again or open a link if you need more."


def _address(name, args, text, msgs, upto, calls):
    key = _open_tools().get(name)
    if key and args.get(key):
        a = str(args[key]).strip()
        if name == "archive_item" and not a.startswith("http"):
            a = "https://archive.org/details/" + a.split("/details/")[-1].strip("/")
        return a
    at = re.search(r"Page URL: (https?://\S+)", text)
    if at:
        return at.group(1)
    for tid, (i, n, a) in sorted(calls.items(), key=lambda x: -x[1][0]):      # the last place the browser was sent to before it
        if i < upto and n == "browser_browser_navigate" and a.get("url"):
            return str(a["url"])
    return ""


def _saved(user, chat, address):
    if not address:
        return []
    want = nbcore.norm_url(address)
    out, size = [], 0
    for e in nbcore.entries(nbcore.nb_dir(user, chat)):
        link = nbcore.norm_url(e.get("link"))
        named = link == want or any(nbcore.norm_url(u.rstrip(".,;")) == want for u in URL.findall(str(e.get("text") or "")))
        if not named:
            continue
        line = f"[{e.get('id')}] {str(e.get('text') or '').strip()}"
        if size + len(line) > SAVED_MAX:
            line = line[:max(0, SAVED_MAX - size)].rstrip() + "..."
        if len(line) > 3:
            out.append(line)
            size += len(line)
        if size >= SAVED_MAX:
            break
    return out


def _open_text(user, chat, name, args, text, pictures, msgs, upto, calls):
    address = _address(name, args, text, msgs, upto, calls)
    part = ", ".join(f"{k}={json.dumps(args[k], ensure_ascii=False)}" for k in PART_KEYS if args.get(k) not in (None, "", 0))
    lines = [MARK, f"{name}: {address or '(no address)'}" + (f" (the part read: {part})" if part else "")]
    saved = _saved(user, chat, address)
    lines += (["Saved from it in this chat's notebook:"] + saved) if saved else ["Nothing from it is saved in the notebook."]
    return "\n".join(lines) + _left_out(pictures) + "\nOpen it again with the same tool if you need more."


def _other_text(name, text, pictures):
    if name == "notebook_read":
        return f"{MARK}\nCall notebook_read again for the notebook as it stands now." + _left_out(pictures)
    if len(text) <= CUT and not pictures:
        return None
    return f"{MARK}\n{text[:CUT_TO]}" + _left_out(pictures) + "\nCall the tool again if you need the rest."


def _kind(name):
    if name in _search_tools():
        return 0
    if name in _open_tools():
        return 1
    return 2


# ---------- the request ----------

def _protected(msgs):
    """Indexes of tool results that stay whole: those after the last assistant message, and the results of the last two
    assistant steps that had tool calls."""
    keep = set()
    last = max((i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "assistant"), default=-1)
    keep.update(i for i in range(last + 1, len(msgs)))
    steps = [i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls")][-2:]
    ids = {c.get("id") for i in steps for c in msgs[i]["tool_calls"] if isinstance(c, dict)}
    keep.update(i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") in ids)
    return keep


def shorten(user, chat, msgs, tools=None, summary=False, ctx=None):
    """The messages to send to the model server: a new list where results shortened before (and, past HIGH, more of the
    oldest) are their short texts. The given list and its messages are never changed. None when nothing is shortened."""
    if not _ok(chat) or not isinstance(msgs, list):
        return None
    limit = ctx or G.CTX_LIMIT
    try:
        st = _read(user, chat)          # read without the lock: it is only taken to write
        short = dict(st["short"])
        here = {m.get("tool_call_id") for m in msgs if isinstance(m, dict) and m.get("role") == "tool"}
        gone = [k for k in short if k not in here]      # after the page's summary they aren't in the chat any more
        for k in gone:
            del short[k]
        out = list(msgs)
        for i, m in enumerate(out):
            if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") in short:
                out[i] = {**m, "content": short[m["tool_call_id"]]}
        made, before, after, new = 0, None, None, {}
        if not summary:
            before = after = _estimate(st, out, tools, short)
            if before > limit * HIGH:
                after, made, new = _batch(user, chat, out, short, before, limit)
        if made or gone:
            with nbcore._lock:
                st = _read(user, chat)
                for k in gone:
                    st["short"].pop(k, None)
                for k, v in new.items():
                    st["short"].setdefault(k, v)        # one written meanwhile by another request stays as it was
                    if st["short"][k] != v:
                        out = [{**m, "content": st["short"][k]} if isinstance(m, dict) and m.get("tool_call_id") == k and m.get("role") == "tool" else m for m in out]
                _write(user, chat, st)
    except (OSError, ValueError) as e:
        G.log("old results: nothing shortened:", type(e).__name__, e)
        return None
    if made:
        G.log(f"old results: chat {chat} of {user}: shortened {made}, estimate {int(before)} -> {int(after)} tokens "
              f"(the room is {limit}, a batch starts above {int(limit * HIGH)})")
    changed = any(a is not b for a, b in zip(out, msgs))
    return out if changed else None


def _estimate(st, msgs, tools, short):
    at, room = st.get("at") or 0, st.get("room") or 0
    # the count fits only while the chat is the one it was made for, with the same short texts (the next request may come
    # before the count of the answer before it is noted)
    if room and 0 < at <= len(msgs) and st.get("mark") == _mark(msgs, at) and st.get("n") == len(short):
        return room + sum(_tokens(m) for m in msgs[at + 1:] if isinstance(m, dict))     # msgs[at] is the counted answer
    return sum(_tokens(m) for m in msgs if isinstance(m, dict)) + len(json.dumps(tools or [], ensure_ascii=False)) / PER_TOKEN


def _batch(user, chat, out, short, est, limit):
    """Shortens the oldest results, searches and pages first, until the estimate is at or below LOW."""
    keep = _protected(out)
    calls = _calls(out)
    todo = []
    for i, m in enumerate(out):
        if i in keep or not isinstance(m, dict) or m.get("role") != "tool" or m.get("tool_call_id") in short:
            continue
        text, pics = G._text_of(m.get("content")), _pictures(m.get("content"))
        if len(text) + PICTURE * PER_TOKEN * pics <= SMALL:
            continue
        name = (calls.get(m.get("tool_call_id")) or (0, m.get("name") or "", {}))[1] or m.get("name") or ""
        todo.append((min(_kind(name), 2) // 2, i, name))      # searches and pages (0) before the rest (1), oldest first
    made, fresh = 0, {}
    for _, i, name in sorted(todo):
        if est <= limit * LOW:
            break
        m = out[i]
        text, pics = G._text_of(m.get("content")), _pictures(m.get("content"))
        args = (calls.get(m.get("tool_call_id")) or (0, "", {}))[2]
        kind = _kind(name)
        if kind == 0:
            new = _search_text(name, args, text, pics)
        elif kind == 1:
            new = _open_text(user, chat, name, args, text, pics, out, i, calls)
        else:
            new = _other_text(name, text, pics)
        if new is None:
            continue
        saved = _tokens(m) - len(new) / PER_TOKEN
        if saved <= 0:
            continue
        short[m["tool_call_id"]] = new_text = new
        out[i] = {**m, "content": new_text}
        est -= saved
        made += 1
        fresh[m["tool_call_id"]] = new_text
    return est, made, fresh
