"""Looks at the map in Blender the way a player would walk it: times to the bomb sites, where the teams meet, places
nobody can reach, gaps and ceilings that are too small, ledges, drops, holes and long lines of sight.

check() is plain numpy and knows nothing of Blender, so it can be tried with small made-up maps. Only setup() and what
is near it use Blender, through the namespace of reach_blender. The shapes are read once on Blender's main thread; the
rest runs in a thread of its own that never touches Blender, while the app asks now and then whether it is done.

How it works: the ground is cut into columns, 16 units apart. For every column the solid parts inside a player's
footprint (32 x 32) are put together; between them is room to stand. Neighbouring columns are then linked by walking,
jumping or dropping, and times are the shortest ways over those links.
"""
import math
import threading
import time
import traceback

import numpy as np

# Sizes of the player and what a player can do: the same numbers as MOVE in pieces.py.
# Source: Valve Developer wiki, "Counter-Strike: Global Offensive/Mapper's Reference", read from search results quoting it
# (the site turns programs away). It is about CS:GO and not official, so NONE of these is confirmed for CS2.
WIDE = 32           # width and depth
TALL = 72           # height standing
CROUCHED = 54       # height crouched
EYES = 64           # eye height standing (64.09)
JUMP = 54           # highest block reached with a plain jump
CROUCH_JUMP = 63    # jump, then crouch (crouch, then jump: 65)
BOOST = 129         # plain jump from a team mate's head (crouch, then jump: 138)
WALK_NORMAL = 0.7   # sv_standable_normal: steeper than about 45.6 degrees is too steep
STEP = 18           # highest step walked up; the usual sv_stepsize, not found on that page (the older Source page says 16)
HURT_A, HURT_B = 9.525, 139.25      # the same page: damage when running off a ledge = 9.525 * sqrt(height) - 139.25
# Speeds in units per second, from weapon tables on public CS2 sites; not from Valve.
KNIFE = 250.0
RIFLE = {"T": 215.0, "CT": 225.0}   # AK-47; M4A4 and M4A1-S
CROUCH_SLOW = 0.34  # from a public forum (85 of 250 crouched); NOT CONFIRMED with rifles
# Choices of this check, not values of the game.
CELL = 16
LONG_SIGHT = 2500   # lines of sight from here on are called long
DETOUR = 400        # a gap matters when the way around it is this much longer
AREA = 64           # cells (128 x 128 units): smaller places off the ground are just crates and the like
ENOUGH_SPAWNS = 5
MAX_ROWS = 14_000_000
TIME_LIMIT = 150    # seconds

BIG = 1e6
OPEN = 1e9
WALK, HOP, HIGH, DROP, BOOSTED = range(5)
TEAMS = {"info_player_terrorist": "T", "info_player_counterterrorist": "CT"}


class Stopped(Exception):
    pass


class TooBig(Exception):
    pass


def hurt(height):
    return max(0, int(HURT_A * math.sqrt(max(height, 0)) - HURT_B))


# ---------------------------------------------------------------- the shapes
def spread(count):
    """For counts [2, 3]: which = [0, 0, 1, 1, 1], place = [0, 1, 0, 1, 2]."""
    count = np.asarray(count, np.int64)
    which = np.repeat(np.arange(len(count)), count)
    return which, np.arange(len(which)) - np.repeat(np.cumsum(count) - count, count)


class Shapes:
    """The solid things: straight boxes apart (quick), everything else as triangles."""

    def __init__(self, solids, tick):
        self.names, low, high, boxes, box_of, tris, tri_of, unseen = [], [], [], [], [], [], [], []
        for s in solids:
            v = np.asarray(s["verts"], float).reshape(-1, 3)
            corners = [(f[0], f[i], f[i + 1]) for f in s["faces"] for i in range(1, len(f) - 1)]
            if not len(v) or not corners or not np.isfinite(v).all():
                continue
            tick()
            n = len(self.names)
            self.names.append(s["name"])
            lo, hi = v.min(0), v.max(0)
            low.append(lo)
            high.append(hi)
            unseen.append(bool(s.get("unseen")))
            tris.append(v[np.array(corners)])
            tri_of.append(np.full(len(corners), n))
            if len(v) == 8 and len(corners) == 12 and (hi - lo > .01).all():
                at_low = np.abs(v - lo) < .01
                if (at_low | (np.abs(v - hi) < .01)).all() and len({tuple(r) for r in at_low.tolist()}) == 8:
                    boxes.append((*lo, *hi))
                    box_of.append(n)
        self.low, self.high = np.array(low).reshape(-1, 3), np.array(high).reshape(-1, 3)
        self.unseen = np.array(unseen, bool)
        self.boxes, self.box_of = np.array(boxes, float).reshape(-1, 6), np.array(box_of, np.int64)
        self.tris = np.concatenate(tris) if tris else np.zeros((0, 3, 3))
        self.tri_of = np.concatenate(tri_of) if tris else np.zeros(0, np.int64)
        normal = np.cross(self.tris[:, 1] - self.tris[:, 0], self.tris[:, 2] - self.tris[:, 0])
        size = np.linalg.norm(normal, axis=1)
        keep = size > 1e-6
        self.tris, self.tri_of = self.tris[keep], self.tri_of[keep]
        self.up = normal[keep, 2] / size[keep]
        self.loose = ~np.isin(self.tri_of, self.box_of)     # triangles of things that are not straight boxes


class Grid:
    def __init__(self, shapes):
        low, high = shapes.low.min(0), shapes.high.max(0)
        self.x0, self.y0 = int(math.floor(low[0] / CELL)) - 3, int(math.floor(low[1] / CELL)) - 3
        self.nx, self.ny = int(math.ceil(high[0] / CELL)) + 4 - self.x0, int(math.ceil(high[1] / CELL)) + 4 - self.y0
        if self.nx * self.ny > 6_000_000 or high[2] - low[2] > BIG / 4:
            raise TooBig(f"The map is {high[0] - low[0]:.0f} x {high[1] - low[1]:.0f} x {high[2] - low[2]:.0f} units, too big for this check. "
                         "If one block lies far away by mistake, move or remove it.")
        self.low, self.high = low, high

    def col(self, ix, iy):
        return iy * self.nx + ix

    def xy(self, col):
        return (col % self.nx + self.x0) * float(CELL), (col // self.nx + self.y0) * float(CELL)

    def at(self, x, y):
        return int(round(x / CELL)) - self.x0, int(round(y / CELL)) - self.y0


def cells_under(grid, low, high, half):
    """Every (thing, column) pair where the footprint around the column's middle overlaps the thing's outline."""
    ix0 = np.floor((low[:, 0] - half) / CELL).astype(np.int64) + 1 - grid.x0
    iy0 = np.floor((low[:, 1] - half) / CELL).astype(np.int64) + 1 - grid.y0
    cx = np.maximum(np.ceil((high[:, 0] + half) / CELL).astype(np.int64) - grid.x0 - ix0, 0)
    cy = np.maximum(np.ceil((high[:, 1] + half) / CELL).astype(np.int64) - grid.y0 - iy0, 0)
    which, place = spread(cx * cy)
    wide = np.maximum(cx[which], 1)
    return which, ix0[which] + place % wide, iy0[which] + place // wide


def rows_of(shapes, grid, half, tick, sight=False):
    """(column, low, high, how level its top is, thing): the solid parts in each column's footprint. For sight, what
    stops only players is left out."""
    out = []
    keep = ~shapes.unseen[shapes.box_of] if sight else np.ones(len(shapes.boxes), bool)
    b, owner = shapes.boxes[keep], shapes.box_of[keep]
    if ((b[:, 3] - b[:, 0] + 48) * (b[:, 4] - b[:, 1] + 48)).sum() / CELL ** 2 > MAX_ROWS:
        raise TooBig("The map has too much surface for this check. If some blocks are far bigger than the map, make them smaller.")
    which, ix, iy = cells_under(grid, b[:, :2], b[:, 3:5], half)
    out.append((grid.col(ix, iy), b[which, 2], b[which, 5], np.ones(len(which)), owner[which]))
    keep = (shapes.loose & ~shapes.unseen[shapes.tri_of]) if sight else shapes.loose
    tris, up, owner = shapes.tris[keep], shapes.up[keep], shapes.tri_of[keep]
    if len(tris):
        low, high = tris[:, :, :2].min(1), tris[:, :, :2].max(1)
        size = np.cumsum((high[:, 0] - low[:, 0] + 2 * half + CELL) * (high[:, 1] - low[:, 1] + 2 * half + CELL) / CELL ** 2)
        if size[-1] > MAX_ROWS:
            raise TooBig("The map has too many detailed shapes for this check.")
        at, crossed = 0, []
        while at < len(tris):      # in portions, for the memory
            end = max(at + 1, int(np.searchsorted(size, (size[at - 1] if at else 0) + 200_000)))
            tick()
            part = slice(at, end)
            which, ix, iy = cells_under(grid, low[part], high[part], half)
            col = grid.col(ix, iy)
            lo, hi, inside, z = clip(tris[part][which], *grid.xy(col), half)
            good = lo <= hi
            level, thing = up[part][which], owner[part][which]
            out.append((col[good], lo[good], hi[good], np.abs(level[good]), thing[good]))
            crossed.append((col[inside], z[inside], np.sign(level[inside]), thing[inside]))
            at = end
        out.append(insides(*(np.concatenate([r[i] for r in crossed]) for i in range(4))))
    return tuple(np.concatenate([r[i] for r in out]) for i in range(5))


def clip(tri, x, y, half):
    """The lowest and highest point of each triangle inside the square around (x, y), and whether a line straight up
    through (nearly) its middle goes through the triangle, and where."""
    p = tri - np.stack([x, y, np.zeros_like(x)], 1)[:, None, :]
    lo, hi = np.full(len(p), np.inf), np.full(len(p), -np.inf)
    for i in range(3):                                           # each edge, cut off at the square
        a, d = p[:, i], p[:, (i + 1) % 3] - p[:, i]
        t0, t1 = np.zeros(len(p)), np.ones(len(p))
        for k in (0, 1):
            flat = np.abs(d[:, k]) < 1e-9
            safe = np.where(flat, 1, d[:, k])
            u, v = (-half - a[:, k]) / safe, (half - a[:, k]) / safe
            t0 = np.where(flat, np.where(np.abs(a[:, k]) < half, t0, 2), np.maximum(t0, np.minimum(u, v)))
            t1 = np.where(flat, t1, np.minimum(t1, np.maximum(u, v)))
        ok = t0 <= t1
        for t in (t0, t1):
            z = a[:, 2] + d[:, 2] * t
            lo, hi = np.where(ok, np.minimum(lo, z), lo), np.where(ok, np.maximum(hi, z), hi)
    e, f = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]
    area = e[:, 0] * f[:, 1] - e[:, 1] * f[:, 0]
    flat = np.abs(area) < 1e-6
    safe = np.where(flat, 1, area)

    def under(cx, cy):                                           # is (cx, cy) in the outline, and the height there
        qx, qy = cx - p[:, 0, 0], cy - p[:, 0, 1]
        s, t = (qx * f[:, 1] - qy * f[:, 0]) / safe, (e[:, 0] * qy - e[:, 1] * qx) / safe
        return ~flat & (s >= 0) & (t >= 0) & (s + t <= 1), p[:, 0, 2] + s * e[:, 2] + t * f[:, 2]

    for cx, cy in ((-half, -half), (half, -half), (half, half), (-half, half)):
        ok, z = under(cx, cy)
        lo, hi = np.where(ok, np.minimum(lo, z), lo), np.where(ok, np.maximum(hi, z), hi)
    inside, z = under(.0137, .0071)                              # a little off the middle: edges often run exactly through it
    return lo, hi, inside, z


def insides(col, z, up, owner):
    """The stretches inside closed things, from where a line up through the column goes in and comes out."""
    if len(col) < 2:
        return tuple(np.zeros(0, t) for t in (np.int64, float, float, float, np.int64))
    order = np.lexsort((z, owner, col))
    col, z, up, owner = col[order], z[order], up[order], owner[order]
    depth = np.cumsum(-up)
    first = np.r_[True, (col[1:] != col[:-1]) | (owner[1:] != owner[:-1])]
    start = np.flatnonzero(first)
    group = np.cumsum(first) - 1
    depth = depth - (depth[start] + up[start])[group]            # starts at 0 for every thing in every column
    last = np.r_[start[1:] - 1, len(col) - 1]
    closed = np.abs(depth[last]) < .5                            # a sheet that isn't closed has no inside
    solid = np.flatnonzero(closed[group[:-1]] & (group[:-1] == group[1:]) & (np.abs(depth[:-1]) > .5))
    return col[solid], z[solid], z[solid + 1], np.zeros(len(solid)), owner[solid]


# ---------------------------------------------------------------- where one can stand, and how it hangs together
class Floors:
    """Every place to stand with at least `room` above it, sorted by column."""

    def __init__(self, grid, rows, room):
        col, lo, hi, level, owner = rows
        order = np.lexsort((lo, col))
        col, lo, hi, level, owner = (a[order] for a in (col, lo, hi, level, owner))
        key = col * BIG
        reach = np.maximum.accumulate(hi + key)
        first = np.r_[True, lo[1:] + key[1:] > reach[:-1] + .5]
        group = np.cumsum(first) - 1
        start = np.flatnonzero(first)
        last = np.r_[start[1:] - 1, len(col) - 1]
        gcol, glow, top = col[start], lo[start], reach[last] - key[last]
        near = np.flatnonzero(hi >= top[group] - .3)             # what one stands on: the most level of the highest parts
        near = near[np.lexsort((level[near], group[near]))]
        best = near[np.r_[group[near][1:] != group[near][:-1], True]]
        above = np.full(len(gcol), OPEN)
        same = gcol[1:] == gcol[:-1]
        above[:-1][same] = glow[1:][same]
        keep = (above - top >= room - .01) & (level[best] >= WALK_NORMAL - .001)
        self.grid = grid
        self.col, self.z, self.above = gcol[keep], top[keep], above[keep]
        self.n = len(self.col)
        self.start = np.searchsorted(self.col, np.arange(grid.nx * grid.ny + 1))
        self.lowest = np.full(grid.nx * grid.ny, OPEN)           # the lowest solid part per column; OPEN = nothing at all
        one = np.r_[True, ~same]
        self.lowest[gcol[one]] = glow[one]
        self.part_col, self.part_top, self.part_level = col, hi, level
        self.x, self.y = grid.xy(self.col)

    def find(self, col, z, off):
        """The place in each column nearest to height z, no further than off; -1 = none."""
        out = np.full(len(col), -1)
        which, place = spread(self.start[col + 1] - self.start[col])
        node = self.start[col][which] + place
        far = np.abs(self.z[node] - z[which])
        order = np.argsort(-far, kind="stable")
        order = order[far[order] <= off + .01]
        out[which[order]] = node[order]                          # the nearest is written last
        return out

    def link(self, room):
        """Pairs (lower, higher, kind) of neighbouring places; also next[place, direction] for plain walking."""
        self.next = np.full((self.n, 8), -1, np.int64)           # +x, +y, -x, -y, then the diagonals between them
        lows, highs, kinds = [], [], []
        for d, step in ((0, 1), (1, self.grid.nx)):
            there = self.col + step                              # the outer columns of the grid are always empty
            which, place = spread(self.start[there + 1] - self.start[there])
            other = self.start[there][which] + place
            low = np.where(self.z[which] <= self.z[other], which, other)
            high = which + other - low
            ok = np.minimum(self.above[low], self.above[high]) - self.z[high] >= room - .01
            which, other, low, high = which[ok], other[ok], low[ok], high[ok]
            rise = self.z[high] - self.z[low]
            walk = rise <= STEP + .01
            maybe = np.flatnonzero(~walk & (rise <= 2 * STEP))   # steep stairs: two steps inside one column
            if len(maybe):
                c = self.col[high[maybe]]
                a, b = np.searchsorted(self.part_col, c), np.searchsorted(self.part_col, c, "right")
                w, p = spread(b - a)
                part = a[w] + p
                top, bottom = self.part_top[part], self.z[low[maybe]][w]
                between = (top > bottom + 1) & (top - bottom <= STEP + .01) & (self.z[high[maybe]][w] - top <= STEP + .01) & (self.part_level[part] >= WALK_NORMAL)
                walk[maybe[w[between]]] = True
            lows.append(low)
            highs.append(high)
            kinds.append(np.select([walk, rise <= JUMP + .01, rise <= CROUCH_JUMP + .01, rise <= BOOST + .01], [WALK, HOP, HIGH, BOOSTED], DROP))
            self.next[which[walk], d] = other[walk]
            self.next[other[walk], d + 2] = which[walk]
        for d, a, b in ((4, 0, 1), (5, 2, 1), (6, 2, 3), (7, 0, 3)):
            self.next[:, d] = self.both(a, b)
        return np.concatenate(lows), np.concatenate(highs), np.concatenate(kinds)

    def both(self, a, b):
        """Where a step in direction a and then one in b lead, if the other order leads there too (no corner in the way)."""
        def go(first, second):
            at = self.next[:, first]
            return np.where(at >= 0, self.next[np.maximum(at, 0), second], -1) if self.n else at
        one, two = go(a, b), go(b, a)
        return np.where(one == two, one, -1)


class Ways:
    """All links with a direction, as (from, to, cost, kind). A cost is in units run upright."""

    def __init__(self, floors, pairs):
        f = self.f = floors
        low, high, kind = self.low, self.high, self.kind = pairs
        slow = np.where(f.above - f.z < TALL - .01, 1 / CROUCH_SLOW, 1.0)
        tight = np.minimum(f.above[low], f.above[high]) - f.z[high] < TALL - .01
        cost = CELL * np.where(tight, 1 / CROUCH_SLOW, np.maximum(slow[low], slow[high]))
        up = np.isin(kind, (WALK, HOP, HIGH))
        parts = [(low[up], high[up], cost[up], kind[up]), (high, low, cost, np.where(kind == WALK, WALK, DROP))]
        aside = [(f.next[:, d], math.sqrt(2)) for d in range(4, 8)]
        aside += [(f.both(a, b), math.sqrt(5)) for a, b in ((0, 4), (1, 4), (1, 5), (2, 5), (2, 6), (3, 6), (3, 7), (0, 7))]   # two on, one aside
        for to, long in aside:
            a = np.flatnonzero(to >= 0)
            b = to[a]
            parts.append((a, b, CELL * long * np.maximum(slow[a], slow[b]), np.full(len(a), WALK)))
        self._set(*(np.concatenate([p[i] for p in parts]) for i in range(4)))

    def _set(self, a, b, cost, kind):
        order = np.argsort(a, kind="stable")
        self.a, self.b, self.cost, self.k = a[order], b[order], cost[order], kind[order]
        self.start = np.searchsorted(self.a, np.arange(self.f.n + 1))

    def add(self, a, b, cost):
        """Ways on foot, in both directions."""
        a, b, cost = np.r_[a, b], np.r_[b, a], np.maximum(np.r_[cost, cost], CELL)
        self._set(np.r_[self.a, a], np.r_[self.b, b], np.r_[self.cost, cost], np.r_[self.k, np.full(len(a), WALK)])

    def shortest(self, sources, tick):
        """Distance from the nearest source to every place, and the place before it. No link is shorter than CELL, so
        everything within one CELL of distance is final at once."""
        far, before = np.full(self.f.n, np.inf), np.full(self.f.n, -1)
        sources = np.unique(np.asarray(sources, np.int64))
        far[sources] = 0
        waiting = {0: [sources]}
        while waiting:
            tick()
            now = min(waiting)
            at = np.unique(np.concatenate(waiting.pop(now)))
            at = at[(far[at] / CELL).astype(np.int64) == now]
            which, place = spread(self.start[at + 1] - self.start[at])
            link = self.start[at][which] + place
            to, new = self.b[link], far[at][which] + self.cost[link]
            better = new < far[to] - 1e-6
            to, new, came = to[better], new[better], at[which[better]]
            order = np.argsort(-new, kind="stable")              # the shortest is written last
            to, new, came = to[order], new[order], came[order]
            far[to], before[to] = new, came
            bucket = (far[to] / CELL).astype(np.int64)
            for k in np.unique(bucket):
                waiting.setdefault(int(k), []).append(to[bucket == k])
        return far, before

    def reach(self, sources, tick, walk_only=False, back=False):
        """Which places can be reached from the sources (or, back, from which places a source can be reached)."""
        keep = np.isin(self.k, (WALK, DROP)) if walk_only else np.ones(len(self.a), bool)
        a, b = (self.b[keep], self.a[keep]) if back else (self.a[keep], self.b[keep])
        order = np.argsort(a, kind="stable")
        a, b = a[order], b[order]
        start = np.searchsorted(a, np.arange(self.f.n + 1))
        seen = np.zeros(self.f.n, bool)
        at = np.unique(np.asarray(sources, np.int64))
        seen[at] = True
        while len(at):
            tick()
            which, place = spread(start[at + 1] - start[at])
            to = b[start[at][which] + place]
            at = np.unique(to[~seen[to]])
            seen[at] = True
        return seen


def connected(n, a, b):
    """A number for each group of places linked by the pairs (a, b)."""
    label = np.arange(n)
    while len(a):
        low = np.minimum(label[a], label[b])
        new = label.copy()
        np.minimum.at(new, label[a], low)
        np.minimum.at(new, label[b], low)
        while True:
            shorter = new[new]
            if (shorter == new).all():
                break
            new = shorter
        label = new
        apart = label[a] != label[b]
        a, b = a[apart], b[apart]
    return label


# ---------------------------------------------------------------- lines of sight
def first_hit(tris, start, way, tick=lambda: None):
    """How far along each line (0..1) the first triangle is; inf = nothing in the way. Exact, but only for few lines."""
    out = np.full(len(start), np.inf)
    if not len(tris) or not len(start):
        return out
    a, e, f = tris[:, 0], tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    size = max(1, 200_000 // len(tris))
    for i in range(0, len(start), size):
        tick()
        o, d = start[i:i + size, None, :], way[i:i + size, None, :]
        p = np.cross(d, f[None])
        det = (e[None] * p).sum(2)
        along = np.abs(det) < 1e-9
        safe = np.where(along, 1, det)
        s = o - a[None]
        u = (s * p).sum(2) / safe
        q = np.cross(s, e[None])
        v = (d * q).sum(2) / safe
        far = (f[None] * q).sum(2) / safe
        hit = ~along & (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6) & (far > 1e-6) & (far <= 1)
        out[i:i + size] = np.where(hit, far, np.inf).min(1)
    return out


class Fog:
    """The map as small solid blocks, for testing very many lines of sight quickly. The blocks are a little too big
    rather than too small, so lines are missed at tight corners and never invented."""

    def __init__(self, grid, rows):
        self.grid = grid
        self.by = 1
        while (grid.nx // self.by + 1) * (grid.ny // self.by + 1) > 300_000:
            self.by += 1
        self.nx = grid.nx // self.by + 1
        n = self.nx * (grid.ny // self.by + 1)
        self.low, self.tall = grid.low[2] - 8, max(8.0, (grid.high[2] - grid.low[2] + 16) / 160)
        self.layers = int((grid.high[2] - self.low) / self.tall) + 3
        col, lo, hi = rows[0], rows[1], rows[2]
        col = (col // grid.nx // self.by) * self.nx + col % grid.nx // self.by
        a = np.clip(np.floor((lo - self.low) / self.tall + .01), 0, self.layers - 2).astype(np.int64)
        b = np.clip(np.ceil((hi - self.low) / self.tall - .01), 0, self.layers - 1).astype(np.int64)
        b = np.maximum(b, a + 1)
        size = n * self.layers
        change = np.bincount(col * self.layers + a, minlength=size) - np.bincount(col * self.layers + b, minlength=size)
        self.solid = np.cumsum(change.reshape(n, self.layers), axis=1) > 0

    def free(self, a, b, tick):
        """Which of the lines from a to b nothing stands in."""
        way = b - a
        steps = np.maximum(np.ceil(np.abs(way[:, :2]).max(1) / 8).astype(np.int64), 1)
        left = np.arange(len(a))
        for at in range(0, int(steps.max(initial=0)), 32):
            tick()
            t = np.minimum(np.arange(at, at + 32)[None, :] / steps[left][:, None], 1)
            x = np.rint((a[left, 0, None] + way[left, 0, None] * t) / CELL).astype(np.int64) - self.grid.x0
            y = np.rint((a[left, 1, None] + way[left, 1, None] * t) / CELL).astype(np.int64) - self.grid.y0
            z = np.clip((a[left, 2, None] + way[left, 2, None] * t - self.low) / self.tall, 0, self.layers - 1).astype(np.int64)
            left = left[~self.solid[(y // self.by) * self.nx + x // self.by, z].any(1)]
            if not len(left):
                break
        out = np.zeros(len(a), bool)
        out[left] = True
        return out


# ---------------------------------------------------------------- the check
def title(kind):
    return {"bomb_a": "bomb site A", "bomb_b": "bomb site B", "buy_t": "the T buy zone", "buy_ct": "the CT buy zone"}.get(kind, kind)


def few(found, most=2):
    """The first ones, and a word on how many more there are for the last of them."""
    more = f" (and {len(found) - most} more like it)" if len(found) > most else ""
    some = found[:most]
    return [(x, more if i == len(some) - 1 else "") for i, x in enumerate(some)]


class Check:
    def __init__(self, solids, zones, spawns, tick):
        self.tick = tick
        self.faults, self.marks = [], []                         # (how bad, text), 0 = worst
        self.zones = [(z["kind"], np.asarray(z["verts"], float).min(0), np.asarray(z["verts"], float).max(0)) for z in zones if len(z["verts"])]
        self.spawns = spawns
        self.s = Shapes(solids, tick)
        if not self.s.names:
            raise ValueError("The map has no blocks yet, so there is nothing to check.")
        self.grid = Grid(self.s)
        self.rows = rows_of(self.s, self.grid, WIDE / 2 - .1, tick)
        tick()
        self.f = Floors(self.grid, self.rows, CROUCHED)
        if not self.f.n:
            raise ValueError("There is no floor in the map a player could stand on.")
        tick()
        self.w = Ways(self.f, self.f.link(CROUCHED))
        tick()

    # ---- words
    def where(self, p):
        """"(x, y, z) by <nearest thing>": what stands beside the place, not the floor under it or the ceiling. Things
        that only stop players and can't be seen are never named."""
        p = np.asarray(p, float)
        low, high = self.s.low, self.s.high
        off = np.maximum(np.maximum(low - p, p - high), 0)
        far = np.hypot(off[:, 0], off[:, 1]) + off[:, 2] + 3000 * ((high[:, 2] <= p[2] + 4) | (low[:, 2] >= p[2] + TALL)) + 1e7 * self.s.unseen
        i = int(far.argmin())
        inside = [k for k, a, b in self.zones if (a[:2] <= p[:2]).all() and (p[:2] <= b[:2]).all() and a[2] - 8 <= p[2] <= b[2]]
        name = f" in {title(inside[0])}" if inside else "" if far[i] >= 1e7 else f" by {self.s.names[i]}" if far[i] < 3000 else f" on {self.s.names[i]}"
        return f"({p[0]:.0f}, {p[1]:.0f}, {p[2]:.0f}){name}"

    def point(self, node):
        return np.array((self.f.x[node], self.f.y[node], self.f.z[node]))

    def here(self, node):
        return self.where(self.point(node))

    def fault(self, bad, text, at=None, label=""):
        self.faults.append((bad, text))
        if at is not None:
            self.spot(label, at)

    def spot(self, label, at):
        self.marks.append(("spot", label, [tuple(map(float, at)), tuple(map(float, np.asarray(at) + (0, 0, 112)))]))

    def groups(self, mask):
        """Lists of places in the mask that hang together, biggest first."""
        a, b = self.near_pairs
        ok = mask[a] & mask[b]
        at = np.flatnonzero(mask)
        label = connected(self.f.n, a[ok], b[ok])[at]
        order = np.argsort(label, kind="stable")
        cut = np.flatnonzero(np.diff(label[order])) + 1
        return sorted((g for g in np.split(at[order], cut) if len(g)), key=len, reverse=True)

    def middle(self, group):
        p = np.stack([self.f.x[group], self.f.y[group]], 1)
        return int(group[((p - p.mean(0)) ** 2).sum(1).argmin()])

    # ---- the parts of the check
    def run(self):
        f, w = self.f, self.w
        walk = w.kind == WALK
        diagonal = [np.flatnonzero(f.next[:, d] >= 0) for d in (4, 5)]
        self.near_pairs = (np.concatenate([w.low[walk], *diagonal]), np.concatenate([w.high[walk], f.next[diagonal[0], 4], f.next[diagonal[1], 5]]))
        self.home = {"T": [], "CT": []}                          # each player start: (its position, the place it stands on or -1)
        for s in self.spawns:
            self.home[s["team"]].append((np.asarray(s["at"], float), self.stand(s["at"])))
        self.starts = {t: np.array([n for _, n in self.home[t] if n >= 0], np.int64) for t in self.home}
        both = np.r_[self.starts["T"], self.starts["CT"]]
        self.sites = []                                          # (name, the places in it, its middle)
        for kind, low, high in self.zones:
            if kind.startswith("bomb"):
                inside = np.flatnonzero((f.x >= low[0]) & (f.x <= high[0]) & (f.y >= low[1]) & (f.y <= high[1]) & (f.z < high[2]) & (f.z + CROUCHED > low[2]))
                self.sites.append((title(kind), inside, (low + high) / 2))
        self.sites.sort(key=lambda s: s[0])
        self.tight(both)
        self.far, self.before = {}, {}
        for t in self.starts:
            self.far[t], self.before[t] = w.shortest(self.starts[t], self.tick)
        self.reached = np.isfinite(self.far["T"]) | np.isfinite(self.far["CT"])
        self.spawn_faults()
        times = self.times()
        if len(both):
            self.easy = w.reach(both, self.tick, walk_only=True)
            self.ledges(both)
            self.falls()
        return self.text(times, self.sight())

    def stand(self, at):
        ix, iy = self.grid.at(at[0], at[1])
        best, node = 1e9, -1
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                if not (0 <= ix + dx < self.grid.nx and 0 <= iy + dy < self.grid.ny):
                    continue
                c = self.grid.col(ix + dx, iy + dy)
                for n in range(self.f.start[c], self.f.start[c + 1]):
                    off = abs(self.f.z[n] - (at[2] - 8))         # markers stand 8 above the floor
                    far = math.hypot(self.f.x[n] - at[0], self.f.y[n] - at[1])
                    if off <= 48 and far < 28 and far + off < best:
                        best, node = far + off, n
        return int(node)

    def tight(self, sources):
        """Gaps and openings that are too small, or only just big enough. The ones a player does fit through, but that lie
        between two columns, are added as ways."""
        f, w, tick = self.f, self.w, self.tick
        far = w.shortest(sources, tick)[0] if len(sources) else np.full(f.n, np.inf)
        firm = np.isin(w.kind, (WALK, HOP, HIGH))
        group = connected(f.n, w.low[firm], w.high[firm])
        size = np.bincount(group, minlength=f.n)
        wanted = np.zeros(f.n, bool)
        for g in [s[1] for s in self.sites] + [sources]:
            wanted[group[g]] = True

        def matters(a, b):
            apart = group[a] != group[b]
            big = np.minimum(size[group[a]], size[group[b]]) >= 16
            with np.errstate(invalid="ignore"):
                around = np.isfinite(far[a]) & np.isfinite(far[b]) & (np.abs(far[a] - far[b]) > DETOUR)
            return np.where(apart, big | (wanted[group[a]] & wanted[group[b]]), around)

        def through(g, mine, most):
            """Straight ways from one good place to the next over places that are not good: (from, to, least room above)."""
            out, good = [], mine >= 0
            for d in (0, 1, 4, 5):
                at = np.flatnonzero(good & (g.next[:, d] >= 0))
                start = at[~good[g.next[at, d]]]
                now = g.next[start, d]
                room = np.full(len(start), OPEN)
                for _ in range(most):
                    if not len(now):
                        break
                    room = np.minimum(room, g.above[now] - g.z[now])
                    on = g.next[now, d]
                    done = (on >= 0) & good[np.maximum(on, 0)]
                    a, b, r = mine[start[done]], mine[on[done]], room[done]
                    ok = matters(a, b)
                    out += [(int(x), int(y), float(z), d) for x, y, z in zip(a[ok], b[ok], r[ok])]
                    go = (on >= 0) & ~done
                    start, now, room = start[go], on[go], room[go]
            return out

        def one_each(found):
            """One of each place, straight and short ones first."""
            keep = []
            for a, b, r, d in sorted(found, key=lambda x: (x[3] > 1, abs(f.x[x[0]] - f.x[x[1]]) + abs(f.y[x[0]] - f.y[x[1]]))):
                m = (self.point(a) + self.point(b)) / 2
                if all(np.abs(m - k[0]).max() > 96 for k in keep):
                    keep.append((m, a, b, r, d))
                if len(keep) == 24:
                    break
            return keep

        # too low: the same columns, but with the places that have less room above them
        self.low_gaps = []
        low = Floors(self.grid, self.rows, STEP + 2)
        if low.n > f.n:
            low.link(STEP + 2)
            self.low_gaps = one_each(through(low, f.find(low.col, low.z, 1), 40))
        tick()
        # too narrow: the same map for somebody only 4 wide
        thin = Floors(self.grid, rows_of(self.s, self.grid, 2, tick), CROUCHED)
        thin.link(CROUCHED)
        tick()
        self.gaps, add = [], []
        for m, a, b, _, d in one_each(through(thin, f.find(thin.col, thin.z, STEP), 8)):
            p, q = self.point(a), self.point(b)
            near = self.s.tris[((self.s.tris.max(1) > np.minimum(p, q) - 80) & (self.s.tris.min(1) < np.maximum(p, q) + 80)).all(1)]
            spots = p + (q - p) * np.linspace(0, 1, max(2, int(np.abs(q - p).max() / 4) + 1))[:, None]
            way = (q - p)[:2] / max(np.hypot(*(q - p)[:2]), 1e-9)
            side = np.tile(np.array((-way[1], way[0], 0)) * 128, (len(spots), 1))
            wide = OPEN
            for up in (STEP + 4, CROUCHED - 4):
                eye = spots + (0, 0, up)
                wide = min(wide, float((first_hit(near, eye, side, tick) + first_hit(near, eye, -side, tick)).min() * 128))
            if wide > 64:
                continue
            fits = wide >= (WIDE if d < 2 else WIDE * 1.42) - .2      # a player's box doesn't turn, so it is wider at an angle
            self.gaps.append((m, a, b, wide, fits))
            if fits:
                add.append((a, b, float(np.hypot(*(q - p)[:2]))))
        if add:
            a, b, cost = (np.array(x) for x in zip(*add))
            w.add(a, b, cost)
            self.near_pairs = (np.r_[self.near_pairs[0], a], np.r_[self.near_pairs[1], b])

    def spawn_faults(self):
        for team in ("T", "CT"):
            have = self.home[team]
            if not have:
                self.fault(1, f"No {team} spawns, so nothing can be said about that team's ways.")
            elif len(have) < ENOUGH_SPAWNS:
                self.fault(1, f"Only {len(have)} {team} spawn(s): each team needs at least {ENOUGH_SPAWNS}.")
            lost = [p for p, n in have if n < 0]
            if lost:
                self.fault(0, f"{len(lost)} {team} spawn(s) have no place to stand, the first at {self.where(lost[0] - (0, 0, 8))}.", lost[0], "spawn")
        goals = np.zeros(self.f.n, bool)
        for _, inside, _ in self.sites:
            goals[inside] = True
        for team, other in (("T", "CT"), ("CT", "T")):
            aim = goals.copy()
            aim[self.starts[other]] = True
            if not aim.any() or not len(self.starts[team]):
                continue
            out = self.w.reach(np.flatnonzero(aim), self.tick, back=True)
            lost = [n for n in self.starts[team] if not out[n]]
            if lost and len(lost) < len(self.starts[team]):      # when all are, times() says what can't be reached
                self.fault(0, f"{len(lost)} of the {len(self.starts[team])} {team} spawns are shut in, with no way to a bomb site or the enemy, the first at {self.here(lost[0])}.",
                           self.point(lost[0]), "shut in")
        t, ct = ([p + (0, 0, EYES - 8) for p, n in self.home[k]] for k in ("T", "CT"))
        if t and ct:
            a, b = np.repeat(np.array(t), len(ct), 0)[:1000], np.tile(np.array(ct), (len(t), 1))[:1000]
            free = np.flatnonzero(~np.isfinite(first_hit(self.seen_tris(), a, b - a, self.tick)))
            if len(free):
                i = free[np.linalg.norm(b[free] - a[free], axis=1).argmin()]
                self.fault(1, f"The spawns see each other: T at {self.where(a[i] - (0, 0, EYES))} and CT at {self.where(b[i] - (0, 0, EYES))}, "
                              f"{np.linalg.norm(b[i] - a[i]):.0f} units apart. Put something between them.")
                self.marks.append(("sight", "spawns in view", [tuple(map(float, a[i])), tuple(map(float, b[i]))]))

    def seen_tris(self):
        return self.s.tris[~self.s.unseen[self.s.tri_of]]

    def times(self):
        """Lines with the times; also notes what can't be reached, and low places on the shortest ways."""
        out, shown = [], set()
        for name, inside, mid in self.sites:
            if not len(inside):
                self.fault(0, f"Nobody can stand in {name}, around ({mid[0]:.0f}, {mid[1]:.0f}, {mid[2]:.0f}): no floor in it, or it is blocked.", mid, name)
                continue
            took = {}
            for team in ("T", "CT"):
                if not len(self.starts[team]):
                    continue
                best = int(inside[self.far[team][inside].argmin()])
                if np.isfinite(self.far[team][best]):
                    took[team] = self.far[team][best]
                    self.route(team, name, best, shown)
                else:
                    at = np.flatnonzero(np.isfinite(self.far[team]))
                    off = np.abs(np.stack([self.f.x[at], self.f.y[at], self.f.z[at]], 1) - self.point(self.middle(inside))).sum(1)
                    close = int(at[off.argmin()])
                    self.fault(0, f"{team} can't reach {name}. The nearest place {team} gets to is {self.here(close)}.", self.point(close), f"{team} stops here")
            parts = [f"{team} {d / KNIFE:.1f} s with knife, {d / RIFLE[team]:.1f} s with rifle" for team, d in took.items()]
            if len(took) == 2:
                ahead = (took["CT"] - took["T"]) / KNIFE
                parts.append("both at the same time" if abs(ahead) < .15 else f"{'T' if ahead > 0 else 'CT'} first by {abs(ahead):.1f} s")
            if parts:
                out.append(f"To {name}: {'; '.join(parts)}.")
        if len(self.starts["T"]) and len(self.starts["CT"]):
            def say(d, team):
                return f"{team} {d / KNIFE:.1f} s with knife, {d / RIFLE[team]:.1f} s with rifle" if np.isfinite(d) else f"{team} has no way"
            ends = self.starts["CT"]
            best = int(ends[self.far["T"][ends].argmin()])
            go, back = self.far["T"][best], self.far["CT"][self.starts["T"]].min()
            if not np.isfinite(go) and not np.isfinite(back):
                self.fault(0, "The teams can't get to each other: no way between the two spawns.")
            else:
                if np.isfinite(go):
                    self.route("T", "CT spawn", best, shown)
                out.append(f"From spawn to spawn: {say(go, 'T')}; {say(back, 'CT')}.")
            out += self.meet()
        return out

    def route(self, team, name, node, shown):
        """Marks the shortest way and notes low places on it."""
        way = [node]
        while self.before[team][way[-1]] >= 0:
            way.append(int(self.before[team][way[-1]]))
        way = np.array(way[::-1])
        p = np.stack([self.f.x[way], self.f.y[way], self.f.z[way] + 8], 1)
        bend = np.abs(np.diff(p, n=2, axis=0)).max(1) > .5 if len(p) > 2 else np.zeros(0, bool)
        keep = np.r_[True, bend, True][:len(p)]
        self.marks.append((team, f"{team} to {name} {self.far[team][node] / KNIFE:.1f} s", [tuple(map(float, x)) for x in p[keep]]))
        low = way[self.f.above[way] - self.f.z[way] < TALL - .01]
        if len(low):
            at = int(low[len(low) // 2])
            place = tuple((self.point(at)[:2] // 128).tolist())
            if place not in shown:
                shown.add(place)
                self.fault(3, f"The shortest way from {team} to {name} goes through a place only {self.f.above[at] - self.f.z[at]:.0f} high at {self.here(at)}: "
                              f"players must crouch there (standing needs {TALL}).", self.point(at), "crouch")

    def meet(self):
        t, ct = self.far["T"], self.far["CT"]
        a, b = self.w.a, self.w.b
        ok = np.isfinite(t[a]) & np.isfinite(ct[a]) & np.isfinite(t[b]) & np.isfinite(ct[b])
        a, b = a[ok], b[ok]
        turn = (t[a] - ct[a]) * (t[b] - ct[b]) <= 0              # between these two places the other team begins to be first
        mask = np.zeros(self.f.n, bool)
        mask[a[turn]] = mask[b[turn]] = True
        if not mask.any():
            return []
        late = np.maximum(t, ct)
        found = sorted((int(g[late[g].argmin()]) for g in self.groups(mask)), key=lambda n: late[n])
        first = found[0]
        d = (t[first] - ct[first]) / KNIFE
        who = "both at the same time" if abs(d) < .15 else f"{'T' if d < 0 else 'CT'} first by {abs(d):.1f} s"
        text = f"The teams can first meet after {late[first] / KNIFE:.1f} s (knife) at {self.here(first)}: {who}."
        more = [n for n in found[1:] if late[n] < 2.5 * late[first] and np.linalg.norm(self.point(n) - self.point(first)) > 300][:2]
        if more:
            text += " Also: " + "; ".join(f"{late[n] / KNIFE:.1f} s at {self.here(n)}" for n in more) + "."
        self.spot("teams meet", self.point(first))
        return [text]

    def ledges(self, both):
        """Openings that are too small, places that take a jump or a boost, and places with no way back."""
        f, w, reached = self.f, self.w, self.reached

        def names(group):
            return " and ".join(name for name, inside, _ in self.sites if np.isin(inside, group).any())

        def shuts(a, b):                                         # worse when it cuts something off than when it only costs time
            return 3 if reached[a] and reached[b] else .5

        for bad in (True, False):
            for (m, a, b, wide, _), more in few([g for g in self.gaps if g[4] != bad and (reached[g[1]] or reached[g[2]])]):
                says = "too narrow for a player" if bad else "a player just fits, but gets caught on it easily"
                self.fault(shuts(a, b) if bad else 4, f"The gap at {self.where(m)} is only {wide:.0f} wide: {says} ({WIDE} wide). Make it 64 or more.{more}", m, f"gap {wide:.0f}")
        for (m, a, b, room, _), more in few([g for g in self.low_gaps if reached[g[1]] or reached[g[2]]]):
            self.fault(shuts(a, b), f"The way at {self.where(m)} is only {room:.0f} high, too low even crouched ({CROUCHED}); standing needs {TALL}.{more}", m, f"low {room:.0f}")

        rise = f.z[w.high] - f.z[w.low]

        def entrances(mask, kinds, sort):
            """For each place in the mask that is big or holds a bomb site: the lowest ledge up to it from a reached place."""
            from_ = np.flatnonzero(np.isin(w.kind, kinds) & reached[w.low] & mask[w.high] & ~mask[w.low])
            out = []
            for g in self.groups(mask) if len(from_) else []:
                if len(g) < AREA and not names(g):
                    continue
                mine = np.zeros(f.n, bool)
                mine[g] = True
                into = from_[mine[w.high[from_]]]
                if len(into):
                    i = into[rise[into].argmin()]
                    out.append((names(g), rise[i], int(w.low[i]), w.kind[i]))
            return few(sorted(out, key=lambda x: (not x[0], sort * x[1])), max(1, sum(1 for x in out if x[0])))

        for (to, up, at, kind), more in entrances(reached & ~self.easy, (HOP, HIGH), -1):
            how = "crouch jump" if kind == HIGH else "jump"
            self.fault(2 if to else 4, f"{to[:1].upper() + to[1:] or 'An area'} can only be reached with a {how}: the ledge at {self.here(at)} is {up:.0f} high. "
                                       f"A ramp, or steps of at most {STEP}, makes it walkable.{more}", self.point(at), how)
        for (to, up, at, _), more in entrances(~reached, (BOOSTED,), 1):
            self.fault(1 if to else 5, f"{to[:1].upper() + to[1:] or 'An area'}, {up:.0f} up at {self.here(at)}, can be reached only with a team mate's boost.{more}", self.point(at), "boost")

        home = w.reach(both, self.tick, back=True)
        stuck = []
        for g in self.groups(reached & ~home):
            mine = np.zeros(f.n, bool)
            mine[g] = True
            into = np.flatnonzero(mine[w.b] & reached[w.a] & home[w.a])
            if len(into):
                i = into[(f.z[w.a[into]] - f.z[w.b[into]]).argmin()]
                stuck.append((names(g), len(g), int(w.a[i]), f.z[w.a[i]] - f.z[w.b[i]]))
        for (to, _, at, down), more in few(sorted(stuck, key=lambda x: (not x[0], -x[1]))):
            self.fault(2, f"No way back{' from ' + to if to else ''}: whoever drops {down:.0f} down at {self.here(at)} can't climb up to the spawns again.{more}", self.point(at), "no way back")

    def falls(self):
        """Edges with nothing below, and drops that hurt."""
        f, w = self.f, self.w
        open_ = np.zeros(f.n, bool)
        for step in (1, -1, self.grid.nx, -self.grid.nx):
            open_ |= f.lowest[f.col + step] >= f.z + CROUCHED
        for g, more in few(sorted(self.groups(open_ & self.reached), key=lambda g: (not self.easy[g].any(), -len(g)))):
            on_foot = g[self.easy[g]]
            at = self.middle(on_foot if len(on_foot) else g)
            self.fault(0 if len(on_foot) else 2, f"Players can fall out of the map at {self.here(at)}: no floor beyond the edge, along about {len(g) * CELL} units"
                                                 f"{'' if len(on_foot) else ' (they have to jump up there first)'}. Close it with a wall or a floor.{more}", self.point(at), "falls out")
        rise = f.z[w.high] - f.z[w.low]
        deep = np.flatnonzero(self.reached[w.high] & (rise > ((HURT_B + 1) / HURT_A) ** 2))
        if len(deep):
            worst = np.zeros(f.n)
            np.maximum.at(worst, w.high[deep], rise[deep])
            found = sorted((int(g[worst[g].argmax()]) for g in self.groups(worst > 0)), key=lambda n: -worst[n])
            for n, more in few(found):
                loss = hurt(worst[n])
                self.fault(4, f"The drop at {self.here(n)} is {worst[n]:.0f} deep and {'kills' if loss >= 100 else f'costs about {loss} health'}.{more}", self.point(n), f"drop {worst[n]:.0f}")

    def sight(self):
        f, grid = self.f, self.grid
        mask = f.above - f.z >= TALL - .01
        if self.reached.any():
            mask &= self.reached
        ix, iy = f.col % grid.nx + grid.x0, f.col // grid.nx + grid.y0
        for every in (6, 8, 10, 12, 16, 24, 32, 48):             # not every place: at most 900 spread over the map
            at = np.flatnonzero(mask & (ix % every == 0) & (iy % every == 0))
            if len(at) <= 900:
                break
        at = at[:900]
        if len(at) < 2:
            return []
        fog = Fog(grid, rows_of(self.s, grid, CELL / 2 - .01, self.tick, sight=True))
        tris = self.seen_tris()
        eyes = np.stack([f.x[at], f.y[at], f.z[at] + EYES], 1)
        i, j = np.triu_indices(len(at), 1)
        far = np.linalg.norm(eyes[i] - eyes[j], axis=1)
        order = np.argsort(-far)
        found = []
        for k in range(0, len(order), 10_000):                   # the longest first
            part = order[k:k + 10_000]
            if len(found) == 3 or (found and far[part[0]] < LONG_SIGHT):
                break
            for n in part[fog.free(eyes[i[part]], eyes[j[part]], self.tick)]:
                a, b = eyes[i[n]], eyes[j[n]]
                if far[n] < LONG_SIGHT and found:
                    break
                if any(min(max(np.linalg.norm(a - p), np.linalg.norm(b - q)), max(np.linalg.norm(a - q), np.linalg.norm(b - p))) < 600 for p, q in found):
                    continue                                     # nearly the same line as one before
                if not np.isfinite(first_hit(tris, a[None], (b - a)[None])[0]):
                    found.append((a, b))
                if len(found) == 3:
                    break
        if not found:
            return []
        lines = []
        for a, b in found:
            d = np.linalg.norm(b - a)
            self.marks.append(("sight", f"sight {d:.0f}", [tuple(map(float, a)), tuple(map(float, b))]))
            lines.append(f"{d:.0f} units from {self.where(a - (0, 0, EYES))} to {self.where(b - (0, 0, EYES))}")
        if np.linalg.norm(found[0][1] - found[0][0]) < LONG_SIGHT:
            return [f"Longest line of sight found: {lines[0]}."]
        return [f"Very long lines of sight: {'; '.join(lines)}. Good for snipers; break them up with a wall or crates if that isn't wanted."]

    def text(self, times, sight):
        if not self.sites:
            times = times + ["No bomb site yet, so no times to one."]
        faults = [t for _, t in sorted(self.faults, key=lambda x: x[0])]
        room = 14 - len(times) - len(sight)
        if len(faults) > room:
            faults = faults[:room - 1] + [f"And {len(faults) - room + 1} smaller thing(s): check again after putting these right."]
        lines = [f"{i + 1}. {t}" for i, t in enumerate(faults)] or ["No faults found in the ways through the map."]
        return "\n".join(["Estimates from the shapes in Blender, not from the game; ladders and long jumps over gaps don't count. Worst first:"] + lines + times + sight)


def check(solids, zones, spawns, tick=lambda: None):
    """solids: [{"name", "verts", "faces", "unseen" (stops players, but one sees through)}], zones: [{"kind", "verts"}]
    with kind bomb_a, bomb_b, buy_t or buy_ct, spawns: [{"team": "T" or "CT", "at": (x, y, z)}], z 8 above the floor.
    Returns the text and the marks [(kind, label, points)]. tick() is called often and may raise Stopped."""
    c = Check(solids, zones, spawns, tick)
    return c.run(), c.marks


# ---------------------------------------------------------------- Blender
MARKS = "Reach check"       # a collection beside the map: the export only reads the collection "Map"
COLORS = {"T": (1, .5, .05, 1), "CT": (.1, .45, 1, 1), "sight": (1, .05, .05, 1), "spot": (1, .1, .9, 1)}
IGNORED = ("toolstrigger", "toolslightmapres", "toolsskip", "toolshint")     # materials that aren't solid
UNSEEN = ("clip", "toolsinvisible")                                          # solid for players, but one sees through
SOLID_KINDS = ("func_brush", "func_breakable", "func_detail", "func_wall", "func_physbox")


def stand_ins(api):
    """The shapes shown for props. The export writes only the model's name, so read_map() need not have them."""
    graph = api.bpy.context.evaluated_depsgraph_get()
    return [api.read_mesh(ob, graph) for ob in api.collection().all_objects
            if ob.type == "MESH" and str(api.kind_of(ob) or "").startswith("prop_") and str(ob.get("cs2_solid", "")) != "0"]


def gather(meshes, ents):
    """What check() wants, from what reach_blender's read_map() gives."""
    solids, zones, spawns = [], [], []

    def add(m):
        mats = [str(x).lower() for x in m["mats"]]
        faces = [f for f, x in zip(m["faces"], mats) if not any(i in x for i in IGNORED)]
        if faces:
            solids.append({"name": m["name"], "verts": m["verts"], "faces": faces, "unseen": all(any(i in x for i in UNSEEN) for x in mats)})

    for m in meshes:
        add(m)
    for e in ents:
        props = e.get("props") or {}
        kind = {"func_buyzone": {"2": "buy_t", "3": "buy_ct"}.get(str(props.get("TeamNum"))),
                "func_bomb_target": {"0": "bomb_a", "1": "bomb_b"}.get(str(props.get("bomb_site_designation")))}.get(e["class"])
        if kind and e.get("meshes"):
            zones.append({"kind": kind, "verts": [v for m in e["meshes"] for v in m["verts"]]})
        elif e["class"] in TEAMS and "origin" in e:
            spawns.append({"team": TEAMS[e["class"]], "at": tuple(e["origin"])})
        elif e["class"].startswith(SOLID_KINDS):
            for m in e.get("meshes") or []:
                add(m)
    return solids, zones, spawns


def clear_marks(bpy):
    c = bpy.data.collections.get(MARKS)      # always looked up by name: Undo makes kept references useless
    if c is None:
        return 0
    obs = list(c.objects)
    for ob in obs:
        data = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if data is not None and data.users == 0:
            bpy.data.curves.remove(data)
    bpy.data.collections.remove(c)
    for m in [m for m in bpy.data.materials if m.name.startswith(MARKS) and m.users == 0]:
        bpy.data.materials.remove(m)
    return len(obs)


def draw_marks(bpy, marks):
    """Thin tubes in a collection of their own; they can't be clicked and are never part of the map."""
    c = bpy.data.collections.new(MARKS)
    bpy.context.scene.collection.children.link(c)
    mats = {}
    for kind, label, points in marks:
        if len(points) < 2:
            continue
        if kind not in mats:
            mats[kind] = bpy.data.materials.new(f"{MARKS} {kind}")
            mats[kind].diffuse_color = COLORS[kind]
        data = bpy.data.curves.new(label, "CURVE")
        data.dimensions = "3D"
        data.bevel_depth = 5 if kind == "spot" else 3
        data.bevel_resolution = 1
        data.materials.append(mats[kind])
        line = data.splines.new("POLY")
        line.points.add(len(points) - 1)
        at = points[-1] if kind == "spot" else points[0]         # the name is shown at the object's own position
        for p, q in zip(line.points, points):
            p.co = (q[0] - at[0], q[1] - at[1], q[2] - at[2], 1)
        ob = bpy.data.objects.new(label, data)
        ob.location = at
        ob.show_name = ob.show_in_front = ob.hide_select = True
        c.objects.link(ob)


def work(job, solids, zones, spawns):
    """Runs in a thread of its own. Nothing in here may touch Blender."""
    began = time.monotonic()

    def tick():
        if job["stop"]:
            raise Stopped("stopped")
        if time.monotonic() - began > TIME_LIMIT:
            raise TooBig(f"The check was given up after {TIME_LIMIT} seconds: the map has too much in it.")
        time.sleep(0)        # lets Blender's window go on

    try:
        job["text"], job["marks"] = check(solids, zones, spawns, tick)
    except MemoryError:
        job["error"] = "There wasn't enough memory for the check."
    except (Stopped, TooBig, ValueError) as e:
        job["error"] = str(e)
    except Exception as e:   # noqa: BLE001 - the model reads it
        traceback.print_exc()
        job["error"] = f"The check itself failed ({type(e).__name__}: {e}). The map was not changed."
    job["done"] = True


def setup(api):
    bpy = api.bpy
    now = {"id": 0, "stop": True}        # the check going on; replaced by the next one

    def redraw():
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()

    def start(a):
        """Reads the map and starts the check, or (marks "remove") only takes the marks away."""
        nonlocal now
        now["stop"] = True
        gone = clear_marks(bpy)
        redraw()
        if a.get("marks") == "remove":
            return {"text": "The marks are gone." if gone else "There were no marks."}
        meshes, ents = api.read_map()
        solids, zones, spawns = gather(meshes + stand_ins(api), ents)
        now = {"id": now["id"] + 1, "stop": False, "done": False, "draw": a.get("marks") != "none"}
        threading.Thread(target=work, args=(now, solids, zones, spawns), daemon=True).start()
        return {"id": now["id"]}

    def result(a):
        if now["id"] != a.get("id"):
            return {"error": "Another check was started, so this one was stopped."}
        if not now.get("done"):
            return {"busy": True}
        if "error" in now:
            return {"error": now["error"]}
        text = now["text"]
        if now["draw"]:
            now["draw"] = False
            try:
                draw_marks(bpy, now["marks"])
                redraw()
                text += ("\nMarked in Blender: shortest ways of T orange and CT blue, lines of sight red, the places above pink. The marks are not "
                         "part of the map; they go with the next check, or with marks \"remove\".")
            except Exception as e:   # noqa: BLE001 - the text is what counts
                clear_marks(bpy)
                text += f"\nThe marks could not be drawn: {e}"
        return {"text": text}

    def stop(a):
        if now["id"] == a.get("id"):
            now["stop"] = True
        return {}

    return {"steps": {}, "ops": {"playcheck_start": start, "playcheck_result": result, "playcheck_stop": stop}, "warn": []}
