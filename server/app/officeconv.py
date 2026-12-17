"""Turn Word, Excel and PowerPoint files into Markdown the model can read (standard library only).

    to_markdown(data: bytes, name: str) -> str      raises ConvertError with a plain-language message
"""
import csv, datetime, io, posixpath, re, zipfile, zlib
import xml.etree.ElementTree as ET

MAX_CHARS = 120_000
MAX_ROWS = 400          # per sheet
MAX_COLS = 40

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
W, A, P, S, R = (f"{{{NS[k]}}}" for k in ("w", "a", "p", "s", "r"))
OLD = {".doc": "Word 97-2003 (.doc)", ".xls": "Excel 97-2003 (.xls)", ".ppt": "PowerPoint 97-2003 (.ppt)"}


class ConvertError(Exception):
    pass


def to_markdown(data, name):
    ext = posixpath.splitext(name.lower())[1]
    if ext in OLD:
        raise ConvertError(f"{OLD[ext]} files can't be read. Open it and save it as {ext}x, then attach that.")
    if ext == ".csv":
        return _clip(_csv(data), name)
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ConvertError("This file is damaged or is not really a Word, Excel or PowerPoint file.")
    if any(n == "EncryptedPackage" for n in z.namelist()):
        raise ConvertError("This file is password-protected. Remove the password and attach it again.")
    fn = {".docx": _docx, ".docm": _docx, ".xlsx": _xlsx, ".xlsm": _xlsx, ".pptx": _pptx, ".pptm": _pptx}.get(ext)
    if not fn:
        raise ConvertError("Only .docx, .xlsx, .csv and .pptx files can be converted.")
    main = {"d": "word/document.xml", "x": "xl/workbook.xml", "p": "ppt/presentation.xml"}[ext[1]]
    try:
        if b"purl.oclc.org/ooxml" in z.read(main)[:20000]:
            raise ConvertError(f"This file is saved as \"Strict Open XML\", which Reach can't read. Open it, choose Save As and the ordinary {ext} type, then attach that.")
        return _clip(fn(z), name)
    except (zipfile.BadZipFile, zlib.error, EOFError, AttributeError, IndexError, TypeError, ValueError, OverflowError, RuntimeError, NotImplementedError):
        raise ConvertError("This file is damaged (its contents could not be read).")
    except KeyError as e:
        raise ConvertError(f"This file is missing a part ({e}); it may be damaged.")
    except ET.ParseError:
        raise ConvertError("This file is damaged (its contents could not be read).")


def _clip(md, name):
    md = re.sub(r"\n{3,}", "\n\n", md).strip() + "\n"
    if len(md) > MAX_CHARS:
        md = md[:MAX_CHARS] + (f"\n\n[... the rest of {name} was cut to fit. The full file is in this chat's files: "
                               "use code_run with it in \"files\" to work with all of it.]\n")
    return md


def _xml(z, path):
    return ET.fromstring(z.read(path))


def _rels(z, part):
    d, b = posixpath.split(part)
    rp = posixpath.join(d, "_rels", b + ".rels")
    out = {}
    if rp in z.namelist():
        for r in _xml(z, rp):
            tgt = r.get("Target", "")
            if r.get("TargetMode") == "External":
                out[r.get("Id")] = tgt
            else:
                out[r.get("Id")] = posixpath.normpath(posixpath.join(d, tgt)) if not tgt.startswith("/") else tgt.lstrip("/")
    return out


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", "<br>").strip()


def _table(rows):
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        return ""
    n = max(len(r) for r in rows)
    rows = [list(r) + [""] * (n - len(r)) for r in rows]
    out = ["| " + " | ".join(_cell(c) for c in rows[0]) + " |", "|" + " --- |" * n]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows[1:]]
    return "\n".join(out)


# ---------------- Word ----------------
def _docx(z):
    root = _xml(z, "word/document.xml")
    body = root.find(W + "body")
    out = []
    for el in body:
        if el.tag == W + "p":
            out.append(_wpara(el))
        elif el.tag == W + "tbl":
            out.append(_wtable(el))
        elif el.tag == W + "sdt":
            for p in el.iter(W + "p"):
                out.append(_wpara(p))
    for part, title in (("word/footnotes.xml", "Footnotes"), ("word/comments.xml", "Comments")):
        if part in z.namelist():
            notes = [t for t in ("".join(x.text or "" for x in n.iter(W + "t")).strip()
                                 for n in _xml(z, part)) if t]
            if notes:
                out.append(f"## {title}\n" + "\n".join(f"- {t}" for t in notes))
    return "\n\n".join(o for o in out if o.strip())


def _wtext(p):
    parts = []
    for node in p.iter():
        if node.tag == W + "t":
            parts.append(node.text or "")
        elif node.tag == W + "tab":
            parts.append("\t")
        elif node.tag in (W + "br", W + "cr"):
            parts.append("\n")
        elif node.tag == W + "delText":
            pass
    return "".join(parts)


def _wpara(p):
    text = _wtext(p).strip()
    if not text:
        return ""
    ppr = p.find(W + "pPr")
    style = ""
    if ppr is not None:
        ps = ppr.find(W + "pStyle")
        style = (ps.get(W + "val") if ps is not None else "") or ""
        if ppr.find(W + "numPr") is not None:
            lvl = ppr.find(W + "numPr/" + W + "ilvl")
            depth = int(lvl.get(W + "val", "0")) if lvl is not None else 0
            return "  " * depth + "- " + text
    if re.fullmatch(r"(?i)title", style):
        return "# " + text
    m = re.fullmatch(r"(?i)heading ?(\d)", style)
    if m:
        return "#" * min(6, int(m.group(1)) + 1) + " " + text
    if re.search(r"(?i)list", style):
        return "- " + text
    return text


def _wtable(tbl):
    rows = []
    for tr in tbl.findall(W + "tr"):
        rows.append(["\n".join(t for t in (_wtext(p).strip() for p in tc.iter(W + "p")) if t) for tc in tr.findall(W + "tc")])
    return _table(rows)


# ---------------- Excel ----------------
DATE_IDS = set(range(14, 23)) | {45, 46, 47}


def _xlsx(z):
    wb = _xml(z, "xl/workbook.xml")
    rels = _rels(z, "xl/workbook.xml")
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in _xml(z, "xl/sharedStrings.xml"):
            shared.append(_stext(si))
    date_styles = _date_styles(z)
    date1904 = any((e.get("date1904") in ("1", "true")) for e in wb.iter(S + "workbookPr"))
    out = []
    sheets = wb.find(S + "sheets")
    for sh in (sheets if sheets is not None else []):
        name = sh.get("name")
        if sh.get("state") in ("hidden", "veryHidden"):
            continue
        target = rels.get(sh.get(R + "id"))
        if not target or target not in z.namelist():
            continue
        out.append(f"## Sheet: {name}\n\n" + _sheet(_xml(z, target), shared, date_styles, date1904))
    return "\n\n".join(out) or "(This workbook has no visible sheets.)"


def _stext(el):
    """The text of a cell, without the reading that Japanese Excel keeps beside it (rPh)."""
    return "".join(t.text or "" for part in el if part.tag != S + "rPh" for t in part.iter(S + "t"))


def _date_styles(z):
    """style number -> date, time (no day in it) or hours (a total that can go past 24)."""
    if "xl/styles.xml" not in z.namelist():
        return {}
    st = _xml(z, "xl/styles.xml")
    custom = {}
    nf = st.find(S + "numFmts")
    for f in (nf if nf is not None else []):
        code = re.sub(r'"[^"]*"|\\.', "", f.get("formatCode", "")).lower()
        total = re.search(r"\[h+\]", code)
        code = re.sub(r"\[[^\]]*\]", "", code)
        if total or re.search(r"[dmyhs]", code.replace("general", "")):
            custom[int(f.get("numFmtId"))] = "hours" if total else "date" if re.search(r"[dy]", code) or not re.search(r"[hs]", code) else "time"
    xfs = st.find(S + "cellXfs")
    out = {}
    for i, xf in enumerate(xfs if xfs is not None else []):
        nid = int(xf.get("numFmtId", "0"))
        if nid in DATE_IDS or custom.get(nid):
            out[i] = custom.get(nid) or ("hours" if nid == 46 else "time" if nid in (18, 19, 20, 21, 45, 47) else "date")
    return out


def _col(ref):
    m = re.match(r"([A-Z]+)(\d+)", ref or "")
    if not m:
        return None, None
    n = 0
    for ch in m.group(1):
        n = n * 26 + ord(ch) - 64
    return n - 1, int(m.group(2))


def _colname(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet(ws, shared, date_styles, date1904):
    data = ws.find(S + "sheetData")
    grid = {}
    formulas = 0
    maxc = 0
    nrows = 0
    for row in (data if data is not None else []):
        nrows += 1
        if len(grid) >= MAX_ROWS:
            continue
        rn = int(row.get("r", len(grid) + 1))
        cells = {}
        for c in row.findall(S + "c"):
            ci, _ = _col(c.get("r"))
            if ci is None:
                ci = len(cells)
            if ci >= MAX_COLS:
                continue
            t = c.get("t")
            v = c.find(S + "v")
            f = c.find(S + "f")
            val = v.text if v is not None else ""
            if t == "s" and val:
                val = shared[int(val)] if int(val) < len(shared) else ""
            elif t == "inlineStr":
                val = "".join(_stext(x) for x in c.findall(S + "is"))
            elif t == "b":
                val = "TRUE" if val == "1" else "FALSE"
            elif val and t not in ("str", "e"):
                val = _num(val, date_styles.get(int(c.get("s", "0"))), date1904)
            if f is not None and (f.text or "").strip():
                formulas += 1
                val = f"{val} (={f.text.strip()})" if val != "" else f"(={f.text.strip()}, not calculated yet)"
            if val != "":
                cells[ci] = val
                maxc = max(maxc, ci + 1)
        if cells:
            grid[rn] = cells
    if not grid:
        return "(empty sheet)"
    rows = [[""] + [_colname(i) for i in range(maxc)]]
    for rn in sorted(grid):
        rows.append([str(rn)] + [grid[rn].get(i, "") for i in range(maxc)])
    md = _table(rows)
    notes = []
    if nrows > MAX_ROWS:
        notes.append(f"Only the first {MAX_ROWS} of {nrows} rows are shown; the full file is in this chat's files for code_run.")
    if formulas:
        notes.append("Cells with formulas show their saved result followed by (=formula).")
    return md + ("\n\n" + " ".join(notes) if notes else "")


def _num(val, kind, date1904):
    try:
        x = float(val)
    except ValueError:
        return val
    if kind == "hours" and x >= 0:
        m = round(x * 1440)
        return f"{m // 60}:{m % 60:02d}"
    if kind == "time" and 0 <= x < 1:
        m, s = divmod(round(x * 86400) % 86400, 60)
        return f"{m // 60:02d}:{m % 60:02d}" + (f":{s:02d}" if s else "")
    if kind and 0 < x < 2958466:
        base = datetime.datetime(1904, 1, 1) if date1904 else datetime.datetime(1899, 12, 30)
        d = base + datetime.timedelta(seconds=round(x * 86400))
        return d.strftime("%Y-%m-%d %H:%M") if d.hour or d.minute else d.strftime("%Y-%m-%d")
    if x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return repr(round(x, 10))


# ---------------- CSV ----------------
def _csv(data):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    n = len(rows)
    md = _table([r[:MAX_COLS] for r in rows[:MAX_ROWS + 1]])
    if n > MAX_ROWS + 1:
        md += f"\n\nOnly the first {MAX_ROWS} of {n - 1} data rows are shown; the full file is in this chat's files for code_run."
    return md


# ---------------- PowerPoint ----------------
def _pptx(z):
    pres = _xml(z, "ppt/presentation.xml")
    rels = _rels(z, "ppt/presentation.xml")
    lst = pres.find(P + "sldIdLst")
    out = []
    for i, sid in enumerate(lst if lst is not None else [], 1):
        part = rels.get(sid.get(R + "id"))
        if not part or part not in z.namelist():
            continue
        if sid.get("show") == "0":
            continue
        slide = _xml(z, part)
        title, lines, tables, pics = "", [], [], 0
        for sp in slide.iter():
            if sp.tag == P + "sp":
                ph = sp.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
                paras = []
                for para in sp.iter(A + "p"):
                    t = "".join(x.text or "" for x in para.iter(A + "t")).strip()
                    if t:
                        ppr = para.find(A + "pPr")
                        lvl = int(ppr.get("lvl", "0")) if ppr is not None else 0
                        paras.append((lvl, t))
                if ph is not None and ph.get("type") in ("title", "ctrTitle") and not title:
                    title = " ".join(t for _, t in paras)
                else:
                    lines += [("  " * lvl) + "- " + t for lvl, t in paras]
            elif sp.tag == A + "tbl":
                rows = [["\n".join("".join(x.text or "" for x in p.iter(A + "t")) for p in tc.iter(A + "p")).strip()
                         for tc in tr.findall(A + "tc")] for tr in sp.findall(A + "tr")]
                tables.append(_table(rows))
            elif sp.tag == P + "pic":
                pics += 1
        srels = _rels(z, part)
        has_chart = any("charts/" in t for t in srels.values())
        notes = ""
        for t in srels.values():
            if "notesSlides/" in t and t in z.namelist():
                nroot = _xml(z, t)
                bits = []
                for sp in nroot.iter(P + "sp"):
                    ph = sp.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
                    if ph is not None and ph.get("type") == "body":
                        bits += ["".join(x.text or "" for x in para.iter(A + "t")).strip() for para in sp.iter(A + "p")]
                notes = " ".join(b for b in bits if b)
        block = [f"## Slide {i}" + (f": {title}" if title else "")]
        block += lines
        block += tables
        extra = [w for w, n in (("picture", pics), ("chart", int(has_chart))) if n]
        if extra:
            block.append(f"[slide has: {', '.join(f'{pics} picture(s)' if w == 'picture' else 'a chart' for w in extra)}]")
        if notes:
            block.append(f"Speaker notes: {notes}")
        out.append("\n".join(block))
    return "\n\n".join(out) or "(This presentation has no slides.)"
