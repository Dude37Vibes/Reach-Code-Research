using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;

namespace ReachCode
{
    /// <summary>map_plan: the layout of a map as data and as a picture from above, agreed with the user before anything is built.
    /// Needs no Blender. The plan is kept in the project folder (map-plan.json); once agreed, Blender gets a copy as flat outlines.
    /// Areas are rectangles with their walls included, so neighbours share an edge.</summary>
    public static class MapPlan
    {
        public const string FileName = "map-plan.json";
        const double Wall = 16, Step = 18, Speed = 250;     // Speed: units a second, running with the knife out
        const int MaxAreas = 80, MaxLinks = 160;

        class Area
        {
            public string Name, Kind;
            public double X, Y, W, D, Floor, Height;
            public double X0 { get { return X - W / 2; } }
            public double X1 { get { return X + W / 2; } }
            public double Y0 { get { return Y - D / 2; } }
            public double Y1 { get { return Y + D / 2; } }
        }

        class Link
        {
            public string Name, Kind;
            public Area A, B;
            public double Width;
            public double[] At;
            // worked out by Place
            public double X, Y, Got;                        // the middle of the opening, and how wide it can really be
            public char Side;                               // the side of A it is in: n e s w, or 'v' for one above the other
            public bool Touches;
            public bool Both = true, Passable = true;       // Both false: only from the higher area down
            public bool From(Area a) { return Passable && (Both || a == High); }
            public Area High { get { return A.Floor >= B.Floor ? A : B; } }
            public Area Other(Area a) { return a == A ? B : A; }
        }

        class Plan
        {
            public string Id = Text.RandomId(8);
            public bool Agreed;
            public List<Area> Areas = new List<Area>();
            public List<Link> Links = new List<Link>();
            public Area Find(string name) { return Areas.FirstOrDefault(a => Same(a.Name, name)); }
        }

        class Way { public double Length; public List<PointF> Points; }

        class KindInfo
        {
            public string Id, Label;
            public Color Fill;
            public KindInfo(string id, string label, int r, int g, int b) { Id = id; Label = label; Fill = Color.FromArgb(r, g, b); }
        }

        // the same colours as in map_view where it has one
        static readonly KindInfo[] Kinds = {
            new KindInfo("t_spawn", "T spawn", 255, 178, 92), new KindInfo("ct_spawn", "CT spawn", 120, 170, 255),
            new KindInfo("site_a", "Site A", 244, 110, 110), new KindInfo("site_b", "Site B", 200, 125, 232),
            new KindInfo("mid", "Mid", 240, 222, 110), new KindInfo("room", "Room", 205, 205, 205),
            new KindInfo("corridor", "Corridor", 226, 208, 186), new KindInfo("outside", "Outside", 168, 214, 160) };

        static readonly KindInfo[] LinkKinds = {
            new KindInfo("door", "Door", 120, 70, 20), new KindInfo("open", "Open", 60, 60, 60), new KindInfo("stairs", "Stairs", 0, 130, 120),
            new KindInfo("ramp", "Ramp", 20, 140, 40), new KindInfo("window", "Window (no way through)", 0, 150, 220), new KindInfo("drop", "Drop (one way down)", 200, 0, 120) };

        // ---------------------------------------------------------------- the tool
        public static ToolResult Call(Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            string file;
            var from = MapProject.PlanFiles(project, stopped, out file);      // per map: a project has a plan of its own
            bool fresh = Json.Bool(a, "start_over", false), agree = Json.Bool(a, "agreed", false), compare = Json.Bool(a, "compare", false);
            bool changes = fresh || Items(a, "areas").Count + Items(a, "connections").Count + Items(a, "remove").Count > 0;
            var say = new List<string>();
            Plan p = null;
            if (!fresh)
            {
                string broken;
                p = Load(from, out broken);
                if (broken != null) return ToolResult.Err(Path.GetFileName(from) + " in the project folder can't be used as a plan: " + broken + " Nothing was changed. It can be put right by hand; start_over true keeps a copy of it and begins a new plan.");
                if (p == null && !changes)
                {
                    p = FromBlender(stopped);
                    if (p == null) return ToolResult.Ok("There is no plan in this project yet. Ask the user for the layout they have in mind, or for a sketch, and send it as areas and connections.");
                    Save(file, p);
                    say.Add("This project had no plan file, so the plan was taken from the Blender file that is open.");
                }
            }
            if (p == null) p = new Plan();
            if (changes)
            {
                var before = Write(p);
                var wrong = Merge(p, a);
                if (wrong.Count > 0) return ToolResult.Err("Nothing was changed. " + string.Join(" ", wrong.Take(6)) + (wrong.Count > 6 ? " And " + (wrong.Count - 6) + " more." : ""));
                if (fresh && File.Exists(file))
                {
                    var keep = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps", "backups")), "map-plan-" + DateTime.Now.ToString("yyyyMMdd-HHmmss", CultureInfo.InvariantCulture) + ".json");
                    File.Copy(file, keep, true);
                    say.Add("The plan that was there is kept as " + keep + ".");
                }
                if (fresh || Write(p) != before)
                {
                    if (p.Agreed) say.Add("The plan has changed, so it is no longer the agreed one. Blender keeps the last agreed outlines until the user agrees to this one.");
                    p.Agreed = false;
                    Save(file, p);
                }
            }
            if (p.Areas.Count == 0) return ToolResult.Ok(string.Join(" ", say.Concat(new[] { "The plan is empty now. Send areas." })));
            foreach (var l in p.Links) Place(l);
            if (agree && changes) say.Add("It was NOT marked as agreed: the user has to see the changed plan first. Show it, and send agreed true alone once they say yes.");
            else if (agree)
            {
                p.Agreed = true;
                Save(file, p);
                if (MapBuilder.Link() == null) say.Add("Agreed. The outlines appear in Blender when map_start has opened it.");
                else
                    try { MapBuilder.Ask("plan", Json.D("show", ForBlender(p), "replace", true), 30, stopped); say.Add("Agreed. The areas are in Blender as flat outlines (collection Plan, never exported)."); }
                    catch (OperationCanceledException) { throw; }
                    catch (Exception e) { say.Add("Agreed, but Blender didn't take the outlines: " + e.Message); }
                say.Add("Now ask the user which area to build first. Build one at a time with plan_area(name) in map_run, and only the one they ask for.");
            }
            Dictionary<string, object> built = null;
            if (compare)
            {
                if (MapBuilder.Link() == null) return ToolResult.Err("Blender isn't open, so the plan can't be compared with the map. Use map_start first.");
                built = MapBuilder.Ask("plan", Json.D("compare", ForBlender(p)), 30, stopped);
                say.Add(Compared(built));
            }
            var ways = Routes(p);
            say.Add("Plan: " + p.Areas.Count + " area(s), " + p.Links.Count + " connection(s), " + (p.Agreed ? "agreed by the user" : "not agreed yet") + "; kept in " + Path.GetFileName(file) + ".");
            if (ways.Count > 0) say.Add("Routes, straight from middle to middle, running with the knife out: " + string.Join("; ", ways.Select(w => w.Key + " " + Long(w.Value))) + ".");
            var look = Remarks(p);
            if (look.Count > 0) say.Add("Remarks:\n- " + string.Join("\n- ", look.Take(14)) + (look.Count > 14 ? "\n- and " + (look.Count - 14) + " more" : ""));
            if (!changes && !agree && !compare) say.Add("The plan as data:\n" + Data(p));
            if (!p.Agreed) say.Add("Next: tell the user the remarks in plain words and ask what to change. Send only the areas that change. When they agree, send agreed true alone.");
            return ToolResult.Ok(string.Join("\n", say) + "\nThe plan from above, +y is up:\ndata:image/png;base64," + Convert.ToBase64String(Draw(p, built)));
        }

        /// <summary>After map_start: says that the project has a plan, and puts an agreed one into Blender if it isn't there. Never spoils the start.</summary>
        public static ToolResult AfterStart(ToolResult r, string project, Func<bool> stopped)
        {
            if (r.IsError) return r;
            try
            {
                string broken;
                string mine;
                var p = Load(MapProject.PlanFiles(project, stopped, out mine), out broken);
                if (p == null)
                {
                    if (broken == null && FromBlender(stopped) != null) r.Text += "\nThis Blender file holds a plan of the map. map_plan without arguments shows it.";
                    return r;
                }
                if (p.Areas.Count == 0) return r;
                r.Text += "\nThis project has a plan of the map (" + p.Areas.Count + " areas, " + (p.Agreed ? "agreed" : "not agreed yet") + "). map_plan without arguments shows it.";
                if (!p.Agreed) return r;
                foreach (var l in p.Links) Place(l);
                if (Json.Bool(MapBuilder.Ask("plan", Json.D("show", ForBlender(p)), 30, stopped), "other", false))
                    r.Text += " Blender holds the outlines of another plan; they were left alone. Ask the user whether the right file is open.";
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { Log.W("map plan: " + e.Message); }
            return r;
        }

        static Plan FromBlender(Func<bool> stopped)
        {
            if (MapBuilder.Link() == null) return null;
            try
            {
                var d = Json.Sub(MapBuilder.Ask("plan", Json.D(), 15, stopped), "plan");
                string broken;
                var p = d == null ? null : Read(d, out broken);
                return p != null && p.Areas.Count > 0 ? p : null;
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { Log.W("map plan: " + e.Message); return null; }
        }

        static string Compared(Dictionary<string, object> r)
        {
            var by = Json.Arr(r, "areas").OfType<Dictionary<string, object>>().ToList();
            Func<string, string> names = s => { var l = by.Where(x => Json.Str(x, "state") == s).Select(x => Json.Str(x, "name")).ToList(); return l.Count == 0 ? "none" : string.Join(", ", l); };
            var notes = by.Where(x => Json.Arr(x, "notes").Count > 0).Select(x => "\n- " + Json.Str(x, "name") + ": " + string.Join("; ", Json.Arr(x, "notes").Select(Convert.ToString)));
            var extra = Json.Arr(r, "extra").Select(Convert.ToString).ToList();
            return "Compared with the map in Blender. Built as planned: " + names("built") + ". Built but different: " + names("differs") + ". Not built: " + names("not built") + "." +
                   string.Concat(notes) + (extra.Count > 0 ? "\nRooms in the map that aren't in the plan: " + string.Join(", ", extra) + "." : "");
        }

        // ---------------------------------------------------------------- the plan as data
        static string Norm(string s) { return Regex.Replace(s ?? "", @"[\s_\-]+", " ").Trim().ToLowerInvariant(); }
        static bool Same(string a, string b) { return Norm(a) == Norm(b); }
        static string N(double v) { return (Math.Round(v * 10) / 10).ToString("0.#", CultureInfo.InvariantCulture); }
        static string Long(Way w) { return N(Math.Round(w.Length / 10) * 10) + " units, about " + N(Math.Round(w.Length / Speed)) + " s"; }

        /// <summary>A list argument. A model sometimes sends the list as text, or a single thing without the list around it.</summary>
        static List<object> Items(Dictionary<string, object> a, string key)
        {
            object v;
            if (a == null || !a.TryGetValue(key, out v) || v == null) return new List<object>();
            var s = v as string;
            if (s != null)
            {
                if (s.Trim().Length == 0) return new List<object>();
                if (!s.TrimStart().StartsWith("[") && !s.TrimStart().StartsWith("{")) return new List<object> { s };
                try { v = Json.Read(s); } catch { return new List<object> { s }; }
            }
            if (v is Dictionary<string, object>) return new List<object> { v };
            var e = v as System.Collections.IEnumerable;
            return e == null || v is string ? new List<object> { v } : e.Cast<object>().ToList();
        }

        /// <summary>Two or three whole numbers: [0, 64], "0, 64" or "1024x768". Null when the key is missing.</summary>
        static double[] Numbers(Dictionary<string, object> d, string key, string who, List<string> wrong)
        {
            object v;
            if (!d.TryGetValue(key, out v) || v == null) return null;
            var parts = v is string ? Regex.Split(((string)v).Trim('[', ']', '(', ')', ' '), @"\s*[,x]\s*|\s+").Cast<object>().ToList() : Json.Arr(d, key);
            var got = new List<double>();
            foreach (var o in parts) { double n; got.Add(Number(o, out n) ? n : double.NaN); }
            if (got.Count < 2 || got.Count > 3 || got.Any(double.IsNaN)) { wrong.Add(who + ": " + key + " must be two numbers, like [512, 768]."); return null; }
            return got.ToArray();
        }

        static bool Number(object o, out double n)
        {
            n = 0;
            if (o == null || o is bool) return false;
            if (!double.TryParse(Convert.ToString(o, CultureInfo.InvariantCulture), NumberStyles.Float, CultureInfo.InvariantCulture, out n)) return false;
            if (double.IsNaN(n) || Math.Abs(n) > 100000) return false;
            n = Math.Round(n);
            return true;
        }

        static double? One(Dictionary<string, object> d, string key, string who, List<string> wrong)
        {
            object v; double n;
            if (!d.TryGetValue(key, out v) || v == null) return null;
            if (Number(v, out n)) return n;
            wrong.Add(who + ": " + key + " must be a number.");
            return null;
        }

        static string KindOf(string s)
        {
            var k = Norm(s).Replace(' ', '_');
            switch (k)
            {
                case "t": case "tspawn": case "spawn_t": return "t_spawn";
                case "ct": case "ctspawn": case "spawn_ct": return "ct_spawn";
                case "a": case "a_site": case "bombsite_a": case "bomb_a": return "site_a";
                case "b": case "b_site": case "bombsite_b": case "bomb_b": return "site_b";
                case "middle": return "mid";
                case "hall": case "hallway": case "connector": case "tunnel": return "corridor";
                case "outdoor": case "outdoors": case "courtyard": case "yard": return "outside";
            }
            return Kinds.Any(x => x.Id == k) ? k : null;
        }

        static string LinkKindOf(string s)
        {
            var k = Norm(s);
            if (k == "doorway") k = "door";
            if (k == "opening") k = "open";
            if (k == "stair") k = "stairs";
            return k == "none" || LinkKinds.Any(x => x.Id == k) ? k : null;
        }

        static bool GoodName(string s) { return s != null && Regex.IsMatch(s, @"\A\w[\w \-'.]{0,29}\z"); }

        /// <summary>Puts what was sent into the plan. Returns what is wrong; then the plan must not be saved.</summary>
        static List<string> Merge(Plan p, Dictionary<string, object> a)
        {
            var wrong = new List<string>();
            foreach (var o in Items(a, "remove"))
            {
                var name = Convert.ToString(o, CultureInfo.InvariantCulture);
                var area = p.Find(name);
                if (area != null) { p.Areas.Remove(area); p.Links.RemoveAll(l => l.A == area || l.B == area); }
                else if (p.Links.RemoveAll(l => l.Name != null && Same(l.Name, name)) == 0) wrong.Add("remove: nothing in the plan is called " + name + ".");
            }
            foreach (var o in Items(a, "areas")) MergeArea(p, o as Dictionary<string, object>, wrong);
            foreach (var o in Items(a, "connections")) MergeLink(p, o as Dictionary<string, object>, wrong);
            if (p.Areas.Count > MaxAreas || p.Links.Count > MaxLinks) wrong.Add("A plan can hold " + MaxAreas + " areas and " + MaxLinks + " connections.");
            return wrong;
        }

        static void MergeArea(Plan p, Dictionary<string, object> d, List<string> wrong)
        {
            var name = Json.Str(d, "name", "").Trim();
            if (d == null || !GoodName(name)) { wrong.Add("Each area needs a name of at most 30 letters, numbers and spaces."); return; }
            var area = p.Find(name);
            bool isNew = area == null;
            if (isNew) area = new Area { Name = name };
            int faults = wrong.Count;
            var kind = Json.Str(d, "kind");
            if (kind != null && (area.Kind = KindOf(kind)) == null) wrong.Add(name + ": kind must be one of " + string.Join(", ", Kinds.Select(k => k.Id)) + ".");
            var at = Numbers(d, "at", name, wrong);
            var size = Numbers(d, "size", name, wrong);
            if (isNew && wrong.Count == faults && (kind == null || at == null || size == null)) { wrong.Add(name + " is not in the plan yet, so it needs kind, at and size. In the plan: " + Names(p) + "."); return; }
            if (at != null) { area.X = at[0]; area.Y = at[1]; if (at.Length > 2) area.Floor = at[2]; }
            if (size != null) { area.W = size[0]; area.D = size[1]; if (size.Length > 2) area.Height = size[2]; }
            area.Floor = One(d, "floor", name, wrong) ?? area.Floor;
            area.Height = One(d, "height", name, wrong) ?? area.Height;
            if (area.Height == 0) area.Height = area.Kind == "outside" ? 384 : 192;
            if (wrong.Count == faults)
            {
                if (area.W < 96 || area.D < 96 || area.W > 16384 || area.D > 16384) wrong.Add(name + ": size must be from 96 to 16384 each way (its walls take 32 of it).");
                if (area.Height < 80 || area.Height > 8192) wrong.Add(name + ": height must be from 80 to 8192; a player is 72 tall.");
                if (Math.Abs(area.X) + area.W / 2 > 16000 || Math.Abs(area.Y) + area.D / 2 > 16000 || area.Floor < -16000 || area.Floor + area.Height > 16000)
                    wrong.Add(name + " reaches out of the space a map can have (16000 units each way from the middle).");
            }
            var rename = Json.Str(d, "rename", "").Trim();
            if (rename.Length > 0)
            {
                var other = p.Find(rename);
                if (!GoodName(rename) || (other != null && other != area)) wrong.Add(name + " can't be renamed to " + rename + ": the name is taken or has signs that can't be used.");
                else area.Name = rename;
            }
            if (isNew) p.Areas.Add(area);
        }

        static void MergeLink(Plan p, Dictionary<string, object> d, List<string> wrong)
        {
            if (d == null) { wrong.Add("Each connection needs from and to, the names of two areas."); return; }
            var name = Json.Str(d, "name", "").Trim();
            string from = Json.Str(d, "from"), to = Json.Str(d, "to");
            var who = "Connection " + (name.Length > 0 ? name : (from ?? "?") + " to " + (to ?? "?"));
            if (name.Length > 0 && !GoodName(name)) { wrong.Add(who + ": that name has signs that can't be used."); return; }
            var link = name.Length > 0 ? p.Links.FirstOrDefault(l => l.Name != null && Same(l.Name, name)) : null;
            Area x = null, y = null;
            if (from != null || to != null || link == null)
            {
                x = p.Find(from); y = p.Find(to);
                if (x == null || y == null || x == y) { wrong.Add(who + ": from and to must be the names of two areas. In the plan: " + Names(p) + "."); return; }
            }
            if (link == null && name.Length == 0) link = p.Links.FirstOrDefault(l => l.Name == null && ((l.A == x && l.B == y) || (l.A == y && l.B == x)));
            bool isNew = link == null;
            if (isNew) link = new Link { Name = name.Length > 0 ? name : null, Kind = "door" };
            if (x != null) { link.A = x; link.B = y; }
            var kind = Json.Str(d, "kind");
            if (kind != null)
            {
                var k = LinkKindOf(kind);
                if (k == null) { wrong.Add(who + ": kind must be door, open, stairs, ramp, window or drop, or none to take it away."); return; }
                if (k == "none")
                {
                    if (isNew) wrong.Add(who + " is not in the plan, so it can't be taken away."); else p.Links.Remove(link);
                    return;
                }
                link.Kind = k;
            }
            var width = One(d, "width", who, wrong);
            if (width != null && (width < 32 || width > 8192)) wrong.Add(who + ": width must be from 32 (one player) to 8192.");
            link.Width = width ?? (link.Width > 0 ? link.Width : link.Kind == "door" || link.Kind == "window" ? 64 : 128);
            link.At = Numbers(d, "at", who, wrong) ?? link.At;
            if (isNew) p.Links.Add(link);
        }

        static string Names(Plan p) { return p.Areas.Count == 0 ? "nothing yet" : string.Join(", ", p.Areas.Select(a => a.Name)); }

        static Dictionary<string, object> Row(Area a) { return Json.D("name", a.Name, "kind", a.Kind, "at", new[] { a.X, a.Y }, "size", new[] { a.W, a.D }, "floor", a.Floor, "height", a.Height); }
        static Dictionary<string, object> Row(Link l)
        {
            var d = Json.D("from", l.A.Name, "to", l.B.Name, "kind", l.Kind, "width", l.Width);
            if (l.Name != null) d["name"] = l.Name;
            if (l.At != null) d["at"] = new[] { l.At[0], l.At[1] };
            return d;
        }

        static string Data(Plan p)
        {
            return "\"areas\": [\n" + string.Join(",\n", p.Areas.Select(a => Json.Write(Row(a)))) + "],\n\"connections\": [\n" + string.Join(",\n", p.Links.Select(l => Json.Write(Row(l)))) + "]";
        }
        static string Write(Plan p) { return "{\"reach_plan\": 1, \"id\": " + Json.Write(p.Id) + ", \"agreed\": " + (p.Agreed ? "true" : "false") + ",\n" + Data(p) + "}\n"; }
        static void Save(string file, Plan p) { Text.Replace(file, Write(p)); }

        static Plan Load(string file, out string broken)
        {
            broken = null;
            if (!File.Exists(file)) return null;
            Dictionary<string, object> d = null;
            try { d = Json.Obj(Text.Read(file)); } catch (ArgumentException) { } catch (InvalidOperationException) { }
            if (d == null) { broken = "it isn't valid JSON."; return null; }
            return Read(d, out broken);
        }

        static Plan Read(Dictionary<string, object> d, out string broken)
        {
            broken = null;
            if (!d.ContainsKey("reach_plan")) { broken = "Reach didn't write it."; return null; }
            var p = new Plan { Agreed = Json.Bool(d, "agreed", false) };
            p.Id = Json.Str(d, "id", p.Id);
            var wrong = Merge(p, Json.D("areas", Json.Arr(d, "areas"), "connections", Json.Arr(d, "connections")));
            if (wrong.Count == 0) return p;
            broken = wrong[0];
            return null;
        }

        // ---------------------------------------------------------------- where the openings are
        static double GapX(Link l) { return Math.Max(l.A.X0, l.B.X0) - Math.Min(l.A.X1, l.B.X1); }
        static double GapY(Link l) { return Math.Max(l.A.Y0, l.B.Y0) - Math.Min(l.A.Y1, l.B.Y1); }

        static void Place(Link l)
        {
            Area a = l.A, b = l.B;
            double gapX = GapX(l), gapY = GapY(l);
            double? wantX = null, wantY = null;
            if (l.At != null) { wantX = l.At[0]; wantY = l.At[1]; }
            l.Both = l.Kind != "drop";
            l.Passable = l.Kind != "window";
            double lowX = Math.Max(a.X0, b.X0) + Wall, highX = Math.Min(a.X1, b.X1) - Wall, lowY = Math.Max(a.Y0, b.Y0) + Wall, highY = Math.Min(a.Y1, b.Y1) - Wall;
            if (gapX < -1 && gapY < -1)      // one above the other, or the same space by mistake
            {
                l.Side = 'v'; l.Touches = true; l.Got = l.Width;
                l.X = Fit(wantX, lowX, highX, l.Width);
                l.Y = Fit(wantY, lowY, highY, l.Width);
                return;
            }
            bool across = gapX >= gapY;      // the shared wall runs along y
            double low = across ? lowY : lowX, high = across ? highY : highX;
            l.Touches = Math.Max(gapX, gapY) <= 1 && high - low >= 32;
            l.Got = Math.Max(0, Math.Min(l.Width, high - low));
            double along = Fit(across ? wantY : wantX, low, high, l.Got);
            if (across) { l.Side = b.X > a.X ? 'e' : 'w'; l.Y = along; l.X = b.X > a.X ? (a.X1 + b.X0) / 2 : (a.X0 + b.X1) / 2; }
            else { l.Side = b.Y > a.Y ? 'n' : 's'; l.X = along; l.Y = b.Y > a.Y ? (a.Y1 + b.Y0) / 2 : (a.Y0 + b.Y1) / 2; }
        }

        static double Fit(double? wanted, double low, double high, double width)
        {
            if (wanted == null || high - low <= width) return (low + high) / 2;
            return Math.Max(low + width / 2, Math.Min(high - width / 2, wanted.Value));
        }

        static char Facing(char side) { return side == 'n' ? 's' : side == 's' ? 'n' : side == 'e' ? 'w' : side == 'w' ? 'e' : 'v'; }
        static string SideName(char side) { return side == 'n' ? "north" : side == 's' ? "south" : side == 'e' ? "east" : "west"; }

        /// <summary>Bottom and top of the opening, in map heights. False when one of the two ceilings is in the way.</summary>
        static bool Opening(Link l, out double bottom, out double top)
        {
            double floor = Math.Max(l.A.Floor, l.B.Floor), roof = Math.Min(l.A.Floor + l.A.Height, l.B.Floor + l.B.Height);
            bottom = l.Kind == "window" ? floor + 40 : floor;
            double tall = l.Kind == "window" ? 48 : l.Kind == "open" ? 8192 : l.Kind == "stairs" || l.Kind == "ramp" ? 128 : 112;
            top = Math.Min(bottom + tall, roof);
            return top - bottom >= (l.Kind == "window" ? 16 : 72);
        }

        /// <summary>What Blender's side needs of the plan: for each area what room() takes, worked out here so that it is worked out once.</summary>
        static Dictionary<string, object> ForBlender(Plan p)
        {
            var areas = new List<object>();
            foreach (var a in p.Areas)
            {
                var doors = new List<object>(); var fill = new List<object>(); var holes = new List<object>(); var climbs = new List<object>(); var says = new List<string>();
                foreach (var l in p.Links.Where(x => x.A == a || x.B == a))
                {
                    var o = l.Other(a);
                    double rise = o.Floor - a.Floor, bottom, top;
                    var what = l.Kind + " to " + o.Name;
                    if (l.Side == 'v') { says.Add(what + ", which is " + (rise > 0 ? "above" : "below") + " it, at (" + N(l.X) + ", " + N(l.Y) + "): needs a hole in the floor between them"); continue; }
                    if (!l.Touches || !Opening(l, out bottom, out top)) { says.Add(what + " can't be made as planned: see the remarks of map_plan"); continue; }
                    var side = l.A == a ? l.Side : Facing(l.Side);
                    bool across = side == 'e' || side == 'w';
                    double along = across ? l.Y - a.Y : l.X - a.X, sill = bottom - a.Floor;
                    double wx = across ? (side == 'e' ? a.X1 - Wall / 2 : a.X0 + Wall / 2) : l.X, wy = across ? l.Y : (side == 'n' ? a.Y1 - Wall / 2 : a.Y0 + Wall / 2);
                    doors.Add(new object[] { side.ToString(), along, l.Got, top - a.Floor });
                    if (sill >= 1) fill.Add(new object[] { new[] { wx, wy, a.Floor }, across ? new[] { Wall, l.Got, sill } : new[] { l.Got, Wall, sill } });
                    holes.Add(Json.D("to", o.Name, "kind", l.Kind, "at", new[] { wx, wy, (bottom + Math.Min(top, bottom + 72)) / 2 }));
                    var climb = rise >= 1 && (l.Kind == "stairs" || l.Kind == "ramp") ? Climb(a, l, side, rise) : null;
                    if (climb != null) climbs.Add(climb);
                    says.Add(what + " in the " + SideName(side) + " wall at (" + N(l.X) + ", " + N(l.Y) + "), " + N(l.Got) + " wide" +
                             (climb != null ? "; still to build in this area: " + Json.Str(climb, "call") : rise > 0 ? "; it lies " + N(rise) + " higher" : rise < 0 ? "; it lies " + N(-rise) + " lower" : ""));
                }
                var c = ColorOf(a);
                areas.Add(Json.D("name", a.Name, "kind", a.Kind, "at", new[] { a.X, a.Y, a.Floor }, "size", new[] { a.W - 2 * Wall, a.D - 2 * Wall, a.Height }, "outer", new[] { a.W, a.D },
                    "ceiling", a.Kind != "outside", "doors", doors, "fill", fill, "holes", holes, "climbs", climbs, "links", says, "color", new[] { c.R / 255.0, c.G / 255.0, c.B / 255.0 }));
            }
            return Json.D("plan", Json.Obj(Write(p)), "areas", areas);
        }

        /// <summary>The stairs or ramp in the lower area that end at the opening, as the call that builds them, or null when there is no room.</summary>
        static Dictionary<string, object> Climb(Area a, Link l, char side, double rise)
        {
            bool across = side == 'e' || side == 'w';
            double length = Math.Min(2 * rise, (across ? a.W : a.D) - 2 * Wall), back = Wall + length / 2;
            if (length < rise) return null;
            double x = side == 'e' ? a.X1 - back : side == 'w' ? a.X0 + back : l.X, y = side == 'n' ? a.Y1 - back : side == 's' ? a.Y0 + back : l.Y;
            double sx = across ? length : l.Got, sy = across ? l.Got : length;
            return Json.D("to", l.Other(a).Name, "kind", l.Kind, "at", new[] { x, y, a.Floor }, "size", new[] { sx, sy, rise }, "call",
                l.Kind + "(" + Json.Write(a.Name + " to " + l.Other(a).Name) + ", at=(" + N(x) + ", " + N(y) + ", " + N(a.Floor) + "), size=(" + N(sx) + ", " + N(sy) + ", " + N(rise) + "), up='" + side + "')");
        }

        // ---------------------------------------------------------------- routes and remarks
        static double Far(double x, double y, double x2, double y2) { return Math.Sqrt((x - x2) * (x - x2) + (y - y2) * (y - y2)); }

        /// <summary>The shortest way from the middle of one area through the openings to the middle of another, or null.</summary>
        static Way Route(Plan p, Area from, Area to, Area without = null)
        {
            if (from == without || to == without) return null;
            int n = p.Links.Count * 2;       // state 2i: came through link i into its A; 2i+1: into its B
            var dist = Enumerable.Repeat(double.MaxValue, n).ToArray();
            var prev = Enumerable.Repeat(-1, n).ToArray();
            var done = new bool[n];
            Action<Area, double, double, double, int> spread = (area, x, y, d, came) =>
            {
                for (int i = 0; i < p.Links.Count; i++)
                {
                    var l = p.Links[i];
                    if ((l.A != area && l.B != area) || !l.From(area) || l.Other(area) == without) continue;
                    int s = l.A == area ? 2 * i + 1 : 2 * i;
                    double nd = d + Far(l.X, l.Y, x, y);
                    if (nd < dist[s]) { dist[s] = nd; prev[s] = came; }
                }
            };
            spread(from, from.X, from.Y, 0, -1);
            int best = -1; double length = double.MaxValue;
            while (true)
            {
                int s = -1;
                for (int i = 0; i < n; i++) if (!done[i] && dist[i] < double.MaxValue && (s < 0 || dist[i] < dist[s])) s = i;
                if (s < 0 || dist[s] >= length) break;
                done[s] = true;
                var l = p.Links[s / 2];
                var inside = s % 2 == 0 ? l.A : l.B;
                if (inside == to)
                {
                    double total = dist[s] + Far(l.X, l.Y, to.X, to.Y);
                    if (total < length) { length = total; best = s; }
                }
                else spread(inside, l.X, l.Y, dist[s], s);
            }
            if (best < 0) return null;
            var points = new List<PointF> { new PointF((float)to.X, (float)to.Y) };
            for (int s = best; s >= 0; s = prev[s]) points.Add(new PointF((float)p.Links[s / 2].X, (float)p.Links[s / 2].Y));
            points.Add(new PointF((float)from.X, (float)from.Y));
            points.Reverse();
            return new Way { Length = length, Points = points };
        }

        static Area First(Plan p, string kind) { return p.Areas.FirstOrDefault(a => a.Kind == kind); }

        /// <summary>"T to site A" and so on, for each pair that can be walked.</summary>
        static Dictionary<string, Way> Routes(Plan p)
        {
            var r = new Dictionary<string, Way>();
            foreach (var t in new[] { "t", "ct" })
                foreach (var s in new[] { "a", "b" })
                {
                    Area from = First(p, t + "_spawn"), to = First(p, "site_" + s);
                    var w = from == null || to == null ? null : Route(p, from, to);
                    if (w != null) r[t.ToUpperInvariant() + " to site " + s.ToUpperInvariant()] = w;
                }
            return r;
        }

        static List<string> Remarks(Plan p)
        {
            var r = new List<string>();
            SameSpace(p, r);
            foreach (var l in p.Links) LinkRemarks(l, r);
            WallRemarks(p, r);
            foreach (var k in Kinds.Take(4))
            {
                int n = p.Areas.Count(a => a.Kind == k.Id);
                if (n == 0 && k.Id != "site_b") r.Add("There is no " + k.Label + " yet.");
                if (n > 1) r.Add("There are " + n + " areas of the kind " + k.Label + "; the routes count only the first.");
            }
            foreach (var a in p.Areas.Where(a => a.Kind == "t_spawn" || a.Kind == "ct_spawn"))
                if (Math.Max(a.W, a.D) < 384 || Math.Min(a.W, a.D) < 160) r.Add(a.Name + " is small for five players in a row and their buy zone.");
            WayRemarks(p, r);
            return r;
        }

        static void SameSpace(Plan p, List<string> r)
        {
            for (int i = 0; i < p.Areas.Count; i++)
                for (int j = 0; j < i; j++)
                {
                    Area a = p.Areas[j], b = p.Areas[i];
                    double w = Math.Min(a.X1, b.X1) - Math.Max(a.X0, b.X0), d = Math.Min(a.Y1, b.Y1) - Math.Max(a.Y0, b.Y0);
                    if (w <= 1 || d <= 1) continue;
                    Area low = a.Floor <= b.Floor ? a : b, high = low == a ? b : a;
                    double need = low.Floor + low.Height + 2 * Wall - high.Floor;      // a ceiling and a floor between them
                    if (need <= 0) continue;
                    if (high.Floor - low.Floor >= 72) r.Add(high.Name + " lies above " + low.Name + " but " + N(need) + " too low for a ceiling and a floor between them.");
                    else r.Add(a.Name + " and " + b.Name + " overlap by " + N(w) + " x " + N(d) + " units. Move or shrink one, or make them one area.");
                }
        }

        static void LinkRemarks(Link l, List<string> r)
        {
            var who = l.A.Name + " and " + l.B.Name;
            Area high = l.High, low = l.Other(high);
            double rise = high.Floor - low.Floor, bottom, top;
            if (l.Side == 'v')
            {
                if (rise >= 72 && (l.Kind == "door" || l.Kind == "open" || l.Kind == "window")) r.Add(high.Name + " lies above " + low.Name + ": connect them with stairs, a ramp or a drop, not " + l.Kind + ".");
                return;
            }
            double gap = Math.Max(GapX(l), GapY(l));
            if (gap > 1) { r.Add(who + " are connected but don't touch (" + N(gap) + " apart). Move one, or put a corridor between them."); return; }
            if (!l.Touches) { r.Add(who + " are connected but touch only at a corner or by too little for a player. Let them share more of an edge."); return; }
            if (l.Got < l.Width) r.Add("The " + l.Kind + " between " + who + " is planned " + N(l.Width) + " wide, but their shared wall has room for " + N(l.Got) + ".");
            if (!Opening(l, out bottom, out top)) r.Add("The " + l.Kind + " between " + who + " doesn't fit under the lower ceiling of the two. Make the lower one higher.");
            bool climb = l.Kind == "stairs" || l.Kind == "ramp";
            if (rise > Step && (l.Kind == "door" || l.Kind == "open")) r.Add(high.Name + " is " + N(rise) + " higher than " + low.Name + ", too high to walk up: use stairs, a ramp or a drop.");
            if (l.Kind == "drop" && rise <= Step) r.Add("The drop between " + who + " goes nowhere: their floors are at nearly the same height.");
            if (climb && rise < 1) r.Add("There " + (l.Kind == "ramp" ? "is a ramp" : "are stairs") + " between " + who + ", but their floors are at the same height.");
            if (climb && rise * 1.5 > (l.Side == 'e' || l.Side == 'w' ? low.W : low.D) - 2 * Wall)
                r.Add("The " + l.Kind + " from " + low.Name + " up to " + high.Name + " would need about " + N(rise * 1.5) + " units of length; " + low.Name + " is too short for that.");
        }

        /// <summary>Two openings in the same piece of wall.</summary>
        static void WallRemarks(Plan p, List<string> r)
        {
            foreach (var a in p.Areas)
                foreach (var side in "nesw")
                {
                    bool alongX = side == 'n' || side == 's';
                    Func<Link, double> middle = l => alongX ? l.X : l.Y;
                    var row = p.Links.Where(l => l.Touches && ((l.A == a && l.Side == side) || (l.B == a && Facing(l.Side) == side))).OrderBy(l => middle(l) - l.Got / 2).ToList();
                    for (int i = 1; i < row.Count; i++)
                    {
                        Area one = row[i - 1].Other(a), two = row[i].Other(a);
                        if (middle(row[i]) - row[i].Got / 2 > middle(row[i - 1]) + row[i - 1].Got / 2 - .01) continue;
                        if (one == two && p.Areas.IndexOf(a) > p.Areas.IndexOf(one)) continue;     // said already, from the other area
                        r.Add("In the " + SideName(side) + " wall of " + a.Name + " the openings to " + one.Name + " and " + two.Name + " overlap: give one of them another place with at.");
                    }
                }
        }

        /// <summary>Ways in and out, and how many ways lead to a site.</summary>
        static void WayRemarks(Plan p, List<string> r)
        {
            var starts = p.Areas.Where(a => a.Kind == "t_spawn" || a.Kind == "ct_spawn").ToList();
            var seen = new HashSet<Area>(starts);
            var todo = new Queue<Area>(starts);
            while (todo.Count > 0)
            {
                var a = todo.Dequeue();
                foreach (var l in p.Links) if ((l.A == a || l.B == a) && l.From(a) && seen.Add(l.Other(a))) todo.Enqueue(l.Other(a));
            }
            foreach (var a in p.Areas)
            {
                var mine = p.Links.Where(l => l.Passable && (l.A == a || l.B == a)).ToList();
                if (mine.Count == 0) { if (p.Areas.Count > 1) r.Add(a.Name + " has no way in."); }
                else if (starts.Count > 0 && !seen.Contains(a)) r.Add(a.Name + " can't be reached from a spawn.");
                else if (!mine.Any(l => l.From(a))) r.Add(a.Name + " has no way out.");
            }
            var t = First(p, "t_spawn");
            foreach (var site in new[] { First(p, "site_a"), First(p, "site_b") }.Where(s => s != null))
            {
                if (p.Links.Count(l => (l.A == site || l.B == site) && l.From(l.Other(site))) == 1) { r.Add("There is only one way into " + site.Name + "."); continue; }
                if (t == null || Route(p, t, site) == null) continue;
                var must = p.Areas.Where(a => a != t && a != site && Route(p, t, site, a) == null).Select(a => a.Name).ToList();
                if (must.Count > 0) r.Add("Every way from " + t.Name + " to " + site.Name + " goes through " + string.Join(", ", must) + ".");
            }
            var ways = Routes(p);
            foreach (var s in new[] { "site A", "site B" })
                if (ways.ContainsKey("T to " + s) && ways.ContainsKey("CT to " + s) && ways["T to " + s].Length < ways["CT to " + s].Length)
                    r.Add("The T side reaches " + s + " before the CT side.");
        }

        // ---------------------------------------------------------------- the picture
        static Color ColorOf(Area a) { return Kinds.First(k => k.Id == a.Kind).Fill; }
        static Color ColorOf(Link l) { return LinkKinds.First(k => k.Id == l.Kind).Fill; }
        static Color RouteColor(string way) { return way.StartsWith("T ") ? Color.FromArgb(205, 95, 0) : Color.FromArgb(20, 70, 200); }
        static Pen RoutePen(string way) { return new Pen(RouteColor(way), 2.4f) { LineJoin = LineJoin.Round, DashStyle = way.EndsWith("B") ? DashStyle.Dash : DashStyle.Solid }; }

        static byte[] Draw(Plan p, Dictionary<string, object> built)
        {
            const int width = 1024, left = 52, right = 14, top = 34, axis = 22;
            var ways = Routes(p);
            double x0 = p.Areas.Min(a => a.X0), x1 = p.Areas.Max(a => a.X1), y0 = p.Areas.Min(a => a.Y0), y1 = p.Areas.Max(a => a.Y1);
            double pad = Math.Max(x1 - x0, y1 - y0) * .03 + 32;
            x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
            int plotW = width - left - right;
            double scale = Math.Min(plotW / (x1 - x0), 660 / (y1 - y0));
            int plotH = (int)Math.Max(260, Math.Ceiling((y1 - y0) * scale));
            double wide = plotW / scale - (x1 - x0), high = plotH / scale - (y1 - y0);      // the room that is left, shared out
            x0 -= wide / 2; x1 += wide / 2; y0 -= high / 2; y1 += high / 2;
            var states = new Dictionary<string, string>();
            foreach (var d in Json.Arr(built, "areas").OfType<Dictionary<string, object>>()) states[Json.Str(d, "name", "")] = Json.Str(d, "state", "");
            Func<double, float> px = x => (float)(left + (x - x0) * scale);
            Func<double, float> py = y => (float)(top + (y1 - y) * scale);
            using (var bmp = new Bitmap(width, top + plotH + axis + 54 + 18 * ((ways.Count + 1) / 2), PixelFormat.Format24bppRgb))
            using (var g = Graphics.FromImage(bmp))
            using (var small = new Font("Segoe UI", 11, GraphicsUnit.Pixel))
            using (var normal = new Font("Segoe UI", 13, GraphicsUnit.Pixel))
            using (var bold = new Font("Segoe UI", 15, FontStyle.Bold, GraphicsUnit.Pixel))
            using (var ink = new SolidBrush(Color.FromArgb(30, 30, 30)))
            using (var soft = new SolidBrush(Color.FromArgb(105, 105, 105)))
            {
                g.Clear(Color.White);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
                double step = 64;
                while (step * scale < 46) step *= 2;
                g.DrawString("Map plan, from above" + (p.Agreed ? " (agreed)" : " (not agreed yet)"), bold, ink, left - 4, 7);
                var scaleText = "one square = " + N(step) + " units; +y is up (north)";
                g.DrawString(scaleText, normal, soft, width - right - g.MeasureString(scaleText, normal).Width, 9);
                using (var line = new Pen(Color.FromArgb(230, 230, 230)))
                using (var zero = new Pen(Color.FromArgb(185, 185, 185)))
                {
                    for (double x = Math.Ceiling(x0 / step) * step; x <= x1; x += step)
                    {
                        g.DrawLine(Math.Abs(x) < .5 ? zero : line, px(x), top, px(x), top + plotH);
                        var m = g.MeasureString(N(x), small);
                        if (px(x) + m.Width / 2 < width) g.DrawString(N(x), small, soft, px(x) - m.Width / 2, top + plotH + 3);
                    }
                    for (double y = Math.Ceiling(y0 / step) * step; y <= y1; y += step)
                    {
                        g.DrawLine(Math.Abs(y) < .5 ? zero : line, left, py(y), left + plotW, py(y));
                        var m = g.MeasureString(N(y), small);
                        g.DrawString(N(y), small, soft, left - m.Width - 2, py(y) - m.Height / 2);
                    }
                    g.DrawRectangle(zero, left, top, plotW, plotH);
                }
                var order = p.Areas.OrderBy(a => a.Floor).ToList();      // the lowest first
                foreach (var a in order)
                {
                    var c = ColorOf(a);
                    bool missing = states.ContainsKey(a.Name) && states[a.Name] == "not built";
                    using (var fill = new SolidBrush(Color.FromArgb(missing ? 90 : 205, c)))
                    using (var edge = new Pen(Color.FromArgb(c.R / 2, c.G / 2, c.B / 2), 2) { DashStyle = missing ? DashStyle.Dash : DashStyle.Solid })
                    {
                        g.FillRectangle(fill, px(a.X0), py(a.Y1), (float)(a.W * scale), (float)(a.D * scale));
                        g.DrawRectangle(edge, px(a.X0), py(a.Y1), (float)(a.W * scale), (float)(a.D * scale));
                    }
                }
                foreach (var l in p.Links) DrawLink(g, l, px, py, scale);
                foreach (var a in order) Label(g, a, states.ContainsKey(a.Name) ? states[a.Name] : null, px, py, scale);
                int i = 0;
                foreach (var w in ways)      // a little apart, so that all of them show where they use the same way
                {
                    float off = 4 * (i++ - (ways.Count - 1) / 2f);
                    var points = w.Value.Points.Select(q => new PointF(px(q.X) + off, py(q.Y) + off)).ToArray();
                    using (var pen = RoutePen(w.Key))
                    using (var head = new AdjustableArrowCap(4, 5)) { pen.CustomEndCap = head; g.DrawLines(pen, points); }
                }
                // what the colours and lines mean
                float lx = left, ly = top + plotH + axis + 4;
                foreach (var k in Kinds.Where(k => p.Areas.Any(a => a.Kind == k.Id)))
                {
                    using (var b = new SolidBrush(k.Fill)) g.FillRectangle(b, lx, ly + 3, 14, 12);
                    g.DrawRectangle(Pens.Gray, lx, ly + 3, 14, 12);
                    g.DrawString(k.Label, normal, ink, lx + 17, ly);
                    lx += 34 + g.MeasureString(k.Label, normal).Width;
                }
                lx = left; ly += 21;
                foreach (var k in LinkKinds.Where(k => p.Links.Any(l => l.Kind == k.Id)))
                {
                    using (var pen = new Pen(k.Fill, 5)) g.DrawLine(pen, lx, ly + 9, lx + 16, ly + 9);
                    g.DrawString(k.Label, normal, ink, lx + 19, ly);
                    lx += 36 + g.MeasureString(k.Label, normal).Width;
                }
                if (p.Links.Any(l => !l.Touches))
                {
                    using (var pen = new Pen(Color.Red, 3) { DashStyle = DashStyle.Dot }) g.DrawLine(pen, lx, ly + 9, lx + 16, ly + 9);
                    g.DrawString("Don't touch", normal, ink, lx + 19, ly);
                }
                ly += 22; i = 0;
                foreach (var w in ways)
                {
                    float x = left + i % 2 * (plotW / 2), y = ly + i / 2 * 18;
                    using (var pen = RoutePen(w.Key)) g.DrawLine(pen, x, y + 9, x + 30, y + 9);
                    g.DrawString(w.Key + ": " + Long(w.Value), normal, ink, x + 34, y);
                    i++;
                }
                using (var m = new MemoryStream()) { bmp.Save(m, ImageFormat.Png); return m.ToArray(); }
            }
        }

        static void DrawLink(Graphics g, Link l, Func<double, float> px, Func<double, float> py, double scale)
        {
            float x = px(l.X), y = py(l.Y), half = (float)Math.Max(4, l.Got * scale / 2);
            if (!l.Touches)
            {
                using (var pen = new Pen(Color.Red, 3) { DashStyle = DashStyle.Dot }) g.DrawLine(pen, px(l.A.X), py(l.A.Y), px(l.B.X), py(l.B.Y));
                return;
            }
            var c = ColorOf(l);
            if (l.Side == 'v')
            {
                using (var pen = new Pen(c, 4)) g.DrawRectangle(pen, x - half, y - half, 2 * half, 2 * half);
                return;
            }
            bool across = l.Side == 'e' || l.Side == 'w';      // the wall runs up and down in the picture
            float dx = across ? 0 : half, dy = across ? half : 0;
            using (var gap = new Pen(Color.White, 9)) g.DrawLine(gap, x - dx, y - dy, x + dx, y + dy);
            using (var pen = new Pen(c, 5)) g.DrawLine(pen, x - dx, y - dy, x + dx, y + dy);
            if (l.Both || Math.Abs(l.A.Floor - l.B.Floor) < 1) return;
            float dir = (l.High == l.A) == (l.Side == 'e' || l.Side == 's') ? 1 : -1;      // a drop: an arrow to the lower side
            using (var head = new AdjustableArrowCap(4, 4))
            using (var pen = new Pen(c, 2.5f) { CustomEndCap = head })
                g.DrawLine(pen, across ? x - 9 * dir : x, across ? y : y - 9 * dir, across ? x + 13 * dir : x, across ? y : y + 13 * dir);
        }

        static void Label(Graphics g, Area a, string state, Func<double, float> px, Func<double, float> py, double scale)
        {
            var text = a.Name + "\n" + N(a.W) + " x " + N(a.D) + (a.Floor != 0 ? "\nfloor " + N(a.Floor) : "") + (state != null ? "\n" + state : "");
            float w = (float)(a.W * scale) - 6, h = (float)(a.D * scale) - 6;
            using (var middle = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                for (int size = 14; ; size--)
                    using (var f = new Font("Segoe UI", size, FontStyle.Bold, GraphicsUnit.Pixel))
                    {
                        var m = g.MeasureString(text, f);
                        bool flat = m.Width <= w && m.Height <= h, turned = !flat && m.Width <= h && m.Height <= w;
                        if (!flat && !turned && size > 10) continue;
                        // near the upper left corner, so that the routes through the middle leave it readable
                        float x = px(a.X), y = py(a.Y);
                        if (flat) { x = px(a.X0) + 3 + m.Width / 2; y = py(a.Y1) + 3 + m.Height / 2; }
                        if (turned) { x = px(a.X0) + 3 + m.Height / 2; y = py(a.Y1) + 3 + m.Width / 2; }
                        var keep = g.Save();
                        g.TranslateTransform(x, y);
                        if (turned) g.RotateTransform(-90);
                        g.DrawString(text, f, Brushes.Black, 0, 0, middle);
                        g.Restore(keep);
                        return;
                    }
        }
    }
}
