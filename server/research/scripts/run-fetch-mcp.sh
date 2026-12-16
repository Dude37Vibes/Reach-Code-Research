#!/bin/sh
# Launcher for the page-reading tool (mcp-server-fetch), used by llama-server (mcp.json).
# Lives in /scripts so it survives container updates; installs itself on first run.
V=/scripts/fetch-venv
if [ ! -x "$V/bin/mcp-server-fetch" ]; then
    echo "installing page-reading tool..." >&2
    /usr/local/bin/python3 -m venv "$V" >&2 || exit 1
    "$V/bin/pip" install --quiet --disable-pip-version-check mcp-server-fetch >&2 || exit 1
fi
# --ignore-robots-txt: pages are read on the user's request, not crawled
exec "$V/bin/mcp-server-fetch" --ignore-robots-txt --user-agent "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
