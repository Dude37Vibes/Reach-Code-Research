"""The map builder's part for changing what is already there: what the user has selected in Blender, and the steps
move, turn, resize, copy, set_material and remove, by name or on the selection.

A room or wall is several objects that belong together. It is never stretched: it is made again from the arguments it was
made with, so doors and thickness stay right. Every object carries those arguments and its place as made, so whatever the
user moved by hand since is seen. Older objects have none; for them the arguments are read from the blocks themselves.

A place is (x, y, z, yaw): turned by yaw degrees around z, then shifted. Directions are counted 0 = east (+x), 1 = north,
2 = west, 3 = south.
"""
import functools
import inspect
import json
import math
import re
import uuid

import bpy
import bmesh
from mathutils import Matrix, Vector

api = None                # reach_blender's own names, from setup()
RAW = {}                  # the building functions themselves, without remember() around them
TOUCHED = set()           # what this step has changed so far
LEFT_EDIT = []            # filled when the step had to leave Edit Mode
HERE = (0.0, 0.0, 0.0, 0.0)
SIDES = {"e": 0, "n": 1, "w": 2, "s": 3, "top": "top", "up": "top", "bottom": "bottom", "down": "bottom",
         "east": 0, "north": 1, "west": 2, "south": 3}
LETTERS = "enws"
LOCKS = ("lock_location", "lock_rotation", "lock_scale")
PART_WORDS = {"n": "north wall", "s": "south wall", "e": "east wall", "w": "west wall", "floor": "floor", "ceiling": "ceiling"}
NOTHING = ("Nothing is selected in Blender. Ask the user to click what they mean in Blender's 3D view (Shift+click adds more), "
           "or use its name")
OUTSIDE = ("{} is in Blender but not in the Map collection, so it isn't part of the map. To make it part of it, the user drags it "
           "onto Map in the list at the top right")


# ---------------------------------------------------------------- numbers (nothing of Blender in here)
def rot(x, y, deg):
    """The point (x, y) turned around 0; exact for quarter turns."""
    q = round(deg / 90)
    if abs(deg - 90 * q) < 1e-3:
        return ((x, y), (-y, x), (-x, -y), (y, -x))[q % 4]
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return x * c - y * s, x * s + y * c


def put(place, p):
    """The point p after the place was applied to it."""
    x, y = rot(p[0], p[1], place[3])
    return x + place[0], y + place[1], (p[2] if len(p) > 2 else 0) + place[2]


def after(a, b):
    """First b, then a, as one place."""
    return (*put(a, b[:3]), (a[3] + b[3]) % 360)


def turned_about(deg, c):
    x, y = rot(c[0], c[1], deg)
    return c[0] - x, c[1] - y, 0.0, deg


def apart(a, b):
    """The angle between two directions in degrees."""
    return min((a - b) % 360, (b - a) % 360)


def same(a, b, by=.1):
    return len(a) == len(b) and all(abs(x - y) <= by for x, y in zip(a, b))


def still(place):
    return same(place[:3], HERE[:3], .001) and apart(place[3], 0) < .001


def txt(x):
    if isinstance(x, (list, tuple)):
        return "(" + ", ".join(txt(v) for v in x) + ("," if len(x) == 1 else "") + ")"
    if isinstance(x, float):
        x = round(x, 2)
        return str(int(x)) if x == int(x) else repr(x)
    return repr(x)


def point(p):
    return txt(tuple(float(v) for v in p))


def by_by(sizes):
    return " x ".join(txt(float(v)) for v in sizes)


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def as_json(v):
    """Arguments as plain lists and numbers; a TypeError for what can't be written down."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, dict):
        return {str(k): as_json(x) for k, x in v.items()}
    if hasattr(v, "session_uid") or not hasattr(v, "__iter__"):
        raise TypeError
    return [as_json(x) for x in v]


def triple(v, keep, what):
    """(x, y, z) from what a step was given; None or a missing z keeps what there is."""
    if v is None or isinstance(v, str) or not hasattr(v, "__len__") or not 2 <= len(v) <= 3 or not all(a is None or number(a) for a in v):
        raise ValueError(f"{what} must be (x, y, z)")
    return tuple(float(k if a is None else a) for a, k in zip((*v, None)[:3], keep))


def turn_side(side, quarter):
    return LETTERS[(LETTERS.index(side) + quarter) % 4] if side and side in LETTERS else side


def turn_doors(doors, quarter):
    """A room's doors after it was turned by quarter * 90 degrees."""
    out = []
    for side, along, *rest in doors:
        for _ in range(quarter % 4):
            along = -along if side in "ew" else along
            side = turn_side(side, 1)
        out.append([side, along, *rest])
    return out


def fold(kind, args, place):
    """Works the place into the arguments as far as they can hold it: (arguments, what is left, quarter turns)."""
    a = dict(args)
    if kind == "wall":
        s, e = put(place, (*a["start"], a["z"])), put(place, (*a["end"], a["z"]))
        a.update(start=[s[0], s[1]], end=[e[0], e[1]], z=s[2])
        return a, HERE, 0
    if kind == "room":
        q = round(place[3] / 90)
        if abs(place[3] - 90 * q) < .01:
            a["at"] = list(put((*place[:3], 90 * q), a["at"]))
            a["size"] = [a["size"][1], a["size"][0], a["size"][2]] if q % 2 else list(a["size"])
            a["doors"] = turn_doors(a["doors"], q)
            return a, HERE, q % 4
        return a, place, 0
    at = a.get("at")
    turns = number(a.get("yaw"))              # the parts' functions turn what they make around at
    if isinstance(at, list) and len(at) == 3 and all(number(v) for v in at) and (turns or apart(place[3], 0) < .001):
        a["at"] = list(put(place, at))
        if turns and apart(place[3], 0) >= .001:
            a["yaw"] = (a["yaw"] + place[3]) % 360
        return a, HERE, 0
    return a, place, 0


def flip_side(side):
    return {"n": "s", "s": "n"}.get(side, side)


def flip(kind, args):
    """The arguments of a room or wall mirrored at y = 0."""
    a = dict(args)
    if kind == "wall":
        a.update(start=[a["start"][0], -a["start"][1]], end=[a["end"][0], -a["end"][1]])
    else:
        a["at"] = [a["at"][0], -a["at"][1], a["at"][2]]
        a["doors"] = [[flip_side(d[0]), -d[1] if d[0] in "ew" else d[1], *d[2:]] for d in a["doors"]]
    return a


def mirrored(place, axis, at):
    """Where something mirrored at its own y = 0 must stand to be the mirror image at the line axis = at."""
    x, y, z, yaw = place
    return (2 * at - x, y, z, (180 - yaw) % 360) if axis == "x" else (x, 2 * at - y, z, -yaw % 360)


def side_of(word):
    if str(word).lower() not in SIDES:
        raise ValueError('side must be "n", "s", "e", "w", "top" or "bottom"')
    return SIDES[str(word).lower()]


def growth(now, yaw, size, side, by):
    """How far each side goes outwards: {0..3 in the thing's own directions, "top", "bottom"}. now is its size in its own
    directions; size, side and by are as the user sees them."""
    k = math.floor(yaw / 90 + .5)
    side = None if side is None else side_of(side)
    if (size is None) == (by is None):
        raise ValueError('say either the new size, or how far one side goes: resize(name, side="e", by=64)')
    g = {d: 0.0 for d in (0, 1, 2, 3, "top", "bottom")}
    if by is not None:
        if side is None or not number(by):
            raise ValueError('by is one number and needs a side: resize(name, side="e", by=64); a minus makes it smaller')
        g[side if isinstance(side, str) else (side - k) % 4] = float(by)
        return g
    seen = (now[1], now[0], now[2]) if k % 2 else tuple(now)
    if number(size):
        if side is None:
            raise ValueError("size must be (x, y, z), with None for what stays; one number needs a side")
        axis = 2 if isinstance(side, str) else side % 2
        size = [size if i == axis else None for i in range(3)]
    want = triple(size, seen, "size")
    for axis in range(3):
        more = want[axis] - seen[axis]
        if axis == 2:
            g["bottom" if side == "bottom" else "top"] = more
        elif side is not None and not isinstance(side, str) and side % 2 == axis:
            g[(side - k) % 4] = more
        else:
            g[(axis - k) % 4] = g[(axis + 2 - k) % 4] = more / 2
    return g


def grow_room(args, g):
    """Bigger or smaller; the doors stay where they are."""
    a = dict(args)
    dx, dy = (g[0] - g[2]) / 2, (g[1] - g[3]) / 2
    x, y, z = a["at"]
    a["at"] = [x + dx, y + dy, z - g["bottom"]]
    a["size"] = [a["size"][0] + g[0] + g[2], a["size"][1] + g[1] + g[3], a["size"][2] + g["top"] + g["bottom"]]
    a["doors"] = [[d[0], d[1] - (dx if d[0] in "ns" else dy), *d[2:]] for d in a["doors"]]
    if min(a["size"]) < 32:
        raise ValueError(f"{a['name']} would be only {by_by(a['size'])} inside")
    return a


def wall_yaw(a):
    return math.degrees(math.atan2(a["end"][1] - a["start"][1], a["end"][0] - a["start"][0]))


def grow_wall(args, g):
    """Longer, higher or thicker; the openings stay where they are, and doors keep reaching the wall's bottom."""
    a = dict(args)
    yaw = wall_yaw(a)
    side = rot(0, (g[1] - g[3]) / 2, yaw)
    s, e = rot(-g[2], 0, yaw), rot(g[0], 0, yaw)
    length = math.dist(a["start"], a["end"]) + g[0] + g[2]
    thick, height = a["thick"] + g[1] + g[3], a["height"] + g["top"] + g["bottom"]
    if min(length, thick, height) < 1:
        raise ValueError(f"{a['name']} would have no size left")
    openings = []
    for along, width, low, high in a["openings"]:
        full = abs(high - a["height"]) < .01
        openings.append([along + g[2], width, low + g["bottom"] if low > 0 else 0, height if full else high + g["bottom"]])
    a.update(start=[a["start"][0] + s[0] + side[0], a["start"][1] + s[1] + side[1]],
             end=[a["end"][0] + e[0] + side[0], a["end"][1] + e[1] + side[1]],
             thick=thick, height=height, z=a["z"] - g["bottom"], openings=openings)
    return a


# A slab is a plain upright block: {"side", "x", "y" (its middle), "yaw", "lx", "ly" (its own length and depth), "lo", "hi"}.
def wall_from(slabs, reach=None, z=None, height=None):
    """The arguments of the wall these blocks make, or None when they don't make one."""
    yaw = slabs[0]["yaw"]
    rows, across, thick = [], None, slabs[0]["ly"]
    for s in slabs:
        if apart(s["yaw"], yaw) > .05 or abs(s["ly"] - thick) > .1:
            return None
        along, b = rot(s["x"], s["y"], -yaw)
        across = b if across is None else across
        if abs(b - across) > .1:
            return None
        rows.append((along - s["lx"] / 2, along + s["lx"] / 2, s["lo"], s["hi"]))
    start, end = reach or (min(r[0] for r in rows), max(r[1] for r in rows))
    z = min(r[2] for r in rows) if z is None else z
    height = max(r[3] for r in rows) - z if height is None else height
    columns = []
    for left, right, lo, hi in sorted(rows):
        if columns and abs(columns[-1][0] - left) < .2 and abs(columns[-1][1] - right) < .2:
            columns[-1][2].append((lo - z, hi - z))
        else:
            columns.append((left, right, [(lo - z, hi - z)]))
    at, holes = start, []
    for left, right, solid in columns:
        if left < at - .2 or right > end + .2:
            return None
        if left > at + .2:
            holes.append([(at + left) / 2 - start, left - at, 0, height])
        spans = []
        for lo, hi in sorted(solid):
            if spans and lo - spans[-1][1] < .1:
                spans[-1][1] = max(spans[-1][1], hi)
            else:
                spans.append([lo, hi])
        floor, top = abs(spans[0][0]) < .1, abs(spans[-1][1] - height) < .1
        middle, width = (left + right) / 2 - start, right - left
        if len(spans) == 1 and floor and top:
            pass
        elif len(spans) == 1 and floor:
            holes.append([middle, width, spans[0][1], height])
        elif len(spans) == 1 and top:
            holes.append([middle, width, 0, spans[0][0]])
        elif len(spans) == 2 and floor and top:
            holes.append([middle, width, spans[0][1], spans[1][0]])
        else:
            return None
        at = right
    if at < end - .2:
        holes.append([(at + end) / 2 - start, end - at, 0, height])
    return {"start": list(rot(start, across, yaw)), "end": list(rot(end, across, yaw)), "height": height, "thick": thick, "z": z, "openings": holes}


def room_from(slabs):
    """(arguments, place, sides that are gone) of the room these blocks make, or None."""
    floors = [s for s in slabs if s["side"] == "floor"]
    if len(floors) != 1 or any(s["side"] not in PART_WORDS for s in slabs):
        return None
    yaw = floors[0]["yaw"]
    slabs = [{**s, "x": rot(s["x"], s["y"], -yaw)[0], "y": rot(s["x"], s["y"], -yaw)[1], "yaw": (s["yaw"] - yaw) % 360} for s in slabs]
    f = next(s for s in slabs if s["side"] == "floor")
    roofs, walls = [s for s in slabs if s["side"] == "ceiling"], [s for s in slabs if s["side"] in LETTERS]
    thick, z = f["hi"] - f["lo"], f["hi"]
    sx, sy = f["lx"] - 2 * thick, f["ly"] - 2 * thick
    if min(sx, sy) <= 0 or not walls or len(roofs) > 1:
        return None
    for r in roofs:
        if apart(r["yaw"], 0) > .05 or not same([r[k] for k in ("x", "y", "lx", "ly")], [f[k] for k in ("x", "y", "lx", "ly")]):
            return None
    sz = (roofs[0]["lo"] if roofs else max(s["hi"] for s in walls)) - z
    doors, gone = [], set()
    for side in "nsew":
        mine = [s for s in walls if s["side"] == side]
        if not mine:
            gone.add(side)
            continue
        ns = side in "ns"
        half, middle = (f["lx"] / 2, f["x"]) if ns else (sy / 2, f["y"])
        a = wall_from(mine, (middle - half, middle + half), z, sz)
        if a is None or abs(a["thick"] - thick) > .1 or any(o[2] > .1 for o in a["openings"]):
            return None
        out = ((sy if ns else sx) + thick) / 2 * (1 if side in "ne" else -1)
        if not same(a["start"], (middle - half, f["y"] + out) if ns else (f["x"] + out, middle - half), .2):
            return None
        doors += [[side, o[0] - half, o[1], o[3]] for o in a["openings"]]
    args = {"at": [f["x"], f["y"], z], "size": [sx, sy, sz], "thick": thick, "doors": doors, "ceiling": bool(roofs)}
    return args, (0.0, 0.0, 0.0, yaw), gone


def gap(a, b):
    """(distance, direction in words) from the box a to the box b; boxes are ((x, y, z) low, (x, y, z) high)."""
    d = [b[0][i] - a[1][i] if b[0][i] > a[1][i] else b[1][i] - a[0][i] if b[1][i] < a[0][i] else 0.0 for i in range(3)]
    far = math.sqrt(sum(v * v for v in d))
    if far < .05:
        deep = [min(a[1][i], b[1][i]) - max(a[0][i], b[0][i]) for i in range(3)]
        if min(deep) > .1:
            return 0.0, "in the same space"
        i = deep.index(min(deep))
        up = (b[0][i] + b[1][i]) > (a[0][i] + a[1][i])
        return 0.0, "touching, " + (("to the west", "to the south", "below"), ("to the east", "to the north", "above"))[up][i]
    words = []
    big = max(abs(d[0]), abs(d[1]))
    if big > .05:
        ns = "north" if d[1] > 0 else "south"
        ew = "east" if d[0] > 0 else "west"
        words.append(ns + "-" + ew if min(abs(d[0]), abs(d[1])) > .4 * big else ew if abs(d[0]) > abs(d[1]) else ns)
    if abs(d[2]) > .05:
        words.append("above" if d[2] > 0 else "below")
    return far, " and ".join(words)


# ---------------------------------------------------------------- reading Blender's objects
def layer():
    return bpy.context.view_layer


def all_seen():
    """The objects of the view. Just after one was deleted, Blender's own list still has an empty place for it."""
    return [o for o in layer().objects if o is not None]


def in_map():
    return list(api.collection().all_objects)


def plain(name):
    return re.sub(r"\.\d{3,}$", "", name)


def world(ob):
    if ob.parent is None:
        return ob.matrix_basis.copy()          # up to date also in the middle of a step
    layer().update()
    return ob.matrix_world.copy()


def where(ob):
    """(place, is it tilted, scale)."""
    if ob.parent is None and ob.rotation_mode == "XYZ":
        loc, e, scale = ob.location, ob.rotation_euler, ob.scale
    else:
        loc, q, scale = world(ob).decompose()
        e = q.to_euler()
    return (*(float(v) for v in loc), math.degrees(e[2]) % 360), max(abs(e[0]), abs(e[1])) > 1e-4, tuple(float(v) for v in scale)


def own_box(ob):
    """Lowest and highest corner in the object's own directions, without its scale."""
    if ob.type != "MESH":
        return ((-16.0, -16.0, -8.0), (16.0, 16.0, 64.0)) if api.kind_of(ob) in api.TEAM_OF else ((-.5,) * 3, (.5,) * 3)
    points = [v.co for v in (bmesh.from_edit_mesh(ob.data).verts if ob.mode == "EDIT" else ob.data.vertices)]
    if not points:
        return (0.0,) * 3, (0.0,) * 3
    return tuple(min(p[i] for p in points) for i in range(3)), tuple(max(p[i] for p in points) for i in range(3))


def outer(obs, yaw=0):
    """The box around objects, in the world, or in directions turned by yaw."""
    points = []
    for ob in obs:
        m, (lo, hi) = world(ob), own_box(ob)
        points += [m @ Vector((x, y, z)) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    if yaw:
        points = [(*rot(p[0], p[1], -yaw), p[2]) for p in points]
    return tuple(min(p[i] for p in points) for i in range(3)), tuple(max(p[i] for p in points) for i in range(3))


def under(box):
    lo, hi = box
    return (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]


def as_made(ob):
    """What tells later whether the object was changed by hand: place, tilt, size, number of corners."""
    place, tilt, scale = where(ob)
    lo, hi = own_box(ob)
    return [*place, int(tilt), *((hi[i] - lo[i]) * scale[i] for i in range(3)), len(ob.data.vertices) if ob.type == "MESH" else 0]


def since(made, now):
    """The place that takes an object from where it was made to where it is now."""
    yaw = (now[3] - made[3]) % 360
    q = round(yaw / 90)
    yaw = 90.0 * (q % 4) if abs(yaw - 90 * q) < 1e-3 else yaw
    x, y = rot(made[0], made[1], yaw)
    return now[0] - x, now[1] - y, now[2] - made[2], yaw


def slab(ob, side):
    place, tilt, scale = where(ob)
    if ob.type != "MESH" or tilt or min(scale) <= 0 or ob.mode == "EDIT" or len(ob.data.vertices) != 8:
        return None
    lo, hi = own_box(ob)
    if any(min(abs(v.co[i] - lo[i]), abs(v.co[i] - hi[i])) > .01 for v in ob.data.vertices for i in range(3)):
        return None
    x, y, z = put(place, ((lo[0] + hi[0]) / 2 * scale[0], (lo[1] + hi[1]) / 2 * scale[1], 0))
    return {"side": side, "x": x, "y": y, "yaw": place[3], "lx": (hi[0] - lo[0]) * scale[0], "ly": (hi[1] - lo[1]) * scale[1],
            "lo": z + lo[2] * scale[2], "hi": z + hi[2] * scale[2]}


def mats_of(ob):
    """([material name per slot], [slot per face] or None when all faces have the first)."""
    if ob.type != "MESH":
        return [], None
    names = [m.name if m else "concrete" for m in ob.data.materials]
    faces = [p.material_index for p in ob.data.polygons]
    return names, faces if any(faces) else None


def main_mat(ob):
    names, faces = mats_of(ob)
    if not names:
        return None
    i = max(set(faces), key=faces.count) if faces else 0
    return names[min(i, len(names) - 1)]


class Piece:
    """What was made in one go: a room, a wall, one block, zone, spawn or lamp."""

    def __init__(self, obs):
        self.obs = obs
        self.record = None
        try:
            made = next((o["reach_make"] for o in obs if o.get("reach_make")), None)
            self.record = json.loads(made) if made else None
            self.kind = self.record["step"] if made else None
        except (ValueError, KeyError, TypeError):
            self.record = self.kind = None
        self.part = obs[0].get("reach_part")
        self.name = self.part if self.part and (len(obs) > 1 or self.kind) else obs[0].name
        if self.kind is None:
            sides = {self.side(o) for o in obs}
            self.kind = "thing" if len(obs) == 1 else "room" if "floor" in sides else "wall" if sides == {""} else "thing"
        self._known = None
        self.quarter = 0

    def side(self, ob):
        """Which part an object is, from its name: n, s, e, w, floor, ceiling; "" for the piece itself."""
        name, part = plain(ob.name), self.part or plain(self.name)
        rest = name[len(part) + 1:] if name.startswith(part + "_") else "" if name == part else name
        return re.sub(r"(^|_)\d+$", "", rest)

    def seen(self, ob):
        """The same, as the user sees it: a room turned by hand has its first north wall somewhere else."""
        if self.kind != "room":
            return self.side(ob)
        self.known()
        return turn_side(self.side(ob), self.quarter)

    def known(self):
        """(arguments, place, sides that are gone); arguments is None when it can't be made again from any."""
        if self._known is None:
            args, place, gone = self._from_record() or self._from_blocks() or (None, HERE, set())
            if args:
                args["name"] = self.part or self.name
                self._looks(args)
                args, place, self.quarter = fold(self.kind, args, place)
                gone = {turn_side(s, self.quarter) for s in gone}
            self._known = args, place, gone
        return self._known

    def _from_record(self):
        if not self.record or not self.record.get("args"):
            return None
        place, have = None, {}
        for ob in self.obs:
            made = list(ob.get("reach_made") or [])
            now = as_made(ob)
            if len(made) != 9 or now[4] or not same(now[4:], made[4:], .05):
                return None
            mine = since(made, now)
            place = place or mine
            if not same(place[:3], mine[:3], .1) or apart(place[3], mine[3]) > .02:
                return None
            have[self.side(ob)] = have.get(self.side(ob), 0) + 1
        parts = self.record.get("parts") or {}
        if set(have) - set(parts) or any(have.get(s, 0) not in (0, n) for s, n in parts.items()):
            return None
        return dict(self.record["args"]), tuple(0.0 if abs(v) < 1e-3 else v for v in place), {s for s in parts if s not in have}

    def _from_blocks(self):
        if self.kind not in ("room", "wall"):
            return None
        slabs = [slab(o, self.side(o)) for o in self.obs]
        if None in slabs:
            return None
        if self.kind == "room":
            found = room_from(slabs)
            return found and ({**found[0], "floor_mat": "concrete", "wall_mat": "light"}, found[1], found[2])
        args = wall_from(slabs)
        return args and ({**args, "mat": "light"}, HERE, set())

    def _looks(self, args):
        """The materials it has now, which may not be those it was made with."""
        have = {}
        for ob in self.obs:
            have.setdefault(self.side(ob), main_mat(ob))
        if self.kind == "wall":
            args["mat"] = have.get("") or args.get("mat")
        elif self.kind == "room":
            walls = [have[s] for s in "nsew" if have.get(s)]
            args["floor_mat"] = have.get("floor") or args.get("floor_mat")
            args["wall_mat"] = max(walls, key=walls.count) if walls else args.get("wall_mat")

    def code(self):
        """How it would be made with a step, or None."""
        args, place, _ = self.known()
        if not args and self.record:
            args, place = self.record.get("args"), HERE
        if not args or self.kind not in RAW:
            return None
        usual = {k: p.default for k, p in inspect.signature(RAW[self.kind]).parameters.items()}
        said = [f"{k}={txt(v)}" for k, v in args.items() if k != "name" and not (k in usual and as_json_or(usual[k]) == v)]
        text = f"{self.kind}({', '.join([repr(args['name']), *said])})"
        if not still(place):
            text += f", then turned {txt(float(place[3]))} degrees around (0, 0) and moved by {point(place[:3])}"
        return text

    def anchor(self):
        """The point that the building functions call at."""
        if self.kind == "room":
            args, place, _ = self.known()
            if args:
                return put(place, args["at"])
        if len(self.obs) > 1:
            return under(outer(self.obs))
        ob = self.obs[0]
        if ob.type != "MESH":
            x, y, z = where(ob)[0][:3]
            return x, y, z - (8 if api.kind_of(ob) in api.TEAM_OF else 0)
        return tuple(world(ob) @ Vector(under(own_box(ob))))

    def looks(self):
        """Per part: materials and what is hidden, to give them back to a new one."""
        out, sides = {}, {}
        for ob in self.obs:
            sides.setdefault(self.seen(ob), []).append(ob)
        for side, mine in sides.items():
            names, faces = mats_of(mine[0])
            out[side] = {"mats": names, "faces": None if self.quarter else faces, "main": main_mat(mine[0]), "hide": all(o.hide_get() for o in mine),
                         "flags": (mine[0].hide_viewport, mine[0].hide_render, mine[0].hide_select)}
        return out


def as_json_or(v):
    try:
        return as_json(v)
    except TypeError:
        return v


def pieces():
    """Everything in the map, sorted into pieces."""
    groups = {}
    for ob in in_map():
        part = ob.get("reach_part")
        key = ob.get("reach_id") or (ob.name if not part or plain(ob.name) == part else "part " + part)
        groups.setdefault(key, []).append(ob)
    out = []
    for obs in groups.values():
        index = [o.get("reach_index") for o in obs]
        if len(obs) > 1 and None not in index and len(set(index)) < len(index):   # copied by hand in Blender (Shift+D): tell the copies apart
            copies = {}
            for ob in obs:
                place = since(list(ob.get("reach_made") or [0] * 9), as_made(ob))
                copies.setdefault((*(round(v) for v in place[:3]), round(place[3]) % 360), []).append(ob)
            out += [Piece(o) for o in copies.values()]
        else:
            out.append(Piece(obs))
    return out


def handle(piece, everything):
    """A name that means only this piece."""
    return piece.obs[0].name if any(p.name == piece.name and p is not piece for p in everything) else piece.name


def chosen():
    """What the user has selected and can see."""
    return [o for o in all_seen() if o.visible_get() and (o.select_get() or o.mode == "EDIT")]


def flat(what):
    if what is None:
        return []
    if isinstance(what, str) or hasattr(what, "session_uid"):
        return [what]
    if not hasattr(what, "__iter__"):
        raise ValueError("name must be a name, a list of names, or nothing for what is selected")
    return [x for w in what for x in flat(w)]


def find(what=None, inside=False):
    """[(piece, those of its objects that were named or selected)]."""
    everything = pieces()
    home = {o.session_uid: p for p in everything for o in p.obs}
    found = {}

    def add(ob):
        p = home[ob.session_uid]
        obs = found.setdefault(id(p), (p, []))[1]
        if ob not in obs:
            obs.append(ob)

    if what is None:
        picked = chosen()
        if not picked:
            raise ValueError(NOTHING)
        out = [o.name for o in picked if o.session_uid not in home]
        for ob in picked:
            if ob.session_uid in home:
                add(ob)
        if not found:
            raise ValueError(OUTSIDE.format(", ".join(out[:5])))
        if out:
            print("Left alone: " + OUTSIDE.format(", ".join(out[:5])) + ".")
    elif not flat(what):
        raise ValueError("the list of names is empty")
    for name in flat(what):
        if hasattr(name, "session_uid"):
            if name.session_uid not in home:
                raise ValueError(OUTSIDE.format(name.name))
            add(name)
            continue
        team = {"spawns_t": "T", "spawns_ct": "CT"}.get(name.lower())
        exact = [o for p in everything for o in p.obs if o.name == name]
        obs = exact or [o for p in everything for o in p.obs if p.part == name or p.side(o) and f"{p.part or p.name}_{p.side(o)}" == name
                        or team and api.kind_of(o) in api.TEAM_OF and api.TEAM_OF[api.kind_of(o)][0] == team]
        if not obs:
            if bpy.data.objects.get(name):
                raise ValueError(OUTSIDE.format(name))
            names = sorted({p.name for p in everything})
            raise ValueError(f"nothing in the map is called {name}. There is: " + (", ".join(names[:40]) or "nothing yet"))
        for ob in obs:
            add(ob)
        if exact:
            more = [p.obs[0].name for p in everything if len(p.obs) == 1 and p.part == name and p.obs[0] not in exact]
            if more:
                print(f"{name} means only the one with exactly that name; others made with it: {', '.join(more[:10])}.")
        elif not team and len({id(home[o.session_uid]) for o in obs}) > 1:
            print(f"More than one thing is called {name}; all of them are meant.")
    if inside:
        lo, hi = outer([o for p, _ in found.values() for o in p.obs])
        for p in everything:
            a, b = outer(p.obs)
            if id(p) not in found and all(lo[i] <= (a[i] + b[i]) / 2 <= hi[i] for i in range(3)):
                found[id(p)] = (p, list(p.obs))
    return list(found.values())


def check_locks(piece, obs, locks):
    for ob in obs:
        if ob.library or ob.data is not None and ob.data.library:
            raise ValueError(f"{ob.name} comes from another Blender file and can't be changed here")
        if any(any(getattr(ob, k)) for k in locks):
            raise ValueError(f"{piece.name} is locked in Blender. If it should change, the user opens the padlocks: click it, press N, tab Item")


def whole(what=None, inside=False, locks=()):
    """The pieces meant, as wholes; says so when only a part was named or selected, and refuses locked ones."""
    found = find(what, inside)
    for p, obs in found:
        check_locks(p, p.obs, locks)
        if len(obs) < len(p.obs):
            print(f"{obs[0].name} is a part of {p.name}: all of {p.name} is meant.")
        if not any(o.visible_get() for o in p.obs):
            print(f"{p.name} is hidden in Blender, so the user can't see this.")
    return [p for p, _ in found]


# ---------------------------------------------------------------- changing them, so that a failed step takes it back
def touch(ob):
    """Call before changing an object that was there before the step. Never change its mesh in place: give it a new one."""
    if ob.session_uid in TOUCHED or ob.session_uid not in api.STEP["old"]:
        return
    TOUCHED.add(ob.session_uid)
    keep = {k: tuple(getattr(ob, k)) for k in ("location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale")}
    data = ob.data

    def back():
        for k, v in keep.items():
            setattr(ob, k, v)
        if data is not None and ob.data != data:
            ob.data = data
    api.on_fail(back)


def as_matrix(place):
    return Matrix.Translation(Vector(place[:3])) @ Matrix.Rotation(math.radians(place[3]), 4, "Z")


def shift(obs, place):
    """Moves and turns objects as one."""
    mine = {o.session_uid for o in obs}
    for ob in obs:
        up = ob.parent
        while up is not None and up.session_uid not in mine:
            up = up.parent
        if up is not None:           # goes along with what it hangs on
            continue
        touch(ob)
        if ob.parent is None and ob.rotation_mode == "XYZ":
            e = tuple(ob.rotation_euler)
            ob.location = put(place, tuple(ob.location))
            if place[3] % 360:
                ob.rotation_euler = (e[0], e[1], math.radians((math.degrees(e[2]) + place[3] + 180) % 360 - 180))
        else:
            ob.matrix_world = as_matrix(place) @ world(ob)


def record(obs, step, args):
    """Writes on new objects that they belong together and how they were made."""
    one = uuid.uuid4().hex[:12]
    for i, ob in enumerate(obs):
        ob["reach_id"], ob["reach_index"] = one, i
        if args and not ob.get("reach_part"):
            ob["reach_part"] = args["name"]
    if not args or not obs:
        return
    p, parts = Piece(obs), {}
    for ob in obs:
        parts[p.side(ob)] = parts.get(p.side(ob), 0) + 1
    made = json.dumps({"step": step, "args": args, "parts": parts})
    for ob in obs:
        ob["reach_make"], ob["reach_made"] = made, [float(v) for v in as_made(ob)]


def select(obs):
    for ob in obs:
        try:
            if ob.visible_get():
                ob.select_set(True)
        except RuntimeError:          # not in the part of the scene that is shown
            pass


def again(kind, args, place, looks, gone, turned=False, old=None):
    """Makes a piece from its arguments, in the place of old, and gives it the looks and the hidden parts back."""
    was = old and any(o.select_get() for o in old.obs)
    active = old and layer().objects.active in old.obs
    made_with = old.code() if old else None
    if old:
        uids = {o.session_uid for o in old.obs}
        api.set_aside(lambda o: o.session_uid in uids)
    keep, api.STEP["old"] = api.STEP["old"], set()     # others of the same name are not replaced
    before = {o.session_uid for o in bpy.data.objects}
    try:
        RAW[kind](**args)
    except ValueError as e:
        if "opening" in str(e) and made_with:
            raise ValueError(f"{e}. A door or window of {args['name']} no longer fits. Make it again with other ones; it is {made_with}") from None
        raise
    finally:
        api.STEP["old"] = keep
    new = [o for o in bpy.data.objects if o.session_uid not in before]
    record(new, kind, args)
    p = Piece(list(new))
    for ob in list(new):
        side = p.side(ob)
        if side in gone:
            new.remove(ob)
            bpy.data.objects.remove(ob, do_unlink=True)
            continue
        look = looks.get(side)
        if not look:
            continue
        if look["mats"] and ob.type == "MESH":
            exact = not turned and look["faces"] and len(look["faces"]) == len(ob.data.polygons)
            ob.data.materials.clear()
            for m in look["mats"] if exact else [look["main"]]:
                ob.data.materials.append(api.material(m))
            for i, face in enumerate(ob.data.polygons):
                face.material_index = look["faces"][i] if exact else 0
        ob.hide_viewport, ob.hide_render, ob.hide_select = look["flags"]
    if not new:
        raise ValueError(f"nothing would be left of {args['name']}")
    if not still(place):
        shift(new, place)
    if was:
        select(new)
    if active:
        layer().objects.active = new[0]
    for ob in new:
        if looks.get(p.side(ob), {}).get("hide"):
            ob.hide_set(True)
    return Piece(new)


def place_pieces(found, place):
    """Moves and turns pieces; a room that makes a quarter turn is made again, so that its walls have the right names."""
    out = []
    for p in found:
        if p.kind == "room" and place[3] % 360 and p.known()[0]:
            args, was, gone = p.known()
            args, left, q = fold("room", args, after(place, was))
            if q:
                looks = {turn_side(k, q): v for k, v in p.looks().items()}
                out.append(again("room", args, left, looks, {turn_side(s, q) for s in gone}, True, p))
                continue
        shift(p.obs, place)
        out.append(Piece(p.obs))
    return out


def middle_of(found):
    return found[0].anchor() if len(found) == 1 else under(outer([o for p in found for o in p.obs]))


def moved(found, by, to):
    if (by is None) == (to is None):
        raise ValueError("say either by=(x, y, z), how far, or to=(x, y, z), where its middle goes")
    if to is not None:
        now = middle_of(found)
        by = [a - b for a, b in zip(triple(to, now, "to"), now)]
    return place_pieces(found, (*triple(by, (0, 0, 0), "by"), 0.0))


def tell(found, what):
    for p in found[:8]:
        print(f"{p.name} {what} {point(p.anchor())}.")
    if len(found) > 8:
        print(f"And {len(found) - 8} more.")


def flip_object(ob, axis, at):
    """Mirrors a new object: its mesh is mirrored and its faces turned round, so nothing points inwards."""
    if ob.type == "MESH":
        ob.data.transform(Matrix.Diagonal((1, -1, 1, 1)))
        ob.data.flip_normals()
        ob.data.update()
    place, tilt, _ = where(ob)
    if not tilt and ob.parent is None and ob.rotation_mode == "XYZ":
        x, y, z, yaw = mirrored(place, axis, at)
        ob.location, ob.rotation_euler = (x, y, z), (0, 0, math.radians(yaw))
        return
    image = Matrix.Diagonal((-1, 1, 1, 1) if axis == "x" else (1, -1, 1, 1))
    ob.matrix_basis = Matrix.Translation(Vector((2 * at, 0, 0) if axis == "x" else (0, 2 * at, 0))) @ image @ world(ob) @ Matrix.Diagonal((1, -1, 1, 1))


def double(p, name, axis, at):
    """A copy of a piece, object by object."""
    new, one = [], uuid.uuid4().hex[:12]
    part = p.part or plain(p.name)
    for ob in p.obs:
        stands, base = world(ob), plain(ob.name)
        dup = ob.copy()
        if ob.data is not None:
            dup.data = ob.data.copy()
        if name:
            dup.name = name + base[len(part):] if base.startswith(part) else name if len(p.obs) == 1 else name + "_" + base
            dup["reach_part"] = name
        api.collection().objects.link(dup)
        if ob.parent is not None:
            dup.parent = None
            dup.matrix_basis = stands
        for k in LOCKS:
            setattr(dup, k, (False,) * 3)
        if ob.get("reach_id"):
            dup["reach_id"] = one
        if axis:
            flip_object(dup, axis, at)
            for k in ("reach_make", "reach_made"):        # no arguments make the mirror image
                if k in dup:
                    del dup[k]
        elif name and ob.get("reach_make"):
            made = json.loads(ob["reach_make"])
            if made.get("args"):
                made["args"]["name"] = name
            dup["reach_make"] = json.dumps(made)
        new.append(dup)
    return Piece(new)


def grow_mesh(p, g):
    """One block: a new mesh, stretched from the sides that stay."""
    ob = p.obs[0]
    place, tilt, scale = where(ob)
    if tilt or min(scale) <= 0:
        raise ValueError(f"{p.name} is tilted or mirrored in Blender, so its sides can't be told apart. Make a new one in the size wanted")
    lo, hi = own_box(ob)
    factor, low = [], []
    for i, (minus, plus) in enumerate(((g[2], g[0]), (g[3], g[1]), (g["bottom"], g["top"]))):
        size = (hi[i] - lo[i]) * scale[i]
        if size < 1e-4 and (minus or plus):
            raise ValueError(f"{p.name} is flat in that direction and can't be resized there")
        if (minus or plus) and size + minus + plus < .5:
            raise ValueError(f"{p.name} would have no size left")
        factor.append((size + minus + plus) / size if size > 1e-4 else 1.0)
        low.append(lo[i] * scale[i] - minus - lo[i] * factor[i] * scale[i])
    touch(ob)
    if api.kind_of(ob) == "prop_static":        # its mesh only stands for the model: the map keeps the object's scale
        ob.scale = [scale[i] * factor[i] for i in range(3)]
    else:
        mesh = ob.data.copy()
        for v in mesh.vertices:
            v.co = [v.co[i] * factor[i] for i in range(3)]
        mesh.update()
        ob.data = mesh
    shift([ob], (*rot(low[0], low[1], place[3]), low[2], 0.0))
    return Piece([ob])


def resize_made(p, size, side, by):
    """Pieces of the other modules: only those with at and size like a box, and only when that gives what was asked."""
    args, place, gone = p.known()
    sorry = ValueError(f"{p.name} can't be resized this way" + (f". Make it again with other values; it is {p.code()}" if args and p.code() else
                                                                ". It was changed by hand in Blender or is a mirror image, and making it again would lose that"))
    size_now = args.get("size") if args else None
    if not size_now or p.kind not in RAW or not still(place) or not isinstance(size_now, list) or not isinstance(args.get("at"), list) \
            or len(args["at"]) != 3 or len(size_now) not in (2, 3) or not all(number(v) for v in (*args["at"], *size_now)):
        raise sorry
    yaw = args["yaw"] if number(args.get("yaw")) else 0
    solid = [o for o in p.obs if o.display_type != "WIRE"] or p.obs        # not the unseen helpers
    lo, hi = outer(solid, yaw)
    g = growth((*size_now, hi[2] - lo[2])[:3], yaw, size, side, by)
    want = (lo[0] - g[2], lo[1] - g[3], lo[2] - g["bottom"], hi[0] + g[0], hi[1] + g[1], hi[2] + g["top"])
    dx, dy = rot((g[0] - g[2]) / 2, (g[1] - g[3]) / 2, yaw)
    x, y, z = args["at"]
    bigger = [size_now[0] + g[0] + g[2], size_now[1] + g[1] + g[3], *(v + g["top"] + g["bottom"] for v in size_now[2:])]
    if min(bigger) < 1:
        raise ValueError(f"{p.name} would have no size left")
    done = again(p.kind, dict(args, at=[x + dx, y + dy, z - g["bottom"]], size=bigger), place, p.looks(), gone, old=p)
    lo, hi = outer([o for o in done.obs if o.display_type != "WIRE"] or done.obs, yaw)
    if not same((*lo, *hi), want, 1):
        raise sorry                        # the step fails, and with it everything it did
    return done


# ---------------------------------------------------------------- the steps
def selected():
    """The names of what the user has selected in Blender; a room's or wall's part gives the room or wall."""
    everything = pieces()
    mine = {o.session_uid for o in chosen()}
    return [handle(p, everything) for p in everything if any(o.session_uid in mine for o in p.obs)]


def move(name=None, by=None, to=None, inside=False):
    """Moves things by (x, y, z) or to a place (the point their building function calls at). Without a name: the selection.
    inside=True takes along what stands in a room."""
    tell(moved(whole(name, inside, ("lock_location",)), by, to), "is now at")


def turn(name=None, degrees=None, about=None, inside=False):
    """Turns things counter-clockwise seen from above, around about = (x, y) or their own middle."""
    if degrees is None and number(name):
        name, degrees = None, name
    if not number(degrees):
        raise ValueError("say how many degrees: turn(name, 90)")
    found = whole(name, inside, ("lock_location", "lock_rotation"))
    place = turned_about(degrees, about or middle_of(found))
    tell(place_pieces(found, place), f"was turned {txt(float(degrees))} degrees and is now at")


def resize(name=None, size=None, side=None, by=None):
    """A new size (x, y, z), None for what stays: a room's inside, anything else's outside. With a side only that side
    moves. Or side and by: how far that side goes out, minus for in. Doors stay where they are."""
    for p in whole(name, locks=LOCKS):
        args, place, gone = p.known()
        if p.kind == "room" and args:
            done = again("room", grow_room(args, growth(args["size"], place[3], size, side, by)), place, p.looks(), gone, old=p)
        elif p.kind == "wall" and args:
            now = (math.dist(args["start"], args["end"]), args["thick"], args["height"])
            done = again("wall", grow_wall(args, growth(now, wall_yaw(args), size, side, by)), place, p.looks(), gone, old=p)
        elif len(p.obs) == 1 and (p.kind == "thing" or api.kind_of(p.obs[0]) == "prop_static"):
            ob = p.obs[0]
            if ob.type != "MESH":
                raise ValueError(f"{p.name} has no size. To change a lamp's light, make it again with light()")
            (lo, hi), (stands, _, scale) = own_box(ob), where(ob)
            done = grow_mesh(p, growth([(hi[i] - lo[i]) * scale[i] for i in range(3)], stands[3], size, side, by))
        else:
            done = resize_made(p, size, side, by)
        if p.kind == "room" and done.known()[0]:
            say = by_by(done.known()[0]["size"]) + " inside"
        else:
            lo, hi = outer(done.obs)
            say = by_by(hi[i] - lo[i] for i in range(3))
        print(f"{done.name} is now {say}, at {point(done.anchor())}.")


def copy(name=None, new=None, by=None, to=None, mirror=None, about=None, turn=0, inside=False):
    """Copies things. mirror="x" puts the mirror image on the other side of the line x = about (0 when not given), "y" the same
    for y; turn=180 with about=(0, 0) is the other way to a symmetric map. by or to then move the copy."""
    if mirror not in (None, "x", "y"):
        raise ValueError('mirror must be "x" (east and west change places) or "y" (north and south)')
    if by is None and to is None and not mirror and not turn:
        raise ValueError("the copy would lie exactly in the first one: say by, to, mirror or turn")
    at = 0.0 if about is None else float(about if number(about) else about["xy".index(mirror or "x")])
    alone = len(selected() if name is None else flat(name)) == 1       # what stands inside it is named after it
    found, done = whole(name, inside), []
    alone = alone and (inside or len(found) == 1)
    taken = {n for o in in_map() for n in (plain(o.name), o.get("reach_part"))}
    for p in found:
        if new:
            called = new if alone and p is found[0] else f"{new}_{plain(p.name)}"
            if called in (p.name, p.part):
                raise ValueError("the copy needs a name of its own")
        elif p.part:
            called, i = p.part + "_copy", 2
            while called in taken:
                called, i = f"{p.part}_copy{i}", i + 1
            taken.add(called)
        else:
            called = None                  # spawns and lamps: Blender numbers them
        if called:
            api.replaces(called)
        args, place, gone = p.known()
        if mirror and p.kind in ("room", "wall") and args:
            args, place, q = fold(p.kind, flip(p.kind, {**args, "name": called or p.name + "_copy"}), mirrored(place, mirror, at))
            looks, gone = p.looks(), set(gone)
            if p.kind == "room":
                looks, gone = {turn_side(flip_side(k), q): v for k, v in looks.items()}, {turn_side(flip_side(s), q) for s in gone}
            done.append(again(p.kind, args, place, looks, gone, True))
        else:
            done.append(double(p, called, mirror, at))
    if turn:
        done = place_pieces(done, turned_about(float(turn), middle_of(done) if about is None or number(about) else about))
    if by is not None or to is not None:
        done = moved(done, by, to)
    tell(done, "is the copy, at")
    everything = pieces()
    first = {p.obs[0].session_uid for p in done}
    return [handle(p, everything) for p in everything if any(o.session_uid in first for o in p.obs)]


def set_material(name=None, mat=None, side=None):
    """Gives things another material: a whole wall, floor or block, or with side only the faces on that side."""
    if mat is None:
        raise ValueError('say which material: set_material(name, mat="dark")')
    if mat not in api.VMATS and bpy.data.materials.get(mat) is None:
        raise ValueError(f'there is no material {mat}. Use concrete, light, dark or grid, or make it first: material("{mat}", vmat)')
    side = None if side is None else side_of(side)
    for p, obs in find(name):
        parts, faces = {p.seen(o) for o in obs}, side             # a wall with a door is several blocks: all of them
        if side is not None and p.kind == "room" and len(obs) == len(p.obs):
            k = math.floor(p.known()[1][3] / 90 + .5)
            parts, faces = {{"top": "ceiling", "bottom": "floor"}.get(side) or LETTERS[(side - k) % 4]}, None
        mine = [o for o in p.obs if p.seen(o) in parts and o.type == "MESH"]
        mine = [o for o in mine if not unseen(o)] or mine          # stairs have a helper players never see
        if not mine:
            raise ValueError(f"{p.name} has nothing there that takes a material")
        if any(api.kind_of(o) or unseen(o) for o in mine):
            raise ValueError(f"{p.name} is a zone or another thing of the game: its material must stay")
        check_locks(p, mine, ())
        for ob in mine:
            paint(ob, api.material(mat), faces)
        print(p.name + (f" ({part_words(parts)})" if any(parts) else "") + f" is now {mat}" + (" on that side." if faces is not None else "."))


def unseen(ob):
    """Made of one of the game's tool materials, which mean something to the game."""
    return any(m and str(m.get("vmat", "")).startswith("materials/tools/") for m in ob.data.materials)


def paint(ob, mat, side):
    touch(ob)
    mesh = ob.data.copy()
    if side is None:
        mesh.materials.clear()
        mesh.materials.append(mat)
        for f in mesh.polygons:
            f.material_index = 0
    else:
        way = Vector({"top": (0, 0, 1), "bottom": (0, 0, -1), 0: (1, 0, 0), 1: (0, 1, 0), 2: (-1, 0, 0), 3: (0, -1, 0)}[side])
        m = world(ob).to_3x3()
        hit = [f for f in mesh.polygons if (m @ f.normal).normalized().dot(way) > .7]
        if not hit:
            raise ValueError(f"{ob.name} has no face on that side")
        if not len(mesh.materials):
            mesh.materials.append(api.material("concrete"))
        names = [x.name if x else None for x in mesh.materials]
        if mat.name not in names:
            names.append(mat.name)
            mesh.materials.append(mat)
        for f in hit:
            f.material_index = names.index(mat.name)
    mesh.update()
    ob.data = mesh


def remove(name=None):
    """Takes away a thing by its name, or one part of a room; without a name what is selected."""
    for n in flat(name):
        n = n if isinstance(n, str) else n.name
        if any(n in (o.name, o.get("reach_part")) for o in in_map()):
            RAW["remove"](n)
        else:
            take_away(find(n))
    if name is None:
        print("Removed: " + ", ".join(take_away(find())[:20]) + ".")


def take_away(found):
    gone = [o for p, obs in found for o in p.obs if p.side(o) in {p.side(x) for x in obs}]
    names, uids = [o.name for o in gone], {o.session_uid for o in gone}
    api.set_aside(lambda o: o.session_uid in uids)
    return names


# ---------------------------------------------------------------- around every step
def remember(step, f):
    """The building function f, with its arguments written on what it makes."""
    if f.__module__ == __name__:
        return f
    RAW[step] = f
    try:
        sig = inspect.signature(f)
    except (TypeError, ValueError):
        return f
    if next(iter(sig.parameters), "") != "name" or step in ("material", "remove"):
        return f
    simple = step == "box" or any(p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in sig.parameters.values())

    @functools.wraps(f)
    def call(*a, **k):
        try:
            bound = sig.bind(*a, **k)
        except TypeError:
            return f(*a, **k)              # says itself what is missing
        bound.apply_defaults()
        name = bound.arguments["name"]
        marked = any(o.get("reach_part") == name for o in chosen())
        before = {o.session_uid for o in bpy.data.objects}
        out = f(*a, **k)
        new = [o for o in bpy.data.objects if o.session_uid not in before]
        if new and not simple:
            try:
                args = as_json(dict(bound.arguments))
                if step == "room":
                    args["doors"] = [[*d, 112] if len(d) == 3 else d for d in args["doors"]]
                if step == "wall":
                    args["start"], args["end"] = args["start"][:2], args["end"][:2]
            except TypeError:
                args = None
            record(new, step, args)
        if marked:                         # what the user had selected was made again: keep it selected
            select(new)
        return out
    return call


def begin():
    """Before every step: out of Edit Mode, where Blender holds back changes, and the selection noted for a failed step."""
    TOUCHED.clear()
    LEFT_EDIT.clear()
    if any(o.mode != "OBJECT" for o in all_seen()):
        win, area, region = api.view3d()
        with bpy.context.temp_override(window=win, area=area, region=region):
            bpy.ops.object.mode_set(mode="OBJECT")
        if any(o.mode != "OBJECT" for o in all_seen()):
            raise RuntimeError("Blender is in the middle of editing a mesh. Ask the user to press Tab in the 3D view, then do this step again")
        LEFT_EDIT.append(True)
    marks = [(o, o.select_get(), o.hide_get()) for o in all_seen()]
    active = layer().objects.active

    def back():
        for ob, on, hidden in marks:
            try:
                if ob.hide_get() != hidden:
                    ob.hide_set(hidden)
                if ob.select_get() != on:
                    ob.select_set(on)
            except (ReferenceError, RuntimeError):
                pass
        try:
            layer().objects.active = active
        except (ReferenceError, RuntimeError):
            pass
    api.on_fail(back)


# ---------------------------------------------------------------- what is selected, in words
KINDS = {"info_player_terrorist": "T spawn", "info_player_counterterrorist": "CT spawn", "light_omni2": "lamp", "func_buyzone": "buy zone",
         "func_bomb_target": "bomb site"}


def kind_words(p):
    if p.kind != "thing":
        return p.kind
    ob = p.obs[0]
    cls = api.kind_of(ob)
    if cls:
        return KINDS.get(cls, cls)
    return "not a mesh, so it can't be exported" if ob.type != "MESH" else "block" if len(p.obs) == 1 and slab(ob, "") else "mesh"


def part_words(sides):
    return ", ".join(PART_WORDS.get(s, s) for s in sorted(sides) if s)


def openings(everything):
    """Every door and window: (middle of its bottom, width, height, where)."""
    out = []
    for p in everything:
        args, place, gone = p.known() if p.kind in ("room", "wall") else (None, None, None)
        if not args:
            continue
        if p.kind == "wall":
            for along, width, low, high in args["openings"]:
                x, y = rot(along, 0, wall_yaw(args))
                out.append((put(place, (args["start"][0] + x, args["start"][1] + y, args["z"] + low)), width, high - low, p.name))
            continue
        (x, y, z), (sx, sy, _), t = args["at"], args["size"], args["thick"] / 2
        for side, along, width, height in args["doors"]:
            if side not in gone:
                spot = {"n": (x + along, y + sy / 2 + t, z), "s": (x + along, y - sy / 2 - t, z),
                        "e": (x + sx / 2 + t, y + along, z), "w": (x - sx / 2 - t, y + along, z)}[side]
                out.append((put(place, spot), width, height, f"{PART_WORDS[side]} of {p.name}"))
    return out


def size_line(obs):
    """Place, size and turn of one block, or of the box around several."""
    if len(obs) > 1:
        lo, hi = outer(obs)
        return f"middle of the bottom {point(under((lo, hi)))}, size {by_by(hi[i] - lo[i] for i in range(3))}"
    place, tilt, scale = where(obs[0])
    lo, hi = own_box(obs[0])
    return (f"middle of the bottom {point(world(obs[0]) @ Vector(under((lo, hi))))}, size {by_by((hi[i] - lo[i]) * scale[i] for i in range(3))}"
            + (f", turned {txt(place[3])} degrees" if apart(place[3], 0) > .01 else "") + (", tilted" if tilt else ""))


def edit_lines():
    out = []
    for ob in chosen():
        if ob.mode != "EDIT" or ob.type != "MESH":
            continue
        bm, m = bmesh.from_edit_mesh(ob.data), world(ob)
        faces = [f for f in bm.faces if f.select]
        for f in faces[:6]:
            n = (m.to_3x3() @ f.normal).normalized()
            i = max(range(3), key=lambda a: abs(n[a]))
            side = (("w", "e"), ("s", "n"), ("bottom", "top"))[i][n[i] > 0] if abs(n[i]) > .7 else "slanted"
            points = [m @ v.co for v in f.verts]
            spans = [max(q[a] for q in points) - min(q[a] for q in points) for a in range(3)]
            out.append(f"Edit Mode: a face of {ob.name} is selected: side {side}, middle {point([sum(q[a] for q in points) / len(points) for a in range(3)])}, spans {by_by(spans)}")
        if len(faces) > 6:
            out.append(f"and {len(faces) - 6} more faces of {ob.name}")
        if not faces:
            points = [m @ v.co for v in bm.verts if v.select]
            out.append(f"Edit Mode is on for {ob.name}, " + ("nothing of it is selected" if not points else
                       f"{len(points)} corner(s) selected around {point([sum(q[a] for q in points) / len(points) for a in range(3)])}"))
    return out


def about_piece(p, obs, everything, around, doors, last):
    """The lines for one selected thing."""
    sides = {p.seen(o) for o in obs}
    args, place, _ = p.known()
    head = f"- {handle(p, everything)}: {kind_words(p)}"
    if len(p.obs) > 1:
        head += ", all of it" if len(obs) == len(p.obs) else (f"; selected of it: {part_words(sides) or 'a part'} "
                                                            f"({', '.join(o.name for o in obs[:4])}{', ...' if len(obs) > 4 else ''}). Its parts change together")
    out = [head + (" (clicked last)" if last else "")]
    if p.kind == "room" and args:
        out.append(f"  middle of the floor {point(p.anchor())}, inside {by_by(args['size'])}" + ("" if still(place) else f", turned {txt(float(place[3]))} degrees"))
    elif len(p.obs) == 1 and p.obs[0].type != "MESH":
        out.append(f"  at {point(p.anchor())}, yaw {txt(where(p.obs[0])[0][3])}")
    else:
        out.append("  " + size_line(p.obs))
    if len(obs) < len(p.obs):
        for side in sorted(sides)[:4]:
            out.append(f"  {PART_WORDS.get(side, side) or obs[0].name}: {size_line([o for o in p.obs if p.seen(o) == side] if side else obs)}")
    code = p.code() if p.kind != "thing" else None
    if code:
        out.append(("  made with " if args else "  changed by hand since it was made with ") + code)
    values = api.prefixed(p.obs[0]) if api.kind_of(p.obs[0]) else {}
    mats = sorted({n for o in obs for n in mats_of(o)[0]})
    if values:
        out.append("  values: " + ", ".join(f"{k}={v}" for k, v in values.items()))
    elif mats:
        out.append("  material: " + ", ".join(mats))
    if any(any(getattr(o, k)) for o in p.obs for k in LOCKS):
        out.append("  locked in Blender by the user")
    me = outer(obs)
    near = sorted(((*gap(me, box), q, side) for q, side, box in around if q is not p), key=lambda r: r[0])[:5]
    if near:
        out.append("  nearest: " + "; ".join((f"{PART_WORDS[side]} of {q.name}" if q.kind == "room" and side in PART_WORDS else handle(q, everything))
                                             + (f" {txt(float(round(far)))}" if far >= .05 else "") + " " + way for far, way, q, side in near))
    spots = sorted(((*gap(me, (tuple(v - .5 for v in d[0]), tuple(v + .5 for v in d[0]))), d) for d in doors), key=lambda r: r[0])[:3]
    if spots:
        out.append("  doors and windows: " + "; ".join(f"{d[3]} at {point(d[0])}, {txt(float(d[1]))} wide, {txt(float(d[2]))} high"
                                                        + (f", {txt(float(round(far)))} {way}" if far >= .05 else "") for far, way, d in spots))
    return out


def samples(obs):
    """The samples of textures and props among them: the user points at one of the choices, not at a part of the map."""
    found = sorted({(int(o.get("reach_sample") or 0), str(o.get("reach_sample_kind") or ""), str(o["reach_sample_path"])) for o in obs if o.get("reach_sample_path")})
    return [f"The user selected sample {number} in Blender: the {kind} {path}. It is one of the choices shown, not a part of the map" for number, kind, path in found]


def op_selected(a):
    """For the tool map_selected: everything the model needs to know about what the user means. Changes nothing."""
    picked = chosen()
    shown = samples(picked)
    picked = [o for o in picked if not o.get("reach_sample_path")]
    if not picked:
        return {"text": "\n".join(shown) or NOTHING + ".", "count": len(shown)}
    everything = pieces()
    mine = {o.session_uid for o in picked}
    active = layer().objects.active
    home = [(p, [o for o in p.obs if o.session_uid in mine]) for p in everything if any(o.session_uid in mine for o in p.obs)]
    doors, around = openings(everything), []
    for p in everything:
        sides = {}
        for ob in p.obs:
            sides.setdefault(p.seen(ob), []).append(ob)
        around += [(p, side, outer(obs)) for side, obs in sides.items()]
    out = [f"Selected in Blender: {len(home)} thing(s) of the map."]
    for p, obs in home[:10]:
        out += about_piece(p, obs, everything, around, doors, len(home) > 1 and active in obs)
    if len(home) > 10:
        out.append(f"and {len(home) - 10} more: " + ", ".join(handle(p, everything) for p, _ in home[10:40]))
    known = {o.session_uid for p in everything for o in p.obs}
    other = [o.name for o in picked if o.session_uid not in known]
    if other:
        out.append(OUTSIDE.format(", ".join(other[:10])) + ".")
    return {"text": "\n".join(shown + out + edit_lines()), "count": len(home) + len(shown)}


def status():
    """One short line for every step's answer."""
    mine, names = {o.session_uid for o in chosen()}, []
    everything = pieces() if mine else []
    for p in everything:
        obs = [o for o in p.obs if o.session_uid in mine]
        if obs:
            part = part_words({p.seen(o) for o in obs}) if len(obs) < len(p.obs) else ""
            names.append(handle(p, everything) + (f" ({part})" if part else ""))
    names += [f"sample {n} ({path})" for n, path in sorted({(int(o.get("reach_sample") or 0), str(o["reach_sample_path"])) for o in chosen() if o.get("reach_sample_path")})]
    line = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    if LEFT_EDIT:
        LEFT_EDIT.clear()
        line = (line or "nothing") + ". Reach left Edit Mode for this step; what the user edited is kept"
    return {"selected": line} if line else {}


def setup(given):
    global api
    api = given
    RAW["remove"] = api.remove
    steps = {f.__name__: f for f in (selected, move, turn, resize, copy, set_material, remove)}
    return {"steps": steps, "ops": {"selected": op_selected}, "warn": [], "begin": [begin], "status": [status], "wrap": [remember]}
