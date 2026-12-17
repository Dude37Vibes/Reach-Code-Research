"""Free textures and models from public libraries in the map: how they look in Blender, and their files for Counter-Strike 2.

The app (MapAssets.cs) searches, lets the user pick and downloads. What it leaves in the project folder, in
assets/<library>/<id>/, is read here: reach-asset.json says what the item is and names its pictures; a model's shape is in
model.gltf. A texture is used as a material name, a model with asset().

A map names an item as materials/reach_assets/<item>_<six letters>.vmat or models/reach_assets/<same>.vmdl. The six letters
stand for the content: when it changes (2K instead of 1K), the name changes too, so nothing old is taken for the new.
Only the part below "in Blender" needs Blender.
"""
import contextlib
import hashlib
import json
import math
import os
import re

import numpy as np

try:
    import bpy
except ImportError:          # the checks without Blender
    bpy = None

INCH = .0254                 # a Hammer unit in metres
UNKNOWN_SIZE = 2.0           # metres one repeat covers when the library doesn't say
MOST_TRIANGLES = 20000       # for one model in the game; a finer one is thinned out
MOST_FILES, MOST_BYTES = 450, 900 << 20   # for one map, compiled; baking on another PC takes at most 500 files and 1 GB
MAKE = "1"                   # goes up when the files written below change, so that they get new names
LONGEST = 48                 # letters of an item's name in the game's files; Blender 4.5 cuts names at 63
LIBRARIES = {"polyhaven": "ph_", "ambientcg": "acg_"}
OURS = re.compile(r"(?:materials|models)/reach_assets/((?:ph|acg)_[a-z0-9_]+)_[0-9a-f]{6}(?:_m\d+)?\.(?:vmat|vmdl)")
ROOT = {"folder": None}      # the project's assets folder; the app tells it


# ---------------------------------------------------------------- what is in the project
def folder():
    return ROOT["folder"] or os.path.join(os.getcwd(), "assets")      # Blender is started in the project folder


def slug_of(library, name):
    return LIBRARIES[library] + re.sub(r"[^a-z0-9_]", "_", name.lower())


def items():
    """slug -> folder of every item in the project."""
    out = {}
    for library in LIBRARIES:
        at = os.path.join(folder(), library)
        for name in sorted(os.listdir(at)) if os.path.isdir(at) else []:
            if os.path.isfile(os.path.join(at, name, "reach-asset.json")):
                out[slug_of(library, name)] = os.path.join(at, name)
    return out


def item(ref, must=True):
    """The item called ref (ph_brick_wall or polyhaven/brick_wall) as a dict, with "folder" and "base", its name in the game's files."""
    ref = str(ref).strip()
    library, _, name = ref.partition("/")
    slug = slug_of(library, name) if library in LIBRARIES and name else ref.lower()
    have = items()
    if slug not in have and len(slug) == LONGEST:          # a name from the game's files, cut to this length
        slug = next((s for s in have if s.startswith(slug)), slug)
    at = have.get(slug)
    if at is None:
        if must:
            raise ValueError(f"{ref} isn't in this project. Get it with map_assets first")
        return None
    try:
        with open(os.path.join(at, "reach-asset.json"), encoding="utf-8") as f:
            a = json.load(f)
        files = sorted((str(x["name"]), str(x["sha256"])) for x in a["files"])
        parts = a["materials"] if a["kind"] == "model" else [a]
        for part in parts:
            for name in part["maps"].values():
                if not re.fullmatch(r"[a-z0-9_]+\.(jpg|png)", name) or not os.path.isfile(os.path.join(at, name)):
                    raise ValueError(name)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"the files of {ref} in the project's assets folder aren't whole ({e}). Get it with map_assets again") from None
    a["sha"] = dict(files)
    a.update(folder=at, slug=slug, parts=parts, base=f"{slug[:LONGEST]}_{hashlib.sha1(json.dumps([MAKE, files]).encode()).hexdigest()[:6]}")
    return a


def repeat(a):
    """How many units one repeat of a texture covers, across and down."""
    w, h = (a.get("size_m") or (UNKNOWN_SIZE, UNKNOWN_SIZE))[:2]
    return [round(w / INCH, 2), round(h / INCH, 2)]


def names(a):
    """The names of an item's materials in the game's files."""
    return [f"{a['base']}_m{i}" for i in range(len(a["parts"]))] if a["kind"] == "model" else [a["base"]]


def load_of(found):
    """About how many compiled files these items are, and how many bytes."""
    files = size = 0
    for a in found:
        files += a["kind"] == "model"
        for part in a["parts"]:
            files += 1 + len(part["maps"])
            size += len(part["maps"]) * part["pixels"][0] * part["pixels"][1] * 1.4       # a byte a pixel, and the smaller copies
    return files, size


# ---------------------------------------------------------------- glTF: the shape of a model
TYPES = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def accessor(g, buffers, i):
    a = g["accessors"][i]
    if "sparse" in a or "bufferView" not in a:
        raise ValueError("its data is stored in a form Reach can't read")
    view, kind, wide = g["bufferViews"][a["bufferView"]], np.dtype(TYPES[a["componentType"]]).newbyteorder("<"), WIDTH[a["type"]]
    step = view.get("byteStride") or kind.itemsize * wide
    start, count = view.get("byteOffset", 0) + a.get("byteOffset", 0), a["count"]
    data = np.frombuffer(buffers[view["buffer"]], np.uint8)
    if count < 1 or start < 0 or start + step * (count - 1) + kind.itemsize * wide > len(data):
        raise ValueError("its data is cut off")
    rows = np.lib.stride_tricks.as_strided(data[start:], (count, kind.itemsize * wide), (step, 1))
    out = np.ascontiguousarray(rows).view(kind).reshape(count, wide)
    if a.get("normalized"):
        return np.maximum(out / np.iinfo(kind).max, -1).astype(np.float64)
    return out


def node_matrix(n):
    if "matrix" in n:
        return np.array(n["matrix"], float).reshape(4, 4).T
    x, y, z, w = n.get("rotation", (0, 0, 0, 1))
    m = np.eye(4)
    m[:3, :3] = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                          [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                          [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]) * np.array(n.get("scale", (1, 1, 1)), float)
    m[:3, 3] = n.get("translation", (0, 0, 0))
    return m


def read_shape(path):
    """The model in path as triangles in Hammer units, z up, the middle of its bottom at 0:
    {"verts": (n,3), "tris": (t,3), "uv": (t,3,2), "normals": (t,3,3) or None, "which": material of each triangle}."""
    with open(path, encoding="utf-8") as f:
        g = json.load(f)
    buffers = []
    for b in g["buffers"]:
        if not re.fullmatch(r"[a-z0-9_]+\.bin", b["uri"]):
            raise ValueError("its data is in an unknown file")
        with open(os.path.join(os.path.dirname(path), b["uri"]), "rb") as f:
            buffers.append(f.read())
    nodes = g.get("nodes", [])
    inner = {c for n in nodes for c in n.get("children", [])}
    scenes = g.get("scenes") or []
    tops = scenes[g.get("scene", 0)].get("nodes", []) if scenes else [i for i in range(len(nodes)) if i not in inner]
    points, sides, uvs, normals, which, total, seen = [], [], [], [], [], 0, set()
    todo = [(i, np.eye(4)) for i in tops]
    while todo:
        i, above = todo.pop()
        if i in seen:
            raise ValueError("its parts are nested wrongly")
        seen.add(i)
        n = nodes[i]
        m = above @ node_matrix(n)
        todo += [(c, m) for c in n.get("children", [])]
        for p in g["meshes"][n["mesh"]]["primitives"] if "mesh" in n else []:
            if p.get("mode", 4) != 4:         # points and lines
                continue
            at = p["attributes"]
            pos = accessor(g, buffers, at["POSITION"]).astype(float)
            tri = accessor(g, buffers, p["indices"]).reshape(-1).astype(np.int64) if "indices" in p else np.arange(len(pos))
            tri = tri[:len(tri) // 3 * 3].reshape(-1, 3)
            if len(tri) and tri.max() >= len(pos):
                raise ValueError("its data doesn't fit together")
            turn = m[:3, :3]
            if np.linalg.det(turn) < 0:       # mirrored: turn the faces over again
                tri = tri[:, ::-1]
            points.append(pos @ turn.T + m[:3, 3])
            sides.append(tri + total)
            uvs.append(accessor(g, buffers, at["TEXCOORD_0"]).astype(float)[tri] if "TEXCOORD_0" in at else np.zeros((len(tri), 3, 2)))
            if "NORMAL" in at:
                flat = accessor(g, buffers, at["NORMAL"]).astype(float) @ np.linalg.pinv(turn)      # the inverse, for a stretched part
                normals.append((flat / np.maximum(np.linalg.norm(flat, axis=1, keepdims=True), 1e-12))[tri])
            which.append(np.full(len(tri), p.get("material", 0)))
            total += len(pos)
    if not sum(len(t) for t in sides):
        raise ValueError("it has no shape in it")

    def up(v):                                # glTF has y up, Blender and the game z
        return np.stack([v[..., 0], -v[..., 2], v[..., 1]], -1)

    verts, tris, uv, which = up(np.concatenate(points)) / INCH, np.concatenate(sides), np.concatenate(uvs), np.concatenate(which)
    normal = up(np.concatenate(normals)) if sum(len(n) for n in normals) == len(tris) else None
    if not (np.isfinite(verts).all() and np.isfinite(uv).all()):
        raise ValueError("its data holds impossible numbers")
    uv[..., 1] = 1 - uv[..., 1]               # Blender's pictures start at the bottom
    # points at the same place become one; then faces without area and doubles go
    _, first, number = np.unique(np.round(verts, 3), axis=0, return_index=True, return_inverse=True)
    verts, tris = verts[first], number.reshape(-1)[tris]
    good = (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])
    _, once = np.unique(np.sort(tris, axis=1), axis=0, return_index=True)
    single = np.zeros(len(tris), bool)
    single[once] = True
    good &= single
    tris, uv, which = tris[good], uv[good], which[good]
    normal = normal[good] if normal is not None else None
    if not len(tris):
        raise ValueError("it has no shape in it")
    used, tris = np.unique(tris, return_inverse=True)
    verts, tris = verts[used], tris.reshape(-1, 3)
    low, high = verts.min(0), verts.max(0)
    verts = verts - [(low[0] + high[0]) / 2, (low[1] + high[1]) / 2, low[2]]
    return {"verts": verts, "tris": tris, "uv": uv, "normals": normal, "which": which}


# ---------------------------------------------------------------- the game's text files
# Names of shaders and values as in the CS2 Workshop Tools' own example files and shaders.
WALL = {"color": "TextureColor1", "normal": "TextureNormal1", "rough": "TextureRoughness1", "ao": "TextureAmbientOcclusion1",
        "metal": "TextureMetalness1", "trans": "TextureTranslucency1"}
PROP = {"color": "TextureColor", "normal": "TextureNormal", "rough": "TextureRoughness", "ao": "TextureAmbientOcclusion",
        "metal": "TextureMetalness", "trans": "TextureTranslucency"}


def vmat_text(name, maps, surface, size=None):
    """A .vmat: for walls and floors with the units one repeat covers, for a model without."""
    lines = ["// Written by Reach from a free (CC0) library item.", "", "Layer0", "{", f'\tshader "{"csgo_environment" if size else "csgo_complex"}.vfx"', ""]
    if "trans" in maps:
        lines.append("\tF_ALPHA_TEST 1")
    if "metal" in maps:
        lines.append('\tg_bMetalness1 "1"' if size else "\tF_METALNESS_TEXTURE 1")
    lines += [f'\t{(WALL if size else PROP)[what]} "materials/reach_assets/{name}_{what}.png"' for what in WALL if what in maps]
    lines += ["", "\tSystemAttributes", "\t{", f'\t\tPhysicsSurfaceProperties "{surface}"']
    if size:
        lines += [f'\t\tWorldMappingWidth "{round(size[0])}"', f'\t\tWorldMappingHeight "{round(size[1])}"']
    return "\n".join(lines + ["\t}", "}", ""])


def kv3(v, pad=""):
    """A value as the text form of Valve's KeyValues3."""
    if isinstance(v, dict):
        inner = "".join(f"{pad}\t{k} = {kv3(x, pad + chr(9))}\n" for k, x in v.items())
        return "\n" + pad + "{\n" + inner + pad + "}"
    if isinstance(v, (list, tuple)):
        return "[ ]" if not v else "\n" + pad + "[\n" + "".join(f"{pad}\t{kv3(x, pad + chr(9)).lstrip()},\n" for x in v) + pad + "]"
    if isinstance(v, bool):
        return "true" if v else "false"
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"' if isinstance(v, str) else repr(v)


def vmdl_text(base, count, surface):
    """A .vmdl: a model that stands still, made from the .fbx beside it, with one simple shape around it to bump into."""
    root = {"_class": "RootNode", "children": [
        {"_class": "MaterialGroupList", "children": [{"_class": "DefaultMaterialGroup",
            "remaps": [{"from": f"{base}_m{i}.vmat", "to": f"materials/reach_assets/{base}_m{i}.vmat"} for i in range(count)],
            "use_global_default": count == 1, "global_default_material": f"materials/reach_assets/{base}_m0.vmat" if count == 1 else ""}]},
        {"_class": "PhysicsShapeList", "children": [{"_class": "PhysicsHullFromRender", "parent_bone": "", "surface_prop": surface,
            "collision_prop": "", "tool_material": "", "faceMergeAngle": 20.0, "maxHullVertices": 32, "optimization_algorithm": "IFR", "renderMeshList": []}]},
        {"_class": "RenderMeshList", "children": [{"_class": "RenderMeshFile", "name": base, "filename": f"models/reach_assets/{base}.fbx",
            "import_scale": 1.0, "import_filter": {"exclude_by_default": False, "exception_list": []}}]}],
        "model_archetype": "static_prop_model", "primary_associated_entity": "prop_static", "anim_graph_name": "", "document_sub_type": "ModelDocSubType_None"}
    return ("<!-- kv3 encoding:text:version{e21c7f3c-8a33-41c5-9977-a76d3a32aa0d} "
            "format:modeldoc36:version{972dada4-b828-45a4-bb93-7795cf0585da} -->" + kv3({"rootNode": root}) + "\n")


def files_for(found, have, write, fbx):
    """Every file the game needs for these items: [{"to", "made" (what it is made from), "from" (a picture to copy)}].
    have: path -> made of those that are there already; write(path, text) and fbx(item, path) make the others."""
    out = []

    def add(to, made, make):
        if have.get(to) != made:
            make()
        out.append({"to": to, "made": made})

    for a in found:
        surface = a.get("surface") if re.fullmatch(r"\w+", str(a.get("surface"))) else "default"
        for name, part in zip(names(a), a["parts"]):
            for what, file in part["maps"].items():
                if what in WALL:
                    out.append({"to": f"materials/reach_assets/{name}_{what}.png", "made": a["sha"].get(file, ""), "from": os.path.join(a["folder"], file)})
            text = vmat_text(name, part["maps"], surface, None if a["kind"] == "model" else repeat(a))
            to = f"materials/reach_assets/{name}.vmat"
            add(to, hashlib.sha1(text.encode()).hexdigest(), lambda: write(to, text))
        if a["kind"] == "model":
            shape = f"models/reach_assets/{a['base']}.fbx"
            add(shape, a["base"], lambda: fbx(a, shape))
            model = vmdl_text(a["base"], len(a["parts"]), surface)
            add(shape[:-4] + ".vmdl", hashlib.sha1(model.encode()).hexdigest(), lambda: write(shape[:-4] + ".vmdl", model))
    return out


# ---------------------------------------------------------------- in Blender
api = None


def dress(m, a, part, vmat, size=None):
    """Makes a Blender material look like one of the item's: colour, normals, roughness, metal, shade and holes."""
    m["vmat"] = vmat
    for key in ("vmat_size", "vmat_pixels"):
        if key in m:
            del m[key]
    if size:
        m["vmat_size"], m["vmat_pixels"] = [float(v) for v in size], [int(v) for v in part["pixels"]]
    m.diffuse_color = (*(float(v) for v in part["average"]), 1)
    m.use_nodes = True
    tree = m.node_tree
    tree.nodes.clear()
    end, shader = tree.nodes.new("ShaderNodeOutputMaterial"), tree.nodes.new("ShaderNodeBsdfPrincipled")
    end.location = (300, 0)
    tree.links.new(shader.outputs["BSDF"], end.inputs["Surface"])
    made = {}
    for i, (what, file) in enumerate(part["maps"].items()):
        node = made[what] = tree.nodes.new("ShaderNodeTexImage")
        node.image = bpy.data.images.load(os.path.join(a["folder"], file), check_existing=True)
        node.image.colorspace_settings.name = "sRGB" if what == "color" else "Non-Color"
        node.location = (-900, 300 - 300 * i)
        node.select = False
    color = made["color"].outputs["Color"]
    if "ao" in made:
        mix = tree.nodes.new("ShaderNodeMix")
        mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
        mix.inputs[0].default_value = 1
        mix.location = (-400, 300)
        tree.links.new(color, mix.inputs[6])
        tree.links.new(made["ao"].outputs["Color"], mix.inputs[7])
        color = mix.outputs[2]
    tree.links.new(color, shader.inputs["Base Color"])
    for what, to in (("rough", "Roughness"), ("metal", "Metallic"), ("trans", "Alpha")):
        if what in made:
            tree.links.new(made[what].outputs["Color"], shader.inputs[to])
    if "normal" in made:
        bend = tree.nodes.new("ShaderNodeNormalMap")
        bend.location = (-400, -300)
        tree.links.new(made["normal"].outputs["Color"], bend.inputs["Color"])
        tree.links.new(bend.outputs["Normal"], shader.inputs["Normal"])
    made["color"].select = True
    tree.nodes.active = made["color"]          # the solid view shows the active picture
    return m


def wall_material(m, a):
    return dress(m, a, a, f"materials/reach_assets/{a['base']}.vmat", repeat(a))


def resolve(name, vmat=None):
    """For RESOLVERS: takes ph_... and acg_..., also as library/id, and the .vmat paths this part writes."""
    ref = str(vmat or name).strip().replace("\\", "/")
    path = OURS.fullmatch(ref)
    if path:
        ref = path.group(1)
    elif not ref.lower().startswith(("ph_", "acg_", "polyhaven/", "ambientcg/")):
        return None
    a = item(ref)
    if a["kind"] == "model":
        raise ValueError(f"{a['slug']} is a model, not a texture: place it with asset('{a['slug']}', at)")
    if a["slug"] not in {x["slug"] for x in used()}:
        room_for(a)
    title = str(name)[:60] if vmat else a["slug"][:60]
    m = bpy.data.materials.get(title)
    if m is not None and m.get("vmat") == f"materials/reach_assets/{a['base']}.vmat":
        return m
    if m is not None and hasattr(api, "on_fail"):
        was = m.get("vmat")
        old = item(OURS.fullmatch(str(was)).group(1), False) if OURS.fullmatch(str(was)) else None
        api.on_fail(lambda: wall_material(m, old) if old else m.__setitem__("vmat", was))
    return wall_material(m or bpy.data.materials.new(title), a)


def room_for(a):
    files, size = load_of([*used(), a])
    if files > MOST_FILES or size > MOST_BYTES:
        raise ValueError(f"the map would have too many library items (about {files} files, {size / (1 << 20):.0f} MB; at most {MOST_FILES} files and "
                         f"{MOST_BYTES >> 20} MB). Use items again that are in it already, take them in 1K, or remove some")


def mesh_of(a):
    """The model's mesh, made once; thinned out when it is too fine for the game."""
    kept = bpy.data.meshes.get(a["base"])
    if kept is not None and kept.get("reach_asset") == a["base"]:
        return kept
    try:
        s = read_shape(os.path.join(a["folder"], "model.gltf"))
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        raise ValueError(f"the shape of {a['slug']} can't be read: {e}. Pick another model") from None
    mesh = bpy.data.meshes.new(a["base"])
    mesh.from_pydata(s["verts"].tolist(), [], s["tris"].tolist(), shade_flat=False)
    if len(mesh.polygons) != len(s["tris"]):
        raise ValueError(f"Blender can't show the shape of {a['slug']}. Pick another model")
    layer = mesh.uv_layers.new(name="UVMap")
    layer.data.foreach_set("uv", s["uv"].astype(np.float32).reshape(-1))
    mesh.polygons.foreach_set("material_index", np.clip(s["which"], 0, len(a["parts"]) - 1).astype(np.int32))
    if s["normals"] is not None and len(s["tris"]) <= MOST_TRIANGLES:
        mesh.normals_split_custom_set(s["normals"].reshape(-1, 3).tolist())
    for name, part in zip(names(a), a["parts"]):
        m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
        mesh.materials.append(dress(m, a, part, f"materials/reach_assets/{name}.vmat"))
    mesh.update()
    if len(s["tris"]) > MOST_TRIANGLES:
        mesh = thinner(mesh, MOST_TRIANGLES / len(s["tris"]))
    mesh["reach_asset"], mesh["reach_size"] = a["base"], (s["verts"].max(0) - s["verts"].min(0)).tolist()
    return mesh


def thinner(mesh, part):
    """The mesh with about this part of its triangles."""
    name = mesh.name
    home = bpy.context.scene.collection
    ob = bpy.data.objects.new("reach thinning", mesh)
    home.objects.link(ob)
    try:
        ob.modifiers.new("fewer", "DECIMATE").ratio = part * .98
        bpy.context.view_layer.update()
        out = bpy.data.meshes.new_from_object(ob.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    finally:
        bpy.data.objects.remove(ob, do_unlink=True)
    bpy.data.meshes.remove(mesh)
    out.name = name
    out.set_sharp_from_angle(angle=math.radians(40))
    return out


def free_name(a):
    """Without a name of its own each one gets the next free name, so a second crate doesn't replace the first."""
    stem = a["slug"].partition("_")[2][:40]
    taken = {o.get("reach_part") for o in bpy.data.objects} | {o.name for o in bpy.data.objects}
    return next(n for n in (stem if i == 1 else f"{stem}_{i}" for i in range(1, 100000)) if n not in taken)


def asset(id, at, yaw=0, scale=1, name=None, solid=True):   # noqa: A002 - the word the model knows
    """A model from a free library in its real size. at = where the middle of its bottom stands (x, y, z)."""
    if len(tuple(at)) != 3:
        raise ValueError("at must be (x, y, z)")
    scale = float(scale)
    if not .01 <= scale <= 100:
        raise ValueError("scale must be between 0.01 and 100; 1 is the real size")
    a = item(id)
    if a["kind"] != "model":
        raise ValueError(f"{a['slug']} is a texture, not a model: use it as a material name, mat='{a['slug']}'")
    try:
        import props
    except ImportError:
        raise ValueError("the part of the map builder that places props is missing. The user can install the add-on again with the Reach App button") from None
    if a["slug"] not in {x["slug"] for x in used()}:
        room_for(a)
    name = str(name) if name else free_name(a)
    ob = props.place(f"models/reach_assets/{a['base']}.vmdl", at, yaw, name, mesh_of(a), keys={"solid": 6 if solid else 0})
    ob.scale = (scale, scale, scale)
    size = [round(v * scale) for v in ob.data["reach_size"]]
    print(f"{name}: {size[0]} x {size[1]} x {size[2]} units" + (", seen but not solid" if not solid else ""))
    return ob


def named():
    """(thing, key, slug) for every place in the map that names one of our files."""
    for ob in api.collection().all_objects:
        path = OURS.fullmatch(str(ob.get("cs2_model", "")))
        if path:
            yield ob, "cs2_model", path.group(1)
        elif ob.type == "MESH":
            for slot in ob.material_slots:
                path = OURS.fullmatch(str(slot.material.get("vmat", ""))) if slot.material else None
                if path:
                    yield slot.material, "vmat", path.group(1)


def used():
    """The items the map uses, each once; one that isn't in the project any more is left out."""
    out = {}
    for _, _, slug in named():
        if slug not in out:
            with contextlib.suppress(ValueError):
                out[slug] = item(slug, False)
    return [a for a in out.values() if a]


def refresh():
    """After a download, and before an export: what was placed with an older content of an item gets the new one."""
    for thing, key, slug in list(named()):
        with contextlib.suppress(ValueError):
            a = item(slug, False)
            if not a or f"/{a['base']}." in thing[key]:
                continue
            if key == "vmat":
                wall_material(thing, a)
            else:
                thing.data = mesh_of(a)
                thing["cs2_model"] = f"models/reach_assets/{a['base']}.vmdl"


# ---------------------------------------------------------------- the user picks
PICKED = {"now": None}       # during a step: what the app says the user picked of the game


def may_use(kind, path):
    """props asks this before it uses a texture or prop of the game. The app knows what the user picked (AssetChoice in
    MapAssets.cs) and sends it with every step; without that nothing but the plain materials and what is in the map gets through."""
    path = str(path).lower()
    if path.startswith(("materials/dev/", "materials/tools/")) or path in {str(v).lower() for v in api.VMATS.values()}:
        return                                 # plain building materials and the game's unseen helpers
    now = PICKED["now"] or {}
    if now.get("auto") or path in {str(p).lower() for p in now.get("paths") or ()}:
        return
    for ob in api.collection().all_objects:    # picked before: it is in the map already
        if str(ob.get("cs2_model", "")).lower() == path or ob.type == "MESH" and any(s.material and str(s.material.get("vmat", "")).lower() == path for s in ob.material_slots):
            return
    if now.get("pointed"):                     # "this one": the sample the user clicked in Blender
        marked = {str(o["reach_sample_path"]).lower() for o in bpy.context.view_layer.objects.selected if o and o.get("reach_sample_path")}
        if marked == {path}:
            return
    raise ValueError(f"the user hasn't picked {path} yet. Show the choices with map_find (kind {kind}), then stop and ask which number they want. "
                     "Only when they said that you may choose: call map_assets with reach_chooses true, and the app asks them once")


def op_run(a):
    """reach_blender's own building step, with what the user picked at hand while it runs."""
    PICKED["now"] = a.get("picked")
    try:
        return RUN["step"](a)
    finally:
        PICKED["now"] = None


RUN = {"step": None}


def op_folder(a):
    """From the app: where the project's items are."""
    if a.get("folder"):
        ROOT["folder"] = str(a["folder"])
    refresh()
    return {"items": len(items())}


def write_fbx(a, path):
    """The model as .fbx in Hammer units, z up. A copy is exported, so nothing in the map changes."""
    scene = bpy.context.scene
    home = bpy.data.collections.new("reach export")
    scene.collection.children.link(home)
    mesh, plain = mesh_of(a).copy(), []
    ob = bpy.data.objects.new(a["base"], mesh)
    home.objects.link(ob)
    try:
        # the .vmdl finds the materials by their names in the .fbx, so a "name.001" from the .blend file may not get in
        for i, name in enumerate(names(a)):
            holder = bpy.data.materials.get(name)
            if holder is not None:
                holder.name = f"reach kept {i}"
            m = bpy.data.materials.new(name)
            plain.append((m, holder, name))
            mesh.materials[i] = m
        bpy.context.view_layer.update()
        try:
            win, area, region = api.view3d()
            place = bpy.context.temp_override(window=win, area=area, region=region)
        except RuntimeError:                   # no 3D view is open; this doesn't need one
            place = contextlib.nullcontext()
        with place:
            bpy.ops.export_scene.fbx(filepath=path, check_existing=False, collection=home.name, object_types={"MESH"}, use_mesh_modifiers=False,
                                     global_scale=.01, apply_unit_scale=False, apply_scale_options="FBX_SCALE_NONE", axis_forward="Y", axis_up="Z",
                                     use_metadata=False, bake_anim=False, path_mode="STRIP", embed_textures=False)
    finally:
        bpy.data.objects.remove(ob, do_unlink=True)
        bpy.data.meshes.remove(mesh)
        bpy.data.collections.remove(home)
        for m, holder, name in plain:
            bpy.data.materials.remove(m)
            if holder is not None:
                holder.name = name
    if not os.path.isfile(path):
        raise RuntimeError(f"Blender didn't write the model {a['slug']}")


def op_export(a):
    """From the app, after the map file was written: the items' files, in a temporary folder the app named."""
    temp = a["folder"]

    def place(path):
        to = os.path.join(temp, *path.split("/"))
        os.makedirs(os.path.dirname(to), exist_ok=True)
        return to

    def write(path, text):
        with open(place(path), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    found = used()
    have = {a["slug"] for a in found}
    gone = sorted({slug for _, _, slug in named()} - have)
    notes = [f"{slug} is in the map but not in the project's assets folder any more, so it will be missing in the game; get it with map_assets again" for slug in gone]
    return {"items": len(found), "files": files_for(found, a.get("have") or {}, write, lambda i, path: write_fbx(i, place(path))), "notes": notes}


def check():
    """A short warning when the files of an item in the map are gone."""
    have = {a["slug"] for a in used()}
    return [f"the files of {slug} aren't in the project any more: get it with map_assets again" for slug in sorted({s for _, _, s in named()} - have)]


def setup(of):
    global api
    api = of
    api.RESOLVERS.insert(0, resolve)           # before props, which refuses a .vmat the game doesn't have
    api.may_use = may_use
    RUN["step"] = api.op_run
    return {"steps": {"asset": asset}, "ops": {"run": op_run, "assets_folder": op_folder, "assets_export": op_export}, "warn": [check]}
