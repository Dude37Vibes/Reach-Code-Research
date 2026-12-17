"""Visits to websites: spaced out, remembered, and stopped for a while when a site asks for it (standard library only).

  wait()             a site is visited at most once every two seconds; different sites never wait for each other
  slow() / fine()    a site that answers "too many requests" is left alone until the time it names
  Part               the text of a page is kept for half an hour, so its next part, or the same page again, is no new visit
Nothing is written to disk, and there is no second way around a site that said no.
"""
import collections
import email.utils
import json
import math
import re
import threading
import time
import urllib.parse

GAP, LONGEST_WAIT = 2.0, 20
FIRST_REST, MOST_REST, LONGEST_REST = 60, 3600, 24 * 3600
KEEP, MOST_PAGES, MOST_BYTES = 30 * 60, 200, 50_000_000
WHOLE = 999_999            # the most the page reader gives at once

_lock = threading.Lock()
_sites = {}                # host -> {"next": when it may be visited again, "until": end of a rest it asked for, "row": rests in a row}
_pages = collections.OrderedDict()      # (user, address, raw, block) -> (when, head, text, more)
_size = 0


def key(url):
    """The host of an address, without "www."."""
    try:
        host = (urllib.parse.urlsplit(str(url).strip()).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _site(k, now):
    if len(_sites) > 2000:
        for old in [h for h, s in _sites.items() if s["next"] < now and s["until"] + MOST_REST < now]:
            del _sites[old]
    return _sites.setdefault(k, {"next": 0, "until": 0, "row": 0})


def _resting(k, s):
    day = "" if time.localtime(s["until"])[:3] == time.localtime()[:3] else "%d %b "
    return (f"{k} asked Reach to slow down until {time.strftime(day + '%H:%M', time.localtime(s['until'] + 59))}. "
            "Use another source, and tell the user this site was not read.")


def wait(url, gone=None):
    """Waits for this site's turn. None when it may be visited now, else the text to answer with instead."""
    k = key(url)
    with _lock:
        now = time.time()
        s = _site(k, now)
        if s["until"] > now:
            return _resting(k, s)
        at = max(now, s["next"])
        if at - now > LONGEST_WAIT:
            return f"Many pages of {k} are already waiting; use another source or try again in {math.ceil(at - now)} seconds."
        s["next"] = at + GAP
    while at > time.time():
        if gone and gone():
            return "Stopped."
        time.sleep(min(.25, max(0, at - time.time())))
    with _lock:
        return _resting(k, s) if s["until"] > time.time() else None


def resting(url):
    """The site asked for a rest that isn't over yet."""
    return refusal(url) is not None


def refusal(url):
    """The text to answer with when the site asked for a rest that isn't over yet, else None. Waits for nothing."""
    k = key(url)
    with _lock:
        s = _sites.get(k)
        return _resting(k, s) if s and s["until"] > time.time() else None


def note(url):
    """This site was visited just now, by way of a redirect."""
    with _lock:
        now = time.time()
        s = _site(key(url), now)
        s["next"] = max(s["next"], now + GAP)


def slow(url, retry_after=None):
    """The site asked for a rest. Returns the text to answer with."""
    seconds = None
    if retry_after:
        try:
            seconds = float(retry_after)
        except ValueError:
            try:
                seconds = email.utils.parsedate_to_datetime(retry_after).timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                pass
    k = key(url)
    with _lock:
        now = time.time()
        s = _site(k, now)
        if seconds is None or not math.isfinite(seconds):
            seconds = min(MOST_REST, FIRST_REST * 2 ** min(s["row"], 10))
            s["row"] += 1
        s["until"] = max(s["until"], now + min(LONGEST_REST, max(1, seconds)))
        return _resting(k, s)


def fine(url):
    """The site answered as it should."""
    with _lock:
        s = _sites.get(key(url))
        if s:
            s["row"] = 0


class Part:
    """One call of the page reader: which part of which page is wanted."""

    def __init__(self, user, params):
        self.url = urllib.parse.urldefrag(str(params["url"]).strip())[0]
        self.start, self.length, self.raw = int(params.get("start_index") or 0), int(params.get("max_length") or 5000), params.get("raw") is True
        if not self.url or self.start < 0 or not 0 < self.length <= WHOLE:
            raise ValueError
        self.block = self.start // WHOLE
        self.id = (user, self.url, self.raw, self.block)
        with _lock:
            self.page = _pages.get(self.id)
            if self.page and time.time() - self.page[0] > KEEP:
                self.page = None
        self.known = bool(self.page)

    def whole(self, params):
        """The call that loads the whole page (or the whole block of a very long one)."""
        return {**params, "start_index": self.block * WHOLE, "max_length": WHOLE}

    def take(self, text):
        """Remembers what the reader answered; returns the part that was asked for, in the reader's own form."""
        global _size
        m = re.match(r"((?:[^\n]*\n)?Contents of [^\n]*:\n)", text)
        if not m:
            return text
        head, body = m.group(1), text[m.end():]
        more = re.search(r"\n\n<error>Content truncated\. [^\n]*</error>$", body)
        if more:
            body = body[:more.start()]
        self.page = (time.time(), head, body, bool(more))
        with _lock:
            old = _pages.pop(self.id, None)
            _size += len(body.encode("utf-8", "replace")) - (len(old[2].encode("utf-8", "replace")) if old else 0)
            _pages[self.id] = self.page
            while _pages and (len(_pages) > MOST_PAGES or _size > MOST_BYTES or time.time() - next(iter(_pages.values()))[0] > KEEP):
                _size -= len(_pages.popitem(last=False)[1][2].encode("utf-8", "replace"))
        return self.text()

    def text(self):
        at, head, body, more = self.page
        s = self.start - self.block * WHOLE
        piece = body[s:s + self.length]
        if not piece:
            out = "<error>No more content available.</error>"
        else:
            out = piece
            if s + len(piece) < len(body) or more:
                out += (f"\n\n<error>Content truncated. Call the fetch tool with a start_index of {self.start + len(piece)} "
                        "to get more content.</error>")
        return head + out + (f"\n\n(Loaded at {time.strftime('%H:%M', time.localtime(at))}; open it in the browser for a fresh copy.)" if self.known else "")

    def answer(self):
        return json.dumps({"plain_text_response": self.text()}).encode("utf-8")
