"""Keeps Reach's tools off this PC and the home network (update list 4, B2). Standard library only.

url_allowed(url) is True only for http(s) addresses whose host name resolves to public internet addresses.
check_redirects(url) follows a few redirects without fetching the pages, refusing if any hop is not allowed.
"""
import paths  # noqa: E402
import http.client, ipaddress, json, os, socket, ssl, time, urllib.error, urllib.parse

BLOCKED_HOSTS = {"localhost", "host.docker.internal", "gateway.docker.internal", "kubernetes.docker.internal"}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".home", ".localdomain")
REFUSAL = "That address is on this PC or the home network, so it can't be opened."

# Test-only exception for the quality test set (update list 4, C1): ONE exact host and port, with an end time.
# Written and removed by a test runner; ignored once it has expired, so a crashed run can't leave it open.
ALLOW_FILE = os.path.join(paths.DATA, "netguard-allow.json")
LOG_FILE = os.path.join(paths.DATA, "gateway.log")


def _test_allowed(u):
    try:
        with open(ALLOW_FILE, encoding="utf-8") as f:
            a = json.load(f)
        port = u.port or (443 if u.scheme.lower() == "https" else 80)
        if (u.hostname or "").lower() == str(a["host"]).lower() and port == int(a["port"]) and time.time() < float(a["until"]):
            _log(f"test allow-list used: {u.scheme}://{u.hostname}:{port}{u.path[:80]} (until {time.strftime('%H:%M', time.localtime(float(a['until'])))})")
            return True
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return False


def _log(text):
    line = time.strftime("%H:%M:%S") + " netguard " + text + "\n"
    for path in (LOG_FILE, LOG_FILE.replace("gateway.log", "netguard.log")):
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
            return
        except OSError:
            continue


def url_allowed(url):
    try:
        u = urllib.parse.urlsplit(str(url).strip())
    except ValueError:
        return False
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return False
    if os.path.exists(ALLOW_FILE) and _test_allowed(u):
        return True
    h = u.hostname.lower().rstrip(".")
    if h in BLOCKED_HOSTS or h.endswith(BLOCKED_SUFFIXES) or "." not in h and ":" not in h:
        return False                     # single-label names (a PC on the network, the router) are local
    try:
        infos = socket.getaddrinfo(h, None)
    except (OSError, UnicodeError):
        return False
    try:
        return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)
    except ValueError:
        return False


class Refused(Exception):
    """safe_get refused an address (this PC or the home network)."""


def _checked_ip(u):
    """Resolve the host once and return one address to connect to, or None if any address is not public.
    The test allow-list (above) lets its one host and port through."""
    if not url_allowed(urllib.parse.urlunsplit(u)):
        return None
    try:
        ips = [i[4][0].split("%")[0] for i in socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80),
                                                                 type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        return None
    if not ips:
        return None
    if os.path.exists(ALLOW_FILE) and _test_allowed(u):
        return ips[0]
    try:
        return ips[0] if all(ipaddress.ip_address(ip).is_global for ip in ips) else None
    except ValueError:
        return None


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, ip, port=None, timeout=40):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, port=None, timeout=40):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)   # certificate checked for the name


def safe_get(url, headers=None, limit=20_000_000, timeout=40, hops=5):
    """GET a public address (second layer behind the gateway's check, merge fix 5). Every redirect hop is checked,
    and the connection goes to the address that was checked, so a name can't switch to a local address in between.
    Returns (data, content_type, final_url). Raises Refused, ValueError (too large), or OSError/HTTPException."""
    for _ in range(hops + 1):
        u = urllib.parse.urlsplit(str(url).strip())
        if u.scheme.lower() not in ("http", "https") or not u.hostname:
            raise Refused(REFUSAL)
        ip = _checked_ip(u)
        if not ip:
            _log(f"refused {u.scheme}://{(u.hostname or '')[:60]}:{u.port or ''}")
            raise Refused(REFUSAL)
        cls = _PinnedHTTPS if u.scheme.lower() == "https" else _PinnedHTTP
        conn = cls(u.hostname, ip, u.port, timeout=timeout)
        try:
            path = (u.path or "/") + ("?" + u.query if u.query else "")
            conn.request("GET", path, headers=dict(headers or {}))
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urllib.parse.urljoin(url, r.getheader("Location"))
                continue
            if r.status >= 400:   # the same error urllib gives, so callers that check e.code keep working
                raise urllib.error.HTTPError(url, r.status, r.reason, r.msg, None)
            data = r.read(limit + 1)
            if len(data) > limit:
                raise ValueError(f"The file is larger than {limit // 1_000_000} MB.")
            return data, r.getheader("Content-Type", "") or "", url
        finally:
            conn.close()
    raise OSError("Too many redirects.")


def check_redirects(url, hops=5, timeout=8):
    """Return None if url and every redirect after it are allowed, else the refusal text.
    Network trouble here is not a refusal: the tool itself then reports what went wrong."""
    for _ in range(hops + 1):
        if not url_allowed(url):
            return REFUSAL
        u = urllib.parse.urlsplit(url)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        try:
            if u.scheme == "https":
                conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=timeout, context=ssl.create_default_context())
            else:
                conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
            conn.request("GET", path, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36",
                                               "Accept": "*/*", "Range": "bytes=0-0"})
            r = conn.getresponse()
            loc = r.getheader("Location") if r.status in (301, 302, 303, 307, 308) else None
            conn.close()
        except (OSError, http.client.HTTPException, ValueError):
            return None
        if not loc:
            return None
        url = urllib.parse.urljoin(url, loc)
    return None


def local_addresses():
    """This PC's own IPv4 addresses and the matching .1 router address, for the browser's blocked-origins list.
    Found at start (nothing about the network is stored in the program)."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                found.add(ip)
                found.add(".".join(ip.split(".")[:3] + ["1"]))
    except OSError:
        pass
    return sorted(found)
