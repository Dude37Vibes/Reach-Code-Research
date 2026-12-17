"""The agreed plan of the map inside Blender: flat outlines in a collection of their own ("Plan", never exported), the step
function plan_area(name), and the comparison of what is planned with what is built.

The app's side (MapPlan.cs) checks and draws the plan and works out every opening; what it sends is kept as text in the scene,
so it is saved with the Blender file. One planned area: name, kind, at (middle of the floor), size (inside, what room() takes),
outer (x, y with walls), ceiling, doors (what room() takes), fill (blocks below an opening that doesn't start at the floor),
holes (a point in each opening), climbs (stairs and ramps that stand in it), links (all of that in words), color.
"""
import contextlib
import json
import re

KEY = "reach_map_plan"
LOW = 8             # the outlines lie this far below the floor's top: a built floor covers them, a removed one shows them again
NEAR = 4            # units something may be off and still count as planned
CLIP = "toolsplayerclip"
HOLDS = {"t_spawn": ("T spawns", "T buy zone"), "ct_spawn": ("CT spawns", "CT buy zone"), "site_a": ("bomb site A",), "site_b": ("bomb site B",)}


def same(name):
    """The app compares names the same way."""
    return re.sub(r"[\s_\-]+", " ", str(name)).strip().lower()


def frame(width, depth, band):
    """A flat frame facing up, its middle at 0."""
    x, y = width / 2, depth / 2
    verts = [(sx * (x - b), sy * (y - b), 0) for b in (0, band) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    return verts, [(i, (i + 1) % 4, (i + 1) % 4 + 4, i + 4) for i in range(4)]


def shared(a, b):
    """How much two boxes ((low, high) for x, y, z) have in common along each axis."""
    return [min(p[1], q[1]) - max(p[0], q[0]) for p, q in zip(a, b)]


def setup(api):
    bpy = api.bpy

    def stored():
        text = bpy.context.scene.get(KEY)
        try:
            return json.loads(text) if text else None
        except ValueError:
            return None

    # ---------------------------------------------------------------- the outlines
    def drawing(make=False):
        c = next((c for c in bpy.data.collections if c.get("reach_plan")), None)
        if c is None and make:
            c = bpy.data.collections.new("Plan")
            c["reach_plan"] = 1
            c.hide_select = True        # so that a click in the window doesn't catch them
        if make and c.name not in bpy.context.scene.collection.children:
            bpy.context.scene.collection.children.link(c)
        return c

    def wipe():
        c = drawing()
        for ob in list(c.objects) if c else []:
            data, store = ob.data, bpy.data.curves if ob.type == "FONT" else bpy.data.meshes
            bpy.data.objects.remove(ob, do_unlink=True)
            if data is not None and data.users == 0:
                store.remove(data)

    def paint(area):
        name = "plan_" + area["kind"]
        m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
        m.diffuse_color = (*area["color"], 1)
        return m

    def outline(area):
        (x, y, z), (w, d) = area["at"], area["outer"]
        mesh = bpy.data.meshes.new("plan " + area["name"])
        verts, faces = frame(w, d, min(16, w / 8, d / 8))
        mesh.from_pydata(verts, [], faces)
        label = bpy.data.curves.new("plan " + area["name"], "FONT")
        label.body = area["name"]
        label.align_x, label.align_y = "CENTER", "CENTER"
        label.size = max(8, min(max(w, d) * .8 / (.6 * len(area["name"])), min(w, d) * .4, 128))
        for data in (mesh, label):
            data.materials.append(paint(area))
            ob = bpy.data.objects.new(data.name, data)
            ob.location = (x, y, z - LOW)
            if data is label and d > w:
                ob.rotation_euler = (0, 0, 1.5707963)
            drawing(True).objects.link(ob)

    def show(sent, replace):
        have, text = stored(), json.dumps(sent)
        if have and not replace and have["plan"].get("id") != sent["plan"].get("id"):
            return {"other": True}
        if have == sent and drawing():
            return {"other": False}
        wipe()
        for area in sent["areas"]:
            outline(area)
        bpy.context.scene[KEY] = text
        bpy.context.view_layer.update()
        with contextlib.suppress(Exception):      # the outlines are there; the view and Undo are extras
            win, area, region = api.view3d()
            if not len(api.collection().all_objects):
                boxes = [(a["at"], a["outer"]) for a in sent["areas"]]
                low, high = ([pick(at[i] + sign * size[i] / 2 for at, size in boxes) for i in (0, 1)] for pick, sign in ((min, -1), (max, 1)))
                api.look("iso")
                rv = area.spaces.active.region_3d
                rv.view_location = ((low[0] + high[0]) / 2, (low[1] + high[1]) / 2, sum(at[2] for at, _ in boxes) / len(boxes))
                rv.view_distance = max(high[0] - low[0], high[1] - low[1]) * 1.5
            with bpy.context.temp_override(window=win, area=area, region=region):
                bpy.ops.ed.undo_push(message="Reach: plan")      # or Ctrl+Z after the next step would take the plan away too
            area.tag_redraw()
        return {"other": False}

    # ---------------------------------------------------------------- the step
    def plan_area(name):
        """One area of the agreed plan: at, size, doors and ceiling are what room() takes; fill = blocks (at, size) that close
        an opening below its sill. What else belongs in the area is printed."""
        plan = stored()
        if not plan:
            raise ValueError("there is no agreed plan in Blender. Show it with map_plan, and send agreed true once the user says yes")
        a = next((a for a in plan["areas"] if same(a["name"]) == same(name)), None)
        if a is None:
            raise ValueError(f"the plan has no area called {name}. It has: " + ", ".join(a["name"] for a in plan["areas"]))
        if a["links"]:
            print(f"Planned for {a['name']}: " + "; ".join(a["links"]))
        return {"name": a["name"], "kind": a["kind"], "at": tuple(a["at"]), "size": tuple(a["size"]), "ceiling": a["ceiling"],
                "doors": [tuple(d) for d in a["doors"]], "fill": [(tuple(at), tuple(size)) for at, size in a["fill"]]}

    # ---------------------------------------------------------------- planned and built
    def bounds(ob):
        points = [ob.matrix_world @ api.Vector(c) for c in ob.bound_box]
        return [(min(p[i] for p in points), max(p[i] for p in points)) for i in range(3)]

    def unseen(ob):
        """The slope over stairs that only players feel: it is no part of the room."""
        mats = [m for m in ob.data.materials if m]
        return bool(mats) and all(CLIP in str(m.get("vmat", "")) for m in mats)

    def inside(ob, point):
        if len(ob.data.vertices) != 8 or abs(ob.matrix_world.determinant()) < 1e-9:
            return False        # only plain blocks fill the whole of their box
        p = ob.matrix_world.inverted() @ api.Vector(point)
        return all(min(c[i] for c in ob.bound_box) < p[i] < max(c[i] for c in ob.bound_box) for i in range(3))

    def contents():
        """(what it is, x, y) for the spawns and zones in the map."""
        out = []
        for ob in api.collection().all_objects:
            cls, what = api.kind_of(ob), None
            if cls in api.TEAM_OF:
                what = api.TEAM_OF[cls][0] + " spawns"
            elif cls == "func_buyzone":
                what = {"2": "T", "3": "CT"}.get(str(ob.get("cs2_TeamNum")), "?") + " buy zone"
            elif cls == "func_bomb_target":
                what = "bomb site " + ("B" if str(ob.get("cs2_bomb_site_designation")) == "1" else "A")
            if what:
                out.append((what, ob.matrix_world.translation[0], ob.matrix_world.translation[1]))
        return out

    def compare(sent):
        bpy.context.view_layer.update()
        parts = {}
        for ob in api.collection().all_objects:
            if ob.type == "MESH" and not api.kind_of(ob) and not unseen(ob):
                parts.setdefault(same(ob.get("reach_part") or ob.name), []).append((ob, bounds(ob)))
        solid = [pair for obs in parts.values() for pair in obs]
        floors = {part: b for part, obs in parts.items() for ob, b in obs if "_floor" in ob.name.lower()}
        planned, things, out = {same(a["name"]) for a in sent["areas"]}, contents(), []
        for a in sent["areas"]:
            (x, y, z), (w, d), high = a["at"], a["outer"], a["size"][2]
            rect = [(x - w / 2, x + w / 2), (y - d / 2, y + d / 2)]
            mine = parts.get(same(a["name"]))
            if not mine:
                notes = []
                for part, b in floors.items():
                    s = shared(rect, b)
                    if part not in planned and min(s) > 0 and s[0] * s[1] > w * d / 2 and abs(b[2][1] - z) < 72:
                        notes.append(f"a room called {part} stands there")
                out.append({"name": a["name"], "state": "not built", "notes": notes})
                continue
            whole = [(min(b[i][0] for _, b in mine), max(b[i][1] for _, b in mine)) for i in range(3)]
            (bx, by), (bw, bd) = [sum(whole[i]) / 2 for i in (0, 1)], [whole[i][1] - whole[i][0] for i in (0, 1)]
            top = next((b[2][1] for ob, b in mine if "_floor" in ob.name.lower()), min(b[2][1] for _, b in mine))
            roof = next((b[2][0] for ob, b in mine if "_ceiling" in ob.name.lower()), None)
            off = []
            if max(abs(bw - w), abs(bd - d)) > NEAR:
                off.append(f"it is {bw:.0f} x {bd:.0f}, planned {w:.0f} x {d:.0f}")
            if max(abs(bx - x), abs(by - y)) > NEAR:
                off.append(f"its middle is at ({bx:.0f}, {by:.0f}), planned ({x:.0f}, {y:.0f})")
            if abs(top - z) > NEAR:
                off.append(f"its floor is at {top:.0f}, planned {z:.0f}")
            tall = (whole[2][1] if roof is None else roof) - top
            if abs(tall - high) > NEAR:
                off.append(f"it is {tall:.0f} high, planned {high:.0f}")
            if (roof is not None) != a["ceiling"]:
                off.append("it has no ceiling" if a["ceiling"] else "it has a ceiling, planned open to the sky")
            todo = []
            if not off:         # in a room that lies elsewhere the openings do too
                for h in a["holes"]:
                    hit = next((ob for ob, _ in solid if inside(ob, h["at"])), None)
                    if hit:
                        off.append(f"the {h['kind']} to {h['to']} is closed by {hit.name}")
                for c in a["climbs"]:
                    spot = [(m - s / 2, m + s / 2) for m, s in zip(c["at"][:2], c["size"][:2])] + [(c["at"][2], c["at"][2] + c["size"][2])]
                    there = (shared(spot, b) for ob, b in solid if ob not in [m for m, _ in mine])
                    if not any(min(s) > 1 and s[0] * s[1] > c["size"][0] * c["size"][1] / 4 for s in there):
                        todo.append(f"the {c['kind']} to {c['to']}")
            todo += [what for what in HOLDS.get(a["kind"], ())
                     if not any(t == what and rect[0][0] < tx < rect[0][1] and rect[1][0] < ty < rect[1][1] for t, tx, ty in things)]
            out.append({"name": a["name"], "state": "differs" if off else "built", "notes": off + (["still missing: " + ", ".join(todo)] if todo else [])})
        return {"areas": out, "extra": sorted(p for p in floors if p not in planned)}

    def op_plan(a):
        """show (with replace), compare, or nothing: the plan this Blender file holds."""
        if a.get("show"):
            return show(a["show"], bool(a.get("replace")))
        if a.get("compare"):
            return compare(a["compare"])
        have = stored()
        return {"plan": have["plan"] if have else None}

    return {"steps": {"plan_area": plan_area}, "ops": {"plan": op_plan}, "warn": []}
