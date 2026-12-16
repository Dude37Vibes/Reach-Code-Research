"""What an answer's sources are worth: Reach's own count, not the model's word.

The server knows which pages were really opened in a chat (opened.jsonl in its notebook) and which addresses were only
seen in search results. While an answer to a web question goes out, every link in it is compared with that:
  opened and read              the link stays as it is
  only seen in results         "not opened" is added to the link
  seen nowhere                 "unchecked address" is added
Percentages and amounts of money that stand in nothing the model was given are listed under the answer.
A claim of high confidence that the opened pages don't carry is left out, and one counted line goes under the answer.
Only the links and the claims about itself are touched, never what the answer says about its subject.
"""
import json
import os
import re
import urllib.parse

import nbcore

URL = r"https?://[^\s)\]>\"'`|]+"
PIECES = re.compile(r"(?P<code>`[^`\n]*`)|(?P<link>!?\[(?P<text>[^\]\n]*)\]\((?P<to>https?://(?:[^\s()]|\([^\s()]*\))+)(?P<title>\s+\"[^\"\n]*\")?\))"
                    r"|(?P<auto><(?P<autourl>" + URL + r")>)|(?P<bare>" + URL + ")", re.I)
OPEN_LINK = re.compile(r"!?\[[^\]\n]*$|\[[^\]\n]*\]\([^)\n]*$|<?https?://\S*$|`[^`\n]*$", re.I)
END = re.compile(r"\n|(?<=[.!?])[)\"'*_]*[ \t]+")
_N = r"\d[\d,]*(?:\.\d+)?"
FIGURE = re.compile(rf"(?<![\w.])(?:(?P<a>{_N})\s?%?\s?(?:-|–|—|to|and)\s?)?(?P<b>{_N})\s?%|[$€£]\s?(?P<m>{_N})(?:\s?(?:-|–|—|to)\s?[$€£]?(?P<n>{_N}))?")
LABELS = {"seen": "not opened", "unknown": "unchecked address"}
HAS_LABEL = re.compile(r"\s*(?:·\s*)?\(?(?:not opened|unchecked address)\)?\s*$")

_SURE = r"(?:(?:very|quite|extremely|fairly) )?(?:high|strong)\b"
CLAIM = re.compile(r"^\W*(?:(?:my|overall|general) )*(?:level of )?confidence(?: level)?\b\W{0,8}(?:(?:is|in [^.:|]{1,60} is|here is)\W+)?" + _SURE
                   + r"|^\W*(?:(?:very|quite) )?high(?:ly)?[- ]confiden(?:ce|t)\b", re.I)
HEADING = re.compile(r"^\s*(?:#+\s*|\*\*\s*)(?:overall )?confidence\b[^.|]{0,30}$", re.I)
HIGH = re.compile(r"^\W*" + _SURE, re.I)
SURE_THAT = re.compile(r"\bI(?:'m|’m| am) (?:(?:very|highly|quite|fully|completely) )?(?:confident|certain|sure) (?:that )?", re.I)
WITH = re.compile(r",?\s*\bwith (?:(?:very|a) )?high (?:degree of )?confidence\b", re.I)
OFFICIAL = re.compile(r",?\s*\b(?:all )?(?:based on|sourced from|taken from|drawn from|straight from|verified (?:against|on|with|from)|confirmed (?:by|on|against|from))"
                      r" (?:(?:their|the|each|its|all|own|respective|site's) )*official\b[^.,:;()\n]{0,60}", re.I)
FAILED = re.compile(r"\s*(?:error\b|failed\b|the address answered with http|too many redirects|the (?:quick search|user) )", re.I)
WALL = re.compile(r"just a moment\.\.\.|enable javascript and cookies|verify(?:ing)? (?:that )?you are (?:a )?human|attention required! \| cloudflare"
                  r"|checking your browser|<title>access denied|you don't have permission to access|unusual traffic from your", re.I)


def core(url):
    """One page, one form: without scheme, www., fragment, tracking and a last slash."""
    u = (url or "").strip().rstrip(".,;:!?*_").split("#")[0]
    u = re.sub(r"^https?://(?:www\.)?", "", u, flags=re.I)
    path, _, query = u.partition("?")
    query = "&".join(q for q in query.split("&") if q and not re.match(r"(?:utm_|fbclid|gclid|ref=)", q, re.I))
    path = urllib.parse.unquote(path).rstrip("/").lower()
    m = re.match(r"arxiv\.org/(?:abs|pdf|html)/([\w./-]+?)(?:v\d+)?(?:\.pdf)?$", path)
    return ("arxiv.org/" + m.group(1) if m else path) + ("?" + query.lower() if query else "")


def said(raw):
    """(what a tool answered, True when it is an error), from the raw response of the tool service."""
    try:
        j = json.loads(raw)
    except ValueError:
        return raw, False
    if isinstance(j, dict) and j.get("error"):
        return str(j["error"]), True
    if isinstance(j, dict) and isinstance(j.get("plain_text_response"), str):
        return j["plain_text_response"], False
    return raw, False


def failed(raw):
    """True when a page tool's raw answer means the page wasn't read: an error, nothing, or only a "are you human" page."""
    text, error = said(raw or "")
    text = text.strip()
    return error or bool(FAILED.match(text)) or len(text) < 20 or len(text) < 2500 and bool(WALL.search(text))


def _plain(number):
    n = number.replace(",", "")
    return n.rstrip("0").rstrip(".") if "." in n else n


class Sources:
    """What is known about addresses in one chat, at the moment an answer starts."""

    def __init__(self, folder, msgs, text_of):
        self.read, self.seen, self.given, fetched = set(), set(), set(), set()
        try:
            for r in nbcore.read_jsonl(os.path.join(folder, "opened.jsonl")):
                if not r.get("failed"):
                    self.read.add(core(r.get("url")))
                    if r.get("tool") == "page_fetch":
                        fetched.add(core(r.get("url")))
                    old = re.match(r"https?://web\.archive\.org/web/[^/]+/(https?://.+)", r.get("url") or "", re.I)
                    if old:
                        self.read.add(core(old.group(1)))       # the page itself, as it was saved
            for s in nbcore.read_jsonl(os.path.join(folder, "searches.jsonl")):
                self.seen.update(core(r.get("link")) for r in s.get("results") or [] if isinstance(r, dict) and r.get("link"))
        except (OSError, ValueError):                           # an unreadable log doesn't end an answer
            pass
        for m in msgs or []:
            if isinstance(m, dict) and m.get("role") in ("tool", "user"):
                (self.given if m["role"] == "user" else self.seen).update(core(u) for u in re.findall(URL, text_of(m.get("content")) or "", re.I))
        self.web = bool(self.read or self.seen)
        given = [text_of(m.get("content")) or "" for m in msgs or [] if isinstance(m, dict) and m.get("role") in ("tool", "user")]
        here = {core(m.group(1)) for m in (re.match(r"Contents of (https?://\S+?):?\n", t) for t in given) if m}
        # after a long chat was summarized the pages' text is gone, so figures can't be checked
        self.numbers = {_plain(n) for t in given for n in re.findall(_N, t)} if given and fetched <= here else None
        self.figures = {}
        self.cited = {}                                         # core -> read, seen or unknown

    def judge(self, url):
        c = core(url)
        if c in self.read:
            kind = "read"
        elif c in self.given or re.match(r"polyhaven\.com(?:/a/|$)", c):     # the user's own link; Poly Haven's credit and asset links
            return "given"
        else:
            kind = "seen" if c in self.seen else "unknown"
        self.cited[c] = kind
        return kind

    def count(self, kind):
        return sum(1 for k in self.cited.values() if k == kind)

    # ---- the text of an answer, whole lines or sentences at a time
    def _piece(self, m):
        if m.group("code") or (m.group("link") or "").startswith("!"):
            return m.group(0)
        if m.group("link"):
            label = LABELS.get(self.judge(m.group("to")))
            text = HAS_LABEL.sub("", m.group("text"))
            return f"[{text}{' · ' if text else ''}{label}]({m.group('to')}{m.group('title') or ''})" if label else f"[{text}]({m.group('to')}{m.group('title') or ''})"
        url = m.group("autourl") or m.group("bare")
        label = LABELS.get(self.judge(url))
        if not label:
            return m.group(0)
        tail = "" if m.group("auto") else url[len(url.rstrip(".,;:!?*_")):]
        return (m.group(0)[:len(m.group(0)) - len(tail)] if tail else m.group(0)) + f" ({label})" + tail

    def _claims(self, s, after_heading):
        weak = not self.count("read") or self.count("seen") or self.count("unknown")
        if weak and (CLAIM.match(s) or after_heading and HIGH.match(s)):
            return "See the line at the end for what was read.\n" if after_heading else "\n" if s.endswith("\n") else ""
        t = OFFICIAL.sub("", s)
        if t != s:
            t = re.sub(r"^(\s*)[,:;]\s*", r"\1", t)
        if weak:
            t = WITH.sub("", SURE_THAT.sub("", t))
        if t != s:
            t = re.sub(r"^(\W*)([a-z])", lambda m: m.group(1) + m.group(2).upper(), t, count=1) if re.match(r"\W*[A-Z]", s) else t
        return t

    def text(self, s, state):
        out = []
        for line in s.splitlines(keepends=True):
            if re.match(r"\s*(?:```|~~~)", line):
                state["fence"] = not state.get("fence")
            elif not state.get("fence"):
                if self.numbers is not None:
                    for m in FIGURE.finditer(PIECES.sub(" ", line)):
                        if any(n and _plain(n) not in self.numbers for n in m.groups()):
                            self.figures.setdefault(re.sub(r"\s", "", m.group(0)), 1)
                line = PIECES.sub(self._piece, line)
                parts, at = [], 0
                for m in END.finditer(line):
                    if not OPEN_LINK.search(line[:m.end()].rstrip("\n ")) or m.group(0) == "\n":
                        parts.append(line[at:m.end()])
                        at = m.end()
                parts.append(line[at:])
                line = ""
                for p in parts:
                    if p.strip():
                        line += self._claims(p, state.get("heading"))
                        state["heading"] = bool(HEADING.match(p.strip()))
                    else:
                        line += p
            out.append(line)
        return "".join(out)

    def footer(self):
        read, seen, unknown = (self.count(k) for k in ("read", "seen", "unknown"))
        total = read + seen + unknown
        odd = ""
        if self.figures:
            some = list(self.figures)
            odd = " In nothing Reach read or found: " + ", ".join(some[:6]) + (" and others" if len(some) > 6 else "") + ". The model worked this out or assumed it."
        if not total:
            return f"\n\n*Counted by Reach:{odd}*" if odd else ""
        if read == total:
            return f"\n\n*Counted by Reach: {'the page linked here was' if total == 1 else f'all {total} pages linked here were'} opened and read.{odd}*"
        s = f"\n\n*Counted by Reach: {read} of the {total} pages linked here {'was' if read == 1 else 'were'} opened and read."
        if total == 1:
            s = "\n\n*Counted by Reach: the page linked here wasn't opened."
        if seen:
            s += " \"Not opened\" means only a few lines about the page were seen, in search results or on another page."
        if unknown:
            s += " \"Unchecked address\" means no search or page showed that address."
        return s + f" What rests on those alone isn't verified.{odd}*"


class Stream:
    """Rewrites a streamed answer on its way to the page. Text is held only until its sentence or link is complete."""

    def __init__(self, sources, log=print):
        self.s, self.log = sources, log
        self.raw, self.held, self.state = b"", "", {}
        self.said = self.called = self.ended = self.off = False

    def _take(self, final):
        cut = len(self.held) if final else 0
        if not final:
            for m in END.finditer(self.held):
                if m.group(0) == "\n" or not OPEN_LINK.search(self.held[:m.end()].rstrip("\n ")):
                    cut = m.end()
            if not cut and len(self.held) > 3000:
                cut = len(self.held)
        part, self.held = self.held[:cut], self.held[cut:]
        return self.s.text(part, self.state) if part else ""

    @staticmethod
    def _event(text):
        return b"data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": text}}]}).encode() + b"\n\n"

    def _end(self, footer):
        text = self._take(True)
        if footer and self.said and not self.called and not self.ended:
            self.ended = True
            text += self.s.footer()
        return self._event(text) if text else b""

    def _one(self, event):
        if not event.startswith(b"data:"):
            return event
        if event[5:].strip() == b"[DONE]":
            return self._end(True) + event
        j = json.loads(event[5:])
        c = (j.get("choices") or [{}])[0] if isinstance(j, dict) else {}
        d = c.get("delta") or {}
        before = b""
        if d.get("tool_calls"):
            self.called = True
            before = self._end(False)
        if isinstance(d.get("content"), str) and d["content"]:
            self.said = True
            self.held += d["content"]
            d["content"] = self._take(False)
            if not d["content"] and not c.get("finish_reason") and not j.get("timings") and len(d) == 1:
                return before
            event = b"data: " + json.dumps(j).encode() + b"\n\n"
        if c.get("finish_reason"):
            before += self._end(True)
        return before + event

    def feed(self, chunk):
        if self.off:
            return chunk
        self.raw += chunk
        out = b""
        while b"\n\n" in self.raw:
            event, _, rest = self.raw.partition(b"\n\n")
            event += b"\n\n"
            try:
                out += self._one(event)
            except Exception as e:  # noqa: BLE001      the answer matters more than its marks
                self.log("source marks off for this answer:", type(e).__name__, e)
                held, self.held, self.off = self.held, "", True
                return out + (self._event(held) if held else b"") + event + rest
            self.raw = rest
        return out

    def close(self):
        """What is left when the stream ends without its last event."""
        rest, self.raw = self.raw, b""
        return (self._end(False) if self.held else b"") + rest
