"""Writes a Counter-Strike 2 map source file (.vmap) as text, from plain lists of meshes and entities.

No Blender in here, so it can be checked on its own. A .vmap is Valve's DMX format; the CS2 Workshop Tools read the
text form ("keyvalues2") as well as the binary one, and bring older format numbers up to date themselves.

The element layout (format 35) follows maps saved by Hammer. It was learned from the open source projects
Valve Resource Format and Datamodel.NET (MIT, see THIRD-PARTY-NOTICES.md).

mesh:   {"name", "verts": [(x,y,z)], "faces": [[vertex numbers, counter-clockwise seen from the visible side]],
         "mats": [material per face]}       positions in Hammer units, in the world
        "tex" may hold {material: (units one repeat covers, x and y; pixels of the texture, x and y)}
entity: {"class", "origin": (x,y,z), "angles": (pitch,yaw,roll), "scales": (x,y,z), "props": {name: text}, "meshes": [mesh]}
"""
import math
import uuid

FORMAT = 35                 # the layout written here; not the newest number, which would promise newer fields
DEFAULT_MATERIAL = "materials/dev/reflectivity_30.vmat"
TRIGGER_MATERIAL = "materials/tools/toolstrigger.vmat"
LIGHTMAP_MATERIAL = "materials/tools/toolslightmapres.vmat"
TEXTURE_SCALE = 0.25
SIZES = {"materials/dev/dev_measuregeneric01.vmat": (32.0, 32.0, 128.0, 128.0)}       # read from the game: units one repeat covers, pixels
TEXTURE_SIZE = 512.0        # used for the first texture coordinates only; Hammer works them out again from the axes


# ---------------------------------------------------------------- the text format
class El:
    """One element: a type and its attributes, in order."""

    def __init__(self, kind, *attrs):
        self.kind, self.attrs = kind, list(attrs)

    def add(self, *attrs):
        self.attrs += attrs
        return self


def num(x):
    x = round(float(x), 6)
    return str(int(x)) if x == int(x) else repr(x)


def vec(v):
    return " ".join(num(x) for x in v)


def quote(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _element(el, pad, out, tail=""):
    out.append(f"{pad}{quote(el.kind)}")
    out.append(pad + "{")
    _attrs(el, pad + "\t", out)
    out.append(pad + "}" + tail)


def _attrs(el, pad, out):
    out.append(f'{pad}"id" "elementid" "{uuid.uuid4()}"')
    for name, kind, value in el.attrs:
        if kind == "element":
            if value is None:
                out.append(f'{pad}{quote(name)} "element" ""')
            else:
                out.append(f"{pad}{quote(name)} {quote(value.kind)}")
                out.append(pad + "{")
                _attrs(value, pad + "\t", out)
                out.append(pad + "}")
        elif kind.endswith("_array"):
            out.append(f'{pad}{quote(name)} "{kind}" ')
            out.append(pad + "[")
            for i, v in enumerate(value):
                comma = "," if i + 1 < len(value) else ""
                if kind == "element_array":
                    _element(v, pad + "\t", out, comma)
                else:
                    out.append(f"{pad}\t{quote(v if isinstance(v, str) else num(v) if isinstance(v, (int, float)) else vec(v))}{comma}")
            out.append(pad + "]")
        else:
            if kind == "bool":
                value = "1" if value else "0"
            elif kind in ("int", "float"):
                value = num(value)
            elif kind in ("vector3", "qangle", "color"):
                value = vec(value)
            out.append(f'{pad}{quote(name)} "{kind}" {quote(value)}')


# ---------------------------------------------------------------- geometry
def sub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def cross(a, b): return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def normal(points):
    """Unit normal of a flat polygon, or None when it has no area."""
    n = [0.0, 0.0, 0.0]
    for i, a in enumerate(points):
        b = points[(i + 1) % len(points)]
        n[0] += (a[1] - b[1]) * (a[2] + b[2])
        n[1] += (a[2] - b[2]) * (a[0] + b[0])
        n[2] += (a[0] - b[0]) * (a[1] + b[1])
    size = math.sqrt(dot(n, n))
    return None if size < 1e-6 else (n[0] / size, n[1] / size, n[2] / size)


def texture_axes(n):
    """Hammer's world-aligned projection: the same axes it gives a new block's faces."""
    ax, ay, az = abs(n[0]), abs(n[1]), abs(n[2])
    if az >= ax and az >= ay:
        return (1, 0, 0), (0, -1, 0)
    if ax >= ay:
        return (0, 1, 0), (0, 0, -1)
    return (1, 0, 0), (0, 0, -1)


def half_edges(faces):
    """The half-edge lists of a mesh, or None when an edge has more than two faces, two faces disagree about its
    direction, or a vertex joins separate open parts. Pairs sit at 2k and 2k+1; an open side belongs to face -1."""
    number, to, face, nxt = {}, [], [], []
    for f, loop in enumerate(faces):
        for i, a in enumerate(loop):
            b = loop[(i + 1) % len(loop)]
            if a == b or (a, b) in number and face[number[(a, b)]] != -1:
                return None
            if (a, b) not in number:
                e = len(to)
                number[(a, b)], number[(b, a)] = e, e + 1
                to += [b, a]
                face += [-1, -1]
                nxt += [-1, -1]
            face[number[(a, b)]] = f
        for i, a in enumerate(loop):
            b, c = loop[(i + 1) % len(loop)], loop[(i + 2) % len(loop)]
            e = number[(a, b)]
            nxt[e] = number.get((b, c), -1)
            if nxt[e] == -1:
                return None
    open_from = {}
    for e in range(len(to)):
        if face[e] == -1:
            start = to[e ^ 1]
            if start in open_from:
                return None
            open_from[start] = e
    for e in range(len(to)):
        if face[e] == -1:
            if to[e] not in open_from:
                return None
            nxt[e] = open_from[to[e]]
    # every edge leaving a vertex must be reachable by turning around it, or the mesh only touches itself there
    leaving = {}
    for e in range(len(to)):
        leaving.setdefault(to[e ^ 1], []).append(e)
    for edges in leaving.values():
        seen, e = set(), edges[0]
        while e not in seen:
            seen.add(e)
            e = nxt[e ^ 1]
        if len(seen) != len(edges):
            return None
    first = [number[(loop[0], loop[1])] for loop in faces]
    return to, face, nxt, first


def clean(mesh):
    """Drops faces without area and vertices nothing uses; splits a mesh that isn't a proper surface into loose faces.
    Returns (vertices, faces, materials, was it split)."""
    verts, faces, mats = [], [], []
    number = {}
    for loop, mat in zip(mesh["faces"], mesh["mats"]):
        loop = [v for i, v in enumerate(loop) if v != loop[i - 1]]
        if len(loop) < 3 or len(set(loop)) != len(loop) or normal([mesh["verts"][v] for v in loop]) is None:
            continue
        new = []
        for v in loop:
            if v not in number:
                number[v] = len(verts)
                verts.append(tuple(float(x) for x in mesh["verts"][v]))
            new.append(number[v])
        faces.append(new)
        mats.append(mat or DEFAULT_MATERIAL)
    if not faces:
        return [], [], [], False
    if half_edges(faces):
        return verts, faces, mats, False
    loose_v, loose_f = [], []
    for loop in faces:
        loose_f.append(list(range(len(loose_v), len(loose_v) + len(loop))))
        loose_v += [verts[v] for v in loop]
    return loose_v, loose_f, mats, True


def middle(verts):
    return tuple(round((min(v[i] for v in verts) + max(v[i] for v in verts)) / 2) for i in range(3))


def _stream(name, kind, flags, data, standard=None, buffer=0):
    return El("CDmePolygonMeshDataStream", ("name", "string", name + ":0"),
              ("standardAttributeName", "string", name if standard is None else standard),
              ("semanticName", "string", name), ("semanticIndex", "int", 0), ("vertexBufferLocation", "int", buffer),
              ("dataStateFlags", "int", flags), ("subdivisionBinding", "element", None), ("data", kind, data))


def _data(size, *streams):
    return El("CDmePolygonMeshDataArray", ("size", "int", size), ("streams", "element_array", list(streams)))


def mesh_data(verts, faces, mats, origin, tex=None):
    to, face, nxt, first = half_edges(faces)
    edges = len(to)
    leaves = {}
    for e in range(edges):
        leaves.setdefault(to[e ^ 1], e)
    names = sorted(set(mats))
    normals = [normal([verts[v] for v in loop]) for loop in faces]
    axes = [texture_axes(n) for n in normals]
    repeat = TEXTURE_SCALE * TEXTURE_SIZE
    sizes = [(tex or {}).get(m) or SIZES.get(m) or (repeat, repeat, TEXTURE_SIZE, TEXTURE_SIZE) for m in mats]
    uv, nrm, tan = [], [], []
    for e in range(edges):
        f = face[e]
        if f < 0:
            uv.append((0, 0)); nrm.append((0, 0, 0)); tan.append((0, 0, 0, 0))
            continue
        u, v = axes[f]
        p = verts[to[e]]
        uv.append((dot(p, u) / sizes[f][0], dot(p, v) / sizes[f][1]))
        nrm.append(normals[f])
        tan.append((*u, 1 if dot(cross(normals[f], u), v) > 0 else -1))
    zeros = [0] * len(faces)
    return names, El(
        "CDmePolygonMesh", ("name", "string", "meshData"),
        ("vertexEdgeIndices", "int_array", [leaves[v] for v in range(len(verts))]),
        ("vertexDataIndices", "int_array", list(range(len(verts)))),
        ("edgeVertexIndices", "int_array", to),
        ("edgeOppositeIndices", "int_array", [e ^ 1 for e in range(edges)]),
        ("edgeNextIndices", "int_array", nxt),
        ("edgeFaceIndices", "int_array", face),
        ("edgeDataIndices", "int_array", [e // 2 for e in range(edges)]),
        ("edgeVertexDataIndices", "int_array", list(range(edges))),
        ("faceEdgeIndices", "int_array", first),
        ("faceDataIndices", "int_array", list(range(len(faces)))),
        ("materials", "string_array", names),
        ("vertexData", "element", _data(len(verts), _stream("position", "vector3_array", 3, [sub(v, origin) for v in verts]))),
        ("faceVertexData", "element", _data(
            edges, _stream("texcoord", "vector2_array", 1, uv), _stream("normal", "vector3_array", 1, nrm),
            _stream("tangent", "vector4_array", 1, tan),
            _stream("VertexPaintTintColor", "vector4_array", 1, [(1, 1, 1, 1)] * edges, "", 1),
            _stream("VertexPaintBlendParams", "vector4_array", 1, [(0, 0, 0, 0)] * edges, "", 1))),
        ("edgeData", "element", _data(edges // 2, _stream("flags", "int_array", 3, [0] * (edges // 2)))),
        ("faceData", "element", _data(
            len(faces), _stream("textureScale", "vector2_array", 0, [(w / x, h / y) for w, h, x, y in sizes]),
            _stream("textureAxisU", "vector4_array", 0, [(*u, 0) for u, _ in axes]),
            _stream("textureAxisV", "vector4_array", 0, [(*v, 0) for _, v in axes]),
            _stream("materialindex", "int_array", 8, [names.index(m) for m in mats]),
            _stream("flags", "int_array", 3, zeros), _stream("lightmapScaleBias", "int_array", 1, zeros))),
        ("subdivisionData", "element", El("CDmePolygonMeshSubdivisionData", ("subdivisionLevels", "int_array", [0] * edges),
                                          ("streams", "element_array", []))))


# ---------------------------------------------------------------- the map
class Writer:
    def __init__(self):
        self.node = 1
        self.assets = set()
        self.notes = []

    def _head(self, children=()):
        self.node += 1
        return [("nodeID", "int", self.node), ("referenceID", "uint64", "0x%x" % (uuid.uuid4().int >> 65)),
                ("children", "element_array", list(children)), ("variableTargetKeys", "string_array", []),
                ("variableNames", "string_array", [])]

    @staticmethod
    def _place(origin=(0, 0, 0), angles=(0, 0, 0), scales=(1, 1, 1)):
        return [("origin", "vector3", origin), ("angles", "qangle", angles), ("scales", "vector3", scales),
                ("transformLocked", "bool", False), ("force_hidden", "bool", False), ("editorOnly", "bool", False)]

    @staticmethod
    def _plugs():
        return [("relayPlugData", "element", El("DmePlugList", ("names", "string_array", []), ("dataTypes", "int_array", []),
                                                ("plugTypes", "int_array", []), ("descriptions", "string_array", []))),
                ("connectionsData", "element_array", [])]

    def mesh(self, mesh):
        verts, faces, mats, split = clean(mesh)
        if not faces:
            self.notes.append(f"{mesh['name']}: no usable faces, left out")
            return None
        if split:
            self.notes.append(f"{mesh['name']}: not a clean surface, written as separate faces")
        origin = middle(verts)
        names, data = mesh_data(verts, faces, mats, origin, mesh.get("tex"))
        self.assets.update(names)
        return El("CMapMesh", *self._head(), ("cubeMapName", "string", ""), ("visexclude", "bool", False),
                  ("disablemerging", "bool", False), ("renderwithdynamic", "bool", False),
                  ("disableHeightDisplacement", "bool", False), ("fademindist", "float", -1), ("fademaxdist", "float", 0),
                  ("bakelighting", "bool", True), ("precomputelightprobes", "bool", True), ("renderToCubemaps", "bool", True),
                  ("emissiveLightingEnabled", "bool", True), ("emissiveLightingBoost", "float", 1),
                  ("disableShadows", "int", 0), ("lightingDummy", "bool", False), ("smoothingAngle", "float", 40),
                  ("tintColor", "color", (255, 255, 255, 255)), ("renderAmt", "int", 255), ("physicsType", "string", "default"),
                  ("physicsGroup", "string", ""), ("physicsInteractsAs", "string", ""), ("physicsInteractsWith", "string", ""),
                  ("physicsInteractsExclude", "string", ""), ("meshData", "element", data),
                  ("physicsSimplificationOverride", "bool", False), ("physicsSimplificationError", "float", 0),
                  *self._place(origin))

    def entity(self, ent):
        children = [m for m in (self.mesh(x) for x in ent.get("meshes") or []) if m]
        if ent.get("meshes") and not children:
            return None
        origin = ent.get("origin") or (0, 0, 0)
        if children:   # a zone sits where its block sits
            origin = dict((n, v) for n, _, v in children[0].attrs)["origin"]
        props = [("classname", "string", ent["class"])]
        props += [(k, "string", str(v)) for k, v in (ent.get("props") or {}).items()]
        for v in (ent.get("props") or {}).values():
            if str(v).endswith((".vmat", ".vmdl")):
                self.assets.add(str(v))
        return El("CMapEntity", *self._head(children), *self._plugs(), ("entity_properties", "element", El("EditGameClassProps", *props)),
                  ("hitNormal", "vector3", (0, 0, 1)), ("isProceduralEntity", "bool", False),
                  *self._place(origin, ent.get("angles") or (0, 0, 0), ent.get("scales") or (1, 1, 1)))

    def write(self, meshes, entities):
        """Returns the whole file as text."""
        children = [m for m in (self.mesh(x) for x in meshes) if m] + [e for e in (self.entity(x) for x in entities) if e]
        world_props = El("EditGameClassProps", *[(k, "string", v) for k, v in (
            ("classname", "worldspawn"), ("targetname", ""), ("skyname", "sky_day01_01"), ("startdark", "0"), ("startcolor", "0 0 0"),
            ("pvstype", "10"), ("newunit", "0"), ("maxpropscreenwidth", "-1"), ("minpropscreenwidth", "0"), ("vrchaperone", "0"),
            ("vrmovement", "0"), ("baked_light_index_min", "0"), ("baked_light_index_max", "256"), ("max_lightmap_resolution", "0"),
            ("lightmap_queries", "1"))])
        none = [("children", "element_array", []), ("variableTargetKeys", "string_array", []), ("variableNames", "string_array", [])]
        world = El("CMapWorld", ("nodeID", "int", 1), ("referenceID", "uint64", "0x0"), ("children", "element_array", children), *none[1:],
                   *self._plugs(), ("entity_properties", "element", world_props), ("nextDecalID", "int", 0),
                   ("fixupEntityNames", "bool", True), ("mapUsageType", "string", "standard"), *self._place())
        root = El(
            "CMapRootElement", ("isprefab", "bool", False), ("editorbuild", "int", 9916), ("editorversion", "int", 400),
            ("itemFile", "string", ""),
            ("defaultcamera", "element", El("CStoredCamera", ("position", "vector3", (0, -1000, 1000)), ("lookat", "vector3", (0, 0, 0)))),
            ("3dcameras", "element", El("CStoredCameras", ("activecamera", "int", -1), ("cameras", "element_array", []))),
            ("world", "element", world),
            ("visbility", "element", El("CVisibilityMgr", ("nodeID", "int", 0), ("referenceID", "uint64", "0x0"), *none,   # Valve's spelling
                                        ("nodes", "element_array", []), ("hiddenFlags", "int_array", []), *self._place())),
            ("mapVariables", "element", El("CMapVariableSet", ("variableNames", "string_array", []), ("variableValues", "string_array", []),
                                           ("variableTypeNames", "string_array", []), ("variableTypeParameters", "string_array", []),
                                           ("m_ChoiceGroups", "element_array", []))),
            ("rootSelectionSet", "element", El("CMapSelectionSet", ("children", "element_array", []), ("selectionSetName", "string", ""),
                                               ("selectionSetData", "element", None))),
            ("m_ReferencedMeshSnapshots", "element_array", []), ("m_bIsCordoning", "bool", False), ("m_bCordonsVisible", "bool", False),
            ("nodeInstanceData", "element_array", []))
        out = [f"<!-- dmx encoding keyvalues2 4 format vmap {FORMAT} -->"]
        _element(El("$prefix_element$", ("map_asset_references", "string_array", sorted(self.assets))), "", out)
        _element(root, "", out)
        return "\n".join(out) + "\n"
