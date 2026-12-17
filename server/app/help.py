"""What can Reach do? The help page (/reach/help).

The content is help.json beside this file: groups, the things a feature needs, and one feature per line, so that a
release can add a line. This file only reads it and shows it for one account: what this account can use now, what it
needs and how to get it, and the account's own settings where a feature has one. Nothing here changes anything.

    body(user, admin, tool_names)   the page's HTML (inside <main>); tool_names: the server's tool names if known
    load()                          (data, error); data is None when help.json can't be read
"""
import html
import json
import os
import re
import threading

import paths

DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "help.json")
_CACHE = {"key": None, "data": None, "error": None}
_LOCK = threading.Lock()
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
STATUS = ("ok", "no", "ask", "info")


def _esc(s):
    return html.escape(str(s), quote=True)


def _version(s):
    m = re.fullmatch(r"\s*(\d+)\.(\d+)\.(\d+)\s*", str(s or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def _check(raw):
    """help.json as the page uses it. A wrong line is left out (and named), never the whole page."""
    if not isinstance(raw, dict):
        raise ValueError("help.json is not an object")
    groups = [g for g in raw.get("groups") or [] if isinstance(g, dict) and ID.fullmatch(str(g.get("id", ""))) and g.get("title")]
    needs = {k: v for k, v in (raw.get("needs") or {}).items() if isinstance(v, dict) and v.get("label") and v.get("how")}
    known, seen, out, bad = {g["id"] for g in groups}, set(), [], []
    for f in raw.get("features") or []:
        ok = (isinstance(f, dict) and ID.fullmatch(str(f.get("id", ""))) and f["id"] not in seen and f.get("group") in known
              and isinstance(f.get("title"), str) and isinstance(f.get("text"), str)
              and all(isinstance(e, str) and e.strip() for e in f.get("examples") or [])
              and all(n in needs for n in f.get("needs") or [])
              and (f.get("since") is None or _version(f["since"]))
              and (f.get("link") is None or str(f["link"]).startswith("/reach/")))
        if ok:
            seen.add(f["id"])
            out.append(f)
        else:
            bad.append(str(f.get("id") if isinstance(f, dict) else f)[:40])
    return {"groups": groups, "needs": needs, "features": out, "bad": bad}


def load():
    """(data, error), read again only when the file changed."""
    try:
        st = os.stat(DATA_FILE)
        key = (st.st_mtime_ns, st.st_size)
    except OSError as e:
        return None, f"help.json is missing ({e.strerror or e})"
    with _LOCK:
        if _CACHE["key"] != key:
            try:
                with open(DATA_FILE, encoding="utf-8-sig") as fh:
                    _CACHE.update(data=_check(json.load(fh)), error=None)
            except (OSError, ValueError) as e:
                _CACHE.update(data=None, error=f"help.json can't be read ({e})")
            _CACHE["key"] = key
        return _CACHE["data"], _CACHE["error"]


# ---------------------------------------------------------------- what this account has

def _servers():
    """The tool servers the launcher set up at the last start (mcp.json leaves out those that need Docker when it
    wasn't running), or None when that isn't known."""
    try:
        with open(os.path.join(paths.SETTINGS, "mcp.json"), encoding="utf-8-sig") as fh:
            s = json.load(fh).get("mcpServers")
        return set(s) if isinstance(s, dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def facts(user, admin, tool_names=()):
    names = set(tool_names or ())
    f = {"admin": "ok" if admin else "no"}
    if names:                      # the tools the server really has now
        f["search"] = "ok" if "web_search" in names else "no"
        f["sandbox"] = "ok" if "code_run" in names else "no"
    else:
        servers = _servers()
        f["search"] = "ask" if servers is None else "ok" if "web" in servers else "no"
        f["sandbox"] = "ask" if servers is None else "ok" if "code" in servers else "no"
    return f


def _state(kind, user):
    """One sentence about this account's own setting, or "" when it can't be read."""
    try:
        if kind == "memory":
            import reachdata
            return "Your memory is on." if reachdata.mem_load(user).get("enabled") else "Your memory is off: Reach doesn't use it or add to it."
        if kind == "leak":
            import leakguard
            return "Leak protection is on for you." if leakguard.is_on(user) else "Leak protection is off for you."
        if kind == "meaning":
            import meaning
            return "It is on." if meaning.is_on() else "It is off; search goes by words only."
        if kind in ("depth", "deep"):
            import depth
            said = {"ask": "Reach asks you: quick or deep.", "quick": "Reach always searches quick.",
                    "deep": "Reach always searches deep."}.get(depth.default(user), "")
            if kind == "deep":
                import deepwork
                s = deepwork.settings(user)
                said += (" Deep checks each claim" if s.get("on") else " Deep's checks are off") + f" and takes at most {int(s.get('minutes') or 0)} minutes."
            return said.strip()
    except Exception:  # noqa: BLE001 - a damaged settings file must not take the help page away
        return ""
    return ""


NEED_WORDS = {"ok": "ready", "no": "not available now", "ask": "needed", "info": ""}


def _need_html(key, need, status):
    word = {"admin": {"ok": "you are one", "no": "ask an admin"}}.get(key, {}).get(status, NEED_WORDS[status])
    link = f' <a href="{_esc(need["link"])}">{_esc(need.get("linktext") or "More")}</a>' if str(need.get("link", "")).startswith("/reach/") else ""
    return (f'<li class="hp-need s-{status}" data-need="{_esc(key)}"><b>{_esc(need["label"])}</b>'
            f'<i class="hp-st">{_esc(word)}</i><span class="hp-how">{_esc(need["how"])}{link}</span></li>')


def _status(key, f):
    if key in f:
        return f[key]
    if key == "serverpc":
        return "info"
    return "ask"                 # the Reach App and its add-ons: the page itself finds out, inside the app


# ---------------------------------------------------------------- the page

CSS = """<style>
#reach-help .hp-intro{color:var(--muted)}
#hp-q{width:100%;box-sizing:border-box;margin:4px 0 14px}
#reach-help .hp-toc{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 6px}
#reach-help .hp-toc a{padding:4px 11px;border:1px solid var(--line);border-radius:999px;text-decoration:none;font-size:13.5px}
#reach-help .hp-f{border:1px solid var(--line);border-radius:14px;background:var(--raise2);padding:12px 16px;margin:10px 0}
#reach-help .hp-f h3{font-size:15.5px;margin:0 0 4px}
#reach-help .hp-f p{margin:4px 0}
#reach-help .hp-new{font-size:12px;font-weight:500;color:var(--glow);border:1px solid var(--glow);border-radius:999px;padding:0 7px;margin-left:6px;vertical-align:2px}
#reach-help .hp-state{color:var(--fg);font-size:14px}
#reach-help .hp-needs{list-style:none;padding:0;margin:6px 0;display:grid;gap:4px;font-size:13.5px}
#reach-help .hp-need b{font-weight:600}
#reach-help .hp-st{font-style:normal;margin:0 8px;padding:0 7px;border-radius:999px;font-size:12px}
#reach-help .s-ok .hp-st{color:#30D158;border:1px solid #30D15866}
#reach-help .s-no .hp-st{color:var(--amber);border:1px solid #FF9F0A66}
#reach-help .s-ask .hp-st{color:var(--muted);border:1px solid var(--line)}
#reach-help .s-info .hp-st{display:none}
#reach-help .s-ok .hp-how{display:none}
#reach-help .hp-how{color:var(--muted)}
#reach-help .hp-ex{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 2px}
#reach-help button.hp-try{background:#0B0B0D;color:var(--fg);font-weight:400;font-size:13.5px;border:1px solid var(--line);border-radius:12px;padding:6px 11px;text-align:left;max-width:100%;overflow-wrap:anywhere}
#reach-help button.hp-try:hover{border-color:var(--glow);background:#0B0B0D}
#reach-help .hp-link{font-size:14px}
#reach-help [hidden]{display:none!important}
</style>"""


def body(user, admin, tool_names=()):
    data, err = load()
    if not data:
        return f'<p class="msg">{_esc(err or "The help can’t be read.")}</p>'
    try:
        import updater
        ver = _version(updater.installed_version())
    except Exception:  # noqa: BLE001 - a development copy: everything is shown
        ver = None
    f = facts(user, admin, tool_names)
    titles = {g["id"]: g["title"] for g in data["groups"]}
    shown = [x for x in data["features"] if not (ver and x.get("since") and _version(x["since"]) > ver)]
    out = [CSS, '<div id="reach-help">',
           '<p class="hp-intro">What Reach can do, in short groups. A click on an example puts it into a new chat; '
           'nothing is sent until you send it. What needs something more says so and how to get it.</p>',
           '<input type="search" id="hp-q" placeholder="Search, for example: PDF, memory, map" aria-label="Search the help" autocomplete="off" hidden>',
           '<p id="hp-none" class="msg" hidden>Nothing matches. Try another word.</p>',
           '<div class="hp-toc">' + "".join(f'<a href="#g-{_esc(g["id"])}">{_esc(g["title"])}</a>' for g in data["groups"]
                                            if any(x["group"] == g["id"] for x in shown)) + "</div>"]
    for g in data["groups"]:
        items = [x for x in shown if x["group"] == g["id"]]
        if not items:
            continue
        out.append(f'<section class="hp-group" id="g-{_esc(g["id"])}"><h2>{_esc(g["title"])}</h2>')
        if g.get("intro"):
            out.append(f'<p class="hp-intro">{_esc(g["intro"])}</p>')
        for x in items:
            needs = list(x.get("needs") or [])
            words = " ".join([x["title"], x["text"], titles[g["id"]], *(x.get("examples") or []),
                              *(data["needs"][n]["label"] for n in needs)]).lower()
            new = ""
            if ver and x.get("since") and _version(x["since"])[:2] == ver[:2]:
                new = f'<span class="hp-new">new in {ver[0]}.{ver[1]}</span>'
            out.append(f'<article class="hp-f" id="f-{_esc(x["id"])}" data-s="{_esc(words)}"><h3>{_esc(x["title"])}{new}</h3>'
                       f'<p>{_esc(x["text"])}</p>')
            said = _state(x["state"], user) if x.get("state") else ""
            if said:
                out.append(f'<p class="hp-state">{_esc(said)}</p>')
            if needs:
                out.append('<ul class="hp-needs">' + "".join(_need_html(n, data["needs"][n], _status(n, f)) for n in needs) + "</ul>")
            if x.get("examples"):
                out.append('<div class="hp-ex">' + "".join(
                    f'<button type="button" class="hp-try" data-ask="{_esc(e)}" title="Put this into a new chat. It is not sent.">{_esc(e.strip())}</button>'
                    for e in x["examples"]) + "</div>")
            if x.get("link"):
                out.append(f'<p class="hp-link"><a href="{_esc(x["link"])}">{_esc(x.get("linktext") or "Open")}</a></p>')
            out.append("</article>")
        out.append("</section>")
    if data["bad"]:              # for whoever adds a line: it is in help.json but not right
        out.append("<!-- left out of help.json: " + _esc(", ".join(data["bad"])).replace("--", "- -") + " -->")
    out.append('</div><script src="/reach/static/reach-help.js"></script>')
    return "".join(out)
