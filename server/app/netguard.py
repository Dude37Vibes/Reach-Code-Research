"""Keeps Reach's tools off this PC and the home network. Standard library only.

url_allowed(url) is True only for http(s) addresses whose host name resolves to public internet addresses.
check_redirects(url) follows a few redirects without fetching the pages, refusing if any hop is not allowed.
"""
import paths  # noqa: E402
import http.client, ipaddress, os, socket, ssl, time, urllib.error, urllib.parse

BLOCKED_HOSTS = {"localhost", "host.docker.internal", "gateway.docker.internal", "kubernetes.docker.internal"}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".home", ".localdomain")
REFUSAL = "That address is on this PC or the home network, so it can't be opened."

LOG_FILE = os.path.join(paths.DATA, "gateway.log")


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


def _checked_ips(u):
    """Resolve the host once and return the addresses to connect to, or [] if any of them is not public."""
    if not url_allowed(urllib.parse.urlunsplit(u)):
        return []
    try:
        ips = [i[4][0].split("%")[0] for i in socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme.lower() == "https" else 80),
                                                                 type=socket.SOCK_STREAM)]
        return list(dict.fromkeys(ips)) if all(ipaddress.ip_address(ip).is_global for ip in ips) else []
    except (OSError, UnicodeError, ValueError):
        return []


def _first(ips, port, timeout):
    """A connection to the first address that answers."""
    for i, ip in enumerate(ips):
        try:
            return socket.create_connection((ip, port), timeout)
        except OSError:
            if i == len(ips) - 1:
                raise


def _path(u):
    """Path and query with spaces and other letters percent-encoded; %XX that is there stays."""
    return urllib.parse.quote((u.path or "/") + ("?" + u.query if u.query else ""), safe="%/:=&?~#+!$,;'@()*[]")


def _location(r):
    """Where a redirect points to, or None."""
    loc = r.getheader("Location") if r.status in (301, 302, 303, 307, 308) else None
    try:
        return loc.encode("latin-1").decode("utf-8") if loc else None     # http.client reads headers as Latin-1
    except UnicodeError:
        return loc


def _open(u, ips, timeout):
    return (_PinnedHTTPS if u.scheme.lower() == "https" else _PinnedHTTP)(u.hostname, ips, u.port, timeout=timeout)


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, ips, port=None, timeout=40):
        super().__init__(host, port, timeout=timeout)
        self._ips = ips

    def connect(self):
        self.sock = _first(self._ips, self.port, self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ips, port=None, timeout=40):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ips = ips

    def connect(self):
        sock = _first(self._ips, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)   # certificate checked for the name


def safe_get(url, headers=None, limit=20_000_000, timeout=40, hops=5):
    """GET a public address (second layer behind the gateway's check). Every redirect hop is checked,
    and the connection goes to the address that was checked, so a name can't switch to a local address in between.
    Returns (data, content_type, final_url). Raises Refused, ValueError (too large), or OSError/HTTPException."""
    for _ in range(hops + 1):
        u = urllib.parse.urlsplit(str(url).strip())
        if u.scheme.lower() not in ("http", "https") or not u.hostname:
            raise Refused(REFUSAL)
        ips = _checked_ips(u)
        if not ips:
            _log(f"refused {u.scheme}://{(u.hostname or '')[:60]}:{u.port or ''}")
            raise Refused(REFUSAL)
        conn = _open(u, ips, timeout)
        try:
            conn.request("GET", _path(u), headers=dict(headers or {}))
            r = conn.getresponse()
            if _location(r):
                url = urllib.parse.urljoin(url, _location(r))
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


def check_redirects(url, hops=5, timeout=8, seen=None, stop=None):
    """Return None if url and every redirect after it are allowed, else the refusal text.
    Network trouble here is not a refusal: the tool itself then reports what went wrong.
    seen (a dict) gets the last address, its status and its Retry-After.
    stop(address), asked before each redirect is followed, returns the text to stop with, or None."""
    for n in range(hops + 1):
        try:
            u = urllib.parse.urlsplit(str(url).strip())
            u.port  # noqa: B018      raises for a port that isn't one
        except ValueError:
            return REFUSAL
        if not url_allowed(url):
            return REFUSAL
        said = stop(url) if stop and n else None
        if said:
            return said
        conn = None
        try:
            ips = _checked_ips(u)
            if not ips:
                return REFUSAL
            conn = _open(u, ips, timeout)
            conn.request("GET", _path(u), headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36",
                                                   "Accept": "*/*", "Range": "bytes=0-0"})
            r = conn.getresponse()
            loc = _location(r)
            if seen is not None:
                seen.update(url=url, status=r.status, retry_after=r.getheader("Retry-After"))
        except (OSError, http.client.HTTPException, ValueError):
            return None
        finally:
            if conn:
                conn.close()
        if not loc:
            return None
        url = urllib.parse.urljoin(url, loc)
    return "That address redirects too many times, so it isn't opened."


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
