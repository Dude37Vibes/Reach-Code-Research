"""Browser tool proxy for Reach (MCP over stdio, standard library only).

Starts the Playwright browser server in Docker and sits between it and the chat:
  * offers only the browser actions Reach really uses (smaller tool list on every message)
  * long page snapshots come in parts; browser_snapshot_more gives the next part
  * screenshots are passed on as pictures the model can look at
  * adds browser_reverse_image_search (Google Lens, Bing, Yandex)
"""
import json, os, re, subprocess, sys, threading, queue, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402
import netguard  # noqa: E402

DOCKER = paths.DOCKER
NAME = f"reach-browser-{os.getpid()}"
# No folder of this PC is mounted: a picture for reverse image search is copied in when needed.
# --blocked-origins backs up the address check below (it also lists this PC's own addresses and its router).
BLOCKED_ORIGINS = ";".join(f"{s}://{h}{p}" for s in ("http", "https")
                           for h in ("localhost", "127.0.0.1", "host.docker.internal", "gateway.docker.internal")
                           + tuple(netguard.local_addresses())
                           for p in ("", ":5000", ":8080", ":8081"))
# pinned by digest, so an image update can't change it unnoticed
PLAYWRIGHT_IMAGE = "mcr.microsoft.com/playwright/mcp@sha256:34a09f5634672531a7955a6a9ae5a4934aa014ec7afc91606c91a8c060d30c14"
CHILD = [DOCKER, "run", "-i", "--rm", "--pull=never", "--label", "reach.browser=1", "--name", NAME,
         PLAYWRIGHT_IMAGE, "--isolated", "--blocked-origins", BLOCKED_ORIGINS]
MOVING = {"browser_navigate", "browser_navigate_back", "browser_click", "browser_type", "browser_press_key"}
KEEP = ["browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_click", "browser_type",
        "browser_press_key", "browser_take_screenshot", "browser_find"]
CAP = 8000
HIDDEN_CODE_TOOL = "browser_run_code_unsafe"

EXTRA_TOOLS = [
    {"name": "browser_snapshot_more",
     "description": "Read the next part of the last browser page that was cut short (long pages come in parts of 8,000 characters).",
     "inputSchema": {"type": "object", "properties": {
         "offset": {"type": "integer", "description": "Character offset given in the cut-off note"}}, "required": ["offset"]}},
    {"name": "browser_reverse_image_search",
     "description": "Reverse image search: find web pages that show the same or a similar picture (a cover, a product, a person, a pattern). Sends the picture to Google Lens, Bing Visual Search and Yandex Images and returns the matching pages. The picture can be an image link or the name of a picture in this chat's project files.",
     "inputSchema": {"type": "object", "properties": {
         "source": {"type": "string", "description": "Image URL, or a picture file name from files_list"},
         "engines": {"type": "string", "description": "Optional: comma-separated subset of google, bing, yandex (default all three)"}},
         "required": ["source"]}},
]

COLLECT_JS = r"""
const host = location.hostname;
const seen = new Set(); const links = [];
for (const a of document.querySelectorAll('a[href]')) {
  const href = a.href; if (!href.startsWith('http')) continue;
  let h; try { h = new URL(href).hostname; } catch { continue; }
  if (/(google|gstatic|bing|microsoft|yandex|ya\.ru|msn)\./.test(h)) continue;
  const text = (a.innerText || a.getAttribute('aria-label') || a.title || '').replace(/\s+/g, ' ').trim();
  if (text.length < 3 || seen.has(href)) continue;
  seen.add(href); links.push(text.slice(0, 140) + ' â€” ' + href);
  if (links.length >= 30) break;
}
const body = (document.body ? document.body.innerText : '').replace(/\n{2,}/g, '\n').slice(0, 1500);
return 'Page: ' + document.title + ' (' + location.href + ')\nText at top of page:\n' + body + '\n\nResult links:\n' + links.join('\n');
"""

ENGINES = {
    "google": {
        "url": "https://lens.google.com/uploadbyurl?url={u}",
        "upload": "await page.goto('https://images.google.com/', {waitUntil: 'domcontentloaded'});"
                  "const b = page.locator('[aria-label=\"Search by image\"], [aria-label=\"Search by Image\"]').first();"
                  "if (await b.count()) await b.click();"
                  "await page.locator('input[type=file]').first().setInputFiles(FILE);",
    },
    "bing": {
        "url": "https://www.bing.com/images/search?view=detailv2&iss=sbi&form=SBIVSP&sbisrc=UrlPaste&q=imgurl:{u}",
        "upload": "await page.goto('https://www.bing.com/images/feed', {waitUntil: 'domcontentloaded'});"
                  "await page.waitForTimeout(1500);"
                  "await page.locator('#sb_fileinput, input[type=file]').first().setInputFiles(FILE);",
    },
    "yandex": {
        "url": "https://yandex.com/images/search?rpt=imageview&url={u}",
        "upload": "await page.goto('https://yandex.com/images/', {waitUntil: 'domcontentloaded'});"
                  "await page.waitForTimeout(1500);"
                  "await page.locator('input[type=file]').first().setInputFiles(FILE);",
    },
}


def safe_part(text, default):
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", str(text or "")).strip("-.")
    return text[:80] or default


class Child:
    def __init__(self):
        self.proc = subprocess.Popen(CHILD, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.q = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()
        self.next_id = 10_000_000

    def _reader(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.q.put(json.loads(line))
            except ValueError:
                pass
        self.q.put(None)

    def send(self, msg):
        self.proc.stdin.write(json.dumps(msg).encode() + b"\n")
        self.proc.stdin.flush()

    def request(self, method, params, mid=None):
        if mid is None:
            self.next_id += 1
            mid = self.next_id
        self.send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        while True:
            msg = self.q.get()
            if msg is None:
                raise RuntimeError("The browser server stopped.")
            if msg.get("id") == mid and ("result" in msg or "error" in msg):
                return msg
            if "method" in msg and "id" in msg:  # a request from the browser server: answer it plainly
                result = {"roots": []} if msg["method"] == "roots/list" else {}
                self.send({"jsonrpc": "2.0", "id": msg["id"], "result": result})


last_full = {"text": ""}


def convert_result(result):
    """Turn images into data lines the chat shows to the model, and cut long text."""
    parts, texts = result.get("content") or [], []
    for p in parts:
        if p.get("type") == "text":
            texts.append(p.get("text", ""))
        elif p.get("type") == "image" and p.get("data"):
            texts.append(f"Screenshot:\ndata:{p.get('mimeType', 'image/png')};base64,{p['data']}")
    text = "\n".join(texts)
    images = [t for t in texts if t.startswith("Screenshot:")]
    plain = "\n".join(t for t in texts if not t.startswith("Screenshot:"))
    if len(plain) > CAP:
        last_full["text"] = plain
        plain = plain[:CAP] + (f"\n\n[Page cut at {CAP:,} of {len(last_full['text']):,} characters. "
                               f"Call browser_snapshot_more with offset={CAP} for the next part, "
                               "or browser_find to jump to specific text.]")
        text = "\n".join([plain] + images)
    return {"content": [{"type": "text", "text": text}], "isError": bool(result.get("isError"))}


def result_url(result):
    text = "\n".join(p.get("text", "") for p in (result or {}).get("content", []) if p.get("type") == "text")
    m = re.search(r"Page URL:\s*(\S+)", text)
    return m.group(1) if m else None


def page_ok(child, result):
    """After an action that can change the page: if the browser ended up on this PC or the home network
    (for example a public page redirecting to the router), go back, or to a blank page (update list 4, B2)."""
    url = result_url(result)
    if not url:
        try:
            url = run_code(child, "async (page) => page.url()").strip().strip('"')
        except Exception:  # noqa: BLE001
            return True
    if not url or url.startswith(("about:", "data:", "chrome-error:")) or netguard.url_allowed(url):
        return True
    for step in ("browser_navigate_back", "blank"):
        try:
            if step == "blank":
                child.request("tools/call", {"name": "browser_navigate", "arguments": {"url": "about:blank"}})
                return False
            back = child.request("tools/call", {"name": step, "arguments": {}})
            u = result_url(back.get("result"))
            if u and (u.startswith("about:") or netguard.url_allowed(u)):
                return False
        except Exception:  # noqa: BLE001
            pass
    return False


def run_code(child, code):
    res = child.request("tools/call", {"name": HIDDEN_CODE_TOOL, "arguments": {"code": code}})
    if "error" in res:
        return f"Error: {res['error'].get('message')}"
    out = "\n".join(p.get("text", "") for p in res["result"].get("content", []) if p.get("type") == "text")
    m = re.search(r"### Result\s*\n(.*?)(?:\n### |\Z)", out, re.S)
    return (m.group(1) if m else out).strip()


def reverse_search(child, args):
    ctx = args.get("_ctx") or {}
    src = (args.get("source") or "").strip()
    wanted = [e.strip().lower() for e in (args.get("engines") or "yandex,bing,google").split(",") if e.strip()]
    is_url = bool(re.match(r"^https?://", src, re.I))
    tmp_file = None
    if is_url:  # search engines no longer accept image links reliably: download, then upload the file
        import hashlib, urllib.request
        if netguard.check_redirects(src):
            return {"content": [{"type": "text", "text": netguard.REFUSAL}], "isError": True}
        try:   # netguard.safe_get: every redirect checked, connection made to the checked address (merge fix 5)
            data, _, _ = netguard.safe_get(src, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36",
                                                         "Accept": "image/*,*/*"}, limit=15_000_000, timeout=40)
        except netguard.Refused:
            return {"content": [{"type": "text", "text": netguard.REFUSAL}], "isError": True}
        except Exception as e:  # noqa: BLE001
            return {"content": [{"type": "text", "text": f"Could not download that picture: {e}"}], "isError": True}
        ext = ".png" if data.startswith(b"\x89PNG") else ".gif" if data.startswith(b"GIF8") else ".webp" if data[8:12] == b"WEBP" else ".jpg"
        name = hashlib.sha1(src.encode()).hexdigest()[:16] + ext
        tmp_dir = os.path.join(paths.NOTEBOOK, "_tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        host_path = tmp_file = os.path.join(tmp_dir, name)
        with open(host_path, "wb") as f:
            f.write(data)
        is_url = False
    else:
        name = os.path.basename(src.replace("\\", "/"))
        host_path = os.path.join(paths.NOTEBOOK, safe_part(ctx.get("user"), "local"), safe_part(ctx.get("chat"), "unsorted"), "files", name)
        if not os.path.exists(host_path):
            return {"content": [{"type": "text", "text": "No such picture in this chat's project files. Use files_list, or give an image link."}], "isError": True}
    # copy just this one picture into the browser container (nothing of this PC is mounted there)
    container_path = "/tmp/reach-upload-" + re.sub(r"[^A-Za-z0-9._-]", "-", name)
    cp = subprocess.run([DOCKER, "cp", host_path, f"{NAME}:{container_path}"], capture_output=True, timeout=60)
    if tmp_file:
        try:
            os.remove(tmp_file)
        except OSError:
            pass
    if cp.returncode != 0:
        return {"content": [{"type": "text", "text": "Could not pass the picture to the browser: " +
                             cp.stderr.decode("utf-8", "replace")[:300]}], "isError": True}
    sections = []
    for eng in wanted:
        if eng not in ENGINES:
            continue
        spec = ENGINES[eng]
        if is_url:
            nav = f"await page.goto({json.dumps(spec['url'].format(u=urllib.parse.quote(src, safe='')))}, {{waitUntil: 'domcontentloaded'}});"
        else:
            nav = ("let before = '';" + spec["upload"].replace("FILE", json.dumps(container_path))
                   .replace("setInputFiles(", "setInputFiles(", 1))
            nav = nav.replace("await page.locator(", "before = page.url(); await page.locator(", 1) if "before = page.url()" not in nav else nav
            nav += (" await page.waitForURL(u => u.toString() !== before, {timeout: 25000}).catch(() => {});"
                    " if (page.url() === before) return 'NO_RESULTS_PAGE';")
        code = ("async (page) => { " + nav +
                " await page.waitForLoadState('networkidle', {timeout: 15000}).catch(() => {});"
                " await page.waitForTimeout(2500);"
                " return await page.evaluate(() => {" + COLLECT_JS + "}); }")
        try:
            text = run_code(child, code)
        except Exception as e:  # noqa: BLE001
            text = f"Error: {e}"
        low = text.lower()
        if "NO_RESULTS_PAGE" in text:
            text = "This engine did not open a results page for the upload, so it gave no results (not a sign that nothing matches)."
        elif "captcha" in low or "unusual traffic" in low or "are you a robot" in low or "not a robot" in low:
            text = ("This engine showed a robot check (CAPTCHA), so it gave no results. Do not try to get around it; "
                    "use the other engines, or ask the user to run this search themselves.\n" + text[:400])
        sections.append(f"## {eng.title()}\n{text[:5000]}")
    if not sections:
        return {"content": [{"type": "text", "text": "No known engine named. Use google, bing or yandex."}], "isError": True}
    return {"content": [{"type": "text", "text": "\n\n".join(sections)}], "isError": False}


def main():
    child = Child()
    out = sys.stdout.buffer
    lock = threading.Lock()

    def send(msg):
        with lock:
            out.write(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n")
            out.flush()

    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:  # notification: pass it on
            child.send(msg)
            continue
        try:
            if method == "initialize":
                params = dict(msg.get("params") or {})
                caps = dict(params.get("capabilities") or {})
                caps.pop("roots", None)
                params["capabilities"] = caps
                res = child.request("initialize", params, mid)
                send(res)
            elif method == "tools/list":
                res = child.request("tools/list", msg.get("params") or {}, mid)
                tools = res.get("result", {}).get("tools", [])
                kept = [t for t in tools if t["name"] in KEEP]
                kept.sort(key=lambda t: KEEP.index(t["name"]))
                send({"jsonrpc": "2.0", "id": mid, "result": {"tools": kept + EXTRA_TOOLS}})
            elif method == "tools/call":
                params = msg.get("params") or {}
                name = params.get("name")
                args = dict(params.get("arguments") or {})
                if name == "browser_snapshot_more":
                    full = last_full["text"]
                    off = max(0, int(args.get("offset") or 0))
                    if not full:
                        text = "Nothing was cut short. Use browser_snapshot to read the current page."
                    else:
                        part = full[off:off + CAP]
                        if off + CAP < len(full):
                            part += f"\n\n[Characters {off:,}-{off + len(part):,} of {len(full):,}. Next part: offset={off + CAP}.]"
                        else:
                            part += "\n\n[End of the page.]"
                        text = part
                    send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
                elif name == "browser_reverse_image_search":
                    send({"jsonrpc": "2.0", "id": mid, "result": reverse_search(child, args)})
                elif name in KEEP:
                    args.pop("_ctx", None)
                    if name == "browser_navigate":
                        target = str(args.get("url") or "").strip()
                        if target and not re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):
                            target = "http://" + target
                        if not netguard.url_allowed(target):
                            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": netguard.REFUSAL}], "isError": True}})
                            continue
                    res = child.request("tools/call", {"name": name, "arguments": args})
                    if "error" in res:
                        send({"jsonrpc": "2.0", "id": mid, "error": res["error"]})
                    elif name in MOVING and not page_ok(child, res["result"]):
                        send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text":
                              "The page tried to go to an address on this PC or the home network, so the browser went back. "
                              + netguard.REFUSAL}], "isError": True}})
                    else:
                        send({"jsonrpc": "2.0", "id": mid, "result": convert_result(res["result"])})
                else:
                    send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"Unknown browser tool {name}"}], "isError": True}})
            else:
                res = child.request(method, msg.get("params") or {}, mid)
                send(res)
        except Exception as e:  # noqa: BLE001
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})


if __name__ == "__main__":
    main()
