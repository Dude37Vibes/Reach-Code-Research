#!/bin/sh
# Launcher for the Local Deep Research MCP server, used by llama-server (mcp.json).
# Reinstalls the optional "mcp" library if a container update removed it.
# Everything except the MCP protocol itself goes to stderr, so stdout stays clean.
if ! /install/.venv/bin/python -c "import mcp" 2>/dev/null; then
    echo "installing mcp library..." >&2
    /usr/local/bin/pip --python /install/.venv/bin/python install --quiet --disable-pip-version-check "mcp[cli]==1.30.0" >&2 || exit 1
fi
# SearXNG searches general web results only: its "it", "science" and "q&a" engines (Docker Hub, MDN...)
# matched single words and flooded results with junk. arXiv, PubMed, Stack Exchange etc. are separate engines.
export LDR_SEARCH_ENGINE_WEB_SEARXNG_DEFAULT_PARAMS_CATEGORIES='["general"]'
# Read SearXNG's JSON answer instead of scraping its web page (JSON is enabled in searxng/settings.yml)
export LDR_SEARCH_ENGINE_WEB_SEARXNG_DEFAULT_PARAMS_RESULT_FORMAT=json
# Pages are read only through the fetch that ldr_mcp_shim.py paces: no page texts during a search, no browser of its own
export LDR_SEARCH_SNIPPETS_ONLY=true
export LDR_WEB_ENABLE_JAVASCRIPT_RENDERING=false
# Start through the shim, which trims page text attached to search results (keeps every result)
exec /install/.venv/bin/python /scripts/ldr_mcp_shim.py
