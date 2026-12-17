# Used by run-fetch-mcp.sh and run-pdf-mcp.sh. Both readers live in one folder and start together, and the PDF reader
# needs a library that comes with the page reader: so whichever is first installs both while the other waits.
V=/scripts/fetch-venv
exec 9>/tmp/reach-fetch-venv.lock
flock 9
WANT="mcp==2.3.0 mcp-server-fetch==2026.12.11 pypdf==7.4.0"
works() { [ -x "$V/bin/mcp-server-fetch" ] && "$V/bin/python" -c "import mcp_server_fetch, mcp.server.mcpserver, pypdf, httpx" 2>/dev/null; }
# readers from before versions were written down, and working: they stay
if [ ! -s "$V/reach-versions.txt" ] && works; then echo "$WANT" > "$V/reach-versions.txt"; fi
if ! works || [ "$(cat "$V/reach-versions.txt" 2>/dev/null)" != "$WANT" ]; then
    echo "installing the page and PDF readers..." >&2
    [ -x "$V/bin/pip" ] || /usr/local/bin/python3 -m venv "$V" >&2 || exit 1
    if "$V/bin/pip" install --quiet --disable-pip-version-check $WANT >&2; then
        echo "$WANT" > "$V/reach-versions.txt"
    fi
    works || exit 1     # without the internet, readers that are there and work are good enough
fi
exec 9>&-
