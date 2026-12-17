"""Ready-made building pieces for map_run: ramp, stairs, platform, railing, wall_with (door, arch, window), pillar, cover.

Every piece takes at = the middle of its bottom side and size = (x, y, z), like box(). yaw turns it around at, in degrees.
A piece that can't work in the game (a ramp too steep to walk up, an opening that doesn't fit) is refused with the numbers
that would work; what is only worth knowing is printed, so the model reads it in the step's answer.

Each shape is drawn as flat polygons side by side and pushed out to its thickness, so it comes out closed, with flat faces
that look outwards.
"""
import math

# Sizes of the player and what a player can do, in Hammer units.
# Source: Valve Developer wiki, "Counter-Strike: Global Offensive/Mapper's Reference". That page says itself that it isn't
# official and is about CS:GO. No such page for CS2 was found, so NONE of these is confirmed for CS2; the numbers were read
# from search results quoting the page, not from the page itself.
MOVE = {
    "width": 32,            # a player's width
    "stand": 72,            # height standing
    "crouch": 54,           # height crouched
    "eye": 64,              # eye height standing (64.09)
    "eye_crouch": 46,       # eye height crouched (46.08)
    "step": 18,             # highest step walked up without jumping
    "tread": 16,            # a stair step is at least this deep (advice)
    "normal": 0.7,          # a floor whose normal has a smaller z is too steep to stand on: 45.573 degrees
    "jump": 54,             # highest block reached with a plain jump
    "crouch_jump": 63,      # jump, then crouch (crouch, then jump: 65)
    "boost": 129,           # plain jump from a teammate's head (crouch, then jump: 138); column read from a garbled table
}
STEEPEST = math.sqrt(1 - MOVE["normal"] ** 2) / MOVE["normal"]      # height / length

# Choices of this add-on, made to fit the numbers above.
COVER = {"step": 16,        # walk up
         "jump": 48,        # plain jump up
         "crouch": 56,      # hides a crouched player; a standing one shoots over it
         "head": 60,        # only a standing player's head shows; crouch-jump up
         "full": 80,        # hides a standing player; too high to jump on alone
         "boost": 120}      # reached only from a teammate's head
OPENING = {"door": (64, 112, 0), "double_door": (128, 112, 0), "arch": (128, 144, 0), "pointed_arch": (128, 160, 0),
           "window": (64, 48, 40)}      # width, height, sill. This window is for looking and shooting; 56 high lets a player through
RISE = 8                    # the step height stairs aim for
RAIL, BAR, POST_GAP = 40, 4, 64
DECK, LEG, LEG_GAP = 8, 12, 256
CLIP_MATERIAL = "materials/tools/toolsplayerclip.vmat"      # unseen, stops players only
TURN = {"e": 0, "n": 1, "w": 2, "s": 3}                     # quarter turns from +x


# ---------------------------------------------------------------- shapes (no Blender in this part)
def push_out(polygons, near, far, put):
    """A closed mesh from flat polygons that share whole edges. They run counter-clockwise seen from the near side;
    put(a, b, depth) gives the position. Returns (vertices, faces)."""
    number, flat = {}, []
    loops = []
    for polygon in polygons:
        loop = []
        for a, b in polygon:
            key = (round(a, 4), round(b, 4))
            if key not in number:
                number[key] = len(flat)
                flat.append((a, b))
            loop.append(number[key])
        loops.append(loop)
    n = len(flat)
    verts = [put(a, b, near) for a, b in flat] + [put(a, b, far) for a, b in flat]
    edges = {(p, loop[(i + 1) % len(loop)]) for loop in loops for i, p in enumerate(loop)}
    faces = [tuple(loop) for loop in loops] + [tuple(v + n for v in reversed(loop)) for loop in loops]
    faces += [(q, p, p + n, q + n) for p, q in sorted(edges) if (q, p) not in edges]
    return verts, faces


def upright(polygons, thick, turn=0):
    """Polygons of (along, height) pushed out to a thickness; turn = quarter turns of "along" away from +x."""
    cos, sin = ((1, 0), (0, 1), (-1, 0), (0, -1))[turn]
    return push_out(polygons, -thick / 2, thick / 2, lambda a, z, d: (a * cos - d * sin, a * sin + d * cos, z))


def block(left, right, low, high):
    return [(left, low), (right, low), (right, high), (left, high)]


def wedge(start, end, height):
    return [[(start, 0), (end, 0), (end, height)]]


def step_shape(length, height, count):
    """The side view of stairs, one column for each step, in pieces of 3 or 4 corners."""
    deep, rise, out = length / count, height / count, []
    for i in range(count):
        left, right, top = i * deep - length / 2, (i + 1) * deep - length / 2, (i + 1) * rise
        if i == 0:
            out.append(block(left, right, 0, top))
        else:
            out += [[(left, 0), (right, 0), (right, top), (left, i * rise)], [(left, i * rise), (right, top), (left, top)]]
    return out


def rail_shape(length, height, climb=0):
    """Posts with a bar on top and one halfway; climb = how much it rises over its length."""
    gaps = max(1, round(length / POST_GAP))
    pitch, half = (length - BAR) / gaps, height / 2
    bars = [(half - BAR / 2, half + BAR / 2), (height - BAR, height)]
    out = []
    for i in range(gaps + 1):
        left = i * pitch - length / 2
        out += [block(left, left + BAR, low, high) for low, high in [(0, bars[0][0]), bars[0], (bars[0][1], bars[1][0]), bars[1]]]
        if i < gaps:
            out += [block(left + BAR, left + pitch, low, high) for low, high in bars]
    return [[(a, z + climb * (a / length + .5)) for a, z in p] for p in out]


def curve(kind, width, rise):
    """The underside of an arch, from its left foot to its right one, as (along, height above the feet)."""
    if kind == "arch":
        return [(-width / 2 * math.cos(math.pi * i / 10), rise * math.sin(math.pi * i / 10)) for i in range(11)]
    left = [(width / 2 - width * math.cos(math.pi / 3 * i / 5), rise * math.sin(math.pi / 3 * i / 5) / math.sin(math.pi / 3)) for i in range(6)]
    return left + [(-a, z) for a, z in reversed(left[:-1])]


def wall_shape(length, height, kind, width, high, sill, count):
    """A wall from the side with count equal openings. Everything is cut at the same heights, so all edges meet."""
    pitch, top = length / count, sill + high
    rise = min(width / 2 if kind == "arch" else width * math.sqrt(3) / 2, high / 2) if "arch" in kind else 0
    foot = top - rise
    cuts = sorted({0, sill, foot, height})
    out, at = [], -length / 2
    for i in range(count + 1):
        middle = (i + .5) * pitch - length / 2
        end = middle - width / 2 if i < count else length / 2
        if end - at > .01:
            out += [block(at, end, low, up) for low, up in zip(cuts, cuts[1:])]
        else:
            end = at
        if i == count:
            break
        at = middle + width / 2
        if sill > 0:
            out.append(block(end, at, 0, sill))
        if rise:
            line = [(middle + a, foot + z) for a, z in curve(kind, width, rise)]
            line[0], line[-1] = (end, foot), (at, foot)
            out += [[p, q, (q[0], height), (p[0], height)] for p, q in zip(line, line[1:])]
        else:
            out.append(block(end, at, top, height))
    return out


def round_shape(x, y, sides):
    """A polygon with flat sides towards x and y where the number allows it, exactly x by y in size."""
    points = [(math.cos(math.pi * (2 * i + 1) / sides), math.sin(math.pi * (2 * i + 1) / sides)) for i in range(sides)]
    low = [min(p[k] for p in points) for k in (0, 1)]
    high = [max(p[k] for p in points) for k in (0, 1)]
    return [tuple((p[k] - (low[k] + high[k]) / 2) / (high[k] - low[k]) * (x, y)[k] for k in (0, 1)) for p in points]


def step_count(length, height):
    """How many steps: about RISE high, not shallower than a tread when that fits, never higher than a player can step."""
    return max(min(math.ceil(height / RISE), int(length / MOVE["tread"])), math.ceil(height / MOVE["step"]), 1)


# ---------------------------------------------------------------- the pieces
def setup(api):
    def three(size, z=None):
        size = tuple(float(v) for v in size)
        if len(size) == 2 and z is not None:
            size = (*size, float(z))
        if len(size) != 3 or min(size) <= 0:
            raise ValueError("size must be three numbers above 0: (x, y, z)")
        return size

    def climbing(size, up):
        """Width, length, height and quarter turns of something that rises towards the side up."""
        x, y, z = three(size)
        if up not in TURN:
            raise ValueError('up must be "n" (+y), "s" (-y), "e" (+x) or "w" (-x): the high side')
        return (x, y, z, TURN[up]) if up in "ns" else (y, x, z, TURN[up])

    def walkable(name, length, height):
        if height / length > STEEPEST:
            need = math.ceil(height / STEEPEST / 8) * 8
            raise ValueError(f"{name} is too steep to walk up: {height:g} high needs a length of at least {need}; {2 * height:g} is comfortable")

    def solid(name, shape, at, mat):
        verts, faces = shape
        mesh = api.bpy.data.meshes.new(name)
        mesh.from_pydata(verts, [], faces)
        mesh.materials.append(api.material(mat))
        ob = api.bpy.data.objects.new(name, mesh)
        ob.location = at
        api.collection().objects.link(ob)
        return ob

    def finish(made, name, at, yaw):
        """Turns the parts around at and makes them one piece, replaced and removed under its name."""
        if yaw:
            t = math.radians(yaw)
            for ob in made:
                x, y = ob.location[0] - at[0], ob.location[1] - at[1]
                ob.location = (at[0] + x * math.cos(t) - y * math.sin(t), at[1] + x * math.sin(t) + y * math.cos(t), ob.location[2])
                ob.rotation_euler = (0, 0, t)
        return api.belongs(made, name)

    def slope_rails(name, at, width, length, height, turn, extra, mat):
        cos, sin = ((1, 0), (0, 1), (-1, 0), (0, -1))[turn]
        off = width / 2 - BAR / 2 - 1
        return [solid(f"{name}_rail", upright(rail_shape(length, RAIL + extra, height), BAR, turn), (at[0] - d * sin, at[1] + d * cos, at[2]), mat)
                for d in (-off, off)]

    def ramp(name, at, size, up="n", rails=False, steep=False, yaw=0, mat="concrete"):
        """A solid ramp filling size = (x, y, z), high on the side up. steep=True allows one nobody can walk up (to slide on)."""
        width, length, height, turn = climbing(size, up)
        if not steep:
            walkable(name, length, height)
        api.replaces(name)
        made = [solid(name, upright(wedge(-length / 2, length / 2, height), width, turn), at, mat)]
        made[0]["reach_slope"] = 0 if steep else 1
        if rails:
            made += slope_rails(name, at, width, length, height, turn, 0, mat)
        return finish(made, name, at, yaw)

    def stairs(name, at, size, up="n", rails=False, yaw=0, mat="concrete"):
        """Solid stairs filling size = (x, y, z), high on the side up. An unseen slope over the steps, which starts one step
        in front, makes walking smooth."""
        width, length, height, turn = climbing(size, up)
        walkable(name, length, height)
        count = step_count(length, height)
        deep = length / count
        api.replaces(name)
        made = [solid(name, upright(step_shape(length, height, count), width, turn), at, mat)]
        if count > 1 and deep <= 2 * MOVE["tread"]:      # long, shallow steps are walked one by one
            api.material("player_clip", CLIP_MATERIAL, (.8, .2, .8))
            clip = solid(name + "_clip", upright(wedge(-length / 2 - deep, length / 2 - deep, height), width, turn), at, "player_clip")
            clip.display_type = "WIRE"       # it would hide the steps in Blender; hiding it could leave it out of the export
            clip["reach_slope"] = 1
            made.append(clip)
        if rails:
            made += slope_rails(name, at, width, length, height, turn, height / count, mat)
        return finish(made, name, at, yaw)

    def railing(name, at, size, yaw=0, mat="dark"):
        """A railing along the longer of x and y, with posts. Without z it is 40 high."""
        x, y, z = three(size, RAIL)
        length = max(x, y)
        if length < 4 * BAR or z < 4 * BAR:
            raise ValueError(f"a railing is at least {4 * BAR} long and high")
        api.replaces(name)
        return finish([solid(name, upright(rail_shape(length, z), min(x, y), 0 if x >= y else 1), at, mat)], name, at, yaw)

    def platform(name, at, size, rails="", legs=True, yaw=0, mat="concrete"):
        """A deck to walk on; its top is size z above at. rails = the sides with a railing, like "ns". Too low to crouch under: solid."""
        x, y, z = three(size)
        rails = "" if not rails else "nsew" if rails is True else "".join(rails)
        if set(rails) - set(TURN):
            raise ValueError('rails are sides: any of "n", "s", "e", "w", like "ns"')
        if rails and min(x, y) < 6 * BAR:
            raise ValueError(f"with a railing, {name} must be at least {6 * BAR} wide")
        px, py, pz = (float(v) for v in at)
        api.replaces(name)
        under = z - DECK
        if under < MOVE["crouch"]:
            made = [api.box(name, at, (x, y, z), mat)]
        else:
            made = [api.box(name + "_deck", (px, py, pz + under), (x, y, DECK), mat)]
            if under < MOVE["stand"]:
                print(f"{name}: players must crouch under it")
            if legs:
                spots = [[-v / 2 + LEG / 2 + i * (v - LEG) / n for i in range(n + 1)] for v in (x, y) for n in (max(1, math.ceil(v / LEG_GAP)),)]
                if min(x, y) < 2 * LEG:
                    raise ValueError(f"{name} must be at least {2 * LEG} wide to stand on legs; use legs=False")
                rim = [(a, b) for a in spots[0] for b in spots[1] if a in (spots[0][0], spots[0][-1]) or b in (spots[1][0], spots[1][-1])]
                made += [api.box(name + "_leg", (px + a, py + b, pz), (LEG, LEG, under), mat) for a, b in rim]
        for side in dict.fromkeys(rails):
            across = side in "ns"
            length = x if across else y - 2 * BAR       # the ones on e and w fit between the others
            off = ((y if across else x) - BAR) / 2 * (1 if side in "ne" else -1)
            spot = (px, py + off, pz + z) if across else (px + off, py, pz + z)
            made.append(solid(f"{name}_rail", upright(rail_shape(length, RAIL), BAR, 0 if across else 1), spot, "dark"))
        return finish(made, name, at, yaw)

    def wall_with(name, at, size, kind="door", width=None, height=None, sill=None, count=None, yaw=0, mat="light"):
        """A straight piece of wall along the longer of x and y with count equal openings: door, double_door, arch,
        pointed_arch or window. width and height are the opening's, sill is how high it starts."""
        x, y, z = three(size)
        if kind not in OPENING:
            raise ValueError("kind must be one of " + ", ".join(OPENING))
        wide, high, low = (float(d if v is None else v) for v, d in zip((width, height, sill), OPENING[kind]))
        length = max(x, y)
        count = int(count or (max(1, length // (2 * wide)) if kind == "window" else 1)) if wide > 0 else 0
        if wide <= 0 or high <= 0 or low < 0 or count < 1:
            raise ValueError("width, height and count must be above 0")
        if low + high > z - 4:
            raise ValueError(f"the opening in {name} reaches {low + high:g}; the wall must be at least {low + high + 4:g} high, or give a lower height")
        if count * wide > length + .001 or count > 1 and length / count - wide < 8:
            raise ValueError(f"{count} opening(s) {wide:g} wide don't fit in {name}, which is {length:g} long" + (" (8 between them)" if count > 1 else ""))
        if low <= MOVE["step"] and wide < MOVE["width"] + 1:
            print(f"{name}: too narrow to walk through; a player is {MOVE['width']} wide")
        elif low <= MOVE["step"] and high < MOVE["stand"] + 1:
            print(f"{name}: " + ("too low to get through" if high < MOVE["crouch"] + 1 else "players must crouch to get through"))
        api.replaces(name)
        shape = upright(wall_shape(length, z, kind, wide, high, low, count), min(x, y), 0 if x >= y else 1)
        return finish([solid(name, shape, at, mat)], name, at, yaw)

    def pillar(name, at, size, sides=4, yaw=0, mat="concrete"):
        """A pillar; sides=4 is square, 8 or 12 looks round."""
        x, y, z = three(size)
        sides = int(sides)
        if not 3 <= sides <= 24:
            raise ValueError("sides must be 3 to 24")
        api.replaces(name)
        shape = push_out([round_shape(x, y, sides)], z, 0, lambda a, b, d: (a, b, d))
        return finish([solid(name, shape, at, mat)], name, at, yaw)

    def cover(name, at, kind="crouch", size=(64, 64), stack=1, yaw=0, mat="grid"):
        """A block as high as its kind: step, jump, crouch, head, full or boost. stack=2 or 3 piles such blocks up along x,
        one fewer on each level."""
        if kind not in COVER:
            raise ValueError("kind must be one of " + ", ".join(COVER))
        size, stack = tuple(float(v) for v in size), int(stack)
        if len(size) not in (2, 3) or min(size) <= 0:
            raise ValueError("size must be two numbers above 0: (x, y); kind sets the height")
        if not 1 <= stack <= 5:
            raise ValueError("stack must be 1 to 5")
        x, y, high = size[0], size[1], COVER[kind]
        if kind in ("crouch", "head", "full") and max(x, y) < MOVE["width"]:
            print(f"{name}: too narrow to hide a player, who is {MOVE['width']} wide")
        if stack > 1 and high > MOVE["crouch_jump"]:
            print(f"{name}: blocks this high can't be climbed without a teammate")
        api.replaces(name)
        made = [api.box(name, (at[0] + (i - (stack - 1) / 2) * x, at[1], at[2] + level * high), (x, y, high), mat)
                for level in range(stack) for i in range(stack - level)]
        return finish(made, name, at, yaw)

    def too_steep():
        """Ramps and stairs that were stretched afterwards until nobody can walk up them."""
        out = []
        for ob in api.collection().all_objects:
            if ob.type != "MESH" or not ob.get("reach_slope"):
                continue
            turn = ob.matrix_world.to_3x3()
            if abs(turn.determinant()) < 1e-9:
                continue
            turn = turn.inverted().transposed()
            if any(.001 < (turn @ f.normal).normalized().z < MOVE["normal"] - .0005 for f in ob.data.polygons):
                out.append(f"{ob.get('reach_part') or ob.name} is too steep to walk up: make it longer or lower")
        return out

    return {"steps": {f.__name__: f for f in (ramp, stairs, platform, railing, wall_with, pillar, cover)}, "ops": {}, "warn": [too_steep]}
