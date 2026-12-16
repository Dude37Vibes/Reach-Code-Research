# Used by run-fetch-mcp.sh and run-pdf-mcp.sh. Both readers live in one folder and start together, and the PDF reader
# needs a library that comes with the page reader: so whichever is first installs both while the other waits.
V=/scripts/fetch-venv
exec 9>/tmp/reach-fetch-venv.lock
flock 9
if [ ! -x "$V/bin/mcp-server-fetch" ] || ! "$V/bin/python" -c "import pypdf, mcp" 2>/dev/null; then
    echo "installing the page and PDF readers..." >&2
    [ -x "$V/bin/pip" ] || /usr/local/bin/python3 -m venv "$V" >&2 || exit 1
    "$V/bin/pip" install --quiet --disable-pip-version-check mcp-server-fetch pypdf >&2 || exit 1
fi
exec 9>&-
