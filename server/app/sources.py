"""Free public sources that need no key and allow automated use: Crossref, DOAJ and the Library of Congress (papers and
library catalogues), the saved copies of a site in the Internet Archive and Common Crawl, and Poly Haven's free 3D assets.

Checked against each service's own pages on 2026-12-16. Requests go one at a time, no faster than PAUSE allows, with an
honest user agent. A service that asks to slow down is left alone for as long as it says. Look at a service's terms
again before adding one here.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse

import netguard
import nbcore
import paths

AGENT = os.environ.get("REACH_SOURCES_AGENT") or "Reach-Research"
PAUSE = {"api.crossref.org": 1.1,           # public pool: 1 search a second, one at a time
         "doaj.org": 0.6,                   # 2 a second
         "www.loc.gov": 3.2,                # 20 a minute, or an hour's block
         "web.archive.org": 2.0, "index.commoncrawl.org": 2.0,      # no number given; "do not overload"
         "api.polyhaven.com": 1.0}          # no number given
CREDIT = ("[Give the user the page link of each asset you name, and end your answer with: Powered by Poly Haven (https://polyhaven.com). "
          "All its assets are CC0: free for any use.]")
_last, _blocked = {}, {}


class SourceError(ValueError):
    pass


def get(url, limit=20_000_000, timeout=40):
    host = urllib.parse.urlsplit(url).netloc
    left = _blocked.get(host, 0) - time.time()
    if left > 0:
        raise SourceError(f"{host} asked to slow down; try it again in {int(left) + 1} seconds and use another source until then.")
    wait = _last.get(host, 0) + PAUSE[host] - time.time()
    if wait > 0:
        time.sleep(wait)
    try:
        data, _, _ = netguard.safe_get(url, headers={"User-Agent": AGENT, "Accept": "application/json"}, limit=limit, timeout=timeout)
        return data.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (429, 503):
            after = str(e.headers.get("Retry-After") or "") if e.headers else ""
            _blocked[host] = time.time() + (min(int(after), 86400) if after.isdigit() else 3600 if host == "www.loc.gov" else 60)
            raise SourceError(f"{host} asks to slow down. Use another source for now.")
        if e.code == 404:
            return ""
        raise SourceError(f"{host} answered {e.code}.")
    except (netguard.Refused, OSError) as e:
        raise SourceError(f"{host} could not be reached ({e}).")
    finally:
        _last[host] = time.time()


def get_json(url, **kw):
    text = get(url, **kw)
    try:
        return json.loads(text) if text else {}
    except ValueError:
        raise SourceError(f"{urllib.parse.urlsplit(url).netloc} gave an answer that can't be read.")


def plain(value, size):
    value = " ".join(str(v) for v in value) if isinstance(value, list) else str(value or "")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value)).strip()[:size]


# ---------- papers and library catalogues ----------

def crossref(query, n):
    d = get_json("https://api.crossref.org/works?" + urllib.parse.urlencode(
        {"query": query, "rows": n, "select": "DOI,title,author,issued,container-title,abstract,type"}))
    for x in (d.get("message") or {}).get("items") or []:
        who = ", ".join(a.get("family") or a.get("name") or "" for a in (x.get("author") or [])[:3])
        year = ((x.get("issued") or {}).get("date-parts") or [[None]])[0][0]
        yield plain(x.get("title"), 250), "https://doi.org/" + x.get("DOI", ""), "; ".join(
            str(p) for p in (who, year, plain(x.get("container-title"), 100), (x.get("type") or "").replace("-", " ")) if p), plain(x.get("abstract"), 300)


def doaj(query, n):
    # its search syntax gives some characters a meaning; plain words are what is meant here
    words = re.sub(r'[^\w\s"-]', " ", query)
    d = get_json(f"https://doaj.org/api/v4/search/articles/{urllib.parse.quote(words, safe='')}?pageSize={n}")
    for x in d.get("results") or []:
        b = x.get("bibjson") or {}
        link = next((u.get("url") for u in b.get("link") or [] if u.get("url")), "https://doaj.org/article/" + str(x.get("id", "")))
        who = ", ".join(a.get("name", "") for a in (b.get("author") or [])[:3])
        yield plain(b.get("title"), 250), link, "; ".join(str(p) for p in (who, b.get("year"), (b.get("journal") or {}).get("title"), "free to read") if p), plain(b.get("abstract"), 300)


def loc(query, n):
    d = get_json("https://www.loc.gov/search/?" + urllib.parse.urlencode({"q": query, "fo": "json", "c": n, "at": "results"}), timeout=60)
    for x in d.get("results") or []:
        if isinstance(x, dict) and x.get("url"):
            yield plain(x.get("title"), 250), re.sub(r"^http:", "https:", x["url"]), "; ".join(
                p for p in (plain(x.get("date"), 20), plain(x.get("original_format"), 80)) if p), plain(x.get("description"), 300)


SOURCES = {"crossref": crossref, "doaj": doaj, "loc": loc}


# ---------- saved copies of a site ----------

LONGEST = 400       # longer addresses are nearly always broken links

def wayback(url, text, n, years):
    q = [("url", url), ("output", "json"), ("limit", str(n)), ("fl", "timestamp,original,mimetype,statuscode"), ("filter", "statuscode:200"),
         ("collapse", "urlkey" if url.endswith("*") else "timestamp:6")]
    q += [(k, v) for k, v in zip(("from", "to"), years) if v]
    if text:
        q.append(("filter", "original:.*" + re.escape(text) + ".*"))
    d = get_json("https://web.archive.org/cdx/search/cdx?" + urllib.parse.urlencode(q), timeout=90) or []
    for t, original, kind, _ in d[1:]:
        if len(original) > LONGEST:
            continue
        yield f"{t[:4]}-{t[4:6]}-{t[6:8]} {original} ({kind}): https://web.archive.org/web/{t}/{original}"


def commoncrawl(url, text, n, years):
    if any(years):
        raise SourceError("commoncrawl only knows the newest crawl; for a year use from: wayback.")
    crawls = get_json("https://index.commoncrawl.org/collinfo.json")
    if not crawls:
        return
    q = [("url", url), ("output", "json"), ("limit", str(n * 3)), ("fl", "timestamp,url,mime,status"), ("filter", "=status:200")]
    if text:
        q.append(("filter", "~url:.*" + re.escape(text) + ".*"))
    seen = set()
    for line in get(f"https://index.commoncrawl.org/{crawls[0]['id']}-index?" + urllib.parse.urlencode(q), timeout=90).splitlines():
        try:
            x = json.loads(line)
        except ValueError:
            continue
        if len(seen) < n and len(x.get("url") or "x" * 999) <= LONGEST and x["url"] not in seen:
            seen.add(x["url"])
            yield f"{x['url']} ({x.get('mime', '')}, seen {x.get('timestamp', '')[:8]})"


SOURCES_TOOLS = [
    ("search", "Search open catalogues of papers and library collections. source: crossref (papers, books and reports of nearly all publishers), "
               "doaj (articles that are free to read), loc (Library of Congress: books, historic newspapers, photos, maps, recordings).",
     {"query": {"type": "string"}, "source": {"type": "string", "enum": list(SOURCES)}, "limit": {"type": "integer", "description": "1-25, default 10"}},
     ["query", "source"]),
    ("captures", "List the saved copies of a web page, or the pages of a whole site, also when it is gone. A page address lists its copies over time; "
                 "an address ending in * (example.com/manuals/*) lists the pages under it. from: wayback (Internet Archive, default) or commoncrawl (pages "
                 "in the newest public web crawl).",
     {"url": {"type": "string"}, "contains": {"type": "string", "description": "Optional: only addresses with this text, e.g. pdf"},
      "from": {"type": "string", "enum": ["wayback", "commoncrawl"]}, "year_from": {"type": "integer"}, "year_to": {"type": "integer"},
      "limit": {"type": "integer", "description": "1-100, default 30, oldest first"}}, ["url"]),
]


def _number(value, default, top):
    try:
        return max(1, min(top, int(value or default)))
    except (TypeError, ValueError):
        return default


def sources_call(name, args):
    if name == "search":
        find = SOURCES.get(args.get("source"))
        if not find:
            raise SourceError("source must be one of: " + ", ".join(SOURCES))
        out = [f"- {title}\n  {link}\n  {about}" + (f"\n  {text}" if text else "") for title, link, about, text in find(str(args["query"]).strip(), _number(args.get("limit"), 10, 25))]
        return "\n".join(out) or "No results. Try fewer or other words, or another source."
    if name == "captures":
        url = re.sub(r"^https?://", "", str(args["url"]).strip(), flags=re.I)
        if not re.match(r"[\w-]+(\.[\w-]+)+", url):
            raise SourceError("Give a web address such as example.com/page or example.com/*")
        find = commoncrawl if args.get("from") == "commoncrawl" else wayback
        years = [str(args.get(k) or "") for k in ("year_from", "year_to")]
        if any(y and not re.fullmatch(r"(19|20)\d\d", y) for y in years):
            raise SourceError("Give years as four digits, e.g. 2005.")
        out = list(find(url, str(args.get("contains") or "").strip(), _number(args.get("limit"), 30, 100), years))
        return "\n".join("- " + x for x in out) or "No saved copies found there."
    raise SourceError("unknown tool")


# ---------- free 3D assets ----------

KINDS = {"hdris": 0, "textures": 1, "models": 2}
CACHE = os.path.join(paths.DATA, "polyhaven.json")


def catalogue():
    """Poly Haven's list of assets, asked for once a day."""
    d = nbcore.read_json(CACHE, {})
    if d.get("assets") and time.time() - d.get("at", 0) < 86400:
        return d["assets"]
    try:
        assets = get_json("https://api.polyhaven.com/assets", timeout=90)
    except SourceError:
        if d.get("assets"):
            return d["assets"]
        raise
    keep = {k: {f: v.get(f) for f in ("name", "type", "categories", "tags", "dimensions", "polycount", "max_resolution", "download_count")}
            for k, v in assets.items() if isinstance(v, dict)}
    if not keep:
        raise SourceError("Poly Haven gave no list of assets.")
    os.makedirs(paths.DATA, exist_ok=True)
    nbcore.write_json(CACHE, {"at": time.time(), "assets": keep})
    return keep


def _stem(w):
    return w[:-2] if w.endswith("es") and len(w) > 4 and w[-3] in "sxh" else w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 3 else w


def _words(s):
    return {_stem(w) for w in re.findall(r"[a-z]+|\d+", str(s).lower())}


ASSETS_TOOLS = [
    ("search", "Find free CC0 3D assets on Poly Haven for maps, games and renders: textures (walls, floors, ground, metal, wood...), models (props, "
               "furniture, plants, rocks...) and hdris (skies and surroundings for light).",
     {"query": {"type": "string", "description": "What it should show, e.g. rusty metal door"},
      "kind": {"type": "string", "enum": list(KINDS), "description": "Optional"}}, ["query"]),
    ("files", "The download links of one Poly Haven asset, with sizes, for one resolution and format. ",
     {"id": {"type": "string", "description": "The id from assets_search"}, "resolution": {"type": "string", "description": "1k (default), 2k, 4k..."},
      "format": {"type": "string", "description": "Models: blend, gltf, fbx. Textures: png, jpg. Hdris: hdr, exr"}}, ["id"]),
]


def assets_call(name, args):
    if name == "search":
        want, kind = _words(args["query"]), KINDS.get(args.get("kind"))
        if not want:
            raise SourceError("Say what the asset should show.")
        hits = []
        for k, a in catalogue().items():
            if kind is not None and a.get("type") != kind:
                continue
            named, tagged = _words(f"{a.get('name')} {k}"), _words(" ".join((a.get("tags") or []) + (a.get("categories") or [])))
            found = want & (named | tagged)
            if found:
                hits.append((len(found), len(want & named), a.get("download_count") or 0, k, a))
        hits.sort(key=lambda h: h[:3], reverse=True)
        if not hits:
            return "Nothing there matches. Try simpler words (material, object or place).\n" + CREDIT
        best = [h for h in hits if h[0] == hits[0][0]] if hits[0][0] > 1 else hits
        out = []
        for _, _, _, k, a in (best if len(best) >= 5 else hits)[:15]:
            what = next((n[:-1] for n, t in KINDS.items() if t == a.get("type")), "asset")
            size = [round(x / 1000, 2) for x in a.get("dimensions") or [] if isinstance(x, (int, float))]
            extra = (f", about {' x '.join(f'{x:g}' for x in size)} m" if size else "") + (f", {a['polycount']} polygons" if a.get("polycount") else "")
            out.append(f"- {a.get('name')} ({what}{extra}), id: {k}\n  https://polyhaven.com/a/{k}\n  picture: https://cdn.polyhaven.com/asset_img/thumbs/{k}.png?width=512")
        return f"{len(hits)} match, best first:\n" + "\n".join(out) + "\n" + CREDIT
    if name == "files":
        ident = str(args["id"]).strip().rstrip("/").split("/")[-1]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", ident):
            raise SourceError("Give an id from assets_search.")
        d = get_json(f"https://api.polyhaven.com/files/{ident}")
        if not isinstance(d, dict) or not d:
            raise SourceError("Poly Haven has no asset with that id; find it with assets_search.")
        res, fmt = str(args.get("resolution") or "1k").lower(), str(args.get("format") or "").lower()
        found, offered = [], set()

        def walk(node, trail):
            if isinstance(node.get("url"), str):
                offered.add((trail[-2] if len(trail) > 1 else "", trail[-1]))
                if res in trail and (fmt in trail if fmt else True):
                    found.append((" ".join(t for t in trail if t != res), node))
                return
            for k, v in node.items():
                if isinstance(v, dict):
                    walk(v, trail + [k])
        walk(d, [])
        if not found:
            raise SourceError("Not in that resolution and format. It has: " + ", ".join(sorted({f"{r} {f}" for r, f in offered})))
        if not fmt and any(t.startswith("gltf") for t, _ in found):       # a model: one complete file set, not every format
            found = [f for f in found if f[0].startswith("gltf")]
        mb = lambda n: f"{(n or 0) / 1048576:.1f} MB"
        out = []
        for t, f in found[:30]:
            out.append(f"- {t}: {f['url']} ({mb(f.get('size'))})")
            for rel, inc in list((f.get("include") or {}).items())[:30]:
                out.append(f"    needs, saved as {rel} beside it: {inc.get('url')} ({mb(inc.get('size'))})")
        return f"{ident} at {res}:\n" + "\n".join(out) + "\n" + CREDIT
    raise SourceError("unknown tool")
