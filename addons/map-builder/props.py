"""The models and textures of the user's own Counter-Strike 2 in the map: finding them, showing a few side by side in
Blender so the user can pick, and placing them.

The map only names them; nothing of the game is copied into it. What Blender shows is read from the game's own files into
memory, with the pictures in Reach's cache folder. When a Blender file is saved, the game's models in it are swapped for
plain boxes; Reach reads their shapes again when the file is opened.
Other add-on parts use RESOLVERS (in reach_blender), place(), show_samples(), clear_samples() and SHOWN.
"""
import hashlib
import math
import os
import struct
import time
import traceback
import zlib

import bpy
import numpy as np
from bpy.app.handlers import persistent
from mathutils import Euler, Matrix, Vector

import cs2files
import vmap
from cs2files import Unreadable

SAMPLES = "Samples"
PROP = "prop_static"
PAGE, MOST = 6, 12                 # samples at a time, hits in all
UNKNOWN = 48                       # the box for a model whose size can't be read
SHOWN = {}                         # number -> {"kind", "path"} of the samples in Blender now
NOTES = {}                         # model -> why its shape can't be shown
STATE = {"api": None, "folder": os.environ.pop("REACH_CS2", ""), "game": None, "view": None, "picked": False}
KEYS = {"rendercolor": "255 255 255", "skin": "default", "solid": 6, "bakelighting": -1, "disableshadows": 0, "lodlevel": -1,
        "rendertocubemaps": 1}     # the same values the Workshop Tools' own example maps have


# ---------------------------------------------------------------- the game
def cache_folder():
    link = STATE["api"].LINK_FILE
    return os.path.join(os.path.dirname(os.path.abspath(link)) if link else bpy.app.tempdir, "cs2-cache")


def game():
    if not STATE["folder"]:
        raise ValueError("Counter-Strike 2 was not found on this PC, so its textures and props can't be used. Once it is installed, close Blender and use map_start again")
    g = STATE["game"]
    if g is None or g.changed():
        try:
            g = STATE["game"] = cs2files.Game(STATE["folder"], cache_folder())
        except (Unreadable, OSError) as e:
            raise ValueError(str(e)) from None
    return g


def known(path, ending):
    """The path as the game writes it, when the game has it."""
    path = str(path).strip().replace("\\", "/").lstrip("/")
    path = path[:-2] if path.endswith(ending + "_c") else path
    g = game()
    if g.has(path):
        return path
    if g.has(path.lower()):
        return path.lower()
    what = "model" if ending == ".vmdl" else "texture"
    raise ValueError(f"the user's Counter-Strike 2 has no {what} {path}. Look for one with map_find and use the path it gives")


def allowed(kind, path):
    """The user picks, not the model: the part that keeps to that is asked here."""
    ask = getattr(STATE["api"], "may_use", None)
    if ask:
        ask(kind, path)


# ---------------------------------------------------------------- textures
def png(path, pixels):
    h, w = pixels.shape[:2]
    rows = np.zeros((h, 1 + w * 3), np.uint8)
    rows[:, 1:] = pixels[..., :3].reshape(h, -1)

    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    with open(path + ".new", "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">2I5B", w, h, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows.tobytes(), 1)) + part(b"IEND", b""))
    os.replace(path + ".new", path)


def game_material(path, name=None, want=512):
    """The Blender material that stands for one of the game's. A picture that can't be read leaves its plain colour."""
    name = name or path.rsplit("/", 1)[-1][:-5][:40]
    m = next((m for m in bpy.data.materials if m.get("vmat") == path and m.get("vmat_size") and m.name.split(".")[0] == name), None)
    if m is None or lost_picture(m):
        if m is None:
            m = bpy.data.materials.get(name)
            m = m if m and m.get("vmat") == path else bpy.data.materials.new(name)
        dress_material(m, path, want)
    return m


def lost_picture(m):
    return bool(m.get("reach_picture")) and not os.path.isfile(m["reach_picture"])


def dress_material(m, path, want=512):
    """Puts a game material's picture, colour and scale on a Blender material."""
    m["vmat"] = path
    for key in ("vmat_size", "vmat_pixels", "reach_picture"):
        if key in m:
            del m[key]
    m.use_nodes = True
    for node in [n for n in m.node_tree.nodes if n.type == "TEX_IMAGE"]:
        m.node_tree.nodes.remove(node)
    m.diffuse_color = (.5, .5, .5, 1)
    try:
        look = game().surface(path)
    except Unreadable as e:
        m["reach_note"] = str(e)
        return m
    m["reach_note"] = "" if look["shader"] in cs2files.SURFACES else "not made for walls and floors"
    if not look["size"]:
        return m
    m["vmat_size"], m["vmat_pixels"] = [float(v) for v in look["size"]], [int(v) for v in look["pixels"]]
    m.diffuse_color = (*(min(1, max(0, float(c))) for c in look["color"]), 1)
    file = os.path.join(cache_folder(), hashlib.sha1(f"{look['texture']} {want}".encode()).hexdigest()[:20] + ".png")
    try:
        if not os.path.isfile(file):
            os.makedirs(cache_folder(), exist_ok=True)
            png(file, cs2files.picture(look["data"], want))
        image = bpy.data.images.load(file, check_existing=True)
    except (Unreadable, OSError, RuntimeError, ImportError) as e:
        m["reach_note"] = f"its picture can't be shown ({e}), only its colour"
        return m
    node = m.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = image
    for other in m.node_tree.nodes:
        other.select = False
    node.select = True
    m.node_tree.nodes.active = node         # the solid view shows the active picture
    shader = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if shader:
        m.node_tree.links.new(node.outputs["Color"], shader.inputs["Base Color"])
    m["reach_picture"] = file
    return m


def resolve(name, vmat=None):
    """For RESOLVERS: takes every .vmat path that the game has."""
    path = vmat or name
    if not str(path).lower().endswith((".vmat", ".vmat_c")):
        return None
    path = known(path, ".vmat")
    if path not in STATE["api"].VMATS.values():      # the plain building materials need no choice
        allowed("texture", path)
    STATE["picked"] = True
    if vmat is None:
        return game_material(path)
    m = bpy.data.materials.get(name) or bpy.data.materials.new(str(name)[:40])
    if m.get("vmat") == path and m.get("vmat_size") and not lost_picture(m):
        return m
    was = m.get("vmat")
    if was and was != path and hasattr(STATE["api"], "on_fail"):
        STATE["api"].on_fail(lambda: dress_material(m, was))
    return dress_material(m, path)


def picture_of(m):
    """The picture that the view shows for a material, or None."""
    node = m.node_tree.nodes.active if m and m.use_nodes and m.node_tree else None
    return node.image if node and node.type == "TEX_IMAGE" else None


def lay_out(mesh, matrix):
    """Texture coordinates as the exported map has them: Hammer's projection along the world's axes."""
    layer = mesh.uv_layers.get("cs2") or mesh.uv_layers.new(name="cs2")
    if layer is None:
        return
    mesh.uv_layers.active = layer
    turn = matrix.to_3x3()
    flip = turn.determinant() < 0
    for face in mesh.polygons:
        m = mesh.materials[face.material_index] if face.material_index < len(mesh.materials) else None
        size = m.get("vmat_size") if m else None
        w, h = (size[0], size[1]) if size else (128, 128)
        points = [matrix @ mesh.vertices[v].co for v in face.vertices]
        n = vmap.normal(points[::-1] if flip else points) or (0, 0, 1)
        u, v = vmap.texture_axes(n)
        for corner, p in zip(face.loop_indices, points):
            layer.data[corner].uv = (vmap.dot(p, u) / w, 1 - vmap.dot(p, v) / h)     # Blender's pictures start at the bottom


def show_pictures():
    """After a step: every block with a picture gets its texture coordinates, and the view shows pictures."""
    any_picture = False
    for ob in list(STATE["api"].collection().all_objects):
        if ob.type != "MESH":
            continue
        if not any(picture_of(m) for m in ob.data.materials):
            continue
        any_picture = True
        if ob.get("cs2_model") or len(ob.data.polygons) > 20000:
            continue
        if ob.data.users > 1:                  # the same mesh in two places needs two layouts
            ob.data = ob.data.copy()
        lay_out(ob.data, ob.matrix_world)
    if any_picture:
        picture_view()


def picture_view():
    try:
        STATE["api"].view3d()[1].spaces.active.shading.color_type = "TEXTURE"
    except RuntimeError:
        pass


# ---------------------------------------------------------------- props
def mesh_name(path):
    return "cs2 " + hashlib.sha1(path.encode()).hexdigest()[:16]


def box_mesh(name, low, high):
    mesh = bpy.data.meshes.new(name)
    (a, b, c), (x, y, z) = low, high
    # a flat sign or a decal still gets a little thickness
    x, y, z = max(x, a + 1), max(y, b + 1), max(z, c + 1)
    verts = [(a, b, c), (x, b, c), (x, y, c), (a, y, c), (a, b, z), (x, b, z), (x, y, z), (a, y, z)]
    mesh.from_pydata(verts, [], [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)])
    return mesh


def shape(path, most=12000):
    """(mesh, lowest corner, highest corner, note) for one of the game's models; a plain box when it can't be shown, or
    when most is 0, because looking took too long already."""
    kept = bpy.data.meshes.get(mesh_name(path))
    if kept and kept.get("cs2_low"):
        return kept, tuple(kept["cs2_low"]), tuple(kept["cs2_high"]), NOTES.get(path, "")
    low = high = None
    try:
        data = game().read(path)
        low, high = cs2files.bounds(data)
        if not most:
            return box_mesh("sample", low, high), low, high, "shown as a box, to save time"
        found = cs2files.mesh(data, most)
    except Unreadable as e:
        if low is None:
            half = UNKNOWN / 2
            NOTES[path] = f"Reach can't show this one and doesn't know its size ({e}); a {UNKNOWN} unit box stands for it"
            low, high = (-half, -half, 0), (half, half, UNKNOWN)
        else:
            NOTES[path] = f"Reach can't show this one ({e}); a box of its real size stands for it"
        mesh = box_mesh(mesh_name(path), low, high)
    else:
        mesh = game_mesh(path, found)
        NOTES.pop(path, None)
    mesh["cs2_low"], mesh["cs2_high"] = [float(v) for v in low], [float(v) for v in high]
    return mesh, low, high, NOTES.get(path, "")


def game_mesh(path, found):
    tris = found["tris"]
    which = np.zeros(len(tris), np.int32)
    whole = (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])
    if not whole.any():
        return box_mesh(mesh_name(path), found["verts"].min(0).tolist(), found["verts"].max(0).tolist())
    mesh = bpy.data.meshes.new(mesh_name(path))
    slots = {}
    for vmat, first, count in found["parts"]:
        if vmat not in slots:
            slots[vmat] = len(slots)
            try:
                mesh.materials.append(game_material(vmat, "cs2 " + hashlib.sha1(vmat.encode()).hexdigest()[:12], 256) if vmat else None)
            except ValueError:
                mesh.materials.append(None)
        which[first:first + count] = slots[vmat]
    tris, which = tris[whole], which[whole]
    mesh.from_pydata(found["verts"].tolist(), [], tris.tolist())
    uv = found["uv"][tris.reshape(-1)].astype(np.float32)
    uv[:, 1] = 1 - uv[:, 1]
    layer = mesh.uv_layers.new(name="cs2")
    if layer and len(layer.data) == len(uv):
        layer.data.foreach_set("uv", np.nan_to_num(uv).reshape(-1))
    if len(mesh.polygons) == len(which):
        mesh.polygons.foreach_set("material_index", which)
    mesh.validate()
    mesh.update()
    return mesh


def place(model, at, yaw=0, name=None, mesh=None, size=None, keys=None):
    """Puts a prop in the map. at = where the middle of its bottom side goes. mesh: how it looks, around the model's own
    origin; or size = (lowest corner, highest corner) for a plain box."""
    api = STATE["api"]
    name = name or str(model).rsplit("/", 1)[-1].split(".")[0][:40]
    api.replaces(name)
    boxed = mesh is None
    if boxed:
        half = UNKNOWN / 2
        size = size or ((-half, -half, 0), (half, half, UNKNOWN))
        mesh = box_mesh(name, *size)
    if size is None:
        size = [[f(v.co[i] for v in mesh.vertices) for i in range(3)] for f in (min, max)]
    low, high = size
    turn = Matrix.Rotation(math.radians(yaw), 3, "Z")
    middle = turn @ Vector(((low[0] + high[0]) / 2, (low[1] + high[1]) / 2, low[2]))
    ob = bpy.data.objects.new(name, mesh)
    ob.location = Vector(at) - middle
    ob.rotation_euler = (0, 0, math.radians(yaw))
    ob["cs2_class"] = PROP
    for k, v in {**KEYS, "model": model, **(keys or {})}.items():
        ob["cs2_" + k] = str(v)
    ob.show_name = boxed
    api.collection().objects.link(ob)
    api.belongs([ob], name)
    return ob


def prop(model, at, yaw=0, name=None):
    """One of the game's models in the map. at = where the middle of its bottom side stands."""
    if len(tuple(at)) != 3:
        raise ValueError("at must be (x, y, z)")
    path = known(model, ".vmdl")
    allowed("prop", path)
    mesh, low, high, note = shape(path)
    ob = place(path, at, yaw, name, mesh, (low, high))
    ob.show_name = bool(note)
    ob["reach_game"] = True          # from the game itself, so the game must have it: see check()
    STATE["picked"] = True
    if note:
        print(f"{ob.name}: {note}")
    return ob


# ---------------------------------------------------------------- samples to pick from
def sample_collection():
    c = bpy.data.collections.get(SAMPLES) or bpy.data.collections.new(SAMPLES)
    if c.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(c)
    return c


def clear_samples(view=True, keep=()):
    """Takes the samples away and puts the view back where it was. keep: meshes that are about to be shown again."""
    c = bpy.data.collections.get(SAMPLES)
    if c:
        for ob in list(c.objects):
            data = ob.data
            bpy.data.objects.remove(ob, do_unlink=True)
            if data and data.users == 0 and data not in keep:
                (bpy.data.curves if isinstance(data, bpy.types.Curve) else bpy.data.meshes).remove(data)
        bpy.data.collections.remove(c)
    SHOWN.clear()
    kept, STATE["view"] = STATE["view"], None
    if view and kept:
        try:
            rv = STATE["api"].view3d()[1].spaces.active.region_3d
            rv.view_perspective, rv.view_rotation, rv.view_location, rv.view_distance = kept
        except RuntimeError:
            pass


def words_at(text, at, size):
    curve = bpy.data.curves.new("sample text", "FONT")
    curve.body, curve.size, curve.align_x = text, size, "CENTER"
    ob = bpy.data.objects.new("sample text", curve)
    ob.location, ob.rotation_euler = at, (math.radians(90), 0, math.radians(180))      # upright, read from the map's side (+y)
    sample_collection().objects.link(ob)
    return ob


LETTER = .55           # a letter's width, as a part of the text's size


def short_name(name, most):
    """The name in at most so many letters, its end kept too: that is where a, b and 01 stand. Empty when it would say nothing."""
    if len(name) <= most:
        return name
    return "" if most < 8 else name[:most - 6] + "\u2026" + name[-5:]


def telling(names):
    """The names without the words that all of them begin with, when they are long: the rest is what tells them apart."""
    words = [n.split("_") for n in names]
    same = 0
    while len(names) > 1 and all(len(w) > same + 1 and w[same] == words[0][same] for w in words):
        same += 1
    return ["\u2026" + "_".join(w[same:]) for w in words] if same and max(map(len, names)) > 16 else names


def rows_of(sizes, names, rows, wide, high):
    """Lays samples out in so many rows. sizes: (width, height, depth) of each; wide, high: what the view shows per unit of distance.
    Returns (distance, the share of the picture's height that the lowest sample has, size of the numbers, size of the names,
    [(x of its middle, z of its bottom, name, how much higher its text stands)]) for a row around x = 0."""
    per = math.ceil(len(sizes) / rows)
    groups = [range(k, min(k + per, len(sizes))) for k in range(0, len(sizes), per)]
    distance = max(sum(s[0] for s in sizes) / rows, max(s[1] for s in sizes)) / wide
    lift = [0.0] * len(sizes)
    for _ in range(12):                    # the text's size depends on the distance, and the distance on the text
        picture = distance * high
        letter, small = picture * .065, picture * .032
        places = [max(w, letter * 1.2, small * LETTER * min(len(n), 16)) for (w, _, _), n in zip(sizes, names)]
        gap = picture * .05
        length = max(sum(places[i] for i in g) + gap * (len(g) - 1) for g in groups)
        tall = [max(sizes[i][1] + lift[i] for i in g) + small * 1.5 + letter * 1.1 for g in groups]
        total = sum(tall) + gap * (len(groups) - 1)
        distance = max(length * 1.06 / wide, total * 1.1 / high)
        # seen from above, the far edge of something deep stands higher in the picture than its front: the text goes above it
        eye, z = total / 2 + distance * math.sin(math.radians(10)), total
        for g, t in zip(groups, tall):
            z -= t
            for i in g:
                lift[i] = max(0.0, (eye - z - sizes[i][1]) * sizes[i][2] / (distance + sizes[i][2]))
            z -= gap
    out, z = [], sum(tall) + gap * (len(groups) - 1)
    for g, t in zip(groups, tall):
        z -= t
        x = -(sum(places[i] for i in g) + gap * (len(g) - 1)) / 2
        for i in g:
            out.append((x + places[i] / 2, z, short_name(names[i], int(places[i] / (small * LETTER))), lift[i]))
            x += places[i] + gap
        z -= gap
    return distance, min(s[1] for s in sizes) / (distance * high), letter, small, total, out


def show_samples(items):
    """Puts up to 12 samples in a row before the map, numbered, and points the view at them alone: it looks away from the map.
    items: {"kind": "texture" or "prop", "path", and "material" (a bpy Material) or "mesh" / "size" ((lowest), (highest));
    "number", "name" optional}."""
    api = STATE["api"]
    clear_samples(keep=[i["mesh"] for i in items if i.get("mesh")])
    wide = high = 1.44 * .625
    try:
        _, area, region = api.view3d()
        space = area.spaces.active
        rv = space.region_3d
        STATE["view"] = (rv.view_perspective, rv.view_rotation.copy(), rv.view_location.copy(), rv.view_distance)
        # the longer side of the window shows 72 mm / lens per unit of distance; map_view's picture has 1024 x 640 points
        shapes = (float(getattr(region, "width", 0) or 1024), float(getattr(region, "height", 0) or 640)), (1024.0, 640.0)
        lens = 72 / float(getattr(space, "lens", 0) or 50)
        wide, high = (lens * min(s[k] / max(s) for s in shapes) for k in (0, 1))
    except RuntimeError:
        rv = None
    try:
        bpy.context.view_layer.update()
        corners = [o.matrix_world @ Vector(c) for o in api.collection().all_objects if o.type == "MESH" for c in o.bound_box]
        left = min((p.x for p in corners), default=0)
        front = min((p.y for p in corners), default=0)
        ready = []
        for item in items[:MOST]:
            mesh, low, high_ = item.get("mesh"), None, None
            if item.get("material"):
                low, high_ = (0, 0, 0), (160, 8, 160)
                mesh = box_mesh("sample", low, high_)
                mesh.materials.append(item["material"])
                lay_out(mesh, Matrix.Identity(4))
            elif mesh is None:
                low, high_ = item.get("size") or ((0, 0, 0), (UNKNOWN,) * 3)
                mesh = box_mesh("sample", low, high_)
            else:
                low, high_ = item.get("size") or [[f(v.co[i] for v in mesh.vertices) for i in range(3)] for f in (min, max)]
            ready.append((item, mesh, low, high_))
        if not ready:
            return
        sizes = [(max(1, b[0] - a[0]), max(1, b[2] - a[2]), max(1, b[1] - a[1])) for _, _, a, b in ready]
        names = telling([item.get("name") or item["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0] for item, _, _, _ in ready])
        tries = [rows_of(sizes, names, n, wide, high) for n in (1, 2, 3) if n <= len(ready)]
        plan = next(t for t in tries if t[1] >= .8 * max(u[1] for u in tries))       # more rows only when that shows them clearly larger
        distance, _, letter, small, total, places = plan
        y = front - distance * 1.1 - 64              # room for the eye between the map and the samples
        middle = left + distance * wide / 2
        for i, ((item, mesh, low, high_), (x, z, name, lift)) in enumerate(zip(ready, places)):
            number = item.get("number", i + 1)
            # the row is turned half around: its front and its left to right are right for an eye on the map's side
            x = middle - x
            ob = bpy.data.objects.new(f"sample {number}", mesh)
            ob.location, ob.rotation_euler = (x + (low[0] + high_[0]) / 2, y + low[1], z - low[2]), (0, 0, math.radians(180))
            sample_collection().objects.link(ob)
            top = z + high_[2] - low[2] + lift
            row = [ob, words_at(str(number), (x, y, top + small * 1.5), letter)] + ([words_at(name, (x, y, top + small * .4), small)] if name else [])
            for part in row:
                part["reach_sample"], part["reach_sample_kind"], part["reach_sample_path"] = number, item["kind"], item["path"]
            SHOWN[number] = {"kind": item["kind"], "path": item["path"]}
        if rv:
            picture_view()
            rv.view_perspective = "PERSP"
            rv.view_rotation = Euler((math.radians(80), 0, math.radians(180))).to_quaternion()
            rv.view_location = Vector((middle, y, total / 2))
            rv.view_distance = distance
    except Exception:
        clear_samples()
        raise


def op_find(a):
    """From the app: looks for textures or props and shows them in Blender."""
    if a.get("clear"):
        clear_samples()
        return {"cleared": True}
    if a.get("game"):
        if a["game"] != STATE["folder"]:
            STATE.update(folder=a["game"], game=None)
    kind = "texture" if a.get("kind") == "texture" else "prop"
    page = max(1, int(a.get("page") or 1))
    g = game()
    paths, every = g.search(str(a.get("words") or ""), kind)
    hits, end = [], time.time() + 10
    for path in paths[:40]:
        if len(hits) >= MOST or time.time() > end:
            break
        try:
            if kind == "texture":
                look = g.surface(path)
                if look["shader"] not in cs2files.SURFACES or not look["size"] or max(look["pixels"]) < 64:
                    continue
                hits.append({"path": path, "fine": max(look["pixels"]) >= 1024, "size": [round(v) for v in look["size"]]})
            else:
                low, high = cs2files.bounds(g.read(path))
                hits.append({"path": path, "fine": True, "size": [round(b - a) for a, b in zip(low, high)]})
        except Unreadable:
            if kind == "prop":               # shown as a box; a texture whose picture the game itself lacks is no use
                hits.append({"path": path, "fine": False, "size": None})
    hits.sort(key=lambda h: not h["fine"])          # the old, coarse textures last; the rest keeps its order
    for i, h in enumerate(hits):
        h["number"] = i + 1
    part = hits[(page - 1) * PAGE:page * PAGE]
    if not part:
        clear_samples()
        return {"hits": [], "total": len(hits), "every": every}
    items = []
    for h in part:
        item = {"kind": kind, "path": h["path"], "number": h["number"]}
        if kind == "texture":
            item["material"] = game_material(h["path"])
            h["note"] = item["material"].get("reach_note") or ""
        else:
            item["mesh"], low, high, h["note"] = shape(h["path"], 6000 if time.time() < end else 0)
            item["size"] = (low, high)
        items.append(item)
    show_samples(items)
    redraw("samples")
    return {"hits": [{k: h[k] for k in ("number", "path", "size", "note")} for h in part], "total": len(hits), "every": every}


def redraw(what):
    api = STATE["api"]
    try:
        win, area, region = api.view3d()
        with bpy.context.temp_override(window=win, area=area, region=region):
            bpy.ops.ed.undo_push(message="Reach: " + what)
        area.tag_redraw()
    except RuntimeError:
        pass


# ---------------------------------------------------------------- after each step, saving, opening
def after_step(good):
    """Called by reach_blender when a step has ended. The samples go once something was picked."""
    picked, STATE["picked"] = STATE["picked"], False
    if not good:
        return
    if picked and SHOWN:
        clear_samples()
    bpy.context.view_layer.update()
    show_pictures()


def check():
    """Short warnings: props the game doesn't have any more, and players who would stand in one."""
    api, out = STATE["api"], []
    props = [o for o in api.collection().all_objects if o.get("cs2_class") == PROP]
    if not props:
        return out
    theirs = [o for o in props if o.get("reach_game") and not str(o.get("cs2_model")).lower().startswith("models/reach_assets/")]   # those are the project's own
    try:
        for o in theirs:
            if str(o.get("cs2_model")) + "_c" not in game().files and not game().has(str(o.get("cs2_model"))):
                out.append(f"{o.name}: the game has no model {o.get('cs2_model')} any more")
    except ValueError as e:
        out.append(str(e))
    starts = [o for o in api.collection().all_objects if api.kind_of(o) in api.TEAM_OF]
    for o in props:
        back = o.matrix_world.inverted_safe()
        low, high = ([f(c[i] for c in o.bound_box) for i in range(3)] for f in (min, max))
        if max(high[0] - low[0], high[1] - low[1]) > 256:
            continue                                  # something large can be hollow: only small props are judged by their box
        for s in starts:
            p = back @ (s.matrix_world.translation + Vector((0, 0, 28)))
            if all(low[i] - 12 < p[i] < high[i] + 12 for i in (0, 1)) and low[2] - 36 < p[2] < high[2] + 36:
                out.append(f"{s.name} stands in the prop {o.name}")
    return out[:6]


SWAPPED = []


@persistent
def before_save(*_):
    """The game's shapes don't go into a saved file, only boxes of the same size."""
    put_back()
    clear_samples()
    for ob in bpy.data.objects:
        if ob.type == "MESH" and ob.get("cs2_model") and ob.data.get("cs2_low") and ob.data.name.startswith("cs2 "):
            box = box_mesh("prop box", tuple(ob.data["cs2_low"]), tuple(ob.data["cs2_high"]))
            box["reach_box"] = True
            SWAPPED.append((ob, ob.data))
            ob.data = box


@persistent
def put_back(*_):
    while SWAPPED:
        ob, mesh = SWAPPED.pop()
        try:
            box, ob.data = ob.data, mesh
            if box.users == 0:
                bpy.data.meshes.remove(box)
        except ReferenceError:
            pass


@persistent
def after_open(*_):
    """A saved file has boxes and the names of pictures: reads the shapes and pictures from the game again."""
    SWAPPED.clear()
    SHOWN.clear()
    STATE["view"] = None
    try:
        for ob in list(bpy.data.objects):
            if ob.type == "MESH" and ob.get("cs2_model") and ob.data.get("reach_box"):
                path = str(ob["cs2_model"])
                if game().has(path):
                    ob.data = shape(path)[0]
        for m in list(bpy.data.materials):
            if lost_picture(m) and game().has(m["vmat"]):
                dress_material(m, m["vmat"])
        show_pictures()
    except Exception:   # noqa: BLE001 - boxes instead of shapes are fine too
        traceback.print_exc()


def setup(api):
    STATE["api"] = api
    api.RESOLVERS.append(resolve)
    api.AFTER.append(after_step)
    for handlers, f in ((bpy.app.handlers.save_pre, before_save), (bpy.app.handlers.save_post, put_back), (bpy.app.handlers.load_post, after_open)):
        handlers.append(f)
    if hasattr(bpy.app.handlers, "save_post_fail"):
        bpy.app.handlers.save_post_fail.append(put_back)
    if bpy.data.filepath:                    # opened together with Blender, before this was there to notice
        bpy.app.timers.register(after_open, first_interval=1)
    return {"steps": {"prop": prop}, "ops": {"find": op_find}, "warn": [check]}
