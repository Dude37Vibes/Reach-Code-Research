"""Starts the research MCP server (ldr-mcp) with smaller search results.

Some engines attach whole page text to every result. The chat's web_search tool
passed that raw copy (the internal `_full_result` field) to the model, so one
search could add ~25,000 tokens and overflow the chat.

This keeps every result, title, link and snippet, and trims only long text
fields to an excerpt. The model can read any page in full with page_fetch.
"""
import functools
import json
import os
import sys
import threading
import time

import local_deep_research.mcp.server as server
from local_deep_research.mcp import run_server

EXCERPT_CHARS = 1500
NOTE = " [...trimmed; read the full page with page_fetch]"


def _cut(text):
    return text[:EXCERPT_CHARS] + NOTE if len(text) > EXCERPT_CHARS else text


def _trim(result):
    """One result: keep its small fields, and one page excerpt instead of several copies."""
    if not isinstance(result, dict):
        return result
    out, excerpt = {}, None
    for key, value in result.items():
        if key == "_full_result" and isinstance(value, dict):
            # raw copy from the engine: keep small extras (date, score, author...), one long text
            for k2, v2 in value.items():
                if isinstance(v2, str) and len(v2) > 300:
                    excerpt = excerpt or v2
                elif isinstance(v2, (str, int, float, bool)) and k2 not in result:
                    out.setdefault(k2, v2)
            continue
        out[key] = _cut(value) if isinstance(value, str) else value
    if excerpt and "full_content" not in out:
        out["excerpt"] = _cut(excerpt)
    return out


_original = server._execute_search


_here = threading.local()        # of the search or page this thread is at

# What the reasons mean that SearXNG gives for an engine without an answer
_BLOCKED = ("captcha", "denied", "too many", "suspended", "forbidden", "429", "403")


def _execute_search(query, engine, max_results, settings):
    _here.silent = []
    out = _original(query, engine, max_results, settings)
    if isinstance(out, dict) and isinstance(out.get("results"), list):
        out["results"] = [_trim(r) for r in out["results"]]
        if not out["results"] and out.get("status") == "success":
            out["note"] = _nothing(_here.silent)
    return out


def _nothing(silent):
    """Why a search found nothing, and what to do now."""
    blocked = [e for e, why in silent if any(b in why.lower() for b in _BLOCKED)]
    other = [f"{e} ({why})" for e, why in silent if e not in blocked]
    said = []
    if blocked:
        said.append("these search engines refused to answer for now: " + ", ".join(blocked))
    if other:
        said.append("these didn't answer: " + ", ".join(other))
    if said:
        return ("Nothing came back, but that doesn't show there is nothing: " + "; ".join(said) + ". Don't repeat this search. Use a "
                "fitting specialist source (another engine of web_search, or sources_search), or tell the user that the web search was limited.")
    return ("No hits: the search engines answered and found nothing for these words. Try once with other or fewer words, "
            "or use a fitting specialist source (another engine of web_search, or sources_search).")


def _watch_engines():
    """Keeps which of SearXNG's engines gave no answer, with the reason: [[name, reason], ...]."""
    from local_deep_research.web_search_engines.engines.search_engine_searxng import SearXNGSearchEngine
    parse = SearXNGSearchEngine._parse_json_results

    @functools.wraps(parse)
    def parsed(self, response, *args, **kwargs):
        try:
            _here.silent = [(str(x[0]), str(x[1])) for x in response.json().get("unresponsive_engines") or []]
        except (ValueError, AttributeError, IndexError, TypeError, KeyError):
            pass
        return parse(self, response, *args, **kwargs)

    SearXNGSearchEngine._parse_json_results = parsed


try:
    _watch_engines()
except (ImportError, AttributeError) as e:      # another version of the research tool: empty searches give no reason
    print("reasons for empty searches are off:", e, file=sys.stderr)


server._execute_search = _execute_search


# --- Hide engines that cannot work here ---
# These need a key, are local-only, or returned nothing when tested. Hiding them from the engine list (and from
# name checks) stops the model from wasting a step on them, in the chat, in
# research jobs and in the Reach App.
HIDDEN_ENGINES = {
    "brave", "mojeek", "github", "google_pse", "nasa_ads", "paperless",
    "scaleserp", "serpapi", "serply", "sofya", "tinyfish", "webz",
    "elasticsearch", "library", "semantic_scholar", "scotus_docket",
    "tavily", "serper", "exa",
}

import local_deep_research.web_search_engines.search_engines_config as _sec

_original_search_config = _sec.search_config


def _search_config(*args, **kwargs):
    config = _original_search_config(*args, **kwargs)
    if isinstance(config, dict):
        return {k: v for k, v in config.items() if k not in HIDDEN_ENGINES}
    return config


_sec.search_config = _search_config


def _fix_descriptions():
    """The tool descriptions name "brave" as an example; name working engines instead."""
    try:
        tools = server.mcp._tool_manager._tools
    except AttributeError:
        return
    for tool in tools.values():
        if tool.description:
            tool.description = tool.description.replace(
                '"searxng", "brave"', '"searxng", "wikipedia"')


_fix_descriptions()

# --- Progress of long research runs ---
# Each search and page is noted in a small file as it starts; the Reach page shows it (app/depth.py reads it).
PROGRESS = "/scripts/progress.json"
_done = {"searches": 0, "pages": 0}
_opened = []            # [time, address] of the pages read, the newest 300: the server marks sources nobody opened


_now = {}


def _note(kind, where, what):
    _done[kind] += 1
    _now.update(kind=kind, where=where, what=str(what)[:200])
    _save()


def _save():
    try:
        with open(PROGRESS + ".tmp", "w", encoding="utf-8") as f:
            json.dump({**_done, **_now, "at": time.time(), "opened": _opened[-300:]}, f)
        os.replace(PROGRESS + ".tmp", PROGRESS)
    except OSError:
        pass


def _watch_progress():
    from local_deep_research.content_fetcher.fetcher import ContentFetcher
    from local_deep_research.web_search_engines.search_engine_base import BaseSearchEngine

    search, fetch = BaseSearchEngine.run, ContentFetcher.fetch

    @functools.wraps(search)
    def run(self, query, *args, **kwargs):
        _note("searches", getattr(self, "_engine_name", "") or "searxng", query)
        return search(self, query, *args, **kwargs)

    @functools.wraps(fetch)
    def fetch_page(self, url, *args, **kwargs):
        _note("pages", "", url)
        got = fetch(self, url, *args, **kwargs)
        if isinstance(got, dict) and got.get("status") == "success" and got.get("content"):
            _opened.append([time.time(), str(url)])
            _save()
        return got

    BaseSearchEngine.run, ContentFetcher.fetch = run, fetch_page


try:
    _watch_progress()
except (ImportError, AttributeError) as e:      # another version of the research tool: no progress, everything else works
    print("progress notes are off:", e, file=sys.stderr)

# --- Page visits in deep research: one visit in two seconds to the same site, and none while a site wants a rest ---
def _pace_visits():
    import pace
    from local_deep_research.content_fetcher.fetcher import ContentFetcher
    from local_deep_research.security.safe_requests import SafeSession

    fetch, request = ContentFetcher.fetch, SafeSession.request

    class NotNow(ValueError):
        pass

    @functools.wraps(fetch)
    def fetch_page(self, url, *args, **kwargs):
        _here.visited, _here.no = set(), None
        try:
            got = fetch(self, url, *args, **kwargs)
            if _here.no and isinstance(got, dict) and got.get("status") == "error":
                got["error"] = _here.no
            return got
        finally:
            _here.visited = None

    @functools.wraps(request)
    def paced(self, method, url, *args, **kwargs):
        visited = getattr(_here, "visited", None)
        if visited is None:                     # a search, not a page
            return request(self, method, url, *args, **kwargs)
        site = pace.key(url)
        if site not in visited or pace.resting(url):
            visited.add(site)
            if pace.wait(url):
                _here.no = f"{site} asked Reach to slow down, or many of its pages are waiting already: not read"
                raise NotNow(_here.no)
        got = request(self, method, url, *args, **kwargs)
        if pace.key(got.url) != site:
            pace.note(got.url)
        rest = got.headers.get("Retry-After")
        if got.status_code == 429 or got.status_code == 503 and rest:
            pace.slow(got.url, rest)
        elif got.ok:
            pace.fine(got.url)
        return got

    ContentFetcher.fetch, SafeSession.request = fetch_page, paced


try:
    _pace_visits()
except (ImportError, AttributeError) as e:
    print("paced page visits are off:", e, file=sys.stderr)

if __name__ == "__main__":
    sys.exit(run_server())
