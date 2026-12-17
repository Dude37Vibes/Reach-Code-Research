"""The page self-test: checks that llama-server's chat page still has every hook Reach's page add-ons rely on.
A llama.cpp update replaces the page, so the gateway runs this at start and every 6 hours."""
import json
import os
import re
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_CHECK = {"ok": None, "missing": [], "checked": 0.0}
ADDONS = ("reach.js", "reach-code.js", "reach-replies.js")


def page_hooks():
    """The strings the add-ons rely on, listed at the top of each add-on (// REACH-PAGE-HOOKS: [...])."""
    hooks = []
    for f in ADDONS:
        try:
            with open(os.path.join(HERE, "static", f), encoding="utf-8") as fh:
                for line in fh.read().splitlines()[:5]:
                    if line.startswith("// REACH-PAGE-HOOKS:"):
                        hooks += [(f, h) for h in json.loads(line.split(":", 1)[1])]
        except (OSError, ValueError):
            hooks.append((f, "(its hook list couldn't be read)"))
    return hooks


def page_self_test(get_upstream, log=print):
    """Fetch the chat page and its scripts from the model server and check every hook is still there.
    get_upstream(path) -> text. The result is kept in PAGE_CHECK for /reach/api/selftest and the page's banner."""
    try:
        index = get_upstream("/")
        text = index
        for src in re.findall(r'(?:src|href)="\.?/?(_app/[^"]+\.js)"', index):
            text += get_upstream("/" + src)
        missing = [f"{f}: {h}" for f, h in page_hooks() if h not in text]
        PAGE_CHECK.update(ok=not missing, missing=missing, checked=time.time())
        log("page self-test: " + ("all hooks found" if not missing else "MISSING " + ", ".join(missing)))
    except Exception as e:  # noqa: BLE001
        PAGE_CHECK.update(ok=None, missing=[f"(couldn't fetch the page: {e})"], checked=time.time())
    return PAGE_CHECK
