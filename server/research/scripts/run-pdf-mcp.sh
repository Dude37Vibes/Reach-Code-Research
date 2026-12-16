#!/bin/sh
# Launcher for the PDF-reading tool, used by llama-server (mcp.json).
# Shares /scripts/fetch-venv with the page reader.
. /scripts/install-readers.sh
exec "$V/bin/python" /scripts/pdf_mcp.py
