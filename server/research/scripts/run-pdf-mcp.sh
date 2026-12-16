#!/bin/sh
# Launcher for the PDF-reading tool, used by llama-server (mcp.json).
# Shares /scripts/fetch-venv with the page reader; installs pypdf on first run.
V=/scripts/fetch-venv
if ! "$V/bin/python" -c "import pypdf" 2>/dev/null; then
    echo "installing PDF reader..." >&2
    "$V/bin/pip" install --quiet --disable-pip-version-check pypdf >&2 || exit 1
fi
exec "$V/bin/python" /scripts/pdf_mcp.py
