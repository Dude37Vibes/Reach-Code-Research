"""Writes a reply into a chat stored in the account, for an answer that came when no page was there to take it.

The chat page stores its chats itself and saves them to the account (reach.js). An answer written here therefore has to fit
the page's own form, and must never overwrite anything: it is added as one more reply below its question, and the chat
gets a newer lastModified, so that every device takes the account's version by the usual sync, and a device with changes
of its own keeps them (its save then clashes, and the existing rules keep both).

    write_reply(user, chat, question_id, text, reasoning="", question="", seen=False, model="reach-research-code")
        -> "written" | "there" | "gone"

STORE is set by the gateway (its Store: a lock and q()).
"""
import json
import re
import time
import uuid

STORE = None
def _words(text):
    """Words without the marks around them: a mark the page or Reach puts after a link doesn't count."""
    t = re.sub(r"\]\([^)\s]*\)", " ", str(text or ""))                                # a link's address
    t = re.sub(r"(?:·\s*)?\(?(?:not opened|unchecked address)\)?", " ", t)            # Reach's marks on a link (citecheck)
    return [w for w in (re.sub(r"[\W_]+", "", x).lower() for x in t.split()) if w]


def _holds(stored, text):
    """The stored reply holds the whole answer: all its words in their order. It may have more (the page adds marks after a
    link or at the end), never fewer: a reply cut off in the middle doesn't count, and the answer is written."""
    want, words = _words(text), _words(stored)
    if not want or len(words) > len(want) * 1.3 + 40:      # a short new answer (after Regenerate) isn't found in a long old one
        return False
    have = iter(words)
    return all(w in have for w in want)


def _below(msgs, top):
    """The messages of the reply below this user message: down to the next user message."""
    out, todo = [], list(msgs[top].get("children") or [])
    while todo:
        m = msgs.get(todo.pop())
        if m and m.get("role") != "user":
            out.append(m)
            todo += m.get("children") or []
    return out


def _new(chat, parent, role, text, at, **more):
    m = {"id": str(uuid.uuid4()), "convId": chat, "parent": parent, "children": [], "role": role, "type": "text", "content": text,
         "timestamp": at, "toolCalls": ""}
    m.update({k: v for k, v in more.items() if v})
    return m


def write_reply(user, chat, question_id, text, reasoning="", question="", seen=False, model="reach-research-code"):
    """The answer below the user message question_id of this stored chat.
    question: that message's text. When the message isn't in the stored chat (the page closed before saving it), the question
        and the answer are added at the chat's end, or as a new chat when the chat isn't stored at all. Without it: "gone".
    seen: the message was in the stored chat earlier, so the user removed it: nothing is written ("gone").
    "there": a reply that holds all of this text is already below the question. "gone": the account, the chat or the question was
    deleted, and nothing was written anywhere."""
    text = str(text or "").strip()
    if not text:
        raise ValueError("no text")
    with STORE.lock:
        if not STORE.q("select 1 from users where name=?", (user,), one=True):
            return "gone"
        row = STORE.q("select data, last_modified, name from convs where user=? and id=?", (user, chat), one=True)
        ms = int(time.time() * 1000)
        if not row:
            if not question or STORE.q("select 1 from deleted where user=? and id=?", (user, chat), one=True):
                return "gone"
            root = _new(chat, None, "system", "", ms, type="root")
            ask = _new(chat, root["id"], "user", question, ms, extra=[])
            ask["id"] = question_id or ask["id"]        # a second call finds it
            ans = _new(chat, ask["id"], "assistant", text, ms + 1, model=model, reasoningContent=reasoning)
            root["children"], ask["children"] = [ask["id"]], [ans["id"]]
            root["type"] = "root"
            title = " ".join(question.split())[:120] or "Chat"
            data = {"conversation": {"id": chat, "name": title, "currNode": ans["id"], "lastModified": ms}, "messages": [root, ask, ans], "stamp": ms}
            STORE.q("insert into convs values(?,?,?,?,?)", (user, chat, float(ms), title, json.dumps(data, ensure_ascii=False)))
            return "written"
        data = json.loads(row[0])
        conv = data.setdefault("conversation", {})
        msgs = {m["id"]: m for m in data.get("messages") or [] if isinstance(m, dict) and m.get("id")}
        ms = max(ms, int(row[1]) + 1)       # always newer than what the browsers have
        q = msgs.get(question_id)
        if q is None or q.get("role") != "user":
            if seen or not question:
                return "gone"
            end = conv.get("currNode") if conv.get("currNode") in msgs else max(msgs, key=lambda i: int(msgs[i].get("timestamp") or 0), default=None)
            q = _new(chat, end, "user", question, ms, extra=[])
            q["id"] = question_id or q["id"]            # the page's own id: a second call finds it and says "there", and a device that
            #                                             still has this message unsaved sees it as its own (a copy "(from this device)" gets new ids)
            if end:
                msgs[end].setdefault("children", []).append(q["id"])
            msgs[q["id"]] = q
            data.setdefault("messages", []).append(q)
            ms += 1
        elif any(m.get("role") == "assistant" and _holds(m.get("content"), text) for m in _below(msgs, q["id"])):
            return "there"
        ans = _new(chat, q["id"], "assistant", text, ms, model=model, reasoningContent=reasoning)
        q.setdefault("children", []).append(ans["id"])
        data.setdefault("messages", []).append(ans)
        # the chat shows the new reply when it showed this question's reply; another branch the user went to stays on screen
        node, path = conv.get("currNode"), []
        while node and node != q["id"] and node in msgs:
            path.append(msgs[node])
            node = msgs[node].get("parent")
        if node == q["id"] and all(m.get("role") != "user" for m in path):
            conv["currNode"] = ans["id"]
        conv["lastModified"] = data["stamp"] = ms
        STORE.q("update convs set data=?, last_modified=? where user=? and id=?", (json.dumps(data, ensure_ascii=False), float(ms), user, chat))
        return "written"
