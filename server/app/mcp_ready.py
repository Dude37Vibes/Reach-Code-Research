"""Go-between for tool servers that load slowly (MCP over stdio, standard library only).

The model server gives each tool server about 10 seconds to list its tools and otherwise runs without them until the
next start. The research tools take longer than that on many PCs, so this answers "which tools do you have?" from a
saved list while the real tool server is still loading, and passes everything else on.

  python mcp_ready.py NAME COMMAND ...      the go-between itself (mcp.json starts it)
  python mcp_ready.py --prepare MCP_JSON    makes the saved lists that are missing (the launcher runs it before the model
                                            server; the first time this also installs the page and PDF readers)
The list is made again when the version of Reach or the command changes.
"""
import hashlib
import json
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402

FOLDER = os.path.join(paths.DATA, "tool-lists")
PREPARE_SECONDS = 300


def list_file(name, command):
    key = hashlib.sha256(json.dumps([os.path.dirname(os.path.abspath(__file__)), command]).encode()).hexdigest()[:16]
    return os.path.join(FOLDER, f"{name}-{key}.json")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if d["tools"].get("tools") and d["initialize"] else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def start(command, **kw):
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kw)


def between(name, command):
    saved = load(list_file(name, command))
    child = start(command)
    out, lock, answered = sys.stdout.buffer, threading.Lock(), set()

    def send(raw):
        with lock:
            out.write(raw)
            out.flush()

    def from_child():
        for raw in child.stdout:
            if answered:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    msg = None
                if isinstance(msg, dict) and "method" not in msg and msg.get("id") in answered:
                    answered.discard(msg["id"])     # already answered from the saved list
                    continue
            send(raw)
        os._exit(child.wait() or 0)                 # the tool server ended: the model server sees that and starts it again

    threading.Thread(target=from_child, daemon=True).start()
    try:
        for raw in sys.stdin.buffer:
            try:
                msg = json.loads(raw)
            except ValueError:
                msg = None
            if saved and isinstance(msg, dict) and msg.get("id") is not None and msg.get("method") in ("initialize", "tools/list"):
                answered.add(msg["id"])
                result = saved["initialize"] if msg["method"] == "initialize" else saved["tools"]
                send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode() + b"\n")
            child.stdin.write(raw)
            child.stdin.flush()
    except OSError:
        pass
    try:
        child.stdin.close()
        child.wait(10)
    except (OSError, subprocess.TimeoutExpired):
        child.kill()


def prepare(name, command):
    path = list_file(name, command)
    if load(path):
        return
    child = start(command, stderr=subprocess.DEVNULL)
    timer = threading.Timer(PREPARE_SECONDS, child.kill)
    timer.start()
    try:
        def ask(i, method, params):
            child.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}).encode() + b"\n")
            child.stdin.flush()
            for raw in child.stdout:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == i and "result" in msg:
                    return msg["result"]
            raise OSError("it stopped without an answer")
        hello = ask(1, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "reach", "version": "1"}})
        child.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        tools = ask(2, "tools/list", {})
        os.makedirs(FOLDER, exist_ok=True)
        for old in os.listdir(FOLDER):
            if old.startswith(name + "-"):
                os.remove(os.path.join(FOLDER, old))
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"initialize": hello, "tools": tools}, f)
        os.replace(path + ".tmp", path)
        print(f"  {name}: {len(tools.get('tools', []))} tools", flush=True)
    except (OSError, ValueError) as e:
        print(f"  {name}: not ready ({e})", flush=True)
    finally:
        timer.cancel()
        try:
            child.stdin.close()
            child.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            child.kill()


def prepare_all(mcp_json):
    with open(mcp_json, encoding="utf-8-sig") as f:
        servers = json.load(f)["mcpServers"]
    jobs = []
    for s in servers.values():
        args = s.get("args") or []
        at = next((i for i, a in enumerate(args) if a.endswith("mcp_ready.py")), None)
        if at is not None:
            jobs.append(threading.Thread(target=prepare, args=(args[at + 1], args[at + 2:])))
            jobs[-1].start()
    for j in jobs:
        j.join()


if __name__ == "__main__":
    if sys.argv[1] == "--prepare":
        prepare_all(sys.argv[2])
    else:
        between(sys.argv[1], sys.argv[2:])
