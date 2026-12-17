"""Save an answer or a whole chat as a Word document (.docx) or a PDF. Standard library only.

    handle(handler, user)          POST /reach/api/export: the chat page sends the text, the file comes back
    build(user, obj)               -> Doc, from what the page sent
    to_docx(doc) -> bytes          to_html(doc, note="") -> str          to_pdf(doc) -> (bytes or None, why)

The page sends what it shows, from its own chat database: the chat's name, and per message the role, the Markdown text,
the time and pictures as data: addresses. Thinking and tool calls are never sent. The text is foreign: in the .docx it is
only ever text (no fields, no macros, only web addresses as links), and the page printed to PDF carries a policy that allows
no script and nothing from outside.

Sources: every web link in an answer gets a number, in the order it first appears, the same number for the same page.
The text keeps a small [n] that points to the numbered list at the end, with the page's title and address. A list of
sources that the model wrote itself at the end of an answer is folded into that list when all its marks are links.

PDF: Microsoft Edge (or Chrome) on this PC prints the page without a window: its own empty profile in a temporary folder,
scripts off, every web address sent to a closed port, no header or footer. Edge is part of Windows, so nothing has to be
installed; writing a PDF by hand would lose fonts, tables and other languages. Without a browser, or when it fails, the
page gets a clean print page instead, which the user saves as PDF with the browser's own Print.
"""
import base64
import datetime
import html
import io
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile

import citecheck
import nbcore

MAX_BODY = 40_000_000          # the page sends pictures as data: addresses (a third larger than the files)
MAX_MESSAGES = 2000
MAX_TEXT = 2_000_000           # characters of text in one document
MAX_PICTURE = 10_000_000
MAX_PICTURES = 60
MAX_PICTURE_BYTES = 60_000_000   # all pictures of one document together
PDF_SECONDS = 90
TMP = os.environ.get("REACH_EXPORT_TMP") or os.path.join(tempfile.gettempdir(), "reach-export")    # not in reach-data: no backup
_PDF_LOCK = threading.Lock()   # one browser at a time
CHAT_ID = re.compile(r"[A-Za-z0-9-]{8,80}")


class Problem(Exception):
    """Something the user can fix, said in plain words."""


# ================================================================ the document

class Picture:
    def __init__(self, data, kind, width, height, alt=""):
        self.data, self.kind, self.width, self.height, self.alt = data, kind, width, height, alt


class Link:
    def __init__(self, href, number=None):
        self.href, self.number = href, number


class Seg:
    """A piece of text with its marks: b, i, s, code, sup, sub, math. kind: t (text), br, cite (number), pic."""
    __slots__ = ("kind", "text", "marks", "link", "pic", "number")

    def __init__(self, kind, text="", marks=frozenset(), link=None, pic=None, number=None):
        self.kind, self.text, self.marks, self.link, self.pic, self.number = kind, text, marks, link, pic, number


class Source:
    def __init__(self, number, url, title, note=""):
        self.number, self.url, self.title, self.note = number, url, title, note
        self.logged = False          # the title came from the chat's search log


class Doc:
    def __init__(self, title, date):
        self.title, self.date = title, date
        self.blocks = []
        self.sources = []
        self._by_core = {}
        self.logged = {}             # titles from the chat's search log, by citecheck.core

    def source(self, url, title="", note="", better=False):
        """The numbered source of this page. better: the title is from the model's own list, which names pages better than
        the words a link was put on (a title from the search log stays)."""
        c = citecheck.core(url)
        s = self._by_core.get(c)
        if not s:
            s = Source(len(self.sources) + 1, url, title, note)
            s.logged = c in self.logged
            self.sources.append(s)
            self._by_core[c] = s
        else:
            if title and (not s.title or better and not s.logged):
                s.title = title
            s.note = s.note or note
        return s


# ================================================================ Markdown

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
RULE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
QUOTE = re.compile(r"^ {0,3}> ?(.*)$")
ITEM = re.compile(r"^( *)([-*+]|\d{1,9}[.)])(?:([ \t]+)(.*)|$)")
DELIM = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
MATH_OPEN = re.compile(r"^ {0,3}(\$\$|\\\[)(.*)$")
TASK = re.compile(r"^\[([ xX])\][ \t]+")
SOURCES_HEADING = re.compile(r"^\W*(?:sources?|references?|citations?|bibliography|links|further reading|quellen)\W*$", re.I)
PLAIN_REF = re.compile(r"\[\d{1,3}\]")
CITE_TEXT = re.compile(r"^\s*\[?\s*(\d{1,3})\s*\]?\s*$")
THINK = re.compile(r"<think>.*?(?:</think>|$)", re.S | re.I)
MENTIONED = re.compile(r"\n\n--- (?:file|folder) @[^\n]{1,300} \([^\n]{1,500}\) ---\n")      # as leakguard._MENTIONED
URL_RE = re.compile(citecheck.URL, re.I)
PAREN_MATH = re.compile(r"\\\((.+?)\\\)", re.S)
DOLLARS = re.compile(r"\$\$(.+?)\$\$", re.S)
AUTOLINK = re.compile(r"<(https?://[^\s<>]+|mailto:[^\s<>]+)>", re.I)
RUN = {c: re.compile(re.escape(c) + "+") for c in "`*_~"}
REACH = 3000                     # how far an opened mark, code span or link is looked for
LOOK_BUDGET = 3_000_000          # in all, per document: odd text (thousands of lone * or [) stays fast
TAG = re.compile(r"<(/?)(b|strong|i|em|u|s|del|strike|sup|sub|br|code|kbd|mark|small|span|details|summary|p|div)\b[^<>]*?/?>", re.I)


def _expand(line):
    return line.expandtabs(4) if "\t" in line[:8] else line


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    out, cur, i = [], "", 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur += "|"
            i += 2
            continue
        if ch == "`":                                   # a | inside code stays in its cell
            j = s.find("`", i + 1)
            if j > 0:
                cur += s[i:j + 1]
                i = j + 1
                continue
        if ch == "|":
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
        i += 1
    out.append(cur.strip())
    return out


def _math_open(line):
    m = MATH_OPEN.match(line)
    if m and m.group(1) == "\\[" and m.group(2).strip() and not m.group(2).rstrip().endswith("\\]"):
        return None                                      # "\[1\] ..." is an escaped bracket, not a formula
    return m


def _starts_block(line, in_para=True):
    """True when this line begins something else than paragraph text."""
    if not line.strip():
        return True
    if FENCE.match(line) or HEADING.match(line) or RULE.match(line) or QUOTE.match(line) or _math_open(line):
        return True
    m = ITEM.match(line)
    if m and _indent(line) < 4 and m.group(4):
        marker = m.group(2)
        return not in_para or not marker[0].isdigit() or marker[:-1] == "1"
    return False


class Parser:
    def __init__(self, doc, ctx):
        self.doc, self.ctx = doc, ctx
        self.budget = LOOK_BUDGET        # steps spent looking for closing marks; once used up, marks stay as text

    # ---------- blocks
    def blocks(self, text):
        lines = [_expand(x) for x in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        return self._blocks(lines)

    def _blocks(self, lines):
        out, i, n = [], 0, len(lines)
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            m = FENCE.match(line)
            if m:
                fence, body, i = m.group(1), [], i + 1
                while i < n and not re.match(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$", lines[i]):
                    body.append(lines[i])
                    i += 1
                out.append(("code", m.group(2), "\n".join(body)))
                i += 1
                continue
            m = _math_open(line)
            if m:
                close = "$$" if m.group(1) == "$$" else "\\]"
                rest, body = m.group(2), []
                if close in rest:
                    body.append(rest[:rest.index(close)])
                    after = rest[rest.index(close) + 2:].strip()
                    out.append(("math", "\n".join(body)))
                    if after:
                        out.append(("p", self.inline(after)))
                    i += 1
                    continue
                body.append(rest)
                i += 1
                while i < n and close not in lines[i]:
                    body.append(lines[i])
                    i += 1
                if i < n:
                    body.append(lines[i][:lines[i].index(close)])
                    i += 1
                out.append(("math", "\n".join(body)))
                continue
            m = HEADING.match(line)
            if m:
                out.append(("h", len(m.group(1)), self.inline(m.group(2) or "")))
                i += 1
                continue
            if RULE.match(line):
                out.append(("hr",))
                i += 1
                continue
            if QUOTE.match(line):
                inner = []
                while i < n and lines[i].strip():
                    q = QUOTE.match(lines[i])
                    if q:
                        inner.append(q.group(1))
                    elif inner and inner[-1].strip() and not _starts_block(lines[i]):
                        inner.append(lines[i])          # a lazy line of the same paragraph
                    else:
                        break
                    i += 1
                out.append(("quote", self._blocks(inner)))
                continue
            m = ITEM.match(line)
            if m and _indent(line) < 4:
                i = self._list(lines, i, out)
                continue
            if "|" in line and i + 1 < n and DELIM.match(lines[i + 1]) and len(_cells(lines[i + 1])) == len(_cells(line)):
                i = self._table(lines, i, out)
                continue
            # a paragraph
            para = [line.lstrip()]
            i += 1
            while i < n:
                nxt = lines[i]
                if para and SETEXT.match(nxt) and len(para) >= 1 and nxt.strip():
                    level = 1 if nxt.strip()[0] == "=" else 2
                    out.append(("h", level, self.inline("\n".join(para))))
                    para = None
                    i += 1
                    break
                if _starts_block(nxt):
                    break
                if "|" in nxt and i + 1 < n and DELIM.match(lines[i + 1]) and len(_cells(lines[i + 1])) == len(_cells(nxt)):
                    break
                para.append(nxt.rstrip("\n"))
                i += 1
            if para:
                out.append(("p", self.inline("\n".join(p if p.endswith("  ") else p.strip() for p in para))))
        return out

    def _list(self, lines, i, out):
        n = len(lines)
        first = ITEM.match(lines[i])
        ordered = first.group(2)[0].isdigit()
        base = _indent(lines[i])
        start = int(first.group(2)[:-1]) if ordered else 1
        items = []
        while i < n:
            m = ITEM.match(lines[i])
            if not m or _indent(lines[i]) > base + 1 or m.group(2)[0].isdigit() != ordered:
                break
            gap = len(m.group(3) or " ")
            content = _indent(lines[i]) + len(m.group(2)) + (gap if gap <= 4 else 1)
            body = [(" " * (gap - 1) if gap > 4 else "") + (m.group(4) or "")]
            i += 1
            blank = False
            while i < n:
                ln = lines[i]
                if not ln.strip():
                    blank = True
                    body.append("")
                    i += 1
                    continue
                ind = _indent(ln)
                sub = ITEM.match(ln)
                if sub and ind <= base + 1:
                    break                                    # the next item of this list
                if ind >= min(content, base + 2) and (sub or ind >= content or not blank):
                    body.append(ln[min(ind, content):])      # nested or continued
                elif not blank and not _starts_block(ln):
                    body.append(ln.strip())                  # a lazy line
                else:
                    break
                blank = False
                i += 1
            while body and not body[-1].strip():
                body.pop()
            task = None
            t = TASK.match(body[0]) if body else None
            if t:
                task = t.group(1) != " "
                body[0] = body[0][t.end():]
            items.append({"task": task, "blocks": self._blocks(body)})
            # a blank line followed by something that is not an item ends the list
            if i < n and not ITEM.match(lines[i]):
                break
        out.append(("list", ordered, start, items))
        return i

    def _table(self, lines, i, out):
        head = _cells(lines[i])
        aligns = []
        for c in _cells(lines[i + 1]):
            c = c.strip()
            aligns.append("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":") else "left")
        rows = []
        i += 2
        while i < len(lines) and lines[i].strip() and "|" in lines[i] and not FENCE.match(lines[i]) and not QUOTE.match(lines[i]):
            cells = _cells(lines[i])[:len(head)]
            rows.append(cells + [""] * (len(head) - len(cells)))
            i += 1
        out.append(("table", aligns, [self.inline(c) for c in head], [[self.inline(c) for c in r] for r in rows]))
        return i

    # ---------- inline
    def inline(self, text, marks=frozenset(), link=None):
        out, buf, i, n = [], [], 0, len(text)

        def flush():
            if buf:
                out.append(Seg("t", "".join(buf), marks, link))
                buf.clear()

        while i < n:
            ch = text[i]
            if ch == "\\" and i + 1 < n:
                if text[i + 1] == "\n":
                    flush()
                    out.append(Seg("br"))
                    i += 2
                    continue
                if text[i + 1] == "(":
                    m = PAREN_MATH.match(text, i)
                    if m:
                        flush()
                        out.append(Seg("t", tex_text(m.group(1)), marks | {"math"}, link))
                        i = m.end()
                        continue
                if text[i + 1] in "\\`*_{}[]()#+-.!|~<>$&\"'":
                    buf.append(text[i + 1])
                    i += 2
                    continue
            if ch == "\n":
                if buf and "".join(buf).endswith("  "):
                    while buf and buf[-1] == " ":
                        buf.pop()
                    flush()
                    out.append(Seg("br"))
                else:
                    buf.append(" ")
                i += 1
                continue
            if ch == "`":
                run = RUN["`"].match(text, i).group(0)
                end = text.find(run, i + len(run), i + REACH)
                while end != -1 and end + len(run) < n and text[end + len(run)] == "`":
                    end = text.find(run, end + len(run) + 1, i + REACH)
                if end != -1:
                    flush()
                    code = text[i + len(run):end].replace("\n", " ")
                    if code.startswith(" ") and code.endswith(" ") and code.strip():
                        code = code[1:-1]
                    out.append(Seg("t", code, marks | {"code"}, link))
                    i = end + len(run)
                    continue
                buf.append(run)
                i += len(run)
                continue
            if ch == "$":
                m = DOLLARS.match(text, i) or citecheck.MATH.match(text, i)
                if m and (i == 0 or text[i - 1] not in "\\$" and not text[i - 1].isalnum()):
                    flush()
                    tex = m.group(0)[2:-2] if m.group(0).startswith("$$") else m.group(0)[1:-1]
                    out.append(Seg("t", tex_text(tex), marks | {"math"}, link))
                    i = m.end()
                    continue
            if ch == "!" and text.startswith("![", i):
                m = self._bracket(text, i + 1)
                if m:
                    alt, src, end = m
                    flush()
                    out.extend(self._image(alt, src, marks, link))
                    i = end
                    continue
            if ch == "[":
                m = self._bracket(text, i)
                if m:
                    label, href, end = m
                    flush()
                    out.extend(self._link(label, href, marks, link))
                    i = end
                    continue
            if ch == "<":
                m = AUTOLINK.match(text, i)
                if m:
                    flush()
                    out.extend(self._bare(m.group(1), marks, link))
                    i = m.end()
                    continue
                m = TAG.match(text, i)
                if m:
                    tag, closing = m.group(2).lower(), m.group(1)
                    if tag == "br":
                        flush()
                        out.append(Seg("br"))
                        i = m.end()
                        continue
                    want = {"b": "b", "strong": "b", "i": "i", "em": "i", "s": "s", "del": "s", "strike": "s", "sup": "sup",
                            "sub": "sub", "code": "code", "kbd": "code"}.get(tag)
                    if not closing and want:
                        close = re.compile(r"</" + tag + r"\s*>", re.I).search(text, m.end())
                        if close:
                            flush()
                            out.extend(self.inline(text[m.end():close.start()], marks | {want}, link))
                            i = close.end()
                            continue
                    i = m.end()                         # any other tag: left out, its text stays
                    continue
            if ch in "hH" and (i == 0 or not text[i - 1].isalnum()) and link is None:
                m = URL_RE.match(text, i)
                if m:
                    url = m.group(0)
                    while url and url[-1] in ".,;:!?*_'\"":
                        url = url[:-1]
                    while url.endswith(")") and url.count(")") > url.count("("):
                        url = url[:-1]
                    flush()
                    out.extend(self._bare(url, marks, link))
                    i += len(url)
                    continue
            if ch in "*_~":
                got = self._emphasis(text, i, marks, link)
                if got:
                    segs, end = got
                    flush()
                    out.extend(segs)
                    i = end
                    continue
                run = RUN[ch].match(text, i).group(0)
                buf.append(run)
                i += len(run)
                continue
            buf.append(ch)
            i += 1
        flush()
        return out

    def _emphasis(self, text, i, marks, link):
        ch = text[i]
        run = RUN[ch].match(text, i).group(0)
        n = len(run)
        after = text[i + n:i + n + 1]
        before = text[i - 1] if i else " "
        if not after or after.isspace():
            return None
        if ch == "_" and before.isalnum():
            return None                                  # snake_case
        if ch == "~":
            if n != 2:
                return None
            end = self._closer(text, i + 2, "~~")
            return (self.inline(text[i + 2:end], marks | {"s"}, link), end + 2) if end else None
        for size in ([3, 2, 1] if n >= 3 else [2, 1] if n == 2 else [1]):
            delim = ch * size
            end = self._closer(text, i + size, delim)
            if end:
                add = {3: {"b", "i"}, 2: {"b"}, 1: {"i"}}[size]
                if size < n:                             # "***x**" and the like: the rest stays as text
                    return [Seg("t", ch * (n - size), marks, link)] + self.inline(text[i + n:end], marks | add, link), end + size
                return self.inline(text[i + size:end], marks | add, link), end + size
        return None

    def _closer(self, text, start, delim):
        """Where the delimiter that closes one opened before start is, skipping code and links; None when there is none."""
        if self.budget <= 0:
            return None
        found = self._scan_closer(text, start, delim)
        self.budget -= (found or min(len(text), start + REACH)) - start
        return found

    def _scan_closer(self, text, start, delim):
        j, n = start, min(len(text), start + REACH)
        while j < n:
            c = text[j]
            if c == "\\":
                j += 2
                continue
            if c == "`":
                run = RUN["`"].match(text, j).group(0)
                end = text.find(run, j + len(run), n)
                j = end + len(run) if end != -1 else j + len(run)
                continue
            if c == "[":
                m = self._bracket(text, j)
                if m:
                    j = m[2]
                    continue
            if text.startswith(delim, j) and j > start and not text[j - 1].isspace():
                run = RUN[delim[0]].match(text, j).group(0)
                if len(run) == len(delim) or (len(run) > len(delim) and len(delim) != 1) or (len(delim) == 1 and len(run) == 3):
                    if delim[0] == "_" and j + len(run) < n and text[j + len(run)].isalnum():
                        j += len(run)
                        continue
                    return j + len(run) - len(delim)
                j += len(run)
                continue
            j += 1
        return None

    def _bracket(self, text, i):
        """[label](target "title") starting at i: (label, target, end) or None."""
        if self.budget <= 0:
            return None
        got = self._scan_bracket(text, i)
        self.budget -= got[1]
        return got[0]

    @staticmethod
    def _scan_bracket(text, i):
        """(result of _bracket, characters looked at)"""
        depth, j, n = 0, i, min(len(text), i + REACH)
        while j < n:
            c = text[j]
            if c == "\\":
                j += 2
                continue
            if c == "`":
                end = text.find("`", j + 1, n)
                j = end + 1 if end != -1 else j + 1
                continue
            if c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    break
            elif c == "\n" and text[j - 1:j] == "\n":
                return None, j - i
            j += 1
        else:
            return None, j - i
        if not text.startswith("(", j + 1):
            return None, j - i
        k, paren = j + 2, 1
        while k < n and paren:
            if text[k] == "(":
                paren += 1
            elif text[k] == ")":
                paren -= 1
            elif text[k] == "\n":
                return None, k - i
            k += 1
        if paren:
            return None, k - i
        target = text[j + 2:k - 1].strip()
        t = re.match(r"^<([^>]*)>|^(\S+)", target)
        href = (t.group(1) or t.group(2)) if t else ""
        return (text[i + 1:j], href, k), k - i

    def _bare(self, url, marks, link):
        if url.lower().startswith("mailto:"):
            return [Seg("t", url[7:], marks, Link(url))]
        if self.ctx.quiet:
            return [Seg("t", url, marks, Link(url))]
        s = self.doc.source(url, self.ctx.title(url, ""), "")
        host = urllib.parse.urlsplit(url).hostname or url
        host = re.sub(r"^www\.", "", host)
        return [Seg("t", host, marks, Link(url)), Seg("cite", number=s.number)]

    def _link(self, label, href, marks, link):
        if not re.match(r"https?://", href, re.I):
            if href.lower().startswith("mailto:"):
                return self.inline(label, marks, Link(href))
            return self.inline(label, marks, link)       # a link inside Reach or the page: its text only
        note = ""
        lab = citecheck.HAS_LABEL.search(label)
        if lab:
            note = "not opened" if "not opened" in lab.group(0) else "unchecked address"
            label = label[:lab.start()]
        if self.ctx.quiet:                               # inside a list of sources the model wrote and that is kept
            return self.inline(label, marks, Link(href))
        number_only = CITE_TEXT.match(label)
        plain = re.sub(r"[*_`]", "", label).strip()
        title = "" if number_only or not plain or re.match(r"https?://", plain) else plain
        s = self.doc.source(href, self.ctx.title(href, title), note)
        if number_only or not plain or plain == href:
            return [Seg("cite", number=s.number)]
        return self.inline(label, marks, Link(href)) + [Seg("cite", number=s.number)]

    def _image(self, alt, src, marks, link):
        pic = self.ctx.picture(src, alt)
        if pic:
            return [Seg("pic", pic=pic)]
        words = "Picture" + (": " + alt.strip() if alt.strip() else "")
        if re.match(r"https?://", src, re.I):
            s = self.doc.source(src, self.ctx.title(src, words), "")
            return [Seg("t", "[" + words + "]", marks | {"i"}, link), Seg("cite", number=s.number)]
        return [Seg("t", "[" + words + "]", marks | {"i"}, link)]


# ---------------- formulas: LaTeX as readable text

GREEK = {n: c for n, c in zip(
    "alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi pi varpi rho varrho sigma varsigma tau "
    "upsilon phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split(),
    "αβγδϵεζηθϑικλμνξπϖρϱσςτυϕφχψωΓΔΘΛΞΠΣΥΦΨΩ")}
SYMBOLS = {
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓", "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "neq": "≠", "ne": "≠",
    "approx": "≈", "equiv": "≡", "sim": "∼", "simeq": "≃", "cong": "≅", "propto": "∝", "infty": "∞", "partial": "∂", "nabla": "∇",
    "sum": "∑", "prod": "∏", "int": "∫", "iint": "∬", "oint": "∮", "to": "→", "rightarrow": "→", "leftarrow": "←", "gets": "←",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "iff": "⇔", "implies": "⇒", "leftrightarrow": "↔", "mapsto": "↦",
    "uparrow": "↑", "downarrow": "↓", "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆", "supset": "⊃",
    "supseteq": "⊇", "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅", "forall": "∀", "exists": "∃", "neg": "¬",
    "lnot": "¬", "land": "∧", "wedge": "∧", "lor": "∨", "vee": "∨", "ldots": "…", "dots": "…", "cdots": "⋯", "vdots": "⋮",
    "ddots": "⋱", "circ": "∘", "degree": "°", "angle": "∠", "perp": "⊥", "parallel": "∥", "mid": "∣", "hbar": "ℏ", "ell": "ℓ",
    "Re": "ℜ", "Im": "ℑ", "aleph": "ℵ", "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
    "prime": "′", "star": "⋆", "ast": "∗", "bullet": "•", "oplus": "⊕", "otimes": "⊗", "top": "⊤", "bot": "⊥", "therefore": "∴",
    "because": "∵", "ll": "≪", "gg": "≫", "setminus": "∖", "backslash": "\\", "lvert": "|", "rvert": "|", "vert": "|",
    "lVert": "‖", "rVert": "‖", "Vert": "‖", "cdotp": "·", "colon": ":", "triangle": "△", "square": "□", "checkmark": "✓",
    "dagger": "†", "percent": "%", "%": "%", "$": "$", "{": "{", "}": "}", "_": "_", "&": "&", "#": "#", "|": "‖",
    "quad": "  ", "qquad": "    ", ",": " ", ";": " ", ":": " ", ">": " ", " ": " ", "!": "", "displaystyle": "", "textstyle": "",
    "limits": "", "nolimits": "", "left": "", "right": "", "big": "", "Big": "", "bigg": "", "Bigg": "", "bigl": "", "bigr": "",
    "Bigl": "", "Bigr": "", "middle": "", "nonumber": "", "notag": "", "tag": "",
}
FUNCS = set("sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh log ln lg exp lim sup inf max min det gcd deg dim ker arg "
            "Pr mod bmod liminf limsup".split())
TEXTY = set("text textrm textit textbf textsf texttt mathrm mathit mathbf mathsf mathtt mathcal mathscr mathfrak boldsymbol bm "
            "operatorname mbox emph pmb".split())
ACCENT = {"hat": "\u0302", "widehat": "\u0302", "bar": "\u0304", "overline": "\u0305", "vec": "\u20d7", "dot": "\u0307",
          "ddot": "\u0308", "tilde": "\u0303", "widetilde": "\u0303", "acute": "\u0301", "grave": "\u0300", "check": "\u030c"}
BB = {"R": "ℝ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ", "P": "ℙ", "H": "ℍ", "E": "𝔼", "1": "𝟙"}
SUP = dict(zip("0123456789+-=()nijkx", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱʲᵏˣ"), **{"−": "⁻", "T": "ᵀ", "*": "*", "′": "′", "a": "ᵃ", "b": "ᵇ", "c": "ᶜ",
                                                                   "d": "ᵈ", "e": "ᵉ", "m": "ᵐ", "t": "ᵗ", "y": "ʸ", "o": "ᵒ"})
SUB = dict(zip("0123456789+-=()aeoxhklmnpstijruv", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼᵣᵤᵥ"), **{"−": "₋"})
MATRIX = {"matrix": ("", ""), "pmatrix": ("(", ")"), "bmatrix": ("[", "]"), "Bmatrix": ("{", "}"), "vmatrix": ("|", "|"),
          "Vmatrix": ("‖", "‖"), "cases": ("{ ", ""), "smallmatrix": ("", "")}


def tex_text(tex):
    """A LaTeX formula as plain readable text: Greek letters and signs as characters, fractions with /, powers raised."""
    try:
        out = _Tex(tex.strip()).seq()
    except (IndexError, RecursionError):
        return tex.strip()
    out = re.sub(r"[ \t]{2,}", "  ", out)
    return re.sub(r" *\n *", "\n", out).strip()


TEX_COMMAND = re.compile(r"\\([A-Za-z]+)\*?|\\(.)", re.S)


class _Tex:
    def __init__(self, s):
        self.s, self.i = s, 0

    def seq(self, until=None):
        out = []
        while self.i < len(self.s):
            c = self.s[self.i]
            if until and c == until:
                self.i += 1
                break
            if c == "}":
                self.i += 1
                if until is None:
                    continue
                break
            out.append(self.atom())
        return "".join(out)

    def atom(self):
        c = self.s[self.i]
        if c == "{":
            self.i += 1
            return self.seq("}")
        if c == "\\":
            return self.command()
        if c in "^_":
            self.i += 1
            return self.script(self.arg(), c == "^")
        if c == "&":
            self.i += 1
            return "  "
        if c == "~":
            self.i += 1
            return " "
        if c == "'":
            self.i += 1
            return "′"
        if c == "-":
            self.i += 1
            return "−"
        self.i += 1
        return c

    def arg(self):
        while self.i < len(self.s) and self.s[self.i] == " ":
            self.i += 1
        if self.i >= len(self.s):
            return ""
        if self.s[self.i] == "{":
            self.i += 1
            return self.seq("}")
        return self.atom()

    def optional(self):
        if self.i < len(self.s) and self.s[self.i] == "[":
            end = self.s.find("]", self.i)
            if end > 0:
                inner = _Tex(self.s[self.i + 1:end]).seq()
                self.i = end + 1
                return inner
        return ""

    @staticmethod
    def wrap(x):
        x = x.strip()
        return x if len(x) <= 1 or re.fullmatch(r"[\w.′]+|\(.*\)|√\S+", x) else "(" + x + ")"

    def script(self, x, up):
        table = SUP if up else SUB
        if x and all(ch in table for ch in x):
            return "".join(table[ch] for ch in x)
        x = x.strip()
        return ("^" if up else "_") + (x if len(x) <= 1 or re.fullmatch(r"\(.*\)", x) else "(" + x + ")")

    def command(self):
        m = TEX_COMMAND.match(self.s, self.i)
        if not m:
            self.i += 1
            return "\\"
        self.i = m.end()
        name = m.group(1) or m.group(2)
        if m.group(2):
            if name == "\\":
                return "\n"
            return SYMBOLS.get(name, name)
        if name in GREEK:
            return GREEK[name]
        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            a, b = self.arg(), self.arg()
            return self.wrap(a) + "/" + self.wrap(b)
        if name == "binom":
            a, b = self.arg(), self.arg()
            return "C(" + a + ", " + b + ")"
        if name == "sqrt":
            n = self.optional()
            x = self.arg()
            return (self.script(n, True) if n else "") + "√" + self.wrap(x)
        if name in TEXTY:
            return self.arg()
        if name == "mathbb":
            x = self.arg()
            return "".join(BB.get(ch, ch) for ch in x)
        if name in ACCENT:
            x = self.arg()
            return x + ACCENT[name] if len(x) == 1 else x
        if name in ("left", "right") and self.i < len(self.s) and self.s[self.i] == ".":
            self.i += 1
            return ""
        if name == "begin":
            env = self.arg().strip("*")
            end = self.s.find("\\end{" + env, self.i)
            body = self.s[self.i:end if end >= 0 else len(self.s)]
            self.i = (self.s.find("}", end) + 1) if end >= 0 else len(self.s)
            rows = [_Tex(r).seq().strip() for r in re.split(r"\\\\", body) if r.strip()]
            left, right = MATRIX.get(env, ("", ""))
            if env in MATRIX and env != "cases":
                return left + "; ".join(rows) + right
            return left + "\n".join(rows) + right
        if name == "end":
            self.arg()
            return ""
        if name in ("operatorname", "mathop"):
            return self.arg()
        if name in FUNCS:
            return name + " "
        if name in SYMBOLS:
            return SYMBOLS[name]
        if name in ("label", "hspace", "vspace", "phantom", "color", "textcolor"):
            self.arg()
            return "" if name != "textcolor" else self.arg()
        return name


# ================================================================ what the page sent

class Context:
    """What the parser needs from outside: titles of pages from the chat's search log, pictures."""

    def __init__(self, user, chat):
        self.user, self.chat, self.quiet = user, chat, False
        self.titles = {}
        self.pictures = self.picture_bytes = 0
        if chat:
            try:
                for s in nbcore.read_jsonl(os.path.join(nbcore.nb_dir(user, chat), "searches.jsonl")):
                    for r in s.get("results") or [] if isinstance(s, dict) else []:
                        if isinstance(r, dict) and r.get("link") and str(r.get("title") or "").strip():
                            self.titles.setdefault(citecheck.core(str(r["link"])), str(r["title"]).strip()[:200])
            except (OSError, ValueError, TypeError):      # an unreadable log only costs titles
                pass

    def title(self, url, given):
        return self.titles.get(citecheck.core(url)) or given

    def picture(self, src, alt=""):
        """A picture that can be put into the document: a data: address, or a file in this account's own chat notebook."""
        if self.pictures >= MAX_PICTURES:
            return None
        data = None
        m = re.match(r"data:image/(?:png|jpe?g|gif);base64,([A-Za-z0-9+/=\s]+)$", src or "", re.I)
        if m:
            try:
                data = base64.b64decode(m.group(1), validate=False)
            except ValueError:
                return None
        else:
            f = re.match(r"^/reach/notebook/([^/?#]+)/file/([^?#]+)$", src or "")
            if f:
                nb_id = urllib.parse.unquote(f.group(1))
                if nb_id.startswith("_shared~") or not CHAT_ID.fullmatch(nb_id):
                    return None
                fp = nbcore.stored(os.path.join(nbcore.nb_dir(self.user, nb_id), "files"), urllib.parse.unquote(f.group(2)))
                try:
                    if os.path.isfile(fp) and os.path.getsize(fp) <= MAX_PICTURE:
                        with open(fp, "rb") as fh:
                            data = fh.read()
                except (OSError, ValueError):
                    return None
        if not data or len(data) > MAX_PICTURE or self.picture_bytes + len(data) > MAX_PICTURE_BYTES:
            return None
        pic = picture_of(data, alt)
        if pic:
            self.pictures += 1
            self.picture_bytes += len(data)
        return pic


def picture_of(data, alt=""):
    """A Picture when data is a PNG, JPEG or GIF whose size can be read, else None."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
            return Picture(data, "png", w, h, alt) if w and h else None
        if data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return Picture(data, "gif", w, h, alt) if w and h else None
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                size = struct.unpack(">H", data[i + 2:i + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return Picture(data, "jpeg", w, h, alt) if w and h else None
                i += 2 + size
    except struct.error:
        return None
    return None


def _clean_user(text):
    """A user's message without the files that the Reach App put into it."""
    m = MENTIONED.search(text)
    return text[:m.start()] if m else text


def _date(ms):
    try:
        d = datetime.datetime.fromtimestamp(float(ms) / 1000) if ms else datetime.datetime.now()
    except (ValueError, OSError, OverflowError, TypeError):
        d = datetime.datetime.now()
    return f"{d.day} {d.strftime('%B')} {d.year}"


def _split_sources(text):
    """(text before the model's own list of sources at the end, the list) or (text, None). Only a list whose every line holds a
    web address counts, and only outside code."""
    lines = text.split("\n")
    fenced, at = False, None
    for k, line in enumerate(lines):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced and line.strip() and SOURCES_HEADING.match(re.sub(r"^\s*#{1,6}\s*|\*\*|__", "", line).strip().rstrip(":")):
            at = k
    if at is None:
        return text, None
    rest = [x for x in lines[at + 1:] if x.strip()]
    if not rest or not all(re.search(r"https?://", x, re.I) for x in rest):
        return text, None
    return "\n".join(lines[:at]), rest


def _listed(doc, ctx, lines):
    """The model's own list of sources goes into the numbered list: its titles, and pages the text never marked."""
    for line in lines:
        line = re.sub(r"^\s*(?:[-*+]|\d{1,3}[.)]|\[\d{1,3}\])\s*(?:\[\d{1,3}\]\s*)?", "", line)
        for m in re.finditer(r"\[([^\]\n]*)\]\((https?://[^)\s]+)[^)]*\)", line):
            label = re.sub(r"[*_`]", "", citecheck.HAS_LABEL.sub("", m.group(1))).strip()
            given = "" if CITE_TEXT.match(label) or label.startswith("http") else label
            doc.source(m.group(2), ctx.title(m.group(2), given), better=bool(given))
        bare = re.sub(r"\[([^\]\n]*)\]\((https?://[^)\s]+)[^)]*\)", "", line)
        for url in URL_RE.findall(bare):
            url = url.rstrip(".,;:!?*_'\")")
            words = re.sub(r"[*_`<>]", "", URL_RE.sub("", bare)).strip(" -–—:,|.\t")
            doc.source(url, ctx.title(url, words[:200]), better=bool(words))


def build(user, obj):
    """The document from what the page sent. Raises Problem with words for the user."""
    if not isinstance(obj, dict):
        raise Problem("The page sent nothing that can be saved.")
    chat = str(obj.get("chat") or "")
    chat = chat if CHAT_ID.fullmatch(chat) else ""
    msgs = obj.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise Problem("There is nothing to save in this chat yet.")
    if len(msgs) > MAX_MESSAGES:
        raise Problem(f"This chat is too long to save as one document (more than {MAX_MESSAGES} messages).")
    whole = obj.get("scope") == "chat"
    title = re.sub(r"\s+", " ", BAD_XML.sub("", str(obj.get("title") or ""))).strip()[:150] or "Reach answer"
    times = [m.get("time") for m in msgs if isinstance(m, dict) and isinstance(m.get("time"), (int, float))]
    doc = Doc(title, _date(max(times) if times else None))
    ctx = Context(user, chat)
    doc.logged = ctx.titles
    parser = Parser(doc, ctx)
    total = 0
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        text = BAD_XML.sub("", str(m.get("text") or ""))
        total += len(text)
        if total > MAX_TEXT:
            raise Problem("This chat is too long to save as one document. Save single answers instead.")
        text = THINK.sub("", text) if m["role"] == "assistant" else _clean_user(text)
        if whole:
            doc.blocks.append(("label", "Question" if m["role"] == "user" else "Answer"))
        body, listed = _split_sources(text) if m["role"] == "assistant" else (text, None)
        doc.blocks.extend(parser.blocks(body))
        if listed is not None:
            if PLAIN_REF.search(re.sub(r"\[[^\]\n]*\]\([^)\n]*\)", "", body)):
                ctx.quiet = True                         # marks written as plain [1]: the model's own list stays, as it is
                try:
                    doc.blocks.append(("h", 3, [Seg("t", "Sources")]))
                    doc.blocks.extend(parser.blocks("\n".join(listed)))
                finally:
                    ctx.quiet = False
            else:
                _listed(doc, ctx, listed)
        for p in (m.get("pictures") or [])[:MAX_PICTURES]:
            pic = ctx.picture(str(p.get("data") or ""), str(p.get("name") or "")) if isinstance(p, dict) else None
            if pic:
                doc.blocks.append(("pic", pic))
        files = [str(f)[:200] for f in (m.get("files") or []) if isinstance(f, str)][:50]
        if files:
            doc.blocks.append(("p", [Seg("t", "Attached: " + ", ".join(files), frozenset({"i"}))]))
    if not any(b[0] != "label" for b in doc.blocks):
        raise Problem("There is nothing to save in this answer.")
    return doc


# ================================================================ Word (.docx)

NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
BAD_XML = re.compile("[^\u0009\u000a\u000d\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
EMU_PER_PX = 9525
CODE_FONT = "Consolas"
BLUE = "1F5FBF"


def _x(text):
    return html.escape(BAD_XML.sub("", str(text)), quote=True)


def _paper():
    """'letter' where the PC is set to US measures, else 'a4'."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(4)
        if ctypes.windll.kernel32.GetLocaleInfoEx(None, 0x0D, buf, 4):     # LOCALE_IMEASURE: 0 metric, 1 US
            return "letter" if buf.value == "1" else "a4"
    except (AttributeError, OSError, ValueError):
        pass
    return "a4"


def safe_href(url):
    """A web or mail address fit for a link in a document, or None."""
    url = BAD_XML.sub("", str(url or "")).strip()
    if not re.match(r"(?:https?://|mailto:)", url, re.I) or len(url) > 2000:
        return None
    return urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~-._")


class _Docx:
    def __init__(self, doc):
        self.doc = doc
        self.rels = []                                  # (id, type, target, external)
        self.media = []                                 # (name, data)
        self.nums = []                                  # (numId, abstractId, start)
        self.ids = 0
        self.bookmark = 0
        self.width_twips = 9026 if _paper() == "a4" else 9360

    def rel(self, kind, target, external=False):
        rid = f"rId{len(self.rels) + 10}"
        self.rels.append((rid, kind, target, external))
        return rid

    # ---------- runs
    def run(self, text, marks=frozenset(), style=None, extra=""):
        props = []
        if style:
            props.append(f'<w:rStyle w:val="{style}"/>')
        if "code" in marks:
            props.append(f'<w:rFonts w:ascii="{CODE_FONT}" w:hAnsi="{CODE_FONT}" w:cs="{CODE_FONT}"/>')
        elif "math" in marks:
            props.append('<w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math"/>')
        if "b" in marks:
            props.append("<w:b/>")
        if "i" in marks:
            props.append("<w:i/>")
        if "s" in marks:
            props.append("<w:strike/>")
        props.append(extra)
        if "code" in marks:
            props.append('<w:shd w:val="clear" w:color="auto" w:fill="F0F0F0"/>')
        if "sup" in marks:
            props.append('<w:vertAlign w:val="superscript"/>')
        elif "sub" in marks:
            props.append('<w:vertAlign w:val="subscript"/>')
        rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if any(props) else ""
        parts = []
        for k, piece in enumerate(BAD_XML.sub("", text).split("\n")):
            if k:
                parts.append("<w:br/>")
            for j, bit in enumerate(piece.split("\t")):
                if j:
                    parts.append("<w:tab/>")
                if bit:
                    parts.append(f'<w:t xml:space="preserve">{_x(bit)}</w:t>')
        return f"<w:r>{rpr}{''.join(parts)}</w:r>" if parts else ""

    def segs(self, segs):
        out, i = [], 0
        while i < len(segs):
            s = segs[i]
            if s.kind == "br":
                out.append("<w:r><w:br/></w:r>")
            elif s.kind == "cite":
                out.append(f'<w:hyperlink w:anchor="source{s.number}" w:history="1">'
                           + self.run(f"[{s.number}]", frozenset({"sup"}), extra=f'<w:color w:val="{BLUE}"/>') + "</w:hyperlink>")
            elif s.kind == "pic":
                out.append(self.picture(s.pic))
            elif s.link is not None:
                group = [s]
                while i + 1 < len(segs) and segs[i + 1].link is s.link and segs[i + 1].kind in ("t", "br"):
                    i += 1
                    group.append(segs[i])
                inner = "".join(self.run(g.text, g.marks, "Hyperlink") if g.kind == "t" else "<w:r><w:br/></w:r>" for g in group)
                href = safe_href(s.link.href)
                out.append(f'<w:hyperlink r:id="{self.rel(REL + "/hyperlink", href, True)}" w:history="1">{inner}</w:hyperlink>' if href else inner)
            else:
                out.append(self.run(s.text, s.marks))
            i += 1
        return "".join(out)

    def picture(self, pic):
        self.ids += 1
        ext = {"jpeg": "jpg"}.get(pic.kind, pic.kind)
        name = f"image{len(self.media) + 1}.{ext}"
        self.media.append((name, pic.data))
        rid = self.rel(REL + "/image", "media/" + name)
        most = self.width_twips / 1440 * 96            # the text's width in pixels at 96 per inch
        w, h = pic.width, pic.height
        if w > most:
            w, h = most, h * most / w
        if h > 860:
            w, h = w * 860 / h, 860
        cx, cy = int(w * EMU_PER_PX), int(h * EMU_PER_PX)
        return ('<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
                f'<wp:extent cx="{cx}" cy="{cy}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
                f'<wp:docPr id="{self.ids}" name="Picture {self.ids}" descr="{_x(pic.alt[:200])}"/>'
                '<wp:cNvGraphicFramePr><a:graphicFrameLocks xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" noChangeAspect="1"/></wp:cNvGraphicFramePr>'
                '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                f'<pic:nvPicPr><pic:cNvPr id="{self.ids}" name="{name}"/><pic:cNvPicPr/></pic:nvPicPr>'
                f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
                f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
                '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')

    # ---------- paragraphs
    @staticmethod
    def para(content, style=None, num=None, ind=None, jc=None, keep=False, before=None):
        pr = []
        if style:
            pr.append(f'<w:pStyle w:val="{style}"/>')
        if keep:
            pr.append("<w:keepNext/>")
        if num:
            pr.append(f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>')
        if before is not None:
            pr.append(f'<w:spacing w:before="{before}"/>')
        if ind:
            pr.append(f'<w:ind w:left="{ind[0]}" w:hanging="{ind[1]}"/>' if ind[1] else f'<w:ind w:left="{ind[0]}"/>')
        if jc:
            pr.append(f'<w:jc w:val="{jc}"/>')
        ppr = f"<w:pPr>{''.join(pr)}</w:pPr>" if pr else ""
        return f"<w:p>{ppr}{content}</w:p>"

    def blocks(self, blocks, indent=0, quote=0):
        out = []
        qstyle = "Quote" if quote else None
        for b in blocks:
            kind = b[0]
            if kind == "h":
                out.append(self.para(self.segs(b[2]), f"Heading{min(b[1], 6)}", ind=(indent, 0) if indent else None))
            elif kind == "p":
                out.append(self.para(self.segs(b[1]), qstyle, ind=(indent, 0) if indent else None))
            elif kind == "label":
                out.append(self.para(self.run(b[1]), "Speaker", keep=True))
            elif kind == "pic":
                out.append(self.para(self.picture(b[1]), ind=(indent, 0) if indent else None))
            elif kind == "code":
                out.append(self.para(self.run(b[2].rstrip("\n") or " ", frozenset()), "CodeBlock", ind=(indent, 0) if indent else None))
            elif kind == "math":
                out.append(self.para(self.run(tex_text(b[1]), frozenset({"math"})), "Formula", jc="center"))
            elif kind == "hr":
                out.append(self.para("", "Rule"))
            elif kind == "quote":
                out.extend(self.blocks(b[1], indent + 400, quote + 1))
            elif kind == "list":
                out.extend(self.list(b, indent, quote, 0))
            elif kind == "table":
                out.append(self.table(b, indent))
                out.append(self.para("", "TableAfter"))
        return out

    def list(self, b, indent, quote, depth):
        _, ordered, start, items = b
        num_id = len(self.nums) + 1
        self.nums.append((num_id, 1 if ordered else 0, start))
        level = min(depth, 8)
        left = indent + 720 + 360 * level
        out = []
        for it in items:
            first = True
            blocks = it["blocks"] or [("p", [])]
            for sub in blocks:
                if sub[0] == "list":
                    out.extend(self.list(sub, indent, quote, depth + 1))
                    continue
                if first and sub[0] in ("p", "h"):
                    segs = sub[-1]
                    if it["task"] is not None:
                        segs = [Seg("t", ("☑ " if it["task"] else "☐ "))] + list(segs)
                    out.append(self.para(self.segs(segs), "Quote" if quote else "ListParagraph", num=(num_id, level), ind=(left, 360)))
                elif first:
                    out.append(self.para("", "ListParagraph", num=(num_id, level), ind=(left, 360)))
                    out.extend(self.blocks([sub], left, quote))
                else:
                    out.extend(self.blocks([sub], left, quote))
                first = False
        return out

    def table(self, b, indent):
        _, aligns, head, rows = b
        cols = max(1, len(head))
        width = max(1200, self.width_twips - indent)
        # columns share the width by how much text they hold, each at least a little
        weight = [max(4, min(60, max([len("".join(s.text for s in r[c])) for r in [head] + rows if c < len(r)] or [4]))) for c in range(cols)]
        total = sum(weight)
        grid = [max(500, int(width * w / total)) for w in weight]
        border = '<w:{0} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
        borders = "".join(border.format(s) for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
        out = [f'<w:tbl><w:tblPr><w:tblW w:w="{sum(grid)}" w:type="dxa"/>'
               + (f'<w:tblInd w:w="{indent}" w:type="dxa"/>' if indent else "")
               + f'<w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/>'
               '<w:tblCellMar><w:top w:w="40" w:type="dxa"/><w:left w:w="100" w:type="dxa"/><w:bottom w:w="40" w:type="dxa"/>'
               '<w:right w:w="100" w:type="dxa"/></w:tblCellMar><w:tblLook w:val="0420" w:firstRow="1" w:lastRow="0" w:firstColumn="0" '
               'w:lastColumn="0" w:noHBand="1" w:noVBand="1"/></w:tblPr>']
        out.append("<w:tblGrid>" + "".join(f'<w:gridCol w:w="{g}"/>' for g in grid) + "</w:tblGrid>")
        for r, row in enumerate([head] + rows):
            cells = []
            for c in range(cols):
                segs = row[c] if c < len(row) else []
                if r == 0:
                    segs = [Seg(s.kind, s.text, s.marks | {"b"}, s.link, s.pic, s.number) for s in segs]
                shade = '<w:shd w:val="clear" w:color="auto" w:fill="EDEFF3"/>' if r == 0 else ""
                jc = {"center": "center", "right": "right"}.get(aligns[c] if c < len(aligns) else "left")
                cells.append(f'<w:tc><w:tcPr><w:tcW w:w="{grid[c]}" w:type="dxa"/>{shade}</w:tcPr>'
                             + self.para(self.segs(segs), "TableText", jc=jc) + "</w:tc>")
            trpr = "<w:trPr><w:tblHeader/></w:trPr>" if r == 0 else ""
            out.append(f"<w:tr>{trpr}{''.join(cells)}</w:tr>")
        out.append("</w:tbl>")
        return "".join(out)

    def sources(self):
        if not self.doc.sources:
            return []
        out = [self.para(self.run("Sources"), "Heading1")]
        for s in self.doc.sources:
            self.bookmark += 1
            href = safe_href(s.url)
            title = s.title.strip() if s.title and s.title.strip() != s.url else ""
            parts = [f'<w:bookmarkStart w:id="{self.bookmark}" w:name="source{s.number}"/>', self.run(f"[{s.number}]\t"),
                     f'<w:bookmarkEnd w:id="{self.bookmark}"/>']
            if title:
                parts.append(self.run(title + " "))
            addr = self.run(s.url, style="Hyperlink")
            parts.append(f'<w:hyperlink r:id="{self.rel(REL + "/hyperlink", href, True)}" w:history="1">{addr}</w:hyperlink>' if href else self.run(s.url))
            if s.note:
                parts.append(self.run(f" ({s.note})", frozenset({"i"})))
            out.append(self.para("".join(parts), "SourceItem"))
        return out

    def document(self):
        body = [self.para(self.run(self.doc.title), "Title"), self.para(self.run(self.doc.date), "Subtitle")]
        body += self.blocks(self.doc.blocks)
        body += self.sources()
        a4 = self.width_twips == 9026
        sect = (f'<w:sectPr><w:pgSz w:w="{11906 if a4 else 12240}" w:h="{16838 if a4 else 15840}"/>'
                f'<w:pgMar w:top="1300" w:right="{1440 if a4 else 1440}" w:bottom="1300" w:left="{1440}" w:header="708" w:footer="708" w:gutter="0"/>'
                '<w:pgNumType w:start="1"/><w:docGrid w:linePitch="360"/></w:sectPr>')
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<w:document xmlns:w="{NS_W}" xmlns:r="{NS_R}" '
                'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
                f'<w:body>{"".join(body)}{sect}</w:body></w:document>')

    def numbering(self):
        bullets = "•◦▪"
        abstract = []
        for aid, ordered in ((0, False), (1, True)):
            lvls = []
            for lv in range(9):
                fmt = ("decimal", "lowerLetter", "lowerRoman")[lv % 3] if ordered else "bullet"
                text = f"%{lv + 1}." if ordered else bullets[lv % 3]
                font = '' if ordered else '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/></w:rPr>'
                lvls.append(f'<w:lvl w:ilvl="{lv}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text}"/>'
                            f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{720 + 360 * lv}" w:hanging="360"/></w:pPr>{font}</w:lvl>')
            abstract.append(f'<w:abstractNum w:abstractNumId="{aid}"><w:multiLevelType w:val="hybridMultilevel"/>{"".join(lvls)}</w:abstractNum>')
        nums = []
        for num_id, aid, start in self.nums:
            over = "".join(f'<w:lvlOverride w:ilvl="{lv}"><w:startOverride w:val="{start if lv == 0 else 1}"/></w:lvlOverride>' for lv in range(9))
            nums.append(f'<w:num w:numId="{num_id}"><w:abstractNumId w:val="{aid}"/>{over}</w:num>')
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<w:numbering xmlns:w="{NS_W}">{"".join(abstract)}{"".join(nums)}</w:numbering>')


STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/><w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="140" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="60"/></w:pPr><w:rPr><w:color w:val="1A1A1A"/><w:sz w:val="44"/><w:szCs w:val="44"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="320"/></w:pPr><w:rPr><w:color w:val="6B6B6B"/></w:rPr></w:style>
%HEADINGS%
<w:style w:type="paragraph" w:styleId="Speaker"><w:name w:val="Speaker"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="320" w:after="80"/></w:pPr><w:rPr><w:b/><w:caps/><w:color w:val="6B6B6B"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="C8CDD6"/></w:pBdr><w:ind w:left="400"/></w:pPr><w:rPr><w:color w:val="404040"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="60"/><w:ind w:left="720"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="CodeBlock"><w:name w:val="Code Block"/><w:basedOn w:val="Normal"/><w:pPr><w:pBdr><w:top w:val="single" w:sz="4" w:space="4" w:color="E1E1E1"/><w:left w:val="single" w:sz="4" w:space="4" w:color="E1E1E1"/><w:bottom w:val="single" w:sz="4" w:space="4" w:color="E1E1E1"/><w:right w:val="single" w:sz="4" w:space="4" w:color="E1E1E1"/></w:pBdr><w:shd w:val="clear" w:color="auto" w:fill="F6F6F6"/><w:spacing w:before="60" w:after="200" w:line="240" w:lineRule="auto"/></w:pPr><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Formula"><w:name w:val="Formula"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="80" w:after="200"/><w:jc w:val="center"/></w:pPr><w:rPr><w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Rule"><w:name w:val="Rule"/><w:basedOn w:val="Normal"/><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="BFBFBF"/></w:pBdr><w:spacing w:after="200"/></w:pPr><w:rPr><w:sz w:val="8"/><w:szCs w:val="8"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="TableText"><w:name w:val="Table Text"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr><w:rPr><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="TableAfter"><w:name w:val="Table After"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="0" w:line="120" w:lineRule="auto"/></w:pPr><w:rPr><w:sz w:val="8"/><w:szCs w:val="8"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="SourceItem"><w:name w:val="Source"/><w:basedOn w:val="Normal"/><w:pPr><w:tabs><w:tab w:val="left" w:pos="560"/></w:tabs><w:spacing w:after="80"/><w:ind w:left="560" w:hanging="560"/></w:pPr><w:rPr><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr></w:style>
<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/><w:semiHidden/></w:style>
<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/><w:basedOn w:val="DefaultParagraphFont"/><w:rPr><w:color w:val="1F5FBF"/><w:u w:val="single"/></w:rPr></w:style>
<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/><w:semiHidden/><w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>
<w:style w:type="numbering" w:default="1" w:styleId="NoList"><w:name w:val="No List"/><w:semiHidden/></w:style>
</w:styles>"""


def _styles():
    sizes = {1: 32, 2: 28, 3: 25, 4: 23, 5: 22, 6: 22}
    heads = []
    for lv in range(1, 7):
        italic = "<w:i/>" if lv >= 5 else ""
        heads.append(f'<w:style w:type="paragraph" w:styleId="Heading{lv}"><w:name w:val="heading {lv}"/><w:basedOn w:val="Normal"/>'
                     f'<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="{320 if lv <= 2 else 220}" w:after="100"/>'
                     f'<w:outlineLvl w:val="{lv - 1}"/></w:pPr><w:rPr><w:b/>{italic}<w:color w:val="1A1A1A"/><w:sz w:val="{sizes[lv]}"/>'
                     f'<w:szCs w:val="{sizes[lv]}"/></w:rPr></w:style>')
    return STYLES.replace("%HEADINGS%", "\n".join(heads))


def to_docx(doc):
    d = _Docx(doc)
    document = d.document()                               # first: it fills rels, media and numbering
    rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{REL}/styles" Target="styles.xml"/>'
            f'<Relationship Id="rId2" Type="{REL}/numbering" Target="numbering.xml"/>'
            f'<Relationship Id="rId3" Type="{REL}/settings" Target="settings.xml"/>']
    for rid, kind, target, external in d.rels:
        rels.append(f'<Relationship Id="{rid}" Type="{kind}" Target="{_x(target)}"' + (' TargetMode="External"' if external else "") + "/>")
    rels.append("</Relationships>")
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    kinds = {name.rsplit(".", 1)[1] for name, _ in d.media}
    ctypes_ = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif"}
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(f'<Default Extension="{k}" ContentType="{ctypes_[k]}"/>' for k in sorted(kinds)) +
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
        '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        "</Types>",
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{REL}/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        f'<Relationship Id="rId3" Type="{REL}/extended-properties" Target="docProps/app.xml"/>'
        "</Relationships>",
        "docProps/core.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:title>{_x(doc.title)}</dc:title>"
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>'
        "</cp:coreProperties>",
        "docProps/app.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        "<Application>Reach</Application></Properties>",
        "word/document.xml": document,
        "word/styles.xml": _styles(),
        "word/numbering.xml": d.numbering(),
        "word/settings.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:settings xmlns:w="{NS_W}"><w:defaultTabStop w:val="720"/><w:characterSpacingControl w:val="doNotCompress"/>'
        '<w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/></w:compat>'
        "</w:settings>",
        "word/_rels/document.xml.rels": "".join(rels),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():                  # [Content_Types].xml first
            z.writestr(name, text.encode("utf-8"))
        for name, data in d.media:
            z.writestr("word/media/" + name, data, zipfile.ZIP_STORED)
    return buf.getvalue()


# ================================================================ the page for PDF and printing

POLICY = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
CSS = """
@page { size: %PAPER%; margin: 20mm 19mm 22mm; }
html { background: #fff; }
body { margin: 0 auto; max-width: 46em; color: #1a1a1a; font: 11pt/1.5 "Segoe UI", Calibri, "Helvetica Neue", Arial, "Noto Sans", sans-serif; overflow-wrap: anywhere; }
h1.title { font-size: 21pt; font-weight: 600; margin: 0 0 2pt; line-height: 1.2; }
p.date { color: #6b6b6b; margin: 0 0 18pt; }
h1, h2, h3, h4, h5, h6 { line-height: 1.25; margin: 16pt 0 6pt; break-after: avoid; page-break-after: avoid; }
h1 { font-size: 16pt; } h2 { font-size: 14pt; } h3 { font-size: 12.5pt; } h4 { font-size: 11.5pt; } h5, h6 { font-size: 11pt; font-style: italic; }
p { margin: 0 0 7pt; }
.speaker { margin: 18pt 0 4pt; font-size: 8.5pt; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: #6b6b6b; break-after: avoid; }
a { color: #1f5fbf; }
sup.cite { font-size: 7.5pt; line-height: 0; }
sup.cite a { text-decoration: none; }
code { font: 9.5pt Consolas, "Cascadia Mono", Menlo, monospace; background: #f0f0f0; padding: 0 2px; border-radius: 3px; }
pre { font: 9.5pt/1.4 Consolas, "Cascadia Mono", Menlo, monospace; background: #f6f6f6; border: 1px solid #e1e1e1; border-radius: 4px; padding: 7pt 9pt;
      white-space: pre-wrap; overflow-wrap: anywhere; margin: 4pt 0 10pt; }
pre code { background: none; padding: 0; font: inherit; }
blockquote { margin: 0 0 8pt; padding: 0 0 0 10pt; border-left: 3px solid #c8cdd6; color: #404040; }
ul, ol { margin: 0 0 8pt; padding-left: 22pt; }
li { margin: 0 0 3pt; }
li > p { margin: 0 0 3pt; }
ul.task { list-style: none; padding-left: 14pt; }
table { border-collapse: collapse; margin: 4pt 0 10pt; font-size: 10pt; width: auto; max-width: 100%; }
th, td { border: 1px solid #bfbfbf; padding: 3pt 6pt; vertical-align: top; }
th { background: #edeff3; }
tr { break-inside: avoid; }
hr { border: 0; border-top: 1px solid #bfbfbf; margin: 10pt 0; }
.math { font-family: "Cambria Math", "STIX Two Math", "Times New Roman", serif; }
div.formula { text-align: center; margin: 6pt 0 10pt; white-space: pre-wrap; }
img { max-width: 100%; max-height: 230mm; }
ol.sources { padding-left: 0; list-style: none; font-size: 9.5pt; }
ol.sources li { margin: 0 0 4pt; padding-left: 26pt; text-indent: -26pt; overflow-wrap: anywhere; }
.note { font-style: italic; color: #6b6b6b; }
.howto { font: 10.5pt/1.45 "Segoe UI", system-ui, sans-serif; background: #eef4ff; border: 1px solid #c4d6f5; border-radius: 8px; padding: 9pt 11pt; margin: 0 0 16pt; }
@media print { .howto { display: none; } }
@media screen { body { padding: 18px; } }
"""


def _h(text):
    return html.escape(BAD_XML.sub("", str(text)), quote=True)


class _Html:
    def __init__(self, doc):
        self.doc = doc

    def segs(self, segs):
        out, i = [], 0
        while i < len(segs):
            s = segs[i]
            if s.kind == "br":
                out.append("<br>")
            elif s.kind == "cite":
                out.append(f'<sup class="cite"><a href="#source{s.number}">[{s.number}]</a></sup>')
            elif s.kind == "pic":
                out.append(self.picture(s.pic))
            elif s.link is not None:
                group = [s]
                while i + 1 < len(segs) and segs[i + 1].link is s.link and segs[i + 1].kind in ("t", "br"):
                    i += 1
                    group.append(segs[i])
                inner = "".join(self.text(g) if g.kind == "t" else "<br>" for g in group)
                href = safe_href(s.link.href)
                out.append(f'<a href="{_h(href)}" rel="noreferrer">{inner}</a>' if href else inner)
            else:
                out.append(self.text(s))
            i += 1
        return "".join(out)

    @staticmethod
    def text(s):
        t = _h(s.text)
        for mark, tag in (("code", "code"), ("b", "strong"), ("i", "em"), ("s", "del"), ("sup", "sup"), ("sub", "sub")):
            if mark in s.marks:
                t = f"<{tag}>{t}</{tag}>"
        if "math" in s.marks:
            t = f'<span class="math">{t}</span>'
        return t

    @staticmethod
    def picture(pic):
        uri = f"data:image/{pic.kind};base64," + base64.b64encode(pic.data).decode("ascii")
        return f'<img src="{uri}" alt="{_h(pic.alt[:200])}" width="{int(pic.width)}">'

    def blocks(self, blocks):
        out = []
        for b in blocks:
            k = b[0]
            if k == "h":
                lv = min(b[1] + 1, 6)            # the document's title is the only h1 at the top
                out.append(f"<h{lv}>{self.segs(b[2])}</h{lv}>")
            elif k == "p":
                out.append(f"<p>{self.segs(b[1])}</p>")
            elif k == "label":
                out.append(f'<div class="speaker">{_h(b[1])}</div>')
            elif k == "pic":
                out.append(f"<p>{self.picture(b[1])}</p>")
            elif k == "code":
                out.append(f"<pre><code>{_h(b[2])}</code></pre>")
            elif k == "math":
                out.append(f'<div class="formula math">{_h(tex_text(b[1]))}</div>')
            elif k == "hr":
                out.append("<hr>")
            elif k == "quote":
                out.append(f"<blockquote>{''.join(self.blocks(b[1]))}</blockquote>")
            elif k == "list":
                _, ordered, start, items = b
                task = all(it["task"] is not None for it in items)
                tag = "ol" if ordered else "ul"
                attrs = (f' start="{start}"' if ordered and start != 1 else "") + (' class="task"' if task and not ordered else "")
                lis = []
                for it in items:
                    inner = self.blocks(it["blocks"])
                    if len(it["blocks"]) == 1 and it["blocks"][0][0] == "p":
                        inner = [inner[0][3:-4]]            # a tight item: no paragraph around its text
                    box = ("☑ " if it["task"] else "☐ ") if it["task"] is not None else ""
                    lis.append(f"<li>{box}{''.join(inner)}</li>")
                out.append(f"<{tag}{attrs}>{''.join(lis)}</{tag}>")
            elif k == "table":
                _, aligns, head, rows = b
                al = lambda c: f' style="text-align:{aligns[c]}"' if c < len(aligns) and aligns[c] != "left" else ""  # noqa: E731
                th = "".join(f"<th{al(c)}>{self.segs(x)}</th>" for c, x in enumerate(head))
                trs = "".join("<tr>" + "".join(f"<td{al(c)}>{self.segs(x)}</td>" for c, x in enumerate(r)) + "</tr>" for r in rows)
                out.append(f"<table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>")
        return out

    def page(self, note=""):
        d = self.doc
        body = [f'<h1 class="title">{_h(d.title)}</h1><p class="date">{_h(d.date)}</p>']
        body += self.blocks(d.blocks)
        if d.sources:
            items = []
            for s in d.sources:
                href = safe_href(s.url)
                title = s.title.strip() if s.title and s.title.strip() != s.url else ""
                addr = f'<a href="{_h(href)}" rel="noreferrer">{_h(s.url)}</a>' if href else _h(s.url)
                items.append(f'<li id="source{s.number}">[{s.number}]&nbsp; {(_h(title) + " ") if title else ""}{addr}'
                             + (f' <span class="note">({_h(s.note)})</span>' if s.note else "") + "</li>")
            body.append(f'<h2>Sources</h2><ol class="sources">{"".join(items)}</ol>')
        how = f'<div class="howto">{_h(note)}</div>' if note else ""
        paper = "A4" if _paper() == "a4" else "letter"
        return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
                f'<meta http-equiv="Content-Security-Policy" content="{POLICY}"><meta name="referrer" content="no-referrer">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                f"<title>{_h(d.title)}</title><style>{CSS.replace('%PAPER%', paper)}</style></head>"
                f"<body>{how}{''.join(body)}</body></html>")


def to_html(doc, note=""):
    return _Html(doc).page(note)


# ================================================================ PDF with the browser of this PC

def browser():
    """Microsoft Edge, else Chrome, else Chromium on this PC: its path, or None."""
    own = os.environ.get("REACH_PDF_BROWSER")
    if own is not None:
        return own if own and os.path.isfile(own) else None
    names = []
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if root:
            names += [os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"),
                      os.path.join(root, "Google", "Chrome", "Application", "chrome.exe")]
    try:
        import winreg
        for exe in ("msedge.exe", "chrome.exe"):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe) as k:
                        names.append(winreg.QueryValue(k, None))
                except OSError:
                    pass
    except ImportError:
        names += [shutil.which(n) or "" for n in ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "chromium", "chromium-browser")]
    return next((n for n in names if n and os.path.isfile(n)), None)


def _tidy_tmp():
    """Folders of earlier runs that could not be removed then (a browser still held a file)."""
    try:
        for name in os.listdir(TMP):
            p = os.path.join(TMP, name)
            if time.time() - os.path.getmtime(p) > 3600:
                shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass


def _family(root, exe):
    """Process ids of the browser processes that root started, and theirs (Windows). The browser starts itself again at
    once and its first process ends, so its processes are found by their parent ids. Only processes of the browser's own
    file name count."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(2, 0)              # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    procs = []
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            procs.append((e.th32ProcessID, e.th32ParentProcessID, e.szExeFile.lower()))
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    name = os.path.basename(exe).lower()
    found, todo = [], [root]
    while todo:
        parent = todo.pop()
        for pid, ppid, file in procs:
            if ppid == parent and file == name and pid not in found and pid != root:
                found.append(pid)
                todo.append(pid)
    return found


def _end(proc, exe):
    """Ends the browser this module started, with the processes it started itself."""
    for pid in ([proc.pid] if proc.poll() is None else []) + _family(proc.pid, exe):
        try:
            if os.name == "nt":
                import ctypes
                k = ctypes.windll.kernel32
                h = k.OpenProcess(1, False, pid)         # PROCESS_TERMINATE
                if h:
                    k.TerminateProcess(h, 1)
                    k.CloseHandle(h)
            else:
                os.kill(pid, 9)
        except OSError:
            pass
    try:
        proc.kill()
        proc.wait(timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def _done(path):
    """The PDF is written: it is there, ends as a PDF ends, and stays the same for a moment."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - 64))
            tail = f.read()
    except OSError:
        return 0
    return size if b"%%EOF" in tail else 0


def to_pdf(doc, page_html=None):
    """(PDF bytes, "") or (None, why in plain words)."""
    exe = browser()
    if not exe:
        return None, "Reach Server found no Microsoft Edge on its PC to make the PDF."
    page_html = page_html or to_html(doc)
    if not _PDF_LOCK.acquire(timeout=PDF_SECONDS):
        return None, "Another PDF is being made and it takes long."
    work = os.path.join(TMP, uuid.uuid4().hex)
    proc = None
    try:
        _tidy_tmp()
        os.makedirs(os.path.join(work, "profile"), exist_ok=True)
        src, out = os.path.join(work, "page.html"), os.path.join(work, "out.pdf")
        with open(src, "w", encoding="utf-8") as f:
            f.write(page_html)
        url = "file:///" + urllib.parse.quote(os.path.abspath(src).replace("\\", "/").lstrip("/"), safe="/:")
        # The page itself allows no script and nothing from outside (POLICY). Besides, every address the browser would
        # open goes to a closed port, and it shows nothing, keeps nothing and updates nothing. (Turning scripts off with
        # --blink-settings stops Edge from printing at all.)
        args = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                "--disable-sync", "--disable-background-networking", "--disable-component-update", "--disable-default-apps",
                "--mute-audio", "--hide-scrollbars", "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
                "--user-data-dir=" + os.path.join(work, "profile"), "--no-pdf-header-footer", "--print-to-pdf=" + out, url]
        try:
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    cwd=work, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            return None, f"Microsoft Edge could not be started ({type(e).__name__})."
        until, last = time.time() + PDF_SECONDS, 0
        while time.time() < until:
            size = _done(out)
            if size and size == last:
                break
            last = size
            time.sleep(0.3)
        else:
            return None, "Microsoft Edge took too long to make the PDF."
        for _ in range(30):                              # the browser closes by itself once it has written the file
            if proc.poll() is not None and not _family(proc.pid, exe):
                break
            time.sleep(0.2)
        with open(out, "rb") as f:
            data = f.read()
        if not data.startswith(b"%PDF"):
            return None, "Microsoft Edge made no usable PDF."
        return data, ""
    except OSError as e:
        return None, f"The PDF could not be made ({type(e).__name__})."
    finally:
        if proc is not None:
            _end(proc, exe)
        _PDF_LOCK.release()
        for _ in range(10):
            shutil.rmtree(work, ignore_errors=True)
            if not os.path.exists(work):
                break
            time.sleep(0.5)


# ================================================================ the address

def file_name(title, ext):
    name = re.sub(r"[<>:\"/\\|?*\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]+", " ", title)
    name = re.sub(r"\s+", " ", name).strip(" .")[:80].strip(" .") or "Reach answer"
    if re.match(r"(?:con|prn|aux|nul|com\d|lpt\d)$", name, re.I):
        name = "_" + name
    return name + "." + ext


def _disposition(name):
    ascii_name = re.sub(r"[^A-Za-z0-9 ._()-]", "_", name)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name)}"


DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PRINT_NOTE = "To save this as a PDF: choose Print (Ctrl+P; on a phone, Share and then Print) and pick “Save as PDF”. This box is not printed."


def handle(h, user):
    """POST /reach/api/export with {format: docx|pdf, scope: answer|chat, chat, title, messages: [{role, text, time,
    pictures: [{name, data}], files: [name]}]}. Answers with the file; for a PDF without a browser, with
    {"print": page, "message": why} so the page can open a print page."""
    if h.command != "POST":
        return h.send_json({"error": "unknown"}, 404)
    if urllib.parse.urlsplit(h.headers.get("Origin") or "").netloc.lower() != (h.headers.get("Host") or "-").lower():
        return h.send_json({"error": "not from Reach's own page"}, 403)
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = 0
    if n > MAX_BODY:
        return h.send_json({"error": f"This is too big to save in one go (limit {MAX_BODY // 1_000_000} MB, pictures included). "
                                     "Save single answers instead."}, 413)
    try:
        obj = json.loads(h.body() or b"{}")
    except ValueError:
        return h.send_json({"error": "The page sent something Reach couldn't read. Reload the page and try again."}, 400)
    fmt = str((obj or {}).get("format") or "") if isinstance(obj, dict) else ""
    if fmt not in ("docx", "pdf"):
        return h.send_json({"error": "Choose Word or PDF."}, 400)
    try:
        doc = build(user, obj)
        data = to_docx(doc) if fmt == "docx" else None
        page_html = to_html(doc) if fmt == "pdf" else ""
    except Problem as e:
        return h.send_json({"error": str(e)}, 422)
    except RecursionError:
        return h.send_json({"error": "This text is nested too deeply to be saved as a document."}, 422)
    if fmt == "docx":
        return h.send_bytes(200, data, DOCX_TYPE, {"Content-Disposition": _disposition(file_name(doc.title, "docx")),
                                                    "X-Content-Type-Options": "nosniff"})
    data, why = to_pdf(doc, page_html)
    if data:
        return h.send_bytes(200, data, "application/pdf", {"Content-Disposition": _disposition(file_name(doc.title, "pdf")),
                                                           "X-Content-Type-Options": "nosniff"})
    return h.send_json({"print": to_html(doc, PRINT_NOTE), "name": file_name(doc.title, "pdf"),
                        "message": why + " A print page opens instead: there, choose Print and then Save as PDF."})
