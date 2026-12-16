"""Runs one piece of Python from stdin inside the Reach sandbox, in /work.

- Charts: plt.show() saves each open figure as chart-N.png; figures left open at the end are saved too.
- After the run, one line "@@REACH-FILES@@ [...]" lists files in /work that are new or changed
  (name, size), so the host can copy them into the chat's files.
"""
import json, os, sys, time, traceback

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


BEFORE = _snapshot()
code = sys.stdin.read()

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
    sys.stdout.flush()
    sys.stderr.flush()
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
    sys.stdout.write("\n@@REACH-FILES@@ " + json.dumps(files[:50]) + "\n")
    sys.stdout.flush()
    os._exit(status)
