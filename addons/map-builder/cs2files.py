"""Reads the list of models and materials, and what they look like, from the user's own Counter-Strike 2. Only reads.

No Blender in here, so it can be checked on its own. The archive (.vpk) and compiled file (_c) layouts, KV3 and the
vertex coding were learned from the open source projects Valve Resource Format and meshoptimizer (MIT, see
THIRD-PARTY-NOTICES.md). Anything that isn't understood for certain raises Unreadable; the caller then shows a plain box
or a plain colour instead of a guess.
"""
import functools
import json
import os
import struct

import numpy as np


class Unreadable(Exception):
    pass


def readable(f):
    """A file that isn't laid out as expected gives Unreadable, whatever it was that went wrong."""
    @functools.wraps(f)
    def call(*a, **k):
        try:
            return f(*a, **k)
        except (KeyError, IndexError, TypeError, ValueError, AttributeError, struct.error, OverflowError) as e:
            raise Unreadable(f"not laid out as expected, {type(e).__name__}") from None
    return call


# ---------------------------------------------------------------- packed data
def lz4(src, size, out=None):
    """LZ4 block data. out: what came before, when blocks build on each other."""
    out = bytearray() if out is None else out
    start, end, i, n = len(out), len(out) + size, 0, len(src)
    try:
        while i < n and len(out) < end:
            token = src[i]
            i += 1
            length = token >> 4
            if length == 15:
                more = 255
                while more == 255:
                    more = src[i]
                    i += 1
                    length += more
            out += src[i:i + length]
            i += length
            if i >= n or len(out) >= end:
                break
            back = src[i] | src[i + 1] << 8
            i += 2
            length = token & 15
            if length == 15:
                more = 255
                while more == 255:
                    more = src[i]
                    i += 1
                    length += more
            length += 4
            at = len(out) - back
            if not back or at < 0:
                raise Unreadable("bad packed data")
            if back >= length:
                out += out[at:at + length]
            else:
                out += (bytes(out[at:]) * (length // back + 1))[:length]
    except IndexError:
        raise Unreadable("packed data ends too early") from None
    if len(out) != end:
        raise Unreadable("packed data has another size than it says")
    return bytes(out[start:])


def kv3(data):
    """A binary KV3 block (versions 3 to 5) as dicts, lists and plain values."""
    try:
        return _kv3(data)
    except (struct.error, IndexError, ValueError, RecursionError) as e:
        raise Unreadable(f"settings block: {e}") from None


class _Lane:
    """The four number lanes of one buffer: 1, 2, 4 and 8 bytes wide."""

    def __init__(self, buf, at, counts):
        self.buf, self.pos, self.ends = buf, {}, {}
        for width, count in zip((1, 2, 4, 8), counts):
            if count:
                at = -(-at // width) * width
            self.pos[width] = at
            at += width * count
            self.ends[width] = at
        self.end = at

    def used_up(self):
        return self.pos == self.ends

    def take(self, width, form):
        at = self.pos[width]
        self.pos[width] = at + width
        return struct.unpack_from("<" + form, self.buf, at)[0]

    def text(self):
        at = self.pos[1]
        end = self.buf.index(0, at)
        self.pos[1] = end + 1
        return self.buf[at:end].decode("utf-8", "replace")


def _kv3(data):
    version = data[0]
    if data[1:4] != b"3VK" or version not in (3, 4, 5):
        raise Unreadable("unknown settings version")
    packing, _, _, n1, n4, n8, n_types, n_objects, _, plain, packed, blobs, _ = struct.unpack_from("<IHHiiiiHHiiii", data, 20)
    at = 64
    n2 = 0
    if version >= 4:
        n2, _ = struct.unpack_from("<ii", data, at)
        at += 8
    if blobs:
        raise Unreadable("settings with raw data in them")
    if packing not in (0, 1):
        raise Unreadable("unknown packing")

    def part(at, size, small):
        if packing == 0:
            return bytes(data[at:at + size]), at + size
        return lz4(data[at:at + small], size), at + small

    if version == 5:
        u1, c1, u2, c2, m1, m2, m4, m8, _, objects2, _, _ = struct.unpack_from("<12i", data, at)
        at += 48
        first, at = part(at, u1, c1)
        second, at = part(at, u2, c2)
        aux = _Lane(first, 0, (n1, n2, n4, n8))
        strings = [aux.text() for _ in range(aux.take(4, "i"))]
        main = _Lane(second, 4 * objects2, (m1, m2, m4, m8))
        lengths = iter(struct.unpack_from(f"<{objects2}i", second, 0))
        types, t = second, main.end
    else:
        buf, at = part(at, plain, packed)
        main = aux = _Lane(buf, 0, (n1, n2, n4, n8))
        count = main.take(4, "i")
        strings, t = [], main.end
        for _ in range(count):
            end = buf.index(0, t)
            strings.append(buf[t:end].decode("utf-8", "replace"))
            t = end + 1
        lengths, types = None, buf
    state = {"t": t, "lane": main}

    def kind():
        k = types[state["t"]]
        state["t"] += 1
        if k & 0x80:
            k &= 0x7F
            state["t"] += 1   # a flag such as "this text is a file name"
        return k

    def value(k):
        lane = state["lane"]
        if k == 1:
            return None
        if k == 2:
            return bool(lane.take(1, "B"))
        if k in (3, 4, 5):
            return lane.take(8, "qQd"[k - 3])
        if k == 6:
            i = lane.take(4, "i")
            return "" if i < 0 else strings[i]
        if k == 8:
            return [value(kind()) for _ in range(lane.take(4, "i"))]
        if k == 9:
            count = next(lengths) if lengths is not None else lane.take(4, "i")
            out = {}
            for _ in range(count):
                name = strings[lane.take(4, "i")]
                out[name] = value(kind())
            return out
        if k in (10, 24, 25):
            count = lane.take(4, "i") if k == 10 else lane.take(1, "B")
            sub = kind()
            if k == 25:
                state["lane"] = aux
            out = [value(sub) for _ in range(count)]
            state["lane"] = lane
            return out
        if k in (11, 12, 19):
            return lane.take(4, {11: "i", 12: "I", 19: "f"}[k])
        if k in (20, 21):
            return lane.take(2, "h" if k == 20 else "H")
        if k == 23:
            return lane.take(1, "B")
        if k in (13, 14, 15, 16, 17, 18, 26, 27):      # 26 and 27: seen since late 2026; every lane adds up with 0 and 1
            return {13: True, 14: False, 15: 0, 16: 1, 17: 0.0, 18: 1.0, 26: 0, 27: 1}[k]
        raise Unreadable(f"unknown value type {k}")

    out = value(kind())
    if not main.used_up() or not aux.used_up():      # something was misread on the way
        raise Unreadable("the settings don't add up")
    return out


# ---------------------------------------------------------------- compiled files
def blocks(data):
    """The parts of a compiled file: [(kind, start, size)], and where the file proper ends (pictures follow there)."""
    try:
        size, _, _, at, count = struct.unpack_from("<IHHII", data, 0)
        out = []
        for i in range(count):
            p = 8 + at + 12 * i
            start, length = struct.unpack_from("<II", data, p + 4)
            if p + 4 + start + length > len(data):
                raise Unreadable("the file is cut off")
            out.append((bytes(data[p:p + 4]), p + 4 + start, length))
        return out, size
    except struct.error:
        raise Unreadable("not a compiled file") from None


def settings(data, kind=b"DATA"):
    for k, start, length in blocks(data)[0]:
        if k == kind:
            return kv3(data[start:start + length])
    raise Unreadable(f"no {kind.decode()} part")


# ---------------------------------------------------------------- textures
# the compressed kinds a picture can be made of: number -> (bytes per 4 x 4 block, the same kind's number in a .dds file)
KINDS = {1: (8, 71), 2: (16, 77), 20: (16, 98), 27: (8, 80)}       # DXT1, DXT5, BC7, BC4 (one channel)
PLAIN_PIXELS = 4                                                  # red, green, blue, alpha, one byte each


@readable
def texture_head(data):
    parts, end = blocks(data)
    start = next((s for k, s, _ in parts if k == b"DATA"), None)
    if start is None:
        raise Unreadable("no texture part")
    version, flags, r, g, b, a, w, h, depth, form, mips, _, extra, count = struct.unpack_from("<HH4f3HBB3I", data, start)
    if version != 1 or not w or not h or not mips:
        raise Unreadable("unknown texture version")
    sizes = None
    for i in range(min(count, 16)):
        p = start + 32 + extra + 12 * i
        kind, at, _ = struct.unpack_from("<3I", data, p)
        if kind == 4:                 # the size of each picture size, packed with LZ4
            packed, at2, n = struct.unpack_from("<3I", data, p + 4 + at)
            if packed == 1 and n == mips:
                sizes = struct.unpack_from(f"<{n}i", data, p + 4 + at + 4 + at2)
    return {"w": w, "h": h, "depth": depth, "flags": flags, "format": form, "mips": mips, "mean": (r, g, b, a), "sizes": sizes, "start": end}


@readable
def picture(data, want=512):
    """A texture as rows of pixels from the top (height, width, 4), 0..255: the smallest stored size that is at least
    want wide or high. Raises Unreadable when its kind isn't known."""
    t = texture_head(data)
    form, count = t["format"], t["mips"]
    if form not in KINDS and form != PLAIN_PIXELS or t["depth"] != 1:
        raise Unreadable(f"texture kind {form}")

    def bytes_of(i):
        w, h = max(1, t["w"] >> i), max(1, t["h"] >> i)
        if form == PLAIN_PIXELS:
            return w * h * 4
        return ((w + 3) // 4) * ((h + 3) // 4) * KINDS[form][0]

    level = 0
    while level + 1 < count and max(t["w"], t["h"]) >> (level + 1) >= want:
        level += 1
    stored = t["sizes"] or [bytes_of(i) for i in range(count)]
    at = t["start"] + sum(stored[level + 1:])        # the smallest comes first in the file
    raw, full = data[at:at + stored[level]], bytes_of(level)
    if len(raw) != stored[level] or stored[level] > full:
        raise Unreadable("texture sizes don't add up")
    if len(raw) < full:
        raw = lz4(raw, full)
    w, h = max(1, t["w"] >> level), max(1, t["h"] >> level)
    if form == PLAIN_PIXELS:
        return np.frombuffer(raw, np.uint8).reshape(h, w, 4).copy()
    return _unblock(raw, w, h, KINDS[form][1])


def _unblock(raw, w, h, kind):
    """Block-compressed pixels, through the .dds reader in the OpenImageIO that comes with Blender."""
    import tempfile

    import OpenImageIO as oiio
    head = struct.pack("<4s7I44x", b"DDS ", 124, 0x81007, h, w, len(raw), 0, 1)
    head += struct.pack("<2I4s5I", 32, 4, b"DX10", 0, 0, 0, 0, 0) + struct.pack("<5I", 0x1000, 0, 0, 0, 0)
    head += struct.pack("<5I", kind, 3, 0, 1, 0)
    fd, path = tempfile.mkstemp(suffix=".dds", prefix="reach-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(head + raw)
        image = oiio.ImageInput.open(path)
        if image is None:
            raise Unreadable("Blender's picture reader: " + oiio.geterror())
        try:
            pixels = image.read_image("uint8")
            channels = image.spec().nchannels
        finally:
            image.close()
    finally:
        os.remove(path)
    if pixels is None:
        raise Unreadable("Blender's picture reader could not read it")
    pixels = np.asarray(pixels, np.uint8).reshape(h, w, channels)
    out = np.full((h, w, 4), 255, np.uint8)
    if channels == 1:
        out[..., :3] = pixels
    else:
        out[..., :channels] = pixels
    return out


# ---------------------------------------------------------------- the meshes of a model
def vertex_data(data, count, width):
    """meshoptimizer's vertex coding, versions 0 and 1, as an array (count, width) of bytes."""
    version = data[0] & 15
    if data[0] & 0xF0 != 0xA0 or version > 1 or width % 4 or not 0 < width <= 256:
        raise Unreadable("unknown vertex coding")
    channels = width // 4 if version else 0
    tail = len(data) - width - channels
    last = np.frombuffer(data, np.uint8, width, tail).copy()
    modes = data[tail + width:]
    at, step = 1, min(8192 // width & ~15, 256)
    out = np.empty((count, width), np.uint8)
    try:
        for first in range(0, count, step):
            n = min(step, count - first)
            full = (n + 15) & ~15
            control = data[at:at + channels]
            at += channels
            lanes = np.zeros((width, full), np.uint8)
            for k in range(width):
                how = control[k // 4] >> (k % 4 * 2) & 3 if version else 0
                if how == 3:
                    lanes[k, :n] = np.frombuffer(data, np.uint8, n, at)
                    at += n
                elif how != 2:
                    at = _byte_lane(data, at, full, (1, 2, 4, 8) if how else (0, 1, 2, 4) if version else (0, 2, 4, 8), lanes[k])
            lanes = lanes[:, :n]
            for k in range(0, width, 4):
                mode = modes[k // 4] if version else 0
                if mode & 3 == 0:
                    v = lanes[k:k + 4]
                    d = (v >> 1) ^ (0 - (v & 1)).astype(np.uint8)
                    out[first:first + n, k:k + 4] = (np.cumsum(d, 1, np.uint8) + last[k:k + 4, None]).T
                elif mode & 3 == 1:
                    v = lanes[k:k + 4].T.copy().view("<u2").astype(np.uint32)
                    d = (v >> 1) ^ np.where(v & 1, 0xFFFF, 0).astype(np.uint32)
                    start = last[k:k + 4].copy().view("<u2")
                    out[first:first + n, k:k + 4] = (np.cumsum(d, 0, np.uint32) + start).astype("<u2").view(np.uint8).reshape(n, 4)
                elif mode & 3 == 2:
                    v = lanes[k:k + 4].T.copy().view("<u4")[:, 0]
                    turn = (32 - (mode >> 4)) & 31
                    if turn:
                        v = v << np.uint32(turn) | v >> np.uint32(32 - turn)
                    start = last[k:k + 4].copy().view("<u4")[0]
                    out[first:first + n, k:k + 4] = (np.bitwise_xor.accumulate(v) ^ start).astype("<u4").view(np.uint8).reshape(n, 4)
                else:
                    raise Unreadable("unknown vertex coding")
            last = out[first + n - 1].copy()
    except (IndexError, ValueError):
        raise Unreadable("vertex data ends too early") from None
    if at > tail:
        raise Unreadable("vertex data doesn't add up")
    return out


_SPLIT = {1: np.array([[b >> i & 1 for i in range(8)] for b in range(256)], np.uint8),
          2: np.array([[b >> i & 3 for i in (6, 4, 2, 0)] for b in range(256)], np.uint8),
          4: np.array([[b >> 4, b & 15] for b in range(256)], np.uint8)}


def _byte_lane(data, at, full, widths, out):
    heads, groups = at, full // 16
    at += (groups + 3) // 4
    for g in range(groups):
        bits = widths[data[heads + g // 4] >> (g % 4 * 2) & 3]
        if bits == 0:
            continue
        if bits == 8:
            out[16 * g:16 * g + 16] = np.frombuffer(data, np.uint8, 16, at)
            at += 16
            continue
        v = _SPLIT[bits][np.frombuffer(data, np.uint8, 2 * bits, at)].reshape(16)
        at += 2 * bits
        big = np.flatnonzero(v == (1 << bits) - 1)
        if len(big):
            v[big] = np.frombuffer(data, np.uint8, len(big), at)
            at += len(big)
        out[16 * g:16 * g + 16] = v
    return at


def index_data(data, count):
    """meshoptimizer's triangle coding as an array (count / 3, 3)."""
    if data[0] & 0xF0 != 0xE0 or data[0] & 15 > 1 or count % 3:
        raise Unreadable("unknown triangle coding")
    most = 13 if data[0] & 15 else 15
    at, table = 1 + count // 3, data[len(data) - 16:]
    edges, points, e, p, fresh, last = [(0, 0)] * 16, [0] * 16, 0, 0, 0, 0
    out = []

    def number():
        nonlocal at, last
        v = shift = 0
        while True:
            b = data[at]
            at += 1
            v |= (b & 127) << shift
            shift += 7
            if b < 128:
                break
        last = (last + ((v >> 1) ^ -(v & 1))) & 0xFFFFFFFF
        return last

    try:
        for code in data[1:1 + count // 3]:
            if code < 0xF0:
                a, b = edges[(e - 1 - (code >> 4)) & 15]
                k = code & 15
                if k == 0:
                    c = fresh
                    fresh += 1
                elif k < most:
                    c = points[(p - 1 - k) & 15]
                elif k == 15:
                    c = number()
                else:
                    c = last = last + (k - (k ^ 3))
                if k == 0 or k >= most:
                    points[p] = c
                    p = (p + 1) & 15
                edges[e] = (c, b)
                edges[(e + 1) & 15] = (a, c)
                e = (e + 2) & 15
            else:
                if code < 0xFE:
                    aux, first = table[code & 15], 0
                else:
                    aux, first = data[at], 0 if code == 0xFE else 15
                    at += 1
                    if aux == 0:
                        fresh = 0
                second, third = aux >> 4, aux & 15
                free = code >= 0xFE            # only here does 15 mean "a number follows"
                a = b = c = 0
                if first == 0:
                    a = fresh
                    fresh += 1
                if second == 0:
                    b = fresh
                    fresh += 1
                else:
                    b = points[(p - second) & 15]
                if third == 0:
                    c = fresh
                    fresh += 1
                else:
                    c = points[(p - third) & 15]
                if free:
                    if first == 15:
                        a = number()
                    if second == 15:
                        b = number()
                    if third == 15:
                        c = number()
                for v, new in ((a, True), (b, second == 0 or free and second == 15), (c, third == 0 or free and third == 15)):
                    if new:
                        points[p] = v
                        p = (p + 1) & 15
                edges[e], edges[(e + 1) & 15], edges[(e + 2) & 15] = (b, a), (c, b), (a, c)
                e = (e + 3) & 15
            out.append((a, b, c))
    except IndexError:
        raise Unreadable("triangle data ends too early") from None
    return np.array(out, np.int64).reshape(-1, 3)


def _unpack(raw, zstd):
    if not zstd:
        return raw
    try:
        import zstandard                # comes with Blender
        return zstandard.ZstdDecompressor().decompress(raw, max_output_size=1 << 28)
    except Exception as e:              # noqa: BLE001 - any failure means the same here
        raise Unreadable(f"packed mesh: {e}") from None


def _buffers(data, parts, entry):
    """A mesh's buffers, not decoded yet: [(count, width, fields, bytes)], [(count, width, bytes)]."""
    def part(i):
        return data[parts[i][1]:parts[i][1] + parts[i][2]]

    if "m_vertexBuffers" in entry:
        out = []
        for name in ("m_vertexBuffers", "m_indexBuffers"):
            for b in entry[name]:
                if not b["m_bMeshoptCompressed"] or b["m_bMeshoptIndexSequence"]:
                    raise Unreadable("unknown mesh packing")
                fields = [(f["m_pSemanticName"].upper(), f["m_nSemanticIndex"], f["m_Format"], f["m_nOffset"]) for f in b["m_inputLayoutFields"]]
                out.append((b["m_nElementCount"], b["m_nElementSizeInBytes"], fields, _unpack(part(b["m_nBlockIndex"]), b["m_bCompressedZSTD"])))
        split = len(entry["m_vertexBuffers"])
        return out[:split], out[split:]
    if entry.get("vbib_block", -1) < 0:
        raise Unreadable("the model has no mesh of its own")
    box = part(entry["vbib_block"])
    sides = []
    for at in (0, 8):
        start, count = struct.unpack_from("<II", box, at)
        if count > 64:
            raise Unreadable("unknown mesh layout")
        side = []
        for i in range(count):
            p = at + start + 24 * i
            items, width, fields_at, n_fields, data_at, size = struct.unpack_from("<IIIIIi", box, p)
            if size <= 0 or width & ~0x3FF or n_fields > 32:
                raise Unreadable("unknown mesh packing")
            fields = []
            for k in range(n_fields):
                q = p + 8 + fields_at + 56 * k
                name = box[q:q + 32].split(b"\0")[0].decode("ascii", "replace").upper()
                fields.append((name, *struct.unpack_from("<3I", box, q + 32)))
            side.append((items, width, fields, box[p + 16 + data_at:p + 16 + data_at + size]))
        sides.append(side)
    return sides


def _field(vertices, fields, name):
    """One 2- or 3-number field of the vertices as floats, or None."""
    f = next((f for f in fields if f[0] == name and f[1] == 0), None)
    if f is None:
        return None
    kinds = {6: ("<f4", 3, 1), 16: ("<f4", 2, 1), 34: ("<f2", 2, 1), 35: ("<u2", 2, 65535), 37: ("<i2", 2, 32767)}
    if f[2] not in kinds:
        return None
    form, n, top = kinds[f[2]]
    wide = np.dtype(form).itemsize * n
    return vertices[:, f[3]:f[3] + wide].copy().view(form).astype(np.float64) / top


def model_meshes(data, settings_):
    """What the model's default look is made of: [(level, mesh settings, entry)] for the levels of detail."""
    parts, _ = blocks(data)
    entries = settings(data, b"CTRL").get("embedded_meshes") or []
    levels, groups, shown = (settings_.get(k) for k in ("m_refLODGroupMasks", "m_refMeshGroupMasks", "m_nDefaultMeshGroupMask"))
    out = []
    for e in entries:
        i = e.get("m_nMeshIndex", e.get("mesh_index", 0))
        if groups and shown and i < len(groups) and not groups[i] & shown:
            continue
        block = e.get("m_nDataBlock", e.get("data_block"))
        if block is None or not 0 <= block < len(parts):
            raise Unreadable("unknown mesh list")
        out.append((levels[i] if levels and i < len(levels) else 1, kv3(data[parts[block][1]:parts[block][1] + parts[block][2]]), e))
    return parts, out


@readable
def bounds(data):
    """The size of a model at full detail: ((x, y, z) lowest, (x, y, z) highest) in Hammer units."""
    _, meshes = model_meshes(data, settings(data))
    first = min((m[0] & -m[0] for m in meshes if m[0]), default=0)
    boxes = [(s["m_vMinBounds"], s["m_vMaxBounds"]) for level, mesh, _ in meshes if level & first
             for s in mesh["m_sceneObjects"] if s["m_drawCalls"]]
    if not boxes:
        raise Unreadable("no visible mesh")
    low = tuple(min(b[0][i] for b in boxes) for i in range(3))
    high = tuple(max(b[1][i] for b in boxes) for i in range(3))
    if not all(np.isfinite((*low, *high))) or any(a > b for a, b in zip(low, high)):
        raise Unreadable("no size")
    return low, high


@readable
def mesh(data, most=12000):
    """The visible mesh in the finest level of detail with at most this many triangles (or the coarsest one that has
    few enough to be read quickly): {"verts", "tris", "uv" (0,0 = top left), "parts": [(material, first, count)]}."""
    parts, meshes = model_meshes(data, settings(data))
    use = {}
    for level, m, e in meshes:
        for bit in range(16):
            if level >> bit & 1:
                use.setdefault(bit, []).append((m, e))
    size = {bit: sum(d["m_nIndexCount"] // 3 for m, _ in ms for s in m["m_sceneObjects"] for d in s["m_drawCalls"]) for bit, ms in use.items()}
    good = [b for b in sorted(size) if size[b]]
    if not good:
        raise Unreadable("no visible mesh")
    level = next((b for b in good if size[b] <= most), min(good, key=lambda b: size[b]))
    if size[level] > 5 * most:
        raise Unreadable("the mesh is too large to show")
    verts, tris, uvs, draws, base = [], [], [], [], 0
    try:
        for m, e in use[level]:
            vb, ib = _buffers(data, parts, e)
            ready = {}

            def points(i):
                if ("v", i) not in ready:
                    count, width, fields, raw = vb[i]
                    if count > 200000:
                        raise Unreadable("the mesh is too large to show")
                    v = np.frombuffer(raw, np.uint8, count * width).reshape(count, width) if len(raw) == count * width else vertex_data(raw, count, width)
                    ready["v", i] = v, fields
                return ready["v", i]

            def corners(i):
                if ("i", i) not in ready:
                    count, width, _, raw = ib[i]
                    plain = len(raw) == count * width and width in (2, 4)
                    ready["i", i] = (np.frombuffer(raw, f"<u{width}", count).astype(np.int64) if plain else index_data(raw, count).reshape(-1))
                return ready["i", i]

            for s in m["m_sceneObjects"]:
                for d in s["m_drawCalls"]:
                    if d["m_nPrimitiveType"] not in ("RENDER_PRIM_TRIANGLES", 5) or not d["m_nIndexCount"]:
                        continue
                    if d["m_vertexBuffers"][0]["m_nBindOffsetBytes"] or d["m_indexBuffer"]["m_nBindOffsetBytes"]:
                        raise Unreadable("unknown mesh layout")
                    v, fields = points(d["m_vertexBuffers"][0]["m_hBuffer"])
                    ix = corners(d["m_indexBuffer"]["m_hBuffer"])[d["m_nStartIndex"]:d["m_nStartIndex"] + d["m_nIndexCount"]] + d["m_nBaseVertex"]
                    if len(ix) != d["m_nIndexCount"] or ix.min() < 0 or ix.max() >= len(v):
                        raise Unreadable("the triangles don't fit the vertices")
                    used, ix = np.unique(ix, return_inverse=True)
                    pos, uv = _field(v[used], fields, "POSITION"), _field(v[used], fields, "TEXCOORD")
                    if pos is None or pos.shape[1] != 3:
                        raise Unreadable("unknown kind of positions")
                    low, high = np.array(s["m_vMinBounds"]), np.array(s["m_vMaxBounds"])
                    slack = .02 + .001 * float(np.abs(high - low).max())
                    if not np.isfinite(pos).all() or (pos < low - slack).any() or (pos > high + slack).any():
                        raise Unreadable("the mesh doesn't fit its own size")     # decoded wrongly: better a box
                    draws.append((d.get("m_material") or "", sum(map(len, tris)), len(ix) // 3))
                    verts.append(pos)
                    uvs.append(uv if uv is not None else np.zeros((len(pos), 2)))
                    tris.append(ix.reshape(-1, 3) + base)
                    base += len(pos)
    except (KeyError, IndexError, TypeError, ValueError, struct.error) as e:
        raise Unreadable(f"mesh: {e!r}") from None
    if not verts:
        raise Unreadable("no visible mesh")
    return {"verts": np.concatenate(verts), "tris": np.concatenate(tris), "uv": np.concatenate(uvs), "parts": draws}


# ---------------------------------------------------------------- the game's archives
KEEP = (".vmdl_c", ".vmat_c", ".vtex_c")
SKIP = ("stickers/", "panorama/", "weapons/", "sounds/")


def archive_list(path):
    """What a ..._dir.vpk holds: {name: [file number, offset, length, where its first bytes are in the list, how many]}."""
    with open(path, "rb") as f:
        b = f.read()
    try:
        magic, version, tree = struct.unpack_from("<3I", b, 0)
        if magic != 0x55AA1234 or version not in (1, 2):
            raise Unreadable("not a game archive")
        at = 28 if version == 2 else 12
        data, out, entry = at + tree, {}, struct.Struct("<IHHIIH")

        def text():
            nonlocal at
            end = b.index(0, at)
            s = b[at:end].decode("utf-8", "replace")
            at = end + 1
            return s

        while (kind := text()):
            while (folder := text()):
                keep = "." + kind in KEEP and not folder.startswith(SKIP)
                while (name := text()):
                    _, few, number, offset, length, _ = entry.unpack_from(b, at)
                    at += 18
                    if keep:
                        if number == 0x7FFF:      # in the list file itself, after the list
                            offset += data
                        out[f"{folder}/{name}.{kind}"] = [number, offset, length, at, few]
                    at += few
        return out
    except (struct.error, ValueError):
        raise Unreadable("the game's archive list could not be read; let Steam check the game's files") from None


class Game:
    """The models and materials of one installed Counter-Strike 2."""

    def __init__(self, folder, cache):
        self.folder, self.cache = folder, cache
        self.paks = [os.path.join(folder, "game", part, "pak01_dir.vpk") for part in ("csgo", "core")]
        if not os.path.isfile(self.paks[0]):
            raise Unreadable("Counter-Strike 2's files were not found where Steam says they are")
        self.stamp = self._stamp()
        self.files = self._load()
        self._index = None

    def _stamp(self):
        out = [1]                         # raise it when what is kept changes
        for p in self.paks:
            s = os.stat(p) if os.path.isfile(p) else None
            out.append([s.st_size, int(s.st_mtime)] if s else None)
        return out

    def changed(self):
        return self._stamp() != self.stamp

    def _load(self):
        """{name: [which archive, file number, offset, length, ...]}, kept in the cache folder until the game is updated."""
        path = os.path.join(self.cache, "list.json")
        try:
            with open(path, encoding="utf-8") as f:
                kept = json.load(f)
            if kept["stamp"] == self.stamp:
                return kept["files"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        files = {}
        for i, p in reversed(list(enumerate(self.paks))):        # what csgo has wins over core
            if os.path.isfile(p):
                files.update({name: [i, *where] for name, where in archive_list(p).items()})
        try:
            os.makedirs(self.cache, exist_ok=True)
            for name in os.listdir(self.cache):                  # pictures of the game before the update
                if name.endswith(".png"):
                    os.remove(os.path.join(self.cache, name))
            with open(path + ".new", "w", encoding="utf-8") as f:
                json.dump({"stamp": self.stamp, "files": files}, f)
            os.replace(path + ".new", path)
        except OSError:
            pass                                                 # it works without, only a little slower
        return files

    def addon_files(self):
        """Compiled models and materials in the user's own addons: {name: path}."""
        root, out = os.path.join(self.folder, "game", "csgo_addons"), {}
        try:
            addons = sorted(os.listdir(root))
        except OSError:
            return out
        for addon in addons:
            if addon in ("workshop_items", "addon_template"):
                continue
            for part in ("materials", "models"):
                for where, _, names in os.walk(os.path.join(root, addon, part)):
                    for n in names:
                        if n.endswith(KEEP):
                            full = os.path.join(where, n)
                            out.setdefault(os.path.relpath(full, os.path.join(root, addon)).replace(os.sep, "/"), full)
                    if len(out) > 20000:
                        return out
        return out

    def has(self, path):
        """path as it is written in a map: ends in .vmat or .vmdl."""
        return path + "_c" in self.files or path + "_c" in self.addon_files()

    def read(self, path):
        e = self.files.get(path + "_c")
        try:
            if e is None:
                full = self.addon_files().get(path + "_c")
                if full is None:
                    raise Unreadable("the game has no " + path)
                with open(full, "rb") as f:
                    return f.read()
            pak, number, offset, length, first, few = e
            data = b""
            if few:
                with open(self.paks[pak], "rb") as f:
                    f.seek(first)
                    data = f.read(few)
            if length:
                with open(self.paks[pak] if number == 0x7FFF else self.paks[pak].replace("_dir.vpk", f"_{number:03d}.vpk"), "rb") as f:
                    f.seek(offset)
                    data += f.read(length)
        except OSError as e:
            raise Unreadable(f"{path}: {e.strerror}") from None
        if len(data) < 16 or e is not None and len(data) != length + few:
            raise Unreadable(path + " is cut off")
        return data

    @readable
    def surface(self, path):
        """What a material looks like: {"shader", "texture", "pixels", "size" (units one repeat covers), "color", "data"}."""
        s = settings(self.read(path))
        numbers = {x["m_name"]: x["m_nValue"] for x in s.get("m_intAttributes") or []}
        pictures = {x["m_name"]: x["m_pValue"] for x in s.get("m_textureParams") or []}
        out = {"shader": s.get("m_shaderName") or "", "texture": None, "pixels": None, "size": None, "color": None, "data": None}
        name = next((n for n in ("g_tColor", "g_tColor1", "g_tColorA", "g_tLayer1Color") if pictures.get(n)), None)
        if name:
            data = self.read(pictures[name])
            head = texture_head(data)
            w, h = head["w"], head["h"]
            world = numbers.get("WorldMappingWidth"), numbers.get("WorldMappingHeight")
            if not all(isinstance(v, int) and v > 0 for v in world):
                # nothing given: Hammer's own quarter unit per pixel, but not the huge repeats that gives for fine textures
                most = max(1, max(w, h) / 1024)
                world = w / 4 / most, h / 4 / most
            out.update(texture=pictures[name], pixels=(w, h), size=world, color=head["mean"][:3], data=data)
        return out

    # ---- search
    def search(self, words, kind):
        """The best matches for everyday words, best first: ([path], did every word match)."""
        if self._index is None:
            self._index = [], []
            for name in self.files:
                self._note(name)
        # what came from the free libraries is found with map_assets: here it would look like the game's
        own = [e for e in (_entry(n) for n in self.addon_files() if "/reach_assets/" not in n) if e and e[0] == kind]
        rows = self._index[kind == "texture"] + [e[1] for e in own]
        asked = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in _words(words.lower()) if w not in EMPTY]
        if not asked:
            return [], True
        sets = [(w, [o for o in SAME.get(w, ()) if o != w]) for w in asked]
        scored, partly = [], []
        for path, names, joined, folders in rows:
            total, missed = 0.0, 0
            for i, (word, others) in enumerate(sets):
                weight = 1.5 if i == len(sets) - 1 else 1        # "wooden crate": the crate counts most
                best = _fit(word, names, joined, folders)
                for o in others:
                    if best < 9:
                        best = max(best, .9 * _fit(o, names, joined, folders))
                missed += not best
                total += weight * best
            if missed == len(sets):
                continue
            for n in names:
                if n in LESS and n not in asked:
                    total -= LESS[n]
            total -= .15 * len(names) + .01 * len(path)
            if path.startswith(("materials/models/", "models/")) and kind == "texture":
                total -= 8                                       # made for one model, seldom right on a wall
            (partly if missed else scored).append((-total, path))
        every = bool(scored)
        out, families, rest = [], {}, []
        for _, path in sorted(scored or partly):
            family = "".join(c for c in path.rsplit("/", 1)[1].split(".")[0] if not c.isdigit())[:-1]
            families[family] = families.get(family, 0) + 1
            (out if families[family] <= 2 else rest).append(path)
            if len(out) >= 60:
                break
        return out + rest[:60], every

    def _note(self, name):
        e = _entry(name)
        if e:
            self._index[e[0] == "texture"].append(e[1])


def _entry(name):
    kind = {"vmdl_c": "prop", "vmat_c": "texture"}.get(name.rsplit(".", 1)[-1])
    if not kind or name.startswith(HIDDEN):
        return None
    folder, _, last = name.rpartition("/")
    joined = last.split(".")[0].lower()
    return kind, (name[:-2], _words(joined), joined, _words(folder.lower()))


def _words(text):
    """The words in a name or a question: letters only, numbers are left out."""
    out, word = [], ""
    for c in text + " ":
        if c.isalpha():
            word += c
        elif word:
            out.append(word)
            word = ""
    return out


def _fit(word, names, joined, folders):
    if word in names or word + "s" in names:
        return 10
    if len(word) > 3 and word in joined:
        return 7
    if word in folders or word + "s" in folders:
        return 4
    return 2 if len(word) > 3 and any(word in f for f in folders) else 0


# what people say -> what files are called
SAME = {
    "wooden": ("wood", "plywood"), "wood": ("wooden", "plank", "planks"), "timber": ("wood",), "metallic": ("metal",), "iron": ("metal", "steel"), "steel": ("metal",),
    "box": ("crate", "cardboard"), "crate": ("crates", "box"), "barrel": ("drum",), "drum": ("barrel",), "keg": ("barrel",), "bin": ("trash", "garbage", "trashcan"),
    "trash": ("garbage", "rubbish", "dumpster"), "rubbish": ("trash", "garbage"), "garbage": ("trash", "dumpster"), "dumpster": ("trash", "skip"),
    "sofa": ("couch",), "couch": ("sofa",), "chair": ("seat", "stool"), "desk": ("table",), "shelf": ("shelves", "shelving", "rack"), "cupboard": ("cabinet",),
    "closet": ("cabinet", "wardrobe"), "lamp": ("light", "lantern"), "light": ("lamp",), "car": ("vehicle", "sedan", "hatchback"), "truck": ("van", "lorry"), "lorry": ("truck",),
    "container": ("cargo", "shipping"), "fence": ("fencing", "chainlink", "railing"), "stair": ("stairs", "step"), "staircase": ("stairs", "stair"), "pallet": ("palette",),
    "tree": ("foliage", "palm", "pine"), "bush": ("shrub", "hedge", "foliage"), "plant": ("foliage", "potted", "flower"), "flower": ("flowers", "planter"), "grass": ("turf",),
    "stone": ("rock", "cobble"), "rock": ("stone", "boulder"), "pavement": ("sidewalk", "pavers", "paver"), "sidewalk": ("pavement", "pavers"), "road": ("asphalt", "street"),
    "street": ("road", "asphalt"), "asphalt": ("tarmac", "road"), "tile": ("tiles", "tiled"), "tiles": ("tile",), "floor": ("ground", "flooring"), "ground": ("floor", "dirt"),
    "dirt": ("ground", "mud", "soil"), "earth": ("dirt", "ground"), "cement": ("concrete",), "concrete": ("cement",), "stucco": ("plaster",), "plaster": ("stucco",),
    "wall": ("walls",), "brick": ("bricks", "brickwall"), "marble": ("travertine",), "carpet": ("rug",), "rug": ("carpet",), "roof": ("rooftop", "shingle"), "window": ("windows",),
    "door": ("doors", "doorway"), "pipe": ("pipes", "plumbing"), "sign": ("signage",), "television": ("tv",), "tv": ("television", "monitor"), "computer": ("pc", "monitor"),
    "fridge": ("refrigerator",), "sack": ("sandbag", "bag"), "sandbag": ("sandbags",), "bench": ("benches",), "statue": ("sculpture",), "cart": ("trolley",), "rusty": ("rust", "rusted"),
    "dirty": ("grime", "worn"), "old": ("worn", "aged"), "paint": ("painted",), "generator": ("power",), "barrier": ("jersey", "barricade"), "vent": ("hvac", "duct"), "bucket": ("pail",)}
EMPTY = {"a", "an", "the", "of", "with", "for", "some", "and", "or", "in", "on", "to", "model", "prop", "texture", "material", "nice", "good"}
# a piece of something, a spare version, or meant for something else: only when asked for
LESS = {"gib": 12, "gibs": 12, "lod": 12, "lp": 6, "proxy": 12, "shadow": 8, "collision": 12, "physics": 8, "phys": 8, "clip": 8, "break": 8, "breakable": 3, "particles": 12, "fragment": 10,
        "piece": 5, "damaged": 3, "dmg": 4, "broken": 4, "destroyed": 4, "debris": 3, "decal": 8, "decals": 8, "overlay": 8, "skybox": 10, "vista": 6, "card": 5, "blend": 2.5, "snow": 3,
        "test": 4, "reference": 10, "ref": 8, "glass": 1, "door": 1.5, "lid": 3, "handle": 4, "wheel": 2, "support": 2, "holder": 3, "trim": 3, "bands": 4, "interior": 4, "sign": 2, "post": 2, "attachment": 4, "details": 3, "background": 5, "static": 1, "template": 5, "tintmask": 8, "wet": 1,
        "icon": 6, "label": 4, "number": 4, "numbers": 4, "drop": 3, "case": 1, "community": 4, "dynamic": 2, "gun": 3, "menu": 6, "viewmodel": 10}
HIDDEN = ("models/inventory_items/", "materials/models/inventory_items/", "models/weapons/", "materials/models/weapons/", "models/editor/", "materials/editor/", "materials/tools/",
          "materials/skybox/", "materials/particle/", "materials/effects/", "materials/vgui/", "materials/console", "materials/decals/", "materials/models/stickers", "models/photobooth/",
          "models/mapveto/", "models/tools/", "agents/", "characters/", "models/player/", "materials/panorama/", "materials/vfxtest/", "materials/physics/", "materials/debug/",
          "materials/overlays/", "models/particle/", "materials/models/particle/", "dev/", "models/props/crates/csgo_drop", "materials/models/props/crates/csgo_drop", "models/ui/",
          "ui/", "materials/default/", "particles/", "materials/cable", "materials/sprites/", "materials/test", "models/vr/", "materials/rendertarget")
# the kinds of material that can lie on a block
SURFACES = ("csgo_environment.vfx", "csgo_environment_blend.vfx", "csgo_lightmappedgeneric.vfx", "csgo_complex.vfx", "csgo_simple.vfx", "csgo_simple_2way_blend.vfx", "generic.vfx")
