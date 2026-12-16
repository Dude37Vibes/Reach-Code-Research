"""reach_check: let the model see what a file it made really contains.

    from reach_check import check
    check("report.xlsx")   # every cell; formulas shown with their computed value
    check("report.docx")   # headings, paragraphs, tables, pictures
    check("slides.pptx")   # each slide's title, text, pictures, charts, tables
    check("report.pdf")    # pages and text-drawing count
    check("data.csv")      # rows and the first lines

Formulas written by Python have no stored results until Excel opens the file, so check() works out
the common ones itself: SUM, AVERAGE, MIN, MAX, COUNT, COUNTA, ROUND, ABS and + - * / between cells.
"""
import os, re, statistics

__all__ = ["check"]


def check(path, max_rows=60):
    ext = os.path.splitext(path)[1].lower()
    if not os.path.exists(path):
        print(f"{path}: no such file in /work")
        return
    print(f"== {path} ({os.path.getsize(path):,} bytes)")
    fn = {".xlsx": _xlsx, ".xlsm": _xlsx, ".docx": _docx, ".pptx": _pptx, ".pdf": _pdf, ".csv": _csv}.get(ext)
    if not fn:
        print("check() knows .xlsx, .docx, .pptx, .pdf and .csv")
        return
    fn(path, max_rows)


# ---------------- Excel ----------------
_REF = re.compile(r"(?<![A-Z_])(\$?[A-Z]{1,3}\$?\d+)(?::(\$?[A-Z]{1,3}\$?\d+))?")


def _xlsx(path, max_rows):
    from openpyxl import load_workbook
    from openpyxl.utils import range_boundaries
    wb = load_workbook(path, data_only=False)
    for ws in wb.worksheets:
        print(f"-- sheet '{ws.title}' ({ws.max_row} rows x {ws.max_column} columns)")
        cache = {}

        def value(coord, depth=0):
            coord = coord.replace("$", "")
            if coord in cache:
                return cache[coord]
            v = ws[coord].value
            if isinstance(v, str) and v.startswith("="):
                v = _eval(v[1:], depth + 1)
            cache[coord] = v
            return v

        def cells(a, b):
            c1, r1, c2, r2 = range_boundaries(f"{a}:{b}".replace("$", ""))
            out = []
            for row in ws.iter_rows(min_row=r1, max_row=r2, min_col=c1, max_col=c2):
                for c in row:
                    out.append(value(c.coordinate))
            return out

        def nums(vals):
            return [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]

        funcs = {
            "SUM": lambda *a: sum(nums(_flat(a))),
            "AVERAGE": lambda *a: statistics.fmean(nums(_flat(a))) if nums(_flat(a)) else "#DIV/0!",
            "MIN": lambda *a: min(nums(_flat(a))) if nums(_flat(a)) else 0,
            "MAX": lambda *a: max(nums(_flat(a))) if nums(_flat(a)) else 0,
            "COUNT": lambda *a: len(nums(_flat(a))),
            "COUNTA": lambda *a: len([v for v in _flat(a) if v not in (None, "")]),
            "ROUND": lambda x, n=0: round(x, int(n)),
            "ABS": abs,
        }

        def _eval(expr, depth):
            if depth > 20:
                return "#CYCLE"
            try:
                def rep(m):
                    if m.group(2):
                        return f"__R({m.group(1)!r},{m.group(2)!r})"
                    return f"__V({m.group(1)!r})"
                py = _REF.sub(rep, expr)
                py = re.sub(r"\b([A-Z]+)\(", lambda m: f"__F['{m.group(1)}'](" if m.group(1) in funcs else m.group(0), py)
                py = py.replace("^", "**").replace("<>", "!=")
                if re.search(r"[A-Za-z_]\w*\(", re.sub(r"__[RVF](\[|\()", "", py)):
                    return f"(not computed: {expr})"
                return eval(py, {"__builtins__": {}}, {"__R": cells, "__V": lambda c: value(c, depth), "__F": funcs})
            except Exception as e:  # noqa: BLE001
                return f"(error computing {expr}: {type(e).__name__})"

        shown = 0
        for row in ws.iter_rows():
            vals = []
            for c in row:
                if c.value is None:
                    continue
                if isinstance(c.value, str) and c.value.startswith("="):
                    r = value(c.coordinate)
                    vals.append(f"{c.coordinate}: {c.value} -> {round(r, 6) if isinstance(r, float) else r}")
                else:
                    vals.append(f"{c.coordinate}: {c.value!r}")
            if vals:
                print("   " + " | ".join(vals))
                shown += 1
                if shown >= max_rows:
                    print(f"   ... ({ws.max_row - shown} more rows)")
                    break
        imgs = len(getattr(ws, "_images", []))
        charts = len(getattr(ws, "_charts", []))
        if imgs or charts:
            print(f"   pictures: {imgs}, charts: {charts}")


def _flat(a):
    out = []
    for x in a:
        if isinstance(x, (list, tuple)):
            out.extend(_flat(x))
        else:
            out.append(x)
    return out


# ---------------- Word ----------------
def _docx(path, max_rows):
    from docx import Document
    d = Document(path)
    n = 0
    for p in d.paragraphs:
        if p.text.strip():
            style = p.style.name if p.style is not None else ""
            tag = f"[{style}] " if style and style != "Normal" else ""
            print(f"   {tag}{p.text[:300]}")
            n += 1
            if n >= max_rows:
                print("   ...")
                break
    for i, t in enumerate(d.tables, 1):
        print(f"-- table {i} ({len(t.rows)} rows x {len(t.columns)} columns)")
        for r in t.rows[:max_rows]:
            print("   " + " | ".join(c.text.strip()[:40] for c in r.cells))
    print(f"-- pictures: {len(d.inline_shapes)}, sections: {len(d.sections)}")


# ---------------- PowerPoint ----------------
def _pptx(path, max_rows):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    p = Presentation(path)
    for i, s in enumerate(p.slides, 1):
        title = s.shapes.title.text if s.shapes.title is not None and s.shapes.title.has_text_frame else ""
        kinds = {"pictures": 0, "charts": 0, "tables": 0}
        texts = []
        for sh in s.shapes:
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                kinds["pictures"] += 1
            if getattr(sh, "has_chart", False) and sh.has_chart:
                kinds["charts"] += 1
            if getattr(sh, "has_table", False) and sh.has_table:
                kinds["tables"] += 1
            if sh.has_text_frame and sh.text_frame.text.strip() and sh != s.shapes.title:
                texts.append(sh.text_frame.text.strip().replace("\n", " / ")[:200])
        extra = ", ".join(f"{v} {k}" for k, v in kinds.items() if v)
        empty = "" if texts or any(kinds.values()) else "  (EMPTY apart from the title)"
        print(f"-- slide {i}: {title!r}{' [' + extra + ']' if extra else ''}{empty}")
        for t in texts:
            print(f"   {t}")


# ---------------- PDF / CSV ----------------
def _pdf(path, max_rows):
    data = open(path, "rb").read()
    pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
    print(f"   {pages} page(s); text can't be extracted here, so check the content in the code that made it")


def _csv(path, max_rows):
    import csv
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        rows = list(csv.reader(f))
    print(f"   {len(rows)} rows")
    for r in rows[:max_rows]:
        print("   " + " | ".join(r))
