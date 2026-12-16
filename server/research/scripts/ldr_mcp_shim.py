"""Starts the research MCP server (ldr-mcp) with smaller search results.

Some engines (Exa, Tavily) attach whole page text to every result. The chat's
web_search tool passed that raw copy (the internal `_full_result` field) to the
model, so one Exa search could add ~25,000 tokens and overflow the chat.

This keeps every result, title, link and snippet, and trims only long text
fields to an excerpt. The model can read any page in full with page_fetch.
"""
import functools
import json
import os
import sys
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


def _execute_search(query, engine, max_results, settings):
    out = _original(query, engine, max_results, settings)
    if isinstance(out, dict) and isinstance(out.get("results"), list):
        out["results"] = [_trim(r) for r in out["results"]]
    return out


server._execute_search = _execute_search


# --- Hide engines that cannot work here ---
# Tested one by one with real queries: these have no API key on this PC, are
# local-only, or returned nothing. Hiding them from the engine list (and from
# name checks) stops the model from wasting a step on them, in the chat, in
# research jobs and in the Reach App.
HIDDEN_ENGINES = {
    "brave", "mojeek", "github", "google_pse", "nasa_ads", "paperless",
    "scaleserp", "serpapi", "serply", "sofya", "tinyfish", "webz",
    "elasticsearch", "library", "semantic_scholar", "scotus_docket",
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
                '"searxng", "brave"', '"searxng", "serper", "tavily"')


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

if __name__ == "__main__":
    sys.exit(run_server())
