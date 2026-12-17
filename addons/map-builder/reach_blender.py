"""Runs inside Blender: lets the Reach App on this PC build a map live, while you watch.

The Reach App starts Blender with this file. It listens on 127.0.0.1 only, and answers only requests that carry the
secret the app made for this start. One request is one line of JSON, and so is the answer. Work is done on Blender's
own main thread, one step at a time, so every step shows in the window and can be undone with Ctrl+Z.

1 Blender unit is 1 Hammer unit (about 1 inch); Z is up. A player is 72 units tall, a doorway about 64 wide and 112 high.
"""
import ast
import base64
import contextlib
import hmac
import importlib
import io
import json
import math
import os
import queue
import socket
import sys
import tempfile
import threading
import traceback

import bpy
import bmesh
from mathutils import Euler, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vmap   # noqa: E402

SECRET = os.environ.pop("REACH_BLENDER_SECRET", "")
LINK_FILE = os.environ.pop("REACH_BLENDER_LINK", "")
JOBS = queue.Queue()
MAP = "Map"                        # everything in this collection is part of the map
COLORS = {"concrete": (.45, .45, .45), "light": (.75, .75, .75), "dark": (.2, .2, .2), "grid": (.8, .5, .2)}
ZONE_COLORS = {"buy_t": (1, .5, .05, .3), "buy_ct": (.1, .4, 1, .3), "bomb_a": (1, .08, .08, .3), "bomb_b": (.75, .1, 1, .3)}
VMATS = {"concrete": "materials/dev/reflectivity_30.vmat", "light": "materials/dev/reflectivity_70.vmat",
         "dark": "materials/dev/reflectivity_10.vmat", "grid": "materials/dev/dev_measuregeneric01.vmat"}


# ---------------------------------------------------------------- what the model's steps can call
def collection():
    c = bpy.data.collections.get(MAP)
    if c is None:
        c = bpy.data.collections.new(MAP)
    if c.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(c)
    return c


# A name, team or zone kind used again in a later step replaces what had it; within one step the things add up, so a loop
# can make many. What is replaced is only set aside until the step ends well: after a failed step it is put
# back and the new objects are removed. What building functions change on things that stay, they tell on_fail() how to
# take back. What a step changed on other objects through bpy itself stays changed.
STEP = {"old": set(), "aside": [], "undo": []}


def on_fail(f):
    """f() is called when this step fails; the last one first, after its new objects are gone."""
    STEP["undo"].append(f)


def set_aside(which):
    c = collection()
    for ob in [o for o in c.all_objects if which(o)]:
        if ob.session_uid in STEP["old"]:
            STEP["aside"].append((ob, ob.name, list(ob.users_collection)))
            ob.name = "replaced"
            for home in list(ob.users_collection):
                home.objects.unlink(ob)
        else:
            bpy.data.objects.remove(ob, do_unlink=True)


def replaces(part):
    set_aside(lambda o: o.get("reach_part") == part and o.session_uid in STEP["old"])


def belongs(obs, part):
    for ob in obs:
        ob["reach_part"] = part
    return obs


def begin_step():
    STEP.update(old={o.session_uid for o in bpy.data.objects}, aside=[], undo=[])
    for f in EXTRA["begin"]:
        f()


def end_step(good):
    old, aside, undo = STEP["old"], STEP["aside"], STEP["undo"]
    STEP.update(old=set(), aside=[], undo=[])
    if not good:
        for ob in [o for o in collection().all_objects if o.session_uid not in old]:
            with contextlib.suppress(ReferenceError, RuntimeError):
                bpy.data.objects.remove(ob, do_unlink=True)
    for ob, name, homes in aside:
        with contextlib.suppress(ReferenceError, RuntimeError):     # the step may have deleted it itself
            if good:
                bpy.data.objects.remove(ob, do_unlink=True)
            else:
                for home in homes or [collection()]:
                    home.objects.link(ob)
                ob.name = name
    for f in reversed(undo if not good else []):
        try:
            f()
        except Exception:   # noqa: BLE001 - the rest is still taken back
            traceback.print_exc()


RESOLVERS = []      # f(name, vmat) -> a Material, or None when it isn't theirs; a ValueError says why it can't be used
AFTER = []          # f(good), when a step has ended and before Blender's Undo notes it


def material(name="concrete", vmat=None, color=None):
    """A material: one of concrete, light, dark, grid, or a new name with the CS2 material file it stands for."""
    m = bpy.data.materials.get(name)
    for find in RESOLVERS if m is None or vmat and m.get("vmat") != vmat else ():
        found = find(name, vmat)
        if found:
            if color:
                found.diffuse_color = (*color, 1)
            return found
    if m is None:
        m = bpy.data.materials.new(name)
        m["vmat"] = vmat or VMATS.get(name, vmap.DEFAULT_MATERIAL)
        m.diffuse_color = (*(color or COLORS.get(name, (.5, .5, .5))), 1)
    elif vmat and m.get("vmat") != vmat:
        on_fail(lambda was=m.get("vmat", vmap.DEFAULT_MATERIAL): m.__setitem__("vmat", was))
        m["vmat"] = vmat
    return m


def box(name, at, size, mat="concrete"):
    """A solid block. at = the middle of its bottom side (x, y, z), size = (x, y, z)."""
    x, y, z = (float(v) / 2 for v in size)
    if min(x, y, z) <= 0:
        raise ValueError("size must be three numbers above 0")
    replaces(name)
    mesh = bpy.data.meshes.new(name)
    verts = [(-x, -y, 0), (x, -y, 0), (x, y, 0), (-x, y, 0), (-x, -y, 2 * z), (x, -y, 2 * z), (x, y, 2 * z), (-x, y, 2 * z)]
    mesh.from_pydata(verts, [], [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)])
    mesh.materials.append(material(mat))
    ob = bpy.data.objects.new(name, mesh)
    ob.location = at
    collection().objects.link(ob)
    belongs([ob], name)
    return ob


def wall(name, start, end, height, thick=16, z=0, openings=(), mat="light"):
    """A straight wall from start (x, y) to end (x, y). openings = [(along, width, bottom, top)]: along is the distance
    from start to the middle of the opening; bottom 0 makes a doorway, above 0 a window."""
    a, b = Vector((start[0], start[1])), Vector((end[0], end[1]))
    length = (b - a).length
    if length < 1:
        raise ValueError("the wall has no length")
    replaces(name)
    parts, at = [], 0.0
    for along, width, bottom, top in sorted(openings):
        left, right = along - width / 2, along + width / 2
        if left < at - .01 or right > length + .01 or not 0 <= bottom < top <= height:
            raise ValueError(f"opening at {along} doesn't fit in {name} (length {length:g}, height {height:g}) or overlaps another")
        if left > at:
            parts.append((at, left, 0, height))
        if bottom > 0:
            parts.append((left, right, 0, bottom))
        if top < height:
            parts.append((left, right, top, height))
        at = right
    if at < length:
        parts.append((at, length, 0, height))
    angle = math.atan2(b.y - a.y, b.x - a.x)
    made = []
    for i, (left, right, low, high) in enumerate(parts):
        p = a + (b - a) * ((left + right) / 2 / length)
        ob = box(name if len(parts) == 1 else f"{name}_{i + 1}", (p.x, p.y, z + low), (right - left, thick, high - low), mat)
        ob.rotation_euler = (0, 0, angle)
        made.append(ob)
    return belongs(made, name)


def room(name, at, size, thick=16, doors=(), ceiling=True, floor_mat="concrete", wall_mat="light"):
    """A room. at = the middle of the floor's top side, size = inside (x, y, z). doors = [(side, along, width, height)]:
    side is "n" (+y), "s" (-y), "e" (+x) or "w" (-x); along is the offset from the middle of that wall; without a height
    a door is 112 high."""
    doors = [tuple(d) if len(d) != 3 else (*d, 112) for d in doors]
    x, y, z = (float(v) for v in at)
    sx, sy, sz = (float(v) for v in size)
    replaces(name)
    ox, oy = sx / 2 + thick, sy / 2 + thick
    made = [box(name + "_floor", (x, y, z - thick), (2 * ox, 2 * oy, thick), floor_mat)]
    if ceiling:
        made.append(box(name + "_ceiling", (x, y, z + sz), (2 * ox, 2 * oy, thick), wall_mat))
    mid = thick / 2
    sides = {"n": ((x - ox, y + sy / 2 + mid), (x + ox, y + sy / 2 + mid), ox), "s": ((x - ox, y - sy / 2 - mid), (x + ox, y - sy / 2 - mid), ox),
             "e": ((x + sx / 2 + mid, y - sy / 2), (x + sx / 2 + mid, y + sy / 2), sy / 2),
             "w": ((x - sx / 2 - mid, y - sy / 2), (x - sx / 2 - mid, y + sy / 2), sy / 2)}
    for d in doors:
        if len(d) != 4 or d[0] not in sides:
            raise ValueError('a door is (side, along, width, height) and its side "n", "s", "e" or "w"')
    for side, (start, end, half) in sides.items():
        openings = [(half + d[1], d[2], 0, d[3]) for d in doors if d[0] == side]
        made += wall(f"{name}_{side}", start, end, sz, thick, z, openings, wall_mat)
    return belongs(made, name)


def _marker(name, shape, at, yaw, cls, props, size):
    ob = bpy.data.objects.new(name, None)
    ob.empty_display_type = shape
    ob.empty_display_size = size
    ob.location = at
    ob.rotation_euler = (0, 0, math.radians(yaw))
    ob.show_in_front = True      # a zone around it doesn't hide it
    ob["cs2_class"] = cls
    for k, v in props.items():
        ob["cs2_" + k] = str(v)
    ob.show_name = True
    collection().objects.link(ob)
    return ob


def spawn(team, at, yaw=0):
    """A player start. team = "t" or "ct"; at = a point on the floor; yaw = the way they face (0 = +x, 90 = +y)."""
    cls = {"t": "info_player_terrorist", "ct": "info_player_counterterrorist"}.get(str(team).lower())
    if not cls:
        raise ValueError('team must be "t" or "ct"')
    return _marker(f"spawn_{team.lower()}", "ARROWS", (at[0], at[1], at[2] + 8), yaw, cls, {"priority": 0, "enabled": 1}, 32)


def spawns(team, at, count=5, yaw=0, gap=64):
    """A row of player starts, side by side, with their middle at at. Replaces that team's earlier ones."""
    set_aside(lambda o: kind_of(o) in TEAM_OF and TEAM_OF[kind_of(o)][0] == str(team).upper() and o.session_uid in STEP["old"])
    side = Vector((-math.sin(math.radians(yaw)), math.cos(math.radians(yaw))))
    return [spawn(team, (at[0] + side.x * gap * (i - (count - 1) / 2), at[1] + side.y * gap * (i - (count - 1) / 2), at[2]), yaw) for i in range(count)]


def light(at, lumens=1500, reach=1024, color=(255, 255, 255)):
    """A lamp inside the map. Replaces one at the same place."""
    set_aside(lambda o: kind_of(o) == "light_omni2" and o.session_uid in STEP["old"] and (o.location - Vector(at)).length < 1)
    return _marker("light", "SPHERE", at, 0, "light_omni2",
                   {"brightness_units": 1, "brightness_lumens": lumens, "range": reach, "colormode": 0, "color": " ".join(str(int(c)) for c in color),
                    "directlight": 1, "castshadows": 2, "enabled": 1}, 16)


def zone(kind, at, size):
    """An area: "buy_t", "buy_ct", "bomb_a" or "bomb_b". at = the middle of its bottom side, size = (x, y, z); without z it
    is 128 high."""
    size = tuple(size) if len(size) != 2 else (*size, 128)
    found = {"buy_t": ("func_buyzone", {"TeamNum": 2}), "buy_ct": ("func_buyzone", {"TeamNum": 3}),
             "bomb_a": ("func_bomb_target", {"bomb_site_designation": 0}), "bomb_b": ("func_bomb_target", {"bomb_site_designation": 1})}.get(kind)
    if not found:
        raise ValueError("kind must be buy_t, buy_ct, bomb_a or bomb_b")
    ob = box("zone_" + kind, at, size, "zone_" + kind)
    ob.data.materials[0]["vmat"] = vmap.TRIGGER_MATERIAL
    ob.data.materials[0].diffuse_color = ZONE_COLORS[kind]
    ob["cs2_class"] = found[0]
    for k, v in found[1].items():
        ob["cs2_" + k] = str(v)
    ob.show_name = True
    return ob


def clear():
    """Removes everything in the map."""
    set_aside(lambda o: True)


def remove(name):
    """Takes away a room, wall, box, zone or lamp by its name, or one part of a room."""
    found = [o for o in collection().all_objects if name in (o.name, o.get("reach_part"))]
    if not found:
        raise ValueError(f"nothing in the map is called {name}")
    set_aside(lambda o: o in found)


TEAM_OF = {"info_player_terrorist": ("T", "2"), "info_player_counterterrorist": ("CT", "3")}


def prefixed(ob):
    return {k[4:]: ob[k] for k in ob.keys() if k.startswith("cs2_") and k != "cs2_class"}


def kind_of(ob):
    return ob.get("cs2_class")


STEPS = {f.__name__: f for f in (material, box, wall, room, spawn, spawns, light, zone, remove, clear)}


# ---------------------------------------------------------------- the other parts, each a file beside this one
MODULES = ("pieces", "change", "playcheck", "props", "assets", "plan", "versions", "project")   # project last: it saves after the others' requests
EXTRA = {"warn": [], "begin": [], "status": [], "wrap": []}   # what they add: faults, before a step, to every answer, around a function
BROKEN = {}


class Api:
    """This file's own names for those parts. Not the module itself: Blender empties that once the file has run."""

    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name, value):
        globals()[name] = value


def load_modules():
    """A part that isn't there is skipped; a broken one is named in every status and stops nothing."""
    for name in MODULES:
        if not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")):
            continue
        try:
            got = importlib.import_module(name).setup(Api()) or {}
            steps, ops = dict(got.get("steps") or {}), dict(got.get("ops") or {})
            extra = {k: list(got.get(k) or []) for k in EXTRA}
            if not all(callable(f) for f in (*steps.values(), *ops.values(), *sum(extra.values(), []))):
                raise TypeError("setup() gave something that can't be called")
            STEPS.update(steps)
            OPS.update(ops)
            for k, v in extra.items():
                EXTRA[k] += v
        except (Exception, SystemExit) as e:   # noqa: BLE001
            BROKEN[name] = f"{type(e).__name__}: {e}"
            traceback.print_exc()
    for wrap in EXTRA["wrap"]:
        STEPS.update({n: wrap(n, f) for n, f in STEPS.items()})


def ask_all(kind):
    """What the parts' functions of one kind say; one that fails is noted and left out."""
    out = []
    for f in EXTRA[kind]:
        part = f"{getattr(f, '__module__', 'a part')} ({kind})"
        try:
            out.append(f() or [])
            BROKEN.pop(part, None)
        except Exception as e:   # noqa: BLE001
            BROKEN[part] = f"{type(e).__name__}: {e}"
            traceback.print_exc()
    return out


def faults():
    return placing() + [str(x) for found in ask_all("warn") for x in found]


# ---------------------------------------------------------------- reading the scene
def read_mesh(ob, graph):
    """The object as it looks with its modifiers, in world positions, faces counter-clockwise from the visible side."""
    shown = ob.evaluated_get(graph)
    mesh = shown.to_mesh()
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        many = [f for f in bm.faces if len(f.verts) > 4]
        if many:
            bmesh.ops.triangulate(bm, faces=many)
        bm.verts.index_update()
        world = shown.matrix_world
        verts = [tuple(world @ v.co) for v in bm.verts]
        mirrored = world.determinant() < 0
        faces, mats, tex = [], [], {}
        for f in bm.faces:
            loop = [v.index for v in f.verts]
            faces.append(loop[::-1] if mirrored else loop)
            slot = shown.material_slots[f.material_index].material if f.material_index < len(shown.material_slots) else None
            mats.append((slot.get("vmat") if slot else None) or vmap.DEFAULT_MATERIAL)
            if slot and slot.get("vmat_size") and slot.get("vmat_pixels"):
                tex[mats[-1]] = (*slot["vmat_size"], *slot["vmat_pixels"])
        return {"name": ob.name, "verts": verts, "faces": faces, "mats": mats, "tex": tex}
    finally:
        bm.free()
        shown.to_mesh_clear()


def read_map():
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    meshes, ents = [], []
    for ob in collection().all_objects:
        cls = kind_of(ob)
        if cls == "prop_static":     # one of the game's models: the mesh in Blender only stands for it
            at, turn, scale = ob.matrix_world.decompose()
            turn = turn.to_euler()
            ents.append({"class": cls, "origin": tuple(at), "angles": tuple(math.degrees(v) for v in (turn.y, turn.z, turn.x)), "scales": tuple(scale),
                         "props": prefixed(ob)})
        elif ob.type == "MESH":
            m = read_mesh(ob, graph)
            if cls:
                ents.append({"class": cls, "props": prefixed(ob), "meshes": [m]})
            else:
                meshes.append(m)
        elif cls:
            yaw = math.degrees(ob.matrix_world.to_euler().z)
            ents.append({"class": cls, "origin": tuple(ob.matrix_world.translation), "angles": (0, yaw, 0), "props": prefixed(ob)})
    return meshes, ents


def add_sky(ents):
    """A sun and a sky, unless the map has its own."""
    have = {e["class"] for e in ents}
    if "env_sky" not in have:
        ents.append({"class": "env_sky", "origin": (0, 0, 64), "props": {"targetname": "sky", "skyname": "materials/dev/default_sky.vmat",
                                                                        "tint_color": "255 255 255", "brightnessscale": "1.0"}})
    if "light_environment" not in have:
        ents.append({"class": "light_environment", "origin": (0, 0, 128), "angles": (50, 45, 0),
                     "props": {"enabled": 1, "color": "255 244 226", "brightness": "2.0", "directlight": 3, "castshadows": 1,
                               "skycolor": "200 220 255", "skyintensity": "1.0"}})


def add_helpers(meshes, ents):
    """What the compiler wants besides the map itself: where players can walk (for the bots' navigation mesh), and the
    volume that gets full detail in baked lighting."""
    if not any(e["class"] == "point_nav_walkable" for e in ents):
        ents += [{"class": "point_nav_walkable", "origin": e["origin"], "props": {}} for e in ents if e["class"] in TEAM_OF]
    if any(m == vmap.LIGHTMAP_MATERIAL for mesh in meshes for m in mesh["mats"]):
        return
    low = [min(v[i] for m in meshes for v in m["verts"]) for i in range(3)]
    high = [max(v[i] for m in meshes for v in m["verts"]) for i in range(3)]
    verts = [(x, y, z) for z in (low[2], high[2]) for x, y in ((low[0], low[1]), (high[0], low[1]), (high[0], high[1]), (low[0], high[1]))]
    faces = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]
    meshes.append({"name": "lightmap_volume", "verts": verts, "faces": faces, "mats": [vmap.LIGHTMAP_MATERIAL] * 6})


def problems(meshes, ents):
    """What would stop the map from being played, in plain words."""
    count = {}
    for e in ents:
        count[e["class"]] = count.get(e["class"], 0) + 1
    out = []
    if not meshes:
        out.append("there is no geometry")
    for cls, what in (("info_player_terrorist", "T spawn"), ("info_player_counterterrorist", "CT spawn")):
        if not count.get(cls):
            out.append(f"no {what}")
    if not count.get("func_buyzone"):
        out.append("no buy zone")
    if not count.get("func_bomb_target"):
        out.append("no bomb site")
    if not count.get("light_omni2"):
        out.append("no lamps (a room with a ceiling will be dark)")
    return out


def placing():
    """What stands wrong in the map, in plain words: the model reads it after each step. Only plain blocks are looked at."""
    solid, areas, starts, lamps = [], [], [], []
    for ob in collection().all_objects:
        cls = kind_of(ob)
        if ob.type != "MESH":
            (starts if cls in TEAM_OF else lamps if cls == "light_omni2" else []).append(ob)
            continue
        if cls == "prop_static" or len(ob.data.vertices) != 8 or abs(ob.matrix_world.determinant()) < 1e-9:
            continue
        local = [Vector(c) for c in ob.bound_box]
        world = [ob.matrix_world @ c for c in local]
        turn = math.degrees(ob.matrix_world.to_euler().z) % 90
        (areas if cls else solid).append({
            "ob": ob, "back": ob.matrix_world.inverted(), "straight": min(turn, 90 - turn) < .1,
            "in": [(min(c[i] for c in local), max(c[i] for c in local)) for i in range(3)],
            "out": [(min(c[i] for c in world), max(c[i] for c in world)) for i in range(3)]})

    def holds(b, p):
        q = b["back"] @ Vector(p)
        return all(b["in"][i][0] + .01 < q[i] < b["in"][i][1] - .01 for i in range(3))

    def shared(a, b):
        return [min(a["out"][i][1], b["out"][i][1]) - max(a["out"][i][0], b["out"][i][0]) for i in range(3)]

    out, outside = [], {}
    for ob in starts:
        x, y, z = ob.matrix_world.translation
        z -= 8   # spawn() puts the marker 8 above the floor
        body = [(x + dx, y + dy, z + dz) for dx in (-15, 0, 15) for dy in (-15, 0, 15) for dz in (4, 36, 70)]
        hit = next((b for b in solid if any(holds(b, p) for p in body)), None)
        if hit:
            out.append(f"{ob.name} at ({x:g}, {y:g}) is inside {hit['ob'].name}: that player would be stuck")
        elif not any(holds(b, (x, y, z - d)) for b in solid for d in (2, 16, 32)):
            out.append(f"{ob.name} at ({x:g}, {y:g}) has no floor under it")
        team = TEAM_OF[kind_of(ob)]
        mine = [b for b in areas if b["ob"].get("cs2_class") == "func_buyzone" and str(b["ob"].get("cs2_TeamNum")) == team[1]]
        if mine and not any(holds(b, (x, y, z + 36)) for b in mine):
            outside.setdefault(team[0], []).append(ob)
    for team, obs in outside.items():
        out.append(f"{len(obs)} {team} spawn(s) stand outside the {team} buy zone, so those players can't buy")
    for ob in lamps:
        hit = next((b for b in solid if holds(b, ob.matrix_world.translation)), None)
        if hit:
            out.append(f"the lamp {ob.name} is inside {hit['ob'].name}")
    for a in areas:
        for b in solid:
            s = shared(a, b)
            if b["straight"] and s[0] > 4 and s[1] > 4 and s[2] >= 72 and max(b["out"][i][1] - b["out"][i][0] for i in (0, 1)) >= 128:
                out.append(f"{b['ob'].name} runs through {a['ob'].name}")
    for i, a in enumerate(solid[:400]):
        for b in solid[:i]:
            s = shared(a, b)
            if a["straight"] and b["straight"] and min(s) > 0:
                size = min(math.prod(q["out"][k][1] - q["out"][k][0] for k in range(3)) for q in (a, b))
                if math.prod(s) > .3 * size:
                    out.append(f"{a['ob'].name} and {b['ob'].name} are partly the same space")
    return out[:10] + ([f"and {len(out) - 10} more"] if len(out) > 10 else [])


# ---------------------------------------------------------------- the requests
def view3d():
    """The window, area and region of the 3D view."""
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                return win, area, next(r for r in area.regions if r.type == "WINDOW")
    raise RuntimeError("Blender shows no 3D view. Switch to the Layout workspace.")


def prepare_view():
    _, area, _ = view3d()
    space = area.spaces.active
    space.clip_start, space.clip_end = 1, 100000
    space.overlay.grid_scale = 64
    space.overlay.show_cursor = False
    space.shading.type = "SOLID"
    space.shading.color_type = "MATERIAL"
    space.shading.show_cavity = True
    for theme in bpy.context.preferences.themes[:1]:   # spawns and lamps in yellow; this Blender has settings of its own
        theme.view_3d.empty = (1, .9, .1)


def look(where):
    """Points the 3D view: "iso", "top", "t" or "ct" (from that team's first spawn); "current" leaves it."""
    _, area, _ = view3d()
    rv = area.spaces.active.region_3d
    if where in ("t", "ct"):
        cls = {"t": "info_player_terrorist", "ct": "info_player_counterterrorist"}[where]
        ob = next((o for o in collection().all_objects if kind_of(o) == cls), None)
        if ob is None:
            raise RuntimeError(f"there is no {where.upper()} spawn to look from")
        rv.view_perspective = "PERSP"
        rv.view_rotation = Euler((math.radians(90), 0, ob.matrix_world.to_euler().z - math.radians(90))).to_quaternion()
        rv.view_distance = 1
        rv.view_location = ob.matrix_world.translation + Vector((0, 0, 56))
        return
    points = [o.matrix_world @ Vector(c) for o in collection().all_objects if o.type == "MESH" for c in o.bound_box] or [Vector((0, 0, 0)), Vector((256, 256, 128))]
    low = Vector([min(p[i] for p in points) for i in range(3)])
    high = Vector([max(p[i] for p in points) for i in range(3)])
    rv.view_perspective = "ORTHO" if where == "top" else "PERSP"
    rv.view_rotation = (Euler((0, 0, 0)) if where == "top" else Euler((math.radians(50), 0, math.radians(40)))).to_quaternion()
    rv.view_location = (low + high) / 2
    rv.view_distance = max((high - low).length * 1.3, 64)


def op_status(a):
    meshes = [o.name for o in collection().all_objects if o.type == "MESH" and not kind_of(o)]
    ents = {}
    for o in collection().all_objects:
        if kind_of(o):
            ents[kind_of(o)] = ents.get(kind_of(o), 0) + 1
    out = {"blender": bpy.app.version_string, "file": bpy.data.filepath, "blocks": len(meshes), "names": meshes[:60], "entities": ents, "look": faults()}
    for more in ask_all("status"):
        out.update(more)
    return {**out, "broken": [f"{k}: {v}" for k, v in BROKEN.items()]}


PLAIN = {"range", "len", "min", "max", "abs", "round", "enumerate", "zip", "print", "int", "float", "str", "list", "tuple", "sorted", "sum"}
NODES = (ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.For, ast.If, ast.IfExp, ast.Pass, ast.Call, ast.keyword, ast.Name, ast.Load, ast.Store,
         ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Subscript, ast.Slice, ast.Starred, ast.JoinedStr, ast.FormattedValue, ast.Attribute,
         ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.operator, ast.unaryop, ast.boolop, ast.cmpop)


def only_steps(code):
    """True when the code can do nothing but call the building functions above, with sums and loops. In the app's
    "Accept edits" mode such a step goes ahead; anything else (Blender's own commands, files, imports) asks the user."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return False
    allowed = set(STEPS) | PLAIN
    called = set()
    for n in ast.walk(tree):
        if not isinstance(n, NODES):
            return False
        if isinstance(n, ast.Attribute) and not (isinstance(n.value, ast.Name) and n.value.id == "math" and isinstance(n.ctx, ast.Load)
                                                 and not n.attr.startswith("_")):
            return False
        if isinstance(n, ast.Call):
            if isinstance(n.func, ast.Name) and n.func.id in allowed:
                called.add(n.func)
            elif not isinstance(n.func, ast.Attribute):
                return False
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            if n.id.startswith("_") or n.id in ("bpy", "Vector", "Euler"):
                return False
            if n.id in allowed and n not in called:   # a function may only be called, not passed around or replaced
                return False
            if n.id == "math" and isinstance(n.ctx, ast.Store):
                return False
    return True


def op_check(a):
    return {"simple": only_steps(a.get("code") or "")}


def op_run(a):
    """One building step: Python with the functions above ready to use."""
    out = io.StringIO()
    env = {"__name__": "__reach_step__", "bpy": bpy, "math": math, "Vector": Vector, "Euler": Euler, **STEPS}
    error = None
    begin_step()
    with contextlib.redirect_stdout(out):
        try:
            exec(compile(a["code"], "<step>", "exec"), env)   # the app asked the user, or the user's mode allows it
        except (Exception, SystemExit, KeyboardInterrupt):   # noqa: BLE001 - the model reads it and tries again
            error = "".join(traceback.format_exception(*sys.exc_info())[2:])[-3000:] or repr(sys.exc_info()[1])
        finally:
            end_step(error is None)
            for f in AFTER:
                try:
                    f(error is None)
                except Exception:   # noqa: BLE001 - the step itself is done
                    traceback.print_exc()
    bpy.context.view_layer.update()
    note = ""
    try:
        win, area, region = view3d()
        with bpy.context.temp_override(window=win, area=area, region=region):
            bpy.ops.ed.undo_push(message="Reach: " + (a.get("title") or "step")[:50])
        area.tag_redraw()
    except Exception as e:   # noqa: BLE001 - the step itself is done, or failed and says so
        note = "" if error else f"\n(The step is done, but Blender's own Undo has no entry for it: {e})"
    return {"output": out.getvalue()[-6000:] + note, "error": error, **op_status(a)}


def op_view(a):
    """A picture of the 3D view."""
    win, area, region = view3d()
    where = a.get("from") or "current"
    hidden = []
    if where != "current":
        look(where)
    if where != "current":   # from above without the roof; through a player's eyes without the zones
        for o in collection().all_objects:
            if ("ceiling" in o.name.lower() if where in ("iso", "top") else o.type != "MESH" or kind_of(o) not in (None, "prop_static")) and not o.hide_get():
                hidden.append((o, o.select_get()))
                o.hide_set(True)
    r = bpy.context.scene.render
    keep = (r.filepath, r.resolution_x, r.resolution_y, r.resolution_percentage, r.image_settings.file_format)
    folder = tempfile.mkdtemp(prefix="reach-view-")
    path = os.path.join(folder, "view.png")
    try:
        r.filepath, r.resolution_x, r.resolution_y, r.resolution_percentage = path, 1024, 640, 100
        r.image_settings.file_format = "PNG"
        area.spaces.active.region_3d.update()
        with bpy.context.temp_override(window=win, area=area, region=region):
            bpy.ops.render.opengl(write_still=True, view_context=True)
        with open(path, "rb") as f:
            return {"png": base64.b64encode(f.read()).decode()}
    finally:
        r.filepath, r.resolution_x, r.resolution_y, r.resolution_percentage, r.image_settings.file_format = keep
        for o, marked in hidden:     # hiding may take a thing out of the user's selection
            o.hide_set(False)
            if marked:
                o.select_set(True)
        with contextlib.suppress(OSError):
            os.remove(path)
        with contextlib.suppress(OSError):
            os.rmdir(folder)
        area.tag_redraw()


def op_export(a):
    """Writes the map source to a temporary file the app named; also saves a copy of the Blender file."""
    meshes, ents = read_map()
    warn = problems(meshes, ents)
    if not meshes:
        raise RuntimeError("the Map collection has no blocks to export")
    blocks = len(meshes)
    add_sky(ents)
    add_helpers(meshes, ents)
    w = vmap.Writer()
    text = w.write(meshes, ents)
    with open(a["path"], "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    saved = None
    if a.get("blend"):
        bpy.ops.wm.save_as_mainfile(filepath=a["blend"], copy=True, check_existing=False)
        saved = a["blend"]
    left = [o.name for o in collection().all_objects if o.type != "MESH" and not kind_of(o)]
    if left:
        warn.append("not in the map, because only blocks (meshes) and CS2 entities can be exported: " + ", ".join(left[:20])
                    + (f" and {len(left) - 20} more" if len(left) > 20 else "") + ". Convert them to meshes first if they belong in it")
    return {"blocks": blocks, "entities": len(ents), "warnings": warn + faults() + w.notes, "blend": saved}


OPS = {"status": op_status, "check": op_check, "run": op_run, "view": op_view, "export": op_export}


# ---------------------------------------------------------------- the link
def pump():
    """Called by Blender a few times a second on its main thread."""
    try:
        op, args, box_, done = JOBS.get_nowait()
    except queue.Empty:
        return .1
    if not done.is_set():   # the app gave up waiting: don't do it late
        box_["started"] = True
        try:
            box_.update(ok=True, result=OPS[op](args))
        except (Exception, SystemExit, KeyboardInterrupt) as e:   # noqa: BLE001
            box_.update(ok=False, error=f"{type(e).__name__}: {e}")
            traceback.print_exc()
        done.set()
    return .05


def serve(conn):
    with conn:
        conn.settimeout(10)
        data = b""
        try:
            while not data.endswith(b"\n"):
                b = conn.recv(65536)
                if not b or len(data) > 4_000_000:
                    return
                data += b
            q = json.loads(data)
            if not isinstance(q, dict) or not SECRET or not hmac.compare_digest(str(q.get("secret", "")).encode(), SECRET.encode()):
                return
            if q.get("op") not in OPS:
                answer = {"ok": False, "error": "unknown request"}
            else:
                answer, done = {}, threading.Event()
                JOBS.put((q["op"], q.get("args") or {}, answer, done))
                if not done.wait(float(q.get("wait") or 60)):
                    done.set()
                    answer = {"ok": False, "error": "this takes long and is still going on in Blender. It may still finish: check the map's status before repeating the step"
                              if answer.get("started") else "Blender is still busy (a long step, or a menu or dialog is open in it). This was not started"}
            conn.settimeout(60)
            conn.sendall(json.dumps(answer).encode() + b"\n")
        except (OSError, ValueError):
            return


def listen():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    with open(LINK_FILE + ".new", "w", encoding="utf-8") as f:
        json.dump({"port": s.getsockname()[1], "pid": os.getpid(), "secret": SECRET}, f)
    os.replace(LINK_FILE + ".new", LINK_FILE)
    while True:
        conn, _ = s.accept()
        threading.Thread(target=serve, args=(conn,), daemon=True).start()


def begin():
    if not bpy.data.filepath:   # a fresh start: take away Blender's own cube, camera and lamp
        for name in ("Cube", "Camera", "Light"):
            if name in bpy.data.objects:
                bpy.data.objects.remove(bpy.data.objects[name], do_unlink=True)
    collection()
    prepare_view()


def start_link():
    if not SECRET or not LINK_FILE:
        print("Reach: start Blender from the Reach App to use this.")
        return
    try:
        begin()
    except Exception:   # noqa: BLE001 - the view is a nicety, the link is not
        traceback.print_exc()
    load_modules()
    bpy.app.timers.register(pump, first_interval=.5, persistent=True)
    threading.Thread(target=listen, daemon=True).start()
    print("Reach: linked with the Reach App on this PC.")


if __name__ == "__main__":
    start_link()
