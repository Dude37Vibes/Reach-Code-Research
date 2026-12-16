"""PDF-reading tool for the local AI (MCP over stdio). Runs in /scripts/fetch-venv inside the research container."""
import io
import ipaddress
import socket
import urllib.parse

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError   # its message reaches the model (a ValueError shows only 'Error executing tool read')
from pypdf import PdfReader

mcp = MCPServer("pdf")
_cache: dict[str, PdfReader] = {}

# Keeps the PDF reader off this PC and the home network (the same rule as the gateway's netguard.py):
# every redirect hop is checked, and the connection goes to the address that was checked.
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
REFUSAL = "That address is on this PC or the home network, so it can't be opened."
BLOCKED_HOSTS = {"localhost", "host.docker.internal", "gateway.docker.internal", "kubernetes.docker.internal"}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".home", ".localdomain")


def _checked(url: str):
    """(parts, ip) for a public address, else None."""
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return None
    h = u.hostname.lower().rstrip(".")
    if h in BLOCKED_HOSTS or h.endswith(BLOCKED_SUFFIXES) or ("." not in h and ":" not in h):
        return None
    try:
        ips = [i[4][0].split("%")[0] for i in socket.getaddrinfo(h, u.port or (443 if u.scheme.lower() == "https" else 80),
                                                                 type=socket.SOCK_STREAM)]
        if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):
            return None
    except (OSError, UnicodeError, ValueError):
        return None
    return u, ips[0]


def _get(url: str) -> bytes:
    for _ in range(6):
        c = _checked(url)
        if not c:
            raise ToolError(REFUSAL)
        u, ip = c
        host = f"[{ip}]" if ":" in ip else ip
        target = urllib.parse.urlunsplit((u.scheme, host + (f":{u.port}" if u.port else ""), u.path or "/", u.query, ""))
        ext = {"sni_hostname": u.hostname} if u.scheme.lower() == "https" else {}
        with httpx.Client(timeout=120, follow_redirects=False) as client:   # certificate checked for the name (sni)
            req = client.build_request("GET", target, extensions=ext,
                                       headers={"User-Agent": UA, "Host": u.hostname + (f":{u.port}" if u.port else "")})
            r = client.send(req)
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
            url = urllib.parse.urljoin(url, r.headers["location"])
            continue
        if r.status_code >= 400:
            raise ToolError(f"The address answered with HTTP {r.status_code}: {url}")
        return r.content
    raise ToolError("Too many redirects.")


def _load(url: str) -> PdfReader:
    if url not in _cache:
        data = _get(url)
        _cache.clear()
        _cache[url] = PdfReader(io.BytesIO(data))
    return _cache[url]


@mcp.tool()
def read(url: str, start_page: int = 1, max_pages: int = 10) -> str:
    """Read the text of a PDF document from a URL (papers, manuals, reports, scanned books with a text layer).
    Returns pages start_page to start_page+max_pages-1 and the total page count.
    For long PDFs call again with a higher start_page to continue."""
    reader = _load(url)
    total = len(reader.pages)
    start = max(1, start_page)
    end = min(total, start + max(1, min(max_pages, 30)) - 1)
    parts = [f"PDF: {url}\nPages {start}-{end} of {total}\n"]
    for i in range(start - 1, end):
        text = (reader.pages[i].extract_text() or "").strip()
        parts.append(f"\n--- Page {i + 1} ---\n{text or '[no text on this page: it may be a scanned image]'}")
    if end < total:
        parts.append(f"\n\n[More pages remain: call again with start_page={end + 1}]")
    return "".join(parts)


if __name__ == "__main__":
    mcp.run()
