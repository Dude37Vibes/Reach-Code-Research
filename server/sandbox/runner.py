"""Runs one piece of Python from stdin inside the Reach sandbox, in /work.

- Charts: plt.show() saves each open figure as chart-N.png; figures left open at the end are saved too.
- After the run, one line "@@REACH-FILES@@ [...]" lists files in /work that are new or changed
  (name, size), so the host can copy them into the chat's files. Files of a run that was stopped before it could list
  them come with the next run. The first argument names the files the host has just copied in.
- print() ends after about 1 MB.
"""
import io, json, os, signal, sys, time, traceback

WORK = "/work"
START = time.time()
os.chdir(WORK)


def _snapshot():
    snap = {}
    for root, dirs, names in os.walk(WORK):
        for n in names:
            p = os.path.join(root, n)
            try:
                st = os.lstat(p)
                snap[p] = (st.st_mtime_ns, st.st_size)
            except OSError:
                pass
    return snap


STATE = "/tmp/reach-before.json"     # there while a run goes on: how /work was when files were last listed
BEFORE = _snapshot()
try:
    with open(STATE, encoding="utf-8") as f:
        _last = {k: tuple(v) for k, v in json.load(f).items()}
    for _n in json.loads(sys.argv[1]) if len(sys.argv) > 1 else []:
        _p = os.path.join(WORK, _n)
        if _p in BEFORE:
            _last[_p] = BEFORE[_p]
    BEFORE = _last
except (OSError, ValueError):
    pass
try:
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(BEFORE, f)
except (OSError, ValueError):
    pass
code = sys.stdin.read()


class _Stopped(BaseException):
    pass


def _stop(*_):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise _Stopped


signal.signal(signal.SIGTERM, _stop)     # the time is up: five seconds are left to list the files


class _Out(io.TextIOWrapper):
    left = 1_000_000

    def write(self, s):
        n = len(s)
        if self.left > 0:
            super().write(s[:self.left])
            self.left -= n
            if self.left <= 0:
                super().write("\n[Output ends here: it was more than 1 MB]\n")
        return n


_RAW = sys.stdout.buffer
_FIRST = sys.stdout, sys.stderr          # kept, or Python closes what they write to
sys.stdout = _OUT = _Out(sys.stdout.buffer, encoding="utf-8", errors="backslashreplace", write_through=True)
sys.stderr = _Out(sys.stderr.buffer, encoding="utf-8", errors="backslashreplace", write_through=True)

_saved = set()


def _save_figures():
    try:
        import matplotlib.pyplot as plt
    except Exception:  # noqa: BLE001
        return
    for num in plt.get_fignums():
        fig = plt.figure(num)
        if id(fig) in _saved:
            continue
        n = 1
        while os.path.exists(os.path.join(WORK, f"chart-{n}.png")) and os.path.getmtime(os.path.join(WORK, f"chart-{n}.png")) >= START:
            n += 1
        fig.savefig(os.path.join(WORK, f"chart-{n}.png"), dpi=110, bbox_inches="tight")
        _saved.add(id(fig))
    plt.close("all")


def _patch_show():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        plt.show = lambda *a, **k: _save_figures()
    except Exception:  # noqa: BLE001
        pass


_patch_show()
status = 0
g = {"__name__": "__main__"}
try:
    exec(compile(code, "<code>", "exec"), g)
except SystemExit as e:
    status = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
except _Stopped:
    status = 124
except BaseException:  # noqa: BLE001
    status = 1
    tb = traceback.format_exc().split("\n")
    # drop the runner's own frame from the traceback
    tb = [line for line in tb if "runner.py" not in line]
    sys.stderr.write("\n".join(tb))
finally:
    try:
        _save_figures()
    except Exception:  # noqa: BLE001
        pass
    for _s in (sys.stdout, sys.stderr, _OUT):
        try:
            _s.flush()
        except Exception:  # noqa: BLE001  (the code closed it)
            pass
    files = []
    for root, dirs, names in os.walk(WORK):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
        for n in names:
            p = os.path.join(root, n)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not os.path.isfile(p) or os.path.islink(p) or n.startswith("."):
                continue
            if BEFORE.get(p) != (st.st_mtime_ns, st.st_size):
                files.append({"name": os.path.relpath(p, WORK), "size": st.st_size})
    listed = files[:50] + ([{"more": len(files) - 50}] if len(files) > 50 else [])
    _RAW.write(("\n@@REACH-FILES@@ " + json.dumps(listed) + "\n").encode("ascii"))
    _RAW.flush()
    try:
        os.remove(STATE)
    except OSError:
        pass
    os._exit(status)
