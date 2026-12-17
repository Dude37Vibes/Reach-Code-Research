"""A map as a project: one .blend file in the project folder that opens ready to work, set up for CS2, and is saved after
every step, so that closing Blender loses nothing.

The app makes and opens the files (op "project"); this part sets the file up, remembers the map's name and its Workshop
Tools addon in the scene, saves, and opens another map in the same window, so that the link with the app stays: the timer
and the handlers are persistent, the listener is a thread, and what the other parts keep between steps is reset here.
A file that isn't a project (one from before, or opened by hand) is left as it is: it isn't saved by itself.

What is remembered is read back as data from a file: every value is checked again before the app gets it.
"""
import contextlib
import json
import math
import os
import re
import sys
import time
import traceback

import bpy

api = None
KEY = "reach_project"                  # in the scene: the project's memory, as JSON text
NAME = re.compile(r"[a-z0-9_]{1,40}\Z")
ADDON = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .\-]{0,79}\Z")    # the app checks that the folder is there
WHEN = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d\Z")
GRID = 16                              # the finest grid; with 2 subdivisions the lines are 16, 32, 64 ... 2048 apart
SLOW = 1.0                             # seconds: a save that takes longer is spaced out
SAVE = {"cost": 0.0, "next": 0.0, "pending": False, "error": ""}
HELPERS = ("Samples", "Reach check")   # collections of Reach's own that aren't the user's work
UNSAVED = ("Blender holds a map that was never saved, and opening another would drop it. To keep it as the new map: map_start "
           "with name and keep true. Otherwise the user saves it in Blender (File > Save As) or closes Blender, then try again")


# ---------------------------------------------------------------- the memory
def clean(text, most):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).strip()[:most]


def memory():
    """The project's memory, checked; None when this file isn't a project."""
    raw = bpy.context.scene.get(KEY)
    try:
        d = json.loads(raw) if isinstance(raw, str) and len(raw) < 4000 else None
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    out = {}
    if isinstance(d.get("map"), str) and NAME.match(d["map"]):
        out["map"] = d["map"]
    if isinstance(d.get("addon"), str) and ADDON.match(d["addon"]):
        out["addon"] = d["addon"]
    if isinstance(d.get("last"), str) and d["last"].strip():
        out["last"] = clean(d["last"], 100)
    if isinstance(d.get("when"), str) and WHEN.match(d["when"]):
        out["when"] = d["when"]
    return out


def remember(**values):
    """Changes the memory; a value None takes it away. Only in a project."""
    d = memory()
    if d is None:
        return False
    new = {**d, **{k: v for k, v in values.items() if v is not None}}
    for k in [k for k, v in values.items() if v is None]:
        new.pop(k, None)
    if new != d:
        bpy.context.scene[KEY] = json.dumps({"v": 1, **new})
    return True


def info():
    return {"file": bpy.data.filepath, "project": memory(), "dirty": bool(bpy.data.is_dirty), "save_error": SAVE["error"]}


# ---------------------------------------------------------------- the settings
def no_start_screen():
    """Blender's splash and its first-run Quick Setup come after the start script: switched off here they never show. This
    Blender runs with factory settings and a settings folder of Reach's own; nothing is saved to the preferences either."""
    prefs = bpy.context.preferences
    for owner, name, value in ((prefs.view, "show_splash", False), (prefs, "use_preferences_save", False),
                               (bpy.app, "use_userpref_skip_save_on_exit", True)):
        with contextlib.suppress(AttributeError, TypeError, ValueError):
            setattr(owner, name, value)


def put(owner, **values):
    """Sets what this Blender has; an unknown name or value is skipped, the rest still set."""
    for name, value in values.items():
        try:
            setattr(owner, name, value)
        except (AttributeError, TypeError, ValueError) as e:
            print(f"Reach: {name} not set: {e}")


def views():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                yield win, area


def ready_view():
    """What is kept with the window: the grid, and new objects go into the map. Also after prepare_view, which sets 64."""
    for _, area in views():
        put(area.spaces.active.overlay, grid_scale=GRID, grid_subdivisions=2)
    with contextlib.suppress(KeyError, AttributeError, RuntimeError):
        layer = bpy.context.view_layer
        layer.active_layer_collection = layer.layer_collection.children[api.collection().name]


def settings():
    """A new project: 1 Blender unit = 1 Hammer unit without metres, grid and snapping in powers of two, the view as
    prepare_view sets it, the collection Map, and in Blender's normal Layout only the windows that building needs."""
    scene = bpy.context.scene
    put(scene.unit_settings, system="NONE", scale_length=1.0)
    ts = scene.tool_settings
    put(ts, use_snap=True, snap_elements_base={"INCREMENT"}, use_snap_grid_absolute=True, use_snap_translate=True,
        use_snap_rotate=True, use_snap_scale=False, snap_angle_increment_3d=math.radians(15))
    api.collection()
    with contextlib.suppress(RuntimeError):         # no 3D view: the file is still right
        api.prepare_view()
    for _, area in views():
        space = area.spaces.active
        put(space, clip_start=1, clip_end=100000)
        put(space.overlay, show_cursor=False)
        put(space.shading, type="SOLID", color_type="MATERIAL", show_cavity=True)
    ready_view()
    for win in bpy.context.window_manager.windows:    # the timeline: a map has no animation
        for area in [a for a in win.screen.areas if a.type == "DOPESHEET_EDITOR" and getattr(a, "ui_type", "") == "TIMELINE"]:
            try:
                with bpy.context.temp_override(window=win, screen=win.screen, area=area):
                    bpy.ops.screen.area_close()
            except Exception as e:   # noqa: BLE001 - only a window less
                print(f"Reach: timeline left open: {e}")


# ---------------------------------------------------------------- saving
def samples_shown():
    c = bpy.data.collections.get("Samples")
    return bool(c and len(c.objects))


def busy():
    """The user is in the middle of something: editing a mesh, or moving a thing with the mouse."""
    with contextlib.suppress(AttributeError, RuntimeError, ReferenceError):
        if any(o.mode != "OBJECT" for o in bpy.context.view_layer.objects):
            return True
        if any(len(getattr(w, "modal_operators", ())) for w in bpy.context.window_manager.windows):
            return True
    return False


def save(force=False, by_timer=False):
    """Saves the project's file when it has changes; "" or why it couldn't. Blender keeps the state before as .blend1. While
    samples are shown (saving would take them away) it waits, by the timer also while the user is busy; a slow save is
    spaced out."""
    here = bpy.data.filepath
    if not here or memory() is None or not (force or bpy.data.is_dirty):
        return ""
    if samples_shown() or by_timer and busy() or time.monotonic() < SAVE["next"]:
        SAVE["pending"] = True
        later()
        return ""
    began = time.perf_counter()
    try:
        done = bpy.ops.wm.save_as_mainfile(filepath=here, check_existing=False)
        if "FINISHED" not in done:
            raise RuntimeError("Blender didn't save it")
    except Exception as e:   # noqa: BLE001 - a failed save doesn't fail the step; the next step tries again
        SAVE.update(error=clean(e, 200), pending=False)
        return f"The map file couldn't be saved ({SAVE['error']}). The step itself is done; the next one tries again, and Ctrl+S in Blender saves it too"
    cost = time.perf_counter() - began
    SAVE.update(cost=cost, pending=False, error="", next=time.monotonic() + (10 * cost if cost > SLOW else 0))
    return ""


def due():
    """The timer for a save that had to wait."""
    if not SAVE["pending"]:
        return None
    save(force=True, by_timer=True)
    return max(2.0, SAVE["next"] - time.monotonic()) if SAVE["pending"] else None


def later():
    if not bpy.app.timers.is_registered(due):
        bpy.app.timers.register(due, first_interval=max(2.0, SAVE["next"] - time.monotonic()))


def undone(*_):
    """Ctrl+Z and Ctrl+Shift+Z in a project: saved a moment later, so that many in a row make one save."""
    with contextlib.suppress(Exception):
        if bpy.data.filepath and memory() is not None:
            SAVE["pending"] = True
            later()


# ---------------------------------------------------------------- another map in the same window
def own_work():
    """What in Blender isn't Reach's own helpers: samples, the check's marks, the plan's outlines."""
    out = []
    for o in bpy.data.objects:
        homes = list(o.users_collection)
        if homes and not any(c.name in HELPERS or c.get("reach_plan") for c in homes):
            out.append(o)
    return out


def leave():
    """Before another map: the one open now is saved, or an error says why it can't be. Returns its file or ""."""
    here = bpy.data.filepath
    if not here:
        if own_work():
            raise RuntimeError(UNSAVED)
        return ""
    if not bpy.data.is_dirty:
        return here
    if memory() is None:
        raise RuntimeError(f"{os.path.basename(here)} has changes that aren't saved, and it isn't a Reach map project, so Reach "
                           "doesn't save it by itself. Ask the user to save it in Blender (Ctrl+S) or to close Blender, then try again")
    SAVE["next"] = 0
    with contextlib.suppress(RuntimeError, AttributeError, StopIteration):
        if any(o.mode != "OBJECT" for o in bpy.context.view_layer.objects):
            win, area = next(views())
            with bpy.context.temp_override(window=win, area=area):
                bpy.ops.object.mode_set(mode="OBJECT")
    if samples_shown() and sys.modules.get("props"):
        sys.modules["props"].clear_samples(view=False)
    SAVE["pending"] = False
    try:
        done = bpy.ops.wm.save_as_mainfile(filepath=here, check_existing=False)
        if "FINISHED" not in done:
            raise RuntimeError("Blender didn't save it")
    except Exception as e:   # noqa: BLE001
        raise RuntimeError(f"{os.path.basename(here)} couldn't be saved ({clean(e, 200)}), so nothing else was opened and the map stays as it is") from None
    return here


RESET = {"change": ("TOUCHED", "LEFT_EDIT"), "props": ("SHOWN", "SWAPPED")}


def reset():
    """What the parts keep between steps belongs to the file that was open."""
    api.STEP.update(old=set(), aside=[], undo=[])
    for name, keys in RESET.items():
        m = sys.modules.get(name)
        for key in keys if m else ():
            with contextlib.suppress(AttributeError):
                getattr(m, key).clear()
    props = sys.modules.get("props")
    if props:
        with contextlib.suppress(AttributeError, KeyError, TypeError):
            props.STATE["view"] = None
            props.STATE["picked"] = False
    assets = sys.modules.get("assets")
    if assets:
        with contextlib.suppress(AttributeError, KeyError, TypeError):
            assets.PICKED["now"] = None
    SAVE.update(pending=False, next=0.0, error="")


def ready():
    """After another file came in: the view as Reach shows it; in a project also the grid and the active collection."""
    try:
        if memory() is not None:
            api.collection()
        api.prepare_view()
        if memory() is not None:
            ready_view()
    except Exception:   # noqa: BLE001 - the view is a nicety, the link is not
        traceback.print_exc()


def opened(*_):
    """Also when the user opens a file by hand in this Blender."""
    reset()
    with contextlib.suppress(Exception):
        bpy.app.timers.register(lambda: ready() and None, first_interval=.2)


def same(a, b):
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def make(path, name, addon, keep):
    """A new project at path, which must not be there. keep: what is in Blender now becomes it."""
    if not NAME.match(str(name or "")):
        raise ValueError("the map name may hold only small letters, numbers and _")
    addon = str(addon or "") if ADDON.match(str(addon or "")) else ""      # one Reach can't keep is named at export
    path = os.path.abspath(str(path))
    if not path.lower().endswith(".blend"):
        raise ValueError("a map file ends with .blend")
    if os.path.exists(path):
        raise FileExistsError(f"{os.path.basename(path)} is there already, and Reach never writes over a map")
    left = ""
    if not keep:
        left = leave()
        if left or own_work() or bpy.data.filepath:
            bpy.ops.wm.read_homefile(use_empty=True)       # Blender's normal start, without its cube, camera and lamp
            reset()
    bpy.context.scene[KEY] = json.dumps({"v": 1, "map": name, "addon": addon})
    settings()
    with contextlib.suppress(Exception):    # an Undo entry of its own: Ctrl+Z after the first step would take the project's memory away too
        win, area, region = api.view3d()
        with bpy.context.temp_override(window=win, area=area, region=region):
            bpy.ops.ed.undo_push(message="Reach: new map")
    if os.path.exists(path):                                # made in the meantime by someone else
        raise FileExistsError(f"{os.path.basename(path)} is there already, and Reach never writes over a map")
    done = bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False)
    if "FINISHED" not in done or not same(bpy.data.filepath, path):
        raise RuntimeError("Blender didn't save the new map file")
    SAVE.update(pending=False, error="")
    return {**api.op_status({}), **info(), "left": left}


def open_file(path):
    path = os.path.abspath(str(path))
    if not os.path.isfile(path) or not path.lower().endswith(".blend"):
        raise FileNotFoundError(f"there is no map file {path}")
    if same(bpy.data.filepath, path):
        return {**api.op_status({}), **info(), "already": True}
    left = leave()
    try:
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=True, use_scripts=False)
    except Exception as e:   # noqa: BLE001
        raise RuntimeError(f"Blender couldn't open {os.path.basename(path)} ({clean(e, 200)}); it may be damaged. "
                           + ("The map that was open was saved first and is still there" if left else "The map that was open is still there")) from None
    if not same(bpy.data.filepath, path):
        raise RuntimeError(f"Blender didn't open {os.path.basename(path)}")
    reset()
    ready()
    return {**api.op_status({}), **info(), "left": left}


def op_project(a):
    """From the app: {} what the project is; make, open, or remember (addon, map)."""
    if a.get("make"):
        return make(a["make"], a.get("name"), a.get("addon") or "", bool(a.get("keep")))
    if a.get("open"):
        return open_file(a["open"])
    if isinstance(a.get("remember"), dict):
        r = a["remember"]
        values = {k: str(r[k]) for k in ("addon", "map") if isinstance(r.get(k), str) and (NAME if k == "map" else ADDON).match(r[k])}
        if values and remember(**values) and bpy.data.is_dirty:
            save(force=True)
    return info()


# ---------------------------------------------------------------- around the other parts' requests
def saving(f, what):
    """f, and after it the project saved; what(args, result) names the step for the memory, or None when nothing changed."""
    def call(a):
        out = f(a)
        try:
            title = what(a, out)
            if title is not None and bpy.data.filepath and memory() is not None:
                if title:
                    remember(last=clean(title, 100), when=time.strftime("%Y-%m-%d %H:%M"))
                note = save(force=True)
                if note and isinstance(out, dict):
                    key = "output" if "output" in out else "note"
                    out = {**out, key: (str(out.get(key) or "") + ("\n" if key == "output" else "") + note).strip()}
        except Exception:   # noqa: BLE001 - the step itself is done
            traceback.print_exc()
        return out
    return call


def export_saving(f):
    """map_export saves a copy of the Blender file; when that is the project itself, it is saved as itself."""
    def call(a):
        here = bpy.data.filepath
        if not (a.get("blend") and same(a["blend"], here) and memory() is not None):
            return f(a)
        out = f({**a, "blend": None})
        try:                                    # as the copy did: samples are taken away by props' save handler
            if "FINISHED" not in bpy.ops.wm.save_as_mainfile(filepath=here, check_existing=False):
                raise RuntimeError("Blender didn't save it")
            SAVE.update(pending=False, error="")
            out["blend"] = here
        except Exception as e:   # noqa: BLE001 - the map file is written; the answer says what wasn't
            SAVE["error"] = clean(e, 200)
            out["warnings"] = list(out.get("warnings") or []) + [f"the Blender file couldn't be saved ({SAVE['error']})"]
        return out
    return call


def setup(given):
    global api
    api = given
    no_start_screen()
    keep = bpy.app.handlers.persistent          # they stay when another file is opened
    for handlers, f in ((bpy.app.handlers.undo_post, undone), (bpy.app.handlers.redo_post, undone), (bpy.app.handlers.load_post, opened)):
        if f not in handlers:
            handlers.append(keep(f))
    if bpy.data.filepath and memory() is not None:      # opened together with Blender
        with contextlib.suppress(Exception):
            ready_view()
    ops = {"project": op_project}
    wrapped = {"run": lambda a, out: (a.get("title") or "a building step") if not out.get("error") else "",
               "versions_back": lambda a, out: a.get("title") or "back to a version",
               "plan": lambda a, out: "the plan's outlines" if a.get("show") else None}
    for op, what in wrapped.items():
        if op in api.OPS:
            ops[op] = saving(api.OPS[op], what)
    if "export" in api.OPS:
        ops["export"] = export_saving(api.OPS["export"])
    return {"ops": ops}
