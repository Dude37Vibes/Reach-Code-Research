"""Named versions of the map: the objects of the collection Map written to a .blend file of their own, and brought back
without opening a file, so that the link with the Reach App, Blender's own Undo and the other parts' handlers all stay.

Only what is in Map belongs to a version: samples to pick from, the check's marks and the plan's outlines are elsewhere.
The game's own shapes of props are written as boxes, as when the Blender file is saved, and read from the game again when
they come back. Going back is done like a building step: if anything fails, the map is put back as it was.

What is written down of each object (about()) is what the app compares and draws from above; for that it needs no Blender.
The app names the files; this part never deletes one.
"""
import contextlib
import hashlib
import json
import math
import os
import re
import sys
import traceback

import bpy
from mathutils import Vector

api = None
NOTE = "reach version"          # a text in the version's file: which collection each object was in, and what was hidden
MOVED = ("at", "start", "end", "z", "yaw")      # arguments that only say where a thing stands


def plain(name):
    return re.sub(r"\.\d{3,}$", "", name)


def num(v):
    v = round(float(v), 2) + 0.0          # no -0.0
    return int(v) if v == int(v) else v


def hull(points):
    """The outline around the points (x, y), counter-clockwise."""
    pts = sorted({(num(x), num(y)) for x, y in points})
    if len(pts) < 3:
        return [list(p) for p in pts]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return [list(p) for p in lower[:-1] + upper[:-1]]


def inside_map():
    """The collection Map and every collection in it, by name."""
    out, todo = {}, [api.collection()]
    while todo:
        c = todo.pop()
        if c.name not in out:
            out[c.name] = c
            todo += list(c.children)
    return out


def members():
    """What belongs to the map: everything in Map, without samples to pick from."""
    return [o for o in api.collection().all_objects if not o.get("reach_sample_path")]


def shape_of(ob):
    """Tells two shapes apart; a prop by its model, because how it is shown depends on whether the game is there."""
    if ob.get("cs2_model"):
        return "model " + str(ob["cs2_model"])
    if ob.type != "MESH" or ob.data is None:
        return ob.type.lower()
    h = hashlib.sha1()
    for v in ob.data.vertices:
        h.update(("%s %s %s;" % tuple(num(c) for c in v.co)).encode())
    h.update(str(len(ob.data.polygons)).encode())
    return h.hexdigest()[:16]


def about(ob):
    """One object, in plain numbers: what the app compares and draws."""
    m = ob.matrix_world
    at = m @ Vector((0, 0, 0))
    cols = [[m[i][j] for i in range(3)] for j in range(3)]
    tilt = any(abs(cols[j][2]) > 1e-4 * max(1e-9, math.sqrt(sum(c * c for c in cols[j]))) for j in (0, 1))
    if ob.type == "MESH" and ob.data is not None and len(ob.data.vertices):
        local = [tuple(c) for c in ob.bound_box]
        corners = [m @ Vector(c) for c in local]
        size = [(max(c[i] for c in local) - min(c[i] for c in local)) * abs(ob.scale[i]) for i in range(3)]
        foot = hull((c[0], c[1]) for c in corners)
    else:
        corners, size, foot = [at], [0, 0, 0], []
    make = None
    with contextlib.suppress(ValueError, TypeError, AttributeError):
        make = json.loads(ob["reach_make"]) if ob.get("reach_make") else None
    mats = [s.name if s else "" for s in ob.data.materials] if ob.type == "MESH" and ob.data is not None else []
    return {"name": ob.name, "part": str(ob.get("reach_part") or plain(ob.name)), "kind": str(ob.get("cs2_class") or ob.type.lower()),
            "at": [num(v) for v in at], "yaw": num(math.degrees(math.atan2(cols[0][1], cols[0][0])) % 360), "tilt": tilt,
            "lo": [num(min(c[i] for c in corners)) for i in range(3)], "hi": [num(max(c[i] for c in corners)) for i in range(3)],
            "size": [num(v) for v in size], "foot": foot, "mats": mats, "shape": shape_of(ob),
            "step": make.get("step") if isinstance(make, dict) else None, "args": make.get("args") if isinstance(make, dict) else None,
            "values": {k[4:]: str(ob[k]) for k in ob.keys() if k.startswith("cs2_") and k not in ("cs2_class", "cs2_model")}, "hidden": hidden_now(ob)}


def hidden_now(ob):
    try:
        return bool(ob.hide_get())
    except RuntimeError:      # not in the part of the scene that is shown
        return False


def describe():
    return {"objects": [about(o) for o in members()], "file": os.path.basename(bpy.data.filepath or "")}


# ---------------------------------------------------------------- keeping a version
def box_mesh(low, high):
    mesh = bpy.data.meshes.new("prop box")
    (a, b, c), (x, y, z) = low, high
    x, y, z = max(x, a + 1), max(y, b + 1), max(z, c + 1)
    mesh.from_pydata([(a, b, c), (x, b, c), (x, y, c), (a, y, c), (a, b, z), (x, b, z), (x, y, z), (a, y, z)], [],
                     [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)])
    mesh["reach_box"], mesh["cs2_low"], mesh["cs2_high"] = True, [float(v) for v in low], [float(v) for v in high]
    return mesh


def op_save(a):
    """Writes the map's objects to a new file the app named; the file is whole or not there."""
    path = str(a["path"])
    obs = members()
    if not obs:
        raise RuntimeError("the map is empty, so there is nothing to keep")
    for ob in obs:
        if ob.mode == "EDIT":                  # Blender holds back what is being edited
            ob.update_from_editmode()
    rooms = inside_map()
    info = {"reach_version": 1, "homes": {o.name: [c.name for c in o.users_collection if c.name in rooms] for o in obs},
            "hidden": [o.name for o in obs if hidden_now(o)]}
    note = bpy.data.texts.new(NOTE)
    note.write(json.dumps(info))
    temp, swapped = os.path.splitext(path)[0] + ".writing.blend", []
    try:
        for ob in obs:                         # the game's shapes stay out of the user's files, as in props.before_save
            if ob.type == "MESH" and ob.get("cs2_model") and ob.data.get("cs2_low") and ob.data.name.startswith("cs2 "):
                swapped.append((ob, ob.data))
                ob.data = box_mesh(tuple(ob.data["cs2_low"]), tuple(ob.data["cs2_high"]))
        bpy.data.libraries.write(temp, {*obs, note}, path_remap="ABSOLUTE", fake_user=True, compress=True)
        os.replace(temp, path)
    finally:
        for ob, mesh in swapped:
            box, ob.data = ob.data, mesh
            bpy.data.meshes.remove(box)
        bpy.data.texts.remove(note)
        with contextlib.suppress(OSError):
            os.remove(temp)
    return describe()


# ---------------------------------------------------------------- going back
def alike(m, n):
    return all(m.get(k) == n.get(k) for k in ("vmat", "vmat_size", "vmat_pixels", "reach_picture")) and \
        all(abs(x - y) < 1e-3 for x, y in zip(m.diffuse_color, n.diffuse_color))


def bring(path):
    """Appends the version's objects, puts them where they were, and gives materials that are already there their own names."""
    mats = {m.session_uid for m in bpy.data.materials}
    obs = {o.session_uid for o in bpy.data.objects}
    meshes = {m.session_uid for m in bpy.data.meshes}
    try:
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            if NOTE not in list(src.texts):
                raise ValueError("this file is not a version of a map")
            names, called = list(src.objects), list(src.materials)
            dst.objects, dst.texts, dst.materials = list(names), [NOTE], list(called)    # copies: Blender fills these lists in place
    except OSError as e:
        raise ValueError(f"the version's file can't be read ({e}); it may be damaged") from None
    loaded = list(zip(names, dst.objects))
    new = [o for _, o in loaded if o is not None]
    made = []

    def take_back():
        for ob in [o for o in bpy.data.objects if o.session_uid not in obs]:
            with contextlib.suppress(ReferenceError, RuntimeError):
                bpy.data.objects.remove(ob, do_unlink=True)
        for c in made:
            with contextlib.suppress(ReferenceError, RuntimeError):
                bpy.data.collections.remove(c)
    api.on_fail(take_back)
    info = {}
    for t in [t for t in dst.texts if t is not None]:
        with contextlib.suppress(ValueError):
            info = json.loads(t.as_string())
        bpy.data.texts.remove(t)
    homes, hidden = info.get("homes") or {}, set(info.get("hidden") or ())

    for base, m in zip(called, dst.materials):  # Blender numbered those whose names were taken
        if m is None or m.session_uid in mats:
            continue
        m.use_fake_user = False
        have = bpy.data.materials.get(base)
        if have is None or have is m:
            m.name = base
        elif alike(have, m):
            m.user_remap(have)
            bpy.data.materials.remove(m)
        else:                                  # the version had other looks under that name: its own come back
            have.name = base + " before"

            def swap_back(have=have, m=m, base=base):
                with contextlib.suppress(ReferenceError):
                    m.name = base + " unused"
                with contextlib.suppress(ReferenceError):
                    have.name = base
            api.on_fail(swap_back)
            m.name = base
    for mesh in [m for m in bpy.data.meshes if m.session_uid not in meshes]:
        mesh.use_fake_user = False

    rooms = inside_map()
    for name, ob in loaded:
        if ob is None:
            continue
        ob.use_fake_user = False
        if name not in homes:                  # not in the map when kept (a parent from elsewhere): left out
            continue
        if ob.name != name and bpy.data.objects.get(name) is None:
            ob.name = name
        for want in homes[name] or [api.MAP]:
            c = rooms.get(want)
            if c is None:
                c = bpy.data.collections.new(want)
                api.collection().children.link(c)
                made.append(c)
                rooms[want] = c
            if ob not in list(c.objects):
                c.objects.link(ob)
        if name in hidden:
            with contextlib.suppress(RuntimeError):
                ob.hide_set(True)
    game_shapes(new, [m for m in bpy.data.materials if m.session_uid not in mats])
    return [o for o in new if o.users_collection]


def game_shapes(obs, mats):
    """Props get the game's shapes again and materials their pictures, as when a saved file is opened. Boxes are fine too."""
    props = sys.modules.get("props")
    if props is None:
        return
    try:
        game = props.game()
    except Exception:   # noqa: BLE001 - no game on this PC: boxes stand for the props
        return
    for ob in obs:
        try:
            if ob.type == "MESH" and ob.data is not None and ob.data.get("reach_box") and ob.get("cs2_model") and game.has(str(ob["cs2_model"])):
                box, ob.data = ob.data, props.shape(str(ob["cs2_model"]))[0]
                if box.users == 0:
                    bpy.data.meshes.remove(box)
        except Exception:   # noqa: BLE001
            traceback.print_exc()
    for m in mats:
        try:
            if props.lost_picture(m) and game.has(m["vmat"]):
                props.dress_material(m, m["vmat"])
        except Exception:   # noqa: BLE001
            traceback.print_exc()


def op_back(a):
    """Makes the map the version in the file again, as one step: a failure leaves the map as it was."""
    path = str(a["path"])
    if not os.path.isfile(path):
        raise RuntimeError(f"the version's file is gone: {path}")
    api.begin_step()
    error, brought = None, []
    try:
        api.clear()
        brought = bring(path)
        if not brought:
            raise ValueError("the version's file holds nothing of the map")
    except Exception as e:   # noqa: BLE001 - said to the app, and the map is put back
        error = f"{e}"
        traceback.print_exc()
    finally:
        api.end_step(error is None)
        for f in api.AFTER:
            try:
                f(error is None)
            except Exception:   # noqa: BLE001
                traceback.print_exc()
    if error:
        raise RuntimeError(error)
    bpy.context.view_layer.update()
    note = ""
    try:
        win, area, region = api.view3d()
        with bpy.context.temp_override(window=win, area=area, region=region):
            bpy.ops.ed.undo_push(message="Reach: " + (a.get("title") or "back to a version")[:50])
        area.tag_redraw()
    except Exception as e:   # noqa: BLE001
        note = f"Blender's own Undo has no entry for it: {e}"
    return {**api.op_status({}), "count": len(brought), "note": note}


def setup(given):
    global api
    api = given
    return {"steps": {}, "ops": {"versions_save": op_save, "versions_now": lambda a: describe(), "versions_back": op_back}, "warn": []}
