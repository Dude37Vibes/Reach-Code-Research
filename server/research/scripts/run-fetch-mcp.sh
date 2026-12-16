#!/bin/sh
# Launcher for the page-reading tool (mcp-server-fetch), used by llama-server (mcp.json).
# Lives in /scripts so it survives container updates.
. /scripts/install-readers.sh
# --ignore-robots-txt: pages are read on the user's request, not crawled
exec "$V/bin/mcp-server-fetch" --ignore-robots-txt --user-agent "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
