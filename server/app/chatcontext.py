"""What the gateway changes in a chat's request besides the account's own block: the coding instructions, and which
of the model's earlier reasoning goes back to it.

Coding instructions: a chat in the Reach App gets templates/code-system-message.txt after the chat page's own
instructions. Such a chat is recognised by the app's tools in the request. The chat page gives the model a tool's plain
name, as the app lists it (read from llama.cpp b13171's page: the tool server's name is not put in front of it).

Reasoning: the model keeps the thoughts of the turn it is working on, so it doesn't start from nothing after every tool
result; those of finished turns are left out. The page has one setting for all or nothing, so it sends everything and
the older part is taken out here. [model] keep_reasoning = no in server.ini leaves all of it out.

The same conversation always gives the same text, so the start the model server has already read stays the same.
"""
import os
import re

import paths

CODING_FILE = os.path.join(paths.TEMPLATES, "code-system-message.txt")
CODING_HEAD = "=== Coding in the user's project ==="
CODING_TOOLS = {"edit_file", "run_command"}     # both in the request: the Reach App's tools are there
TOOL_IN_TEXT = re.compile(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)*)`")     # how the instructions write a tool's name; nothing else in them looks like this
KEEP_REASONING = (os.environ.get("REACH_KEEP_REASONING") or "yes").strip().lower() not in ("no", "off", "0", "false")

_text = None


def _coding_text():
    global _text
    if _text is None:
        with open(CODING_FILE, encoding="utf-8-sig") as f:
            _text = f.read().replace("\r\n", "\n").strip()
    return _text


def tool_names(obj):
    tools = obj.get("tools")
    if not isinstance(tools, list):
        return set()
    return {(t.get("function") or {}).get("name") for t in tools if isinstance(t, dict)}


def coding_block(obj):
    """The coding instructions for a request with the app's tools, else "". A line that names a tool this request doesn't
    have (an add-on that isn't installed, a server without Docker) is left out."""
    names = tool_names(obj)
    if not CODING_TOOLS <= names:
        return ""
    try:
        lines = _coding_text().split("\n")
    except OSError as e:
        print("coding instructions:", e, flush=True)
        return ""
    return "\n\n" + CODING_HEAD + "\n" + "\n".join(ln for ln in lines if set(TOOL_IN_TEXT.findall(ln)) <= names)


def _plain(content):
    if isinstance(content, list):
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return str(content or "")


def turn_start(msgs, summary=False):
    """Where the turn being worked on begins: the last user message, found the way the model's own chat template does
    (a tool result sent as a user message isn't one). With summary, the last message is the page's own request to
    summarize the chat, which belongs to the turn before it. -1 when there is none."""
    for i in range(len(msgs) - (2 if summary else 1), -1, -1):
        m = msgs[i]
        if isinstance(m, dict) and m.get("role") == "user":
            text = _plain(m.get("content")).strip()
            if not (text.startswith("<tool_response>") and text.endswith("</tool_response>")):
                return i
    return -1


def trim_reasoning(msgs, summary=False):
    """Takes the reasoning of finished turns out of a chat page's request. Returns True when something changed."""
    start = turn_start(msgs, summary) if KEEP_REASONING else len(msgs)
    changed = False
    for m in msgs[:max(start, 0)]:
        if isinstance(m, dict) and "reasoning_content" in m:
            del m["reasoning_content"]
            changed = True
    return changed


def own_message(choice):
    """The model's answer as the next request of the same task carries it, with its reasoning and tool calls."""
    out = {"role": "assistant", "content": choice.get("content") or ""}
    if KEEP_REASONING and choice.get("reasoning_content"):
        out["reasoning_content"] = choice["reasoning_content"]
    if choice.get("tool_calls"):
        out["tool_calls"] = choice["tool_calls"]
    return out
