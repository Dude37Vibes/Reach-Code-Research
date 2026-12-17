"""The problem report ("Something went wrong"): what helps to find a fault, as one .zip that the user saves and passes on
by hand. Reach itself sends it nowhere.

What goes in is chosen here, file by file; nothing is copied as a whole. Every text then passes clean(): keys, passwords,
e-mail addresses, user and computer names, addresses at home and the names of other accounts are replaced. The page shows
each file before it is saved, and saves exactly what it showed.

    report.py            writes a report to the desktop (Start menu: "Save a problem report"); Reach needn't be running
"""
import ctypes
import glob
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile

if __name__ == "__main__":              # started with -I: this folder isn't on the path by itself
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import leakguard  # noqa: E402
import paths  # noqa: E402
import updater  # noqa: E402

LINES, MOST, MOST_ALL = 2000, 2_000_000, 20_000_000
NAME = re.compile(r"[a-z0-9-]{1,40}\.(?:txt|json|ini|log)")

ABOUT = {
    "what-happened.txt": "what you wrote",
    "versions.txt": "versions of Reach, Windows and the graphics driver, memory and free space",
    "settings.json": "this account's settings: switches and numbers",
    "page-errors.txt": "errors that the chat page noticed since it was opened",
    "chat.txt": "this chat as text",
    "chat.json": "this chat with its tool calls, for a program",
    "server.ini": "the server's settings",
    "gateway.log": "the end of the log of Reach's page and tools",
    "launcher.log": "the end of the log of starting and stopping",
    "update.json": "the result of the last update",
    "app.log": "the end of the Reach App's log",
    "map-compile.log": "the log of the last map that was compiled",
}


# ---------------------------------------------------------------- taking out what is private

_USERS = re.compile(r"(?i)((?:[a-z]:|/[a-z]|/mnt/[a-z])?(?:\\\\|\\|/)(?:users|documents and settings)(?:\\\\|\\|/))([^\\/:*?\"<>|\r\n]+(?=[\\/])|[^\\/:*?\"<>|\s]+)")
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_HOME4 = re.compile(r"(?<![\d.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|169\.254(?:\.\d{1,3}){2}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2})(?![\d.]*\d)")
_HOME6 = re.compile(r"(?i)(?<![0-9a-f:])(?:fe[89ab][0-9a-f]|f[cd][0-9a-f]{2}):[0-9a-f:]{2,}(?:%\w+)?")
_HOSTS = re.compile(r"(?i)\b[\w-]+(?:\.[\w-]+)*\.(?:local|lan|home|fritz\.box|ts\.net|home\.arpa)\b")
_SETTING = re.compile(r"(?im)^(\s*[\w.-]*(?:key|password|passwd|secret|token|cookie|credential)[\w.-]*\s*[=:]\s*)(\S.*)$")
_HEADER = re.compile(r"(?i)\b((?:authorization|cookie|set-cookie|x-reach-code-secret|x-api-key)[\"']?\s*[:=]\s*[\"']?)([^\r\n\"']+)")
_ASKED = re.compile(r"(/[\w/.-]*)\?[^\s\"'<>]+")


def accounts():
    """All account names, read beside a running Reach."""
    p = os.path.join(paths.DATA, "reach.db")
    if not os.path.exists(p):
        return []
    db = sqlite3.connect("file:" + p.replace("\\", "/").replace("?", "%3f").replace("#", "%23") + "?mode=ro", uri=True, timeout=10)
    try:
        return [r[0] for r in db.execute("select name from users order by created, name")]
    finally:
        db.close()


def own_secrets():
    """Reach's own keys, as they stand in its files."""
    out = []
    for f in glob.glob(os.path.join(glob.escape(paths.DATA), "*.txt")):
        if re.search(r"key|secret|token", os.path.basename(f), re.I):
            try:
                with open(f, encoding="utf-8-sig", errors="replace") as h:
                    out += [x.strip() for x in h.read(20000).split("\n") if len(x.strip()) >= 8]
            except OSError:
                pass
    return out


def word(name):
    """The name by itself, also right after a line break that a log wrote as \\n."""
    return re.compile(r"(?i)(?:(?<![^\W_])|(?<=\\[nrt]))" + re.escape(name) + r"(?![^\W_])")


class Cleaner:
    """hide: further names of this PC's user and of the computer, from the Reach App."""
    def __init__(self, me=None, hide=()):
        self.secrets = sorted(set(own_secrets()), key=len, reverse=True)
        names = accounts()
        mine = [n for n in names if me and n.lower() == me.lower()]
        self.others = [n for n in names if n not in mine]
        self.names = [(n, f"account {i}") for i, n in enumerate(mine + self.others, 1 if mine or not me else 2)]
        self.hide = [(os.environ.get("USERNAME"), "<user>"), (os.environ.get("COMPUTERNAME"), "<computer>")] + \
                    [(str(h), "<user>") for h in list(hide or ())[:6]]
        self.words = [(word(n), to)
                      for n, to in sorted(self.names + [(n, to) for n, to in self.hide if n and len(n) > 1], key=lambda x: -len(x[0]))]

    def __call__(self, text):
        text = str(text or "").replace("\0", "")
        for s in self.secrets:
            text = text.replace(s, "<key>")
        text = _HEADER.sub(r"\1<left out>", text)
        text = _SETTING.sub(r"\1<left out>", text)
        for s in sorted(set(leakguard.all_keys(text)), key=len, reverse=True):
            text = text.replace(s, "<key>")
        text = _USERS.sub(r"\1<user>", text)
        text = _MAIL.sub("<e-mail>", text)
        for rx in (_HOME4, _HOME6, _HOSTS):
            text = rx.sub("<address>", text)
        for rx, to in self.words:
            text = rx.sub(to, text)
        return text

    def all(self, x):
        """Every text in a list or dict: before it becomes JSON, where a line break would hide a name."""
        if isinstance(x, str):
            return self(x)
        if isinstance(x, dict):
            return {self(k): self.all(v) for k, v in x.items()}
        return [self.all(v) for v in x] if isinstance(x, list) else x

    def log(self, text):
        """A log also loses what was asked for in an address."""
        return self(_ASKED.sub(r"\1?<left out>", text))


# ---------------------------------------------------------------- the parts

def tail(path, lines=LINES):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - MOST))
            data = f.read()
    except OSError:
        return None
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "replace").replace("\r\n", "\n")
    return "\n".join(text.split("\n")[-lines - 1:])


def _ask_windows(script):
    try:
        r = subprocess.run([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile", "-NonInteractive",
                            "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script], capture_output=True, timeout=25, stdin=subprocess.DEVNULL, creationflags=0x08000000)
        return r.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


class _Memory(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(n, ctypes.c_ulonglong) for n in ("total", "free", "a", "b", "c", "d", "e")]


def versions(app):
    gb = lambda n: f"{n / 1024 ** 3:.1f} GB"  # noqa: E731
    out = [f"Report made: {time.strftime('%Y-%m-%d %H:%M')}", f"Reach Server: {updater.installed_version()}"]
    if isinstance(app, dict) and app.get("version"):
        out.append(f"Reach App: {app['version']}")
        out += [f"  add-on {a.get('id')}: {a.get('version') or 'installed'}" for a in app.get("addons") or [] if isinstance(a, dict)]
        out += ["", "The PC with the Reach App:", str(app.get("pc") or "")[:2000]]
    out += ["", "The PC with Reach Server:"]
    out.append(_ask_windows("$o=Get-CimInstance Win32_OperatingSystem;\"$($o.Caption) $($o.Version)\";"
                            "Get-CimInstance Win32_VideoController|%{\"Graphics: $($_.Name), driver $($_.DriverVersion)\"}") or "Windows " + ".".join(map(str, sys.getwindowsversion()[:3])))
    try:
        m = _Memory(size=ctypes.sizeof(_Memory))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        out.append(f"Memory: {gb(m.total)}, free {gb(m.free)}")
        for what, p in (("program", paths.HOME), ("data", paths.ROOT)):
            d = shutil.disk_usage(p)
            out.append(f"Drive with Reach's {what}: {gb(d.free)} free of {gb(d.total)}")
    except OSError:
        pass
    return "\n".join(out)


def settings(config, more):
    """Switches, numbers and short choices; never texts such as instructions, nor anything named like a key or an address."""
    out = {}
    for k, v in (config if isinstance(config, dict) else {}).items():
        if re.search(r"key|token|secret|password|server|header|message|prompt|instruction|url|cookie|custom", str(k), re.I):
            continue
        if isinstance(v, (bool, int, float)) or isinstance(v, str) and len(v) <= 40 and "\n" not in v:
            out[str(k)] = v
    return {"reach": more, "chat page": out}


# What these tools return is the subject of a search or a command and helps to find a fault. Every other tool's result may hold
# files, memory, other chats or instructions: of those only an error is kept.
_SHOWN = re.compile(r"web_|page_fetch|pdf_read|archive_|reddit_|browser_|sources_|assets_|code_run|map_|run_command|command_output|glob|list_dir")
_PRIVATE = re.compile(r"memory_|chats_|skills_|notebook_|files_|project|write_file|edit_file|multi_edit|pages_save")
_ERROR = re.compile(r"\s*(?:\{\"error\"|\W{0,3}(?:error|failed|not (?:run|sent|found|allowed)|no such|the user|traceback|exit code [^0]))", re.I)
_PICTURE = re.compile(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]+")


def _short(text, most):
    text = _PICTURE.sub("<picture>", str(text or ""))
    return text if len(text) <= most else f"{text[:most * 2 // 3]}\n<{len(text) - most} characters left out>\n{text[-(most // 3):]}"


def _calls(m):
    c = m.get("toolCalls")
    try:
        c = json.loads(c) if isinstance(c, str) and c else c
    except ValueError:
        c = None
    return [x for x in c if isinstance(x, dict)] if isinstance(c, list) else []


def chat_files(data):
    """(text, data) of a stored chat, without instructions, attachments, pictures and what tools read from files."""
    msgs = sorted((m for m in data.get("messages") or [] if isinstance(m, dict)), key=lambda m: int(m.get("timestamp") or 0))
    names = {c.get("id"): (c.get("function") or {}).get("name") or "" for m in msgs for c in _calls(m)}
    out, text = [], []
    for m in msgs:
        role, body = m.get("role"), str(m.get("content") or "")
        if role == "system":
            body = "<instructions left out>" if body else ""
        elif role == "tool":
            name = names.get(m.get("toolCallId"), "")
            body = _short(body, 3000) if _SHOWN.match(name) else _short(body, 600) if _ERROR.match(body) else f"<{len(body)} characters left out>"
        else:
            for rx in (leakguard._ATTACHED, leakguard._MENTIONED):      # files that the page or the app put into the message
                at = rx.search(body) if role == "user" else None
                if at:
                    body = body[:at.start()] + "\n<files left out>"
            body = _short(body, 20000)
        row = {"id": m.get("id"), "parent": m.get("parent"), "children": m.get("children"), "role": role, "time": m.get("timestamp"), "content": body}
        if m.get("toolCallId"):
            row["toolCallId"] = m["toolCallId"]
        calls = []
        for c in _calls(m):
            f = c.get("function") or {}
            args = str(f.get("arguments") or "")
            calls.append({"id": c.get("id"), "name": f.get("name"), "arguments": f"<{len(args)} characters left out>" if _PRIVATE.match(str(f.get("name"))) else _short(args, 1500)})
        if calls:
            row["calls"] = calls
        if m.get("reasoningContent"):
            row["thinking"] = f"<{len(str(m['reasoningContent']))} characters left out>"
        if isinstance(m.get("extra"), list) and m["extra"]:
            row["attached"] = [str(e.get("type") or "file") for e in m["extra"] if isinstance(e, dict)]
        if isinstance(m.get("timings"), dict):
            row["timings"] = {k: v for k, v in m["timings"].items() if isinstance(v, (int, float))}
        out.append(row)
        try:
            at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(m.get("timestamp") or 0) / 1000))
        except (ValueError, OSError, OverflowError):
            at = ""
        text.append(f"=== {role} {at}\n{body}" + "".join(f"\n[calls {c['name']}: {c['arguments']}]" for c in calls) +
                    (f"\n[attached: {', '.join(row['attached'])}]" if row.get("attached") else ""))
    c = data.get("conversation") or {}
    return "\n\n".join(text), {"shown": c.get("currNode"), "messages": out}


def collect(user, admin, what="", chat=None, config=None, reach=None, page_errors=None, app=None):
    """[(name, text)], clean. user None: the PC's own user, from the Start menu."""
    app = app if isinstance(app, dict) else {}
    clean = Cleaner(user, app.get("hide") if isinstance(app.get("hide"), list) else ())
    files = [("what-happened.txt", clean(str(what or "").strip()[:20000]))] if str(what or "").strip() else []
    files.append(("versions.txt", clean(versions(app))))
    if user:
        files.append(("settings.json", json.dumps(clean.all(settings(config, reach or {})), ensure_ascii=False, indent=1)))
    rows = [e for e in page_errors or [] if isinstance(e, dict)][-50:]
    if rows:
        files.append(("page-errors.txt", clean.log("\n".join(f"{str(e.get('time'))[:30]}  {str(e.get('text'))[:1500]}  ({str(e.get('place'))[:300]})" for e in rows))))
    if chat:
        a, b = chat_files(chat)
        files += [("chat.txt", clean(a)), ("chat.json", json.dumps(clean.all(b), ensure_ascii=False, indent=1))]
    gate = tail(os.path.join(paths.DATA, "gateway.log"))
    if admin:
        ini = tail(os.path.join(paths.SETTINGS, "server.ini"))
        for name, text in (("server.ini", ini), ("gateway.log", gate), ("launcher.log", tail(os.path.join(paths.DATA, "restart.log"))),
                           ("update.json", tail(os.path.join(paths.DATA, "update-result.json")))):
            if text:
                files.append((name, clean.log(text)))
    elif gate and user:             # only the lines with this account's name, and none that names another one too
        me, theirs = word(user), [word(n) for n in clean.others]
        mine = [x for x in gate.split("\n") if me.search(x) and not any(t.search(x) for t in theirs)]
        if mine:
            files.append(("gateway.log", clean.log("\n".join(mine))))
    given = app.get("files") if isinstance(app.get("files"), dict) else {}
    for name in ("app.log", "map-compile.log"):
        if isinstance(given.get(name), str) and given[name].strip():
            files.append((name, clean.log("\n".join(given[name][-MOST:].split("\n")[-LINES:]))))
    return [(n, t if len(t) <= MOST else t[-MOST:]) for n, t in files]


def package(files):
    """The .zip of [(name, text)], with a list of what is in it."""
    size, seen, out = 0, set(), io.BytesIO()
    for name, text in files:
        size += len(text)
        if not NAME.fullmatch(name) or name not in ABOUT or name in seen or size > MOST_ALL:
            raise ValueError("these files can't be saved as a report")
        seen.add(name)
    read = ("A problem report from Reach\n===========================\n\nReach has sent this file to nobody. Whoever has it, got it from you.\n\nIn it:\n" +
            "".join(f"- {n}: {ABOUT[n]}\n" for n, _ in files) +
            "\nTaken out or never in it: passwords, keys, sign-ins, memory, instructions, the model's thinking, project files, attachments and other chats. "
            "What tools read from files, memory, notebooks or other chats is left out as well, apart from their error messages. Names of accounts, "
            "Windows users and computers, e-mail addresses and addresses at home are replaced by words such as <user>.\n"
            "A program did that. If you wrote something private in the chat itself, it can still be there: look at chat.txt before you pass the file on.\n"
            "The model server keeps no log of its own, so there is none here.\n")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("READ-ME.txt", read)
        for name, text in files:
            z.writestr(name, text)
    return out.getvalue()


def file_name():
    return time.strftime("reach-report-%Y-%m-%d-%H%M%S.zip")


# ---------------------------------------------------------------- the page for when the chat page doesn't load

def page_body():
    return ('<p>Collects what helps to find a fault, for you to save as a file. Nothing is sent anywhere.</p><p><button id="reach-report-go">Make a report</button></p>'
            '<link rel="stylesheet" href="/reach/static/reach.css"><script src="/reach/static/reach-report.js"></script>'
            "<script>document.getElementById('reach-report-go').onclick=()=>window.__reachReport();window.__reachReport()</script>")


def main():
    """From the Start menu: to the desktop of whoever clicked."""
    files = collect(None, True)
    folder = _ask_windows("[Environment]::GetFolderPath('Desktop')")
    if not os.path.isdir(folder):
        folder = os.path.expanduser("~")
    target = os.path.join(folder, file_name())
    with open(target, "xb") as f:
        f.write(package(files))
    print(f"The report is on your desktop: {os.path.basename(target)}" if folder != os.path.expanduser("~") else f"The report is saved: {target}")
    print("Reach sent it nowhere. In it:")
    for name, text in files:
        print(f"  {name:20} {max(1, len(text.encode('utf-8', 'replace')) // 1024):6} KB  {ABOUT[name]}")
    print("A chat can't be added here. For that, use \"Something went wrong\" in the Reach menu of the chat page.")


if __name__ == "__main__":
    main()
