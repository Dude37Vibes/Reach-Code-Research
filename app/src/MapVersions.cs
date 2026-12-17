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
    /// <summary>map_versions: named versions of the map in Blender, kept in the project folder (map-versions). Each is a .blend
    /// file with only the map's objects, and a .json file: its first line says number, name and time, its second describes every
    /// object. Two versions are compared and drawn from above from the .json files alone; only "now" and going back need Blender.
    /// Reach never deletes a version. Going back first keeps the map as it is as a version of its own.</summary>
    public static class MapVersions
    {
        public const string Tool = "map_versions", FolderName = "map-versions";
        static readonly object Gate = new object();          // one number for each version, also when two chats save at once
        const string Empty = "the map is empty";             // what Blender says when there is nothing to keep

        public static bool GoesBack(string tool, Dictionary<string, object> a) { return tool == Tool && Action(a) == "back"; }
        static string Action(Dictionary<string, object> a) { return Json.Str(a, "action", "").Trim().ToLowerInvariant(); }
        static string Where(string store) { return "\nVersions are files in " + store + "; Reach never deletes them."; }

        // Which map's versions: the open project's name (its own folder map-versions\<name>); "" for a map that isn't a project
        // (the folder itself, as before); null when that isn't clear (Blender isn't open and the project folder has several maps).
        // Replaced in tests.
        internal static Func<string, Func<bool>, string> MapKey = Which;

        static string Which(string project, Func<bool> stopped)
        {
            var key = MapProject.OpenKey(stopped);
            if (key != null) return key;
            var maps = MapProject.Maps(project);
            if (maps.Count > 1) return null;
            var one = maps.Count == 1 ? MapProject.Key(maps[0].Name) : "";
            return one.Length > 0 && Directory.Exists(Path.Combine(project, FolderName, one)) ? one : "";
        }

        static string Store(string project, string key) { return key.Length == 0 ? Path.Combine(project, FolderName) : Path.Combine(project, FolderName, key); }

        internal class Version
        {
            public int Number, Count;
            public string Name, Time, From, Json, Blend, Map;
            public List<Thing> Things;
            public string Label { get { return "version " + Number + " \"" + Name + "\""; } }
        }

        internal class Thing
        {
            public string Name, Part, Kind, Step, Shape, Args, Values, Mats;
            public double[] At, Lo, Hi, Size;
            public double Yaw;
            public bool Tilt;
            public PointF[] Foot;
            public Dictionary<string, object> ArgsD, ValuesD;
        }

        // ---------------------------------------------------------------- the tool
        public static ToolResult Call(Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            var name = Json.Str(a, "name", "").Trim();
            var key = MapKey(project, stopped);
            if (key == null)
                return Action(a) == "list" || Action(a) == "" ? PerMap(project)
                    : ToolResult.Err("Blender isn't open and the project folder has several maps, so it isn't clear whose versions are meant. Nothing was done. map_start opens the map; then use this again.");
            var store = Store(project, key);
            switch (Action(a))
            {
                case "save": return Save(name, store, key, stopped);
                case "list": case "": return List(store);
                case "compare": return Compare(name, Json.Str(a, "other", "").Trim(), store, stopped);
                case "back":
                    if (a.ContainsKey("for map") && Json.Str(a, "for map", "") != key)
                        return ToolResult.Err("Blender shows another map now than when the user said yes, so nothing was changed. Ask again.");
                    return Back(name, store, key, project, stopped);
            }
            return ToolResult.Err("action must be save, list, compare or back.");
        }

        /// <summary>What the approval card shows.</summary>
        public static Dictionary<string, object> Card(Dictionary<string, object> a, string project, string reason)
        {
            var key = MapKey(project, () => false) ?? "";
            a["for map"] = key;                              // what the user says yes to is gone back to only in this map
            var v = Find(All(Store(project, key), new List<string>()), Json.Str(a, "name", ""));
            var what = v == null ? "the version " + Json.Str(a, "name", "") : v.Label + ", kept " + v.Time;
            return Json.D("kind", "tool", "tool", Tool, "args", Json.D("go back to", what),
                "reason", (reason != null ? reason + " " : "") + "The map in Blender becomes " + what + " again. The map as it is now is kept first as a new version, and Ctrl+Z in Blender takes it back too.");
        }

        static ToolResult Save(string name, string store, string key, Func<bool> stopped)
        {
            if (!Regex.IsMatch(name, @"\A[^\x00-\x1f]{1,60}\z")) return ToolResult.Err("save needs a name of at most 60 letters, such as \"before the stairs\".");
            if (MapBuilder.Link() == null) return ToolResult.Err("Blender isn't open. Use map_start first.");
            var all = All(store, new List<string>());
            var same = all.LastOrDefault(v => Norm(v.Name) == Norm(name));
            if (same != null) return ToolResult.Err("There is already " + same.Label + ". Use another name; nothing was saved.");
            Version made;
            try { made = Keep(name, store, key, stopped); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { return ToolResult.Err(Plain(e).Contains(Empty) ? "The map in Blender is empty, so there is nothing to keep." : "The version couldn't be saved: " + Plain(e)); }
            return ToolResult.Ok("Saved the map as " + made.Label + " (" + made.Count + " objects): " + made.Blend + Where(store));
        }

        static ToolResult List(string store)
        {
            var notes = new List<string>();
            var all = All(store, notes);
            if (Directory.Exists(store))         // written by Blender, but the app was closed before it noted the version
            {
                var alone = Directory.GetFiles(store, "*.blend").Where(f => !f.EndsWith(".writing.blend", StringComparison.OrdinalIgnoreCase) &&
                                                                                    !all.Any(v => string.Equals(v.Blend, f, StringComparison.OrdinalIgnoreCase))).ToList();
                if (alone.Count > 0) notes.Add(alone.Count + " .blend file(s) there are not in this list, such as " + Path.GetFileName(alone[0]) + ". Blender can open them as files.");
            }
            if (all.Count == 0) return ToolResult.Ok("There are no versions of the map yet. save keeps one." + (notes.Count > 0 ? "\n" + string.Join("\n", notes) : ""));
            var lines = all.Select(v => v.Number + ". \"" + v.Name + "\", " + v.Time + ", " + v.Count + " objects" + (v.From.Length > 0 ? ", from " + v.From : "") +
                                        (File.Exists(v.Blend) ? "" : " (its .blend file is missing, so it can be compared but not gone back to)"));
            return ToolResult.Ok("Versions of the map:\n" + string.Join("\n", lines) + (notes.Count > 0 ? "\n" + string.Join("\n", notes) : "") + Where(store));
        }

        static ToolResult Compare(string name, string other, string store, Func<bool> stopped)
        {
            var notes = new List<string>();
            var all = All(store, notes);
            var a = Find(all, name);
            if (a == null) return Unknown(name, all);
            Version b;
            if (other.Length == 0 || Norm(other) == "now")
            {
                if (MapBuilder.Link() == null) return ToolResult.Err("Blender isn't open, so " + a.Label + " can only be compared with another version. Use map_start first, or name other.");
                var r = MapBuilder.Ask("versions_now", Json.D(), 60, stopped);
                b = new Version { Name = "now", Things = Things(Json.Arr(r, "objects")) };
            }
            else if ((b = Find(all, other)) == null) return Unknown(other, all);
            string broken = Load(a) ?? Load(b);
            if (broken != null) return ToolResult.Err(broken);
            var label = b.Number == 0 ? "the map now" : b.Label;
            var changes = Diff(a.Things, b.Things);
            if (changes.Count == 0) return ToolResult.Ok(a.Label + " and " + label + " are the same.");
            var says = changes.Take(40).Select(c => (c.State == "added" ? "+ " : c.State == "removed" ? "- " : "~ ") + c.Part + " (" + c.Kind + "): " + c.State + (c.Says.Count > 0 ? ", " + string.Join("; ", c.Says) : "")).ToList();
            if (changes.Count > 40) says.Add("and " + (changes.Count - 40) + " more");
            return ToolResult.Ok("From " + a.Label + " to " + label + ": " + changes.Count(c => c.State == "added") + " added, " + changes.Count(c => c.State == "removed") + " removed, " +
                changes.Count(c => c.State == "changed") + " changed (by name; sizes in units, x y z).\n" + string.Join("\n", says) +
                "\nFrom above, +y is up:\ndata:image/png;base64," + Convert.ToBase64String(Draw(a.Things, b.Things, "From " + a.Label + " to " + label)));
        }

        static ToolResult Back(string name, string store, string key, string project, Func<bool> stopped)
        {
            if (MapBuilder.Link() == null) return ToolResult.Err("Blender isn't open. Use map_start first.");
            var all = All(store, new List<string>());
            var v = Find(all, name);
            if (v == null) return Unknown(name, all, project, key);
            if (v.Map != null && v.Map != key)
                return ToolResult.Err(v.Label + " was kept from the map " + (v.Map.Length > 0 ? v.Map : "that isn't a project") + ", not from the one open now. Nothing was changed.");
            if (!File.Exists(v.Blend)) return ToolResult.Err("The file of " + v.Label + " is missing (" + v.Blend + "), so it can't be brought back. Nothing was changed.");
            string kept;
            try { kept = "The map as it was is kept as " + Keep(Cut("before going back to " + v.Name), store, key, stopped).Label + "."; }
            catch (OperationCanceledException) { throw; }
            catch (Exception e)
            {
                if (!Plain(e).Contains(Empty)) return ToolResult.Err("Nothing was changed: the map as it is now couldn't be kept first (" + Plain(e) + ").");
                kept = "The map was empty, so there was nothing to keep first.";
            }
            if (MapKey(project, stopped) != key) return ToolResult.Err("Blender opened another map in the meantime, so nothing was brought back. " + kept);
            Dictionary<string, object> r;
            try { r = MapBuilder.Ask("versions_back", Json.D("path", v.Blend, "title", Cut("back to " + v.Name)), 300, stopped); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { return ToolResult.Err("Going back to " + v.Label + " didn't work, and the map is as it was: " + Plain(e) + ". " + kept); }
            var note = Json.Str(r, "note", "");
            return ToolResult.Ok("The map in Blender is " + v.Label + " again (" + Json.Int(r, "count", 0) + " objects). " + kept +
                (note.Length > 0 ? " " + note + "." : " Ctrl+Z in Blender takes this back too.") + Where(store) + "\n" + MapBuilder.Describe(r));
        }

        static ToolResult Unknown(string name, List<Version> all, string project = null, string key = null)
        {
            var elsewhere = project == null || name.Length == 0 ? new List<string>() : Others(project, key).Where(m => Find(All(Store(project, m), new List<string>()), name) != null).ToList();
            if (elsewhere.Count > 0)
                return ToolResult.Err("A version " + name + " belongs to " + string.Join(" and to ", elsewhere.Select(m => m.Length > 0 ? "the map " + m : "a map that isn't a project")) +
                                      ", not to the one open now. Nothing was changed; to use it, open that map with map_start first.");
            return ToolResult.Err((name.Length == 0 ? "Say which version, by name or number." : "There is no version called " + name + ".") +
                (all.Count == 0 ? " There are none yet." : " There are: " + string.Join(", ", all.Take(30).Select(v => v.Number + " \"" + v.Name + "\"")) + (all.Count > 30 ? " and more." : ".")));
        }

        /// <summary>The maps with versions here, other than key: "" is the folder itself.</summary>
        static List<string> Others(string project, string key)
        {
            var root = Path.Combine(project, FolderName);
            if (!Directory.Exists(root)) return new List<string>();
            return new[] { "" }.Concat(Directory.GetDirectories(root).Select(Path.GetFileName)).Where(m => m != key).ToList();
        }

        /// <summary>Without Blender and with several maps: how many versions each has.</summary>
        static ToolResult PerMap(string project)
        {
            var have = Others(project, null).Select(m => new { m, n = All(Store(project, m), new List<string>()).Count }).Where(x => x.n > 0).ToList();
            return ToolResult.Ok("Blender isn't open, and the project folder has several maps; each has versions of its own. " +
                (have.Count == 0 ? "None has a version yet." : string.Join(", ", have.Select(x => (x.m.Length > 0 ? x.m : "maps that aren't projects") + ": " + x.n))) +
                " map_start opens a map; then list shows its versions." + Where(Path.Combine(project, FolderName)));
        }

        static string Plain(Exception e) { return Regex.Replace(e.Message, @"^(Blender: )?(\w+(Error|Exception): )?", "").TrimEnd('.'); }
        static string Cut(string s) { return s.Length <= 60 ? s : s.Substring(0, 59) + "~"; }
        static string Norm(string s) { return Regex.Replace(s ?? "", @"\s+", " ").Trim().ToLowerInvariant(); }

        // ---------------------------------------------------------------- the files
        /// <summary>Keeps the map in Blender as the next version.</summary>
        static Version Keep(string name, string store, string key, Func<bool> stopped)
        {
            lock (Gate)
            {
                var dir = Paths.Dir(store);
                int n = All(store, new List<string>()).Select(v => v.Number).Concat(Directory.GetFiles(dir).Select(Leading)).DefaultIfEmpty(0).Max() + 1;
                var stem = n.ToString("000", CultureInfo.InvariantCulture) + " " + Safe(name);
                var blend = Path.Combine(dir, stem + ".blend");
                var r = MapBuilder.Ask("versions_save", Json.D("path", blend), 120, stopped);
                var objects = Json.Arr(r, "objects");
                var made = new Version { Number = n, Name = name, Time = DateTime.Now.ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture), From = Json.Str(r, "file", ""),
                                         Json = Path.Combine(dir, stem + ".json"), Blend = blend, Count = objects.Count };
                var head = Json.D("reach_map_version", 1, "number", n, "name", name, "time", made.Time, "from", made.From, "blend", stem + ".blend", "count", made.Count, "map", key);
                Text.Replace(made.Json, Json.Write(head) + "\n" + Json.Write(Json.D("objects", objects)) + "\n");
                return made;
            }
        }

        static int Leading(string file)
        {
            var m = Regex.Match(Path.GetFileName(file), @"^(\d{1,6}) ");
            return m.Success ? int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture) : 0;
        }

        static string Safe(string name)
        {
            var s = Regex.Replace(Regex.Replace(name, @"[^\w\- ]", "_"), @"\s+", " ").Trim(' ', '.', '_');
            s = (s.Length > 40 ? s.Substring(0, 40) : s).TrimEnd(' ', '.');
            return s.Length > 0 ? s : "version";
        }

        /// <summary>Every version, by number; only the first line of each .json file is read.</summary>
        internal static List<Version> All(string store, List<string> notes)
        {
            var dir = store;
            var list = new List<Version>();
            if (!Directory.Exists(dir)) return list;
            foreach (var f in Directory.GetFiles(dir, "*.json"))
            {
                try
                {
                    string first;
                    using (var r = new StreamReader(f)) first = r.ReadLine();
                    var d = Json.Obj(first);
                    if (d == null || !d.ContainsKey("reach_map_version") || Json.Int(d, "number", 0) <= 0) throw new FormatException();
                    list.Add(new Version { Number = Json.Int(d, "number", 0), Name = Json.Str(d, "name", "?"), Time = Json.Str(d, "time", ""), From = Json.Str(d, "from", ""),
                                           Count = Json.Int(d, "count", 0), Map = Json.Str(d, "map"), Json = f, Blend = Path.Combine(dir, Path.GetFileName(Json.Str(d, "blend", "") ?? "")) });
                }
                catch (Exception e)
                {
                    if (!Readable(e)) throw;
                    notes.Add(Path.GetFileName(f) + " in " + dir + " can't be read, so it is left out.");
                }
            }
            return list.OrderBy(v => v.Number).ToList();
        }

        internal static Version Find(List<Version> all, string spec)
        {
            spec = (spec ?? "").Trim();
            var m = Regex.Match(spec, @"\A(?:version\s*|#)?(\d{1,6})\z", RegexOptions.IgnoreCase);
            if (m.Success)
            {
                int n = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
                var v = all.FirstOrDefault(x => x.Number == n);
                if (v != null) return v;
            }
            return spec.Length == 0 ? null : all.LastOrDefault(x => Norm(x.Name) == Norm(spec));
        }

        /// <summary>Reads what a version says about its objects; an error text, or null.</summary>
        static string Load(Version v)
        {
            if (v.Things != null) return null;
            try
            {
                string second;
                using (var r = new StreamReader(v.Json)) { r.ReadLine(); second = r.ReadLine(); }
                var d = Json.Obj(second);
                if (d == null) throw new FormatException();
                v.Things = Things(Json.Arr(d, "objects"));
                return null;
            }
            catch (Exception e)
            {
                if (!Readable(e)) throw;
                return "What " + v.Label + " holds can't be read from " + v.Json + "; it may be damaged. Other versions still work.";
            }
        }

        static bool Readable(Exception e)
        {
            return e is IOException || e is UnauthorizedAccessException || e is FormatException || e is ArgumentException || e is InvalidOperationException || e is InvalidCastException;
        }

        static double D(object o) { try { return Convert.ToDouble(o, CultureInfo.InvariantCulture); } catch { return 0; } }
        static double[] Three(Dictionary<string, object> d, string k)
        {
            var l = Json.Arr(d, k).Select(D).ToList();
            while (l.Count < 3) l.Add(0);
            return l.Take(3).ToArray();
        }

        internal static List<Thing> Things(List<object> objects)
        {
            var out_ = new List<Thing>();
            foreach (var d in objects.OfType<Dictionary<string, object>>())
            {
                var args = Json.Sub(d, "args");
                var values = Json.Sub(d, "values");
                out_.Add(new Thing
                {
                    Name = Json.Str(d, "name", ""), Part = Json.Str(d, "part", "") ?? "", Kind = Json.Str(d, "kind", ""), Step = Json.Str(d, "step"), Shape = Json.Str(d, "shape", ""),
                    At = Three(d, "at"), Lo = Three(d, "lo"), Hi = Three(d, "hi"), Size = Three(d, "size"), Yaw = Json.Num(d, "yaw", 0), Tilt = Json.Bool(d, "tilt", false),
                    Mats = string.Join(", ", Json.Arr(d, "mats").Select(Convert.ToString)), ArgsD = args, ValuesD = values,
                    Args = args == null ? "" : Json.Write(args), Values = values == null ? "" : Json.Write(values),
                    Foot = Json.Arr(d, "foot").OfType<System.Collections.IEnumerable>().Select(p => p.Cast<object>().Select(D).ToArray()).Where(p => p.Length >= 2)
                               .Select(p => new PointF((float)p[0], (float)p[1])).ToArray()
                });
                if (out_[out_.Count - 1].Part.Length == 0) out_[out_.Count - 1].Part = out_[out_.Count - 1].Name;
            }
            return out_;
        }

        // ---------------------------------------------------------------- what changed
        internal class Change
        {
            public string Part, State, Kind;
            public List<Thing> Before = new List<Thing>(), After = new List<Thing>();
            public List<string> Says = new List<string>();
        }

        static readonly Dictionary<string, string> KindWords = new Dictionary<string, string> {
            { "info_player_terrorist", "T spawn" }, { "info_player_counterterrorist", "CT spawn" }, { "light_omni2", "lamp" }, { "func_buyzone", "buy zone" },
            { "func_bomb_target", "bomb site" }, { "prop_static", "prop" }, { "mesh", "block" } };
        static readonly HashSet<string> Placing = new HashSet<string> { "name", "at", "start", "end", "z", "yaw", "size" };   // said by the sizes and moves

        static string N(double v) { return (Math.Round(v * 10) / 10).ToString("0.#", CultureInfo.InvariantCulture); }
        static string P(double[] v) { return "(" + N(v[0]) + ", " + N(v[1]) + ", " + N(v[2]) + ")"; }
        static bool Near(double[] a, double[] b, double by) { return a.Zip(b, (x, y) => Math.Abs(x - y) <= by).All(x => x); }
        static double Turn(double a, double b) { var d = ((b - a) % 360 + 540) % 360 - 180; return Math.Abs(d) < .05 ? 0 : d; }
        static double[] Minus(double[] a, double[] b) { return new[] { a[0] - b[0], a[1] - b[1], a[2] - b[2] }; }

        static bool Same(Thing a, Thing b)
        {
            return Near(a.At, b.At, .5) && Turn(a.Yaw, b.Yaw) == 0 && Near(a.Size, b.Size, .5) && a.Tilt == b.Tilt && a.Mats == b.Mats && a.Shape == b.Shape &&
                   a.Args == b.Args && a.Values == b.Values && a.Kind == b.Kind;
        }

        static void Box(List<Thing> things, out double[] lo, out double[] hi)
        {
            lo = Enumerable.Range(0, 3).Select(i => things.Min(t => t.Lo[i])).ToArray();
            hi = Enumerable.Range(0, 3).Select(i => things.Max(t => t.Hi[i])).ToArray();
        }

        static string Where(List<Thing> things)
        {
            double[] lo, hi;
            Box(things, out lo, out hi);
            var bottom = new[] { (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2] };
            if (things.All(t => t.Foot.Length == 0)) return (things.Count > 1 ? things.Count + " around " : "at ") + P(bottom);
            return N(hi[0] - lo[0]) + " x " + N(hi[1] - lo[1]) + " x " + N(hi[2] - lo[2]) + " at " + P(bottom);
        }

        static string KindOf(List<Thing> things)
        {
            var t = things[0];
            string word;
            if (t.Step != null) word = t.Step;
            else if (!KindWords.TryGetValue(t.Kind, out word)) word = t.Kind;
            return things.Count > 1 && t.Step == null ? things.Count + " x " + word : word;
        }

        /// <summary>The changes, part by part (a room is one part), matched by the names of the objects.</summary>
        internal static List<Change> Diff(List<Thing> before, List<Thing> after)
        {
            var a = new Dictionary<string, Thing>();
            foreach (var t in before) if (!a.ContainsKey(t.Name)) a[t.Name] = t;
            var b = new Dictionary<string, Thing>();
            foreach (var t in after) if (!b.ContainsKey(t.Name)) b[t.Name] = t;
            var parts = new Dictionary<string, Change>();
            var order = new List<Change>();
            Func<string, Change> part = p => { Change c; if (!parts.TryGetValue(p, out c)) { parts[p] = c = new Change { Part = p }; order.Add(c); } return c; };
            foreach (var t in b.Values) { var c = part(t.Part); c.After.Add(t); if (a.ContainsKey(t.Name)) c.Before.Add(a[t.Name]); }
            foreach (var t in a.Values) if (!b.ContainsKey(t.Name)) part(t.Part).Before.Add(t);
            foreach (var c in order) Tell(c, a, b);
            return order.Where(c => c.State != null).ToList();
        }

        static void Tell(Change c, Dictionary<string, Thing> a, Dictionary<string, Thing> b)
        {
            var added = c.After.Where(t => !a.ContainsKey(t.Name)).ToList();
            var removed = c.Before.Where(t => !b.ContainsKey(t.Name)).ToList();
            var pairs = c.After.Where(t => a.ContainsKey(t.Name) && !Same(a[t.Name], t)).Select(t => Tuple.Create(a[t.Name], t)).ToList();
            if (added.Count + removed.Count + pairs.Count == 0) return;
            c.Kind = KindOf(c.After.Count > 0 ? c.After : c.Before);
            if (c.Before.Count == 0) { c.State = "added"; c.Says.Add(Where(c.After)); return; }
            if (c.After.Count == 0) { c.State = "removed"; c.Says.Add("was " + Where(c.Before)); return; }
            c.State = "changed";
            var s = c.Says;
            if (added.Count > 0) s.Add("new: " + string.Join(", ", added.Take(4).Select(t => t.Name)) + (added.Count > 4 ? " and " + (added.Count - 4) + " more" : ""));
            if (removed.Count > 0) s.Add("gone: " + string.Join(", ", removed.Take(4).Select(t => t.Name)) + (removed.Count > 4 ? " and " + (removed.Count - 4) + " more" : ""));
            double[] lo0, hi0, lo1, hi1;
            Box(c.Before, out lo0, out hi0);
            Box(c.After, out lo1, out hi1);
            var size0 = Minus(hi0, lo0); var size1 = Minus(hi1, lo1);
            bool resized = !Near(size0, size1, .5);
            var moves = pairs.Select(p => Minus(p.Item2.At, p.Item1.At)).ToList();
            var turns = pairs.Select(p => Turn(p.Item1.Yaw, p.Item2.Yaw)).ToList();
            bool oneMove = moves.Count > 0 && moves.All(m => Near(m, moves[0], .5)) && !Near(moves[0], new double[3], .5);
            if (resized) s.Add("size " + N(size0[0]) + " x " + N(size0[1]) + " x " + N(size0[2]) + " -> " + N(size1[0]) + " x " + N(size1[1]) + " x " + N(size1[2]));
            if (turns.Count > 0 && turns.All(t => Math.Abs(t - turns[0]) < .05) && turns[0] != 0) s.Add("turned " + N(turns[0]) + " degrees");
            if (oneMove && !resized && added.Count + removed.Count == 0) s.Add("moved by " + P(moves[0]));
            else
            {
                var from = new[] { (lo0[0] + hi0[0]) / 2, (lo0[1] + hi0[1]) / 2, lo0[2] };
                var to = new[] { (lo1[0] + hi1[0]) / 2, (lo1[1] + hi1[1]) / 2, lo1[2] };
                if (!Near(from, to, .5)) s.Add("middle of its bottom " + P(from) + " -> " + P(to));
            }
            var painted = pairs.Where(p => p.Item1.Mats != p.Item2.Mats).ToList();
            if (painted.Count > 0)
                s.Add((painted.Count == 1 && c.After.Count > 1 ? painted[0].Item2.Name + " " : "") + "material " + string.Join(" / ", painted.Select(p => p.Item1.Mats).Distinct().Take(3)) +
                      " -> " + string.Join(" / ", painted.Select(p => p.Item2.Mats).Distinct().Take(3)));
            var p0 = pairs.FirstOrDefault(p => p.Item1.Args != p.Item2.Args);
            if (p0 != null) s.AddRange(Keys(p0.Item1.ArgsD, p0.Item2.ArgsD, Placing));
            var p1 = pairs.FirstOrDefault(p => p.Item1.Values != p.Item2.Values);
            if (p1 != null) s.AddRange(Keys(p1.Item1.ValuesD, p1.Item2.ValuesD, new HashSet<string>()));
            if (pairs.Any(p => p.Item1.Tilt != p.Item2.Tilt)) s.Add(pairs.Any(p => p.Item2.Tilt) ? "now tilted" : "no longer tilted");
            if (s.Count == 0) s.Add(pairs.Any(p => p.Item1.Shape != p.Item2.Shape) ? "shape changed" : "changed by hand");
        }

        /// <summary>What differs between two sets of arguments or values, at most three of them.</summary>
        static IEnumerable<string> Keys(Dictionary<string, object> a, Dictionary<string, object> b, HashSet<string> skip)
        {
            a = a ?? new Dictionary<string, object>(); b = b ?? new Dictionary<string, object>();
            var said = new List<string>();
            foreach (var k in a.Keys.Union(b.Keys).Where(k => !skip.Contains(k)))
            {
                object x, y;
                a.TryGetValue(k, out x); b.TryGetValue(k, out y);
                string sx = Json.Write(x), sy = Json.Write(y);
                if (sx == sy) continue;
                var lx = x as System.Collections.ICollection; var ly = y as System.Collections.ICollection;
                if ((lx != null || ly != null) && !(x is string) && !(y is string))
                    said.Add(k + (lx != null && ly != null && lx.Count != ly.Count ? " " + lx.Count + " -> " + ly.Count : " changed"));
                else said.Add(k + " " + Short(x) + " -> " + Short(y));
                if (said.Count == 3) break;
            }
            return said;
        }

        static string Short(object o) { var s = o == null ? "-" : o is string ? (string)o : Json.Write(o); return s.Length > 40 ? s.Substring(0, 39) + "~" : s; }

        // ---------------------------------------------------------------- the picture
        static readonly Color Added = Color.FromArgb(40, 160, 60), Removed = Color.FromArgb(215, 40, 40), Changed = Color.FromArgb(235, 140, 0), Kept = Color.FromArgb(150, 150, 150);

        internal static byte[] Draw(List<Thing> before, List<Thing> after, string title)
        {
            var a = new Dictionary<string, Thing>(); foreach (var t in before) if (!a.ContainsKey(t.Name)) a[t.Name] = t;
            var b = new Dictionary<string, Thing>(); foreach (var t in after) if (!b.ContainsKey(t.Name)) b[t.Name] = t;
            var kept = b.Values.Where(t => a.ContainsKey(t.Name) && Same(a[t.Name], t)).OrderBy(t => t.Lo[2]).ToList();
            var gone = a.Values.Where(t => !b.ContainsKey(t.Name)).ToList();
            var was = b.Values.Where(t => a.ContainsKey(t.Name) && !Same(a[t.Name], t)).Select(t => a[t.Name]).ToList();
            var now = b.Values.Where(t => a.ContainsKey(t.Name) && !Same(a[t.Name], t)).ToList();
            var fresh = b.Values.Where(t => !a.ContainsKey(t.Name)).ToList();
            var every = a.Values.Concat(b.Values).ToList();
            const int width = 1024, left = 52, right = 14, top = 34, axis = 22;
            double x0 = every.Min(t => t.Lo[0]), x1 = every.Max(t => t.Hi[0]), y0 = every.Min(t => t.Lo[1]), y1 = every.Max(t => t.Hi[1]);
            double pad = Math.Max(Math.Max(x1 - x0, y1 - y0) * .03, 32);
            x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
            int plotW = width - left - right;
            double scale = Math.Min(plotW / (x1 - x0), 660 / (y1 - y0));
            int plotH = (int)Math.Max(260, Math.Ceiling((y1 - y0) * scale));
            double wide = plotW / scale - (x1 - x0), high = plotH / scale - (y1 - y0);
            x0 -= wide / 2; x1 += wide / 2; y0 -= high / 2; y1 += high / 2;
            Func<double, float> px = x => (float)(left + (x - x0) * scale);
            Func<double, float> py = y => (float)(top + (y1 - y) * scale);
            using (var bmp = new Bitmap(width, top + plotH + axis + 34, PixelFormat.Format24bppRgb))
            using (var g = Graphics.FromImage(bmp))
            using (var small = new Font("Segoe UI", 11, GraphicsUnit.Pixel))
            using (var normal = new Font("Segoe UI", 13, GraphicsUnit.Pixel))
            using (var bold = new Font("Segoe UI", 15, FontStyle.Bold, GraphicsUnit.Pixel))
            using (var label = new Font("Segoe UI", 12, FontStyle.Bold, GraphicsUnit.Pixel))
            using (var ink = new SolidBrush(Color.FromArgb(30, 30, 30)))
            using (var soft = new SolidBrush(Color.FromArgb(105, 105, 105)))
            {
                g.Clear(Color.White);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
                g.DrawString(title.Length > 110 ? title.Substring(0, 109) + "~" : title, bold, ink, left - 4, 7);
                double step = 64;
                while (step * scale < 46) step *= 2;
                var scaleText = "one square = " + N(step) + " units";
                g.DrawString(scaleText, normal, soft, width - right - g.MeasureString(scaleText, normal).Width, 9);
                using (var line = new Pen(Color.FromArgb(235, 235, 235)))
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
                foreach (var dots in new[] { false, true })        // spawns and lamps on top
                {
                    foreach (var t in kept) Shape(g, t, px, py, Kept, 35, false, dots);
                    foreach (var t in gone) Shape(g, t, px, py, Removed, 70, true, dots);
                    foreach (var t in was) Shape(g, t, px, py, Changed, 0, true, dots);
                    foreach (var t in now) Shape(g, t, px, py, Changed, 70, false, dots);
                    foreach (var t in fresh) Shape(g, t, px, py, Added, 90, false, dots);
                }
                // the names of what changed, once for each part
                var named = new HashSet<string>();
                foreach (var group in new[] { Tuple.Create(gone, Removed), Tuple.Create(now, Changed), Tuple.Create(fresh, Added) })
                    foreach (var part in group.Item1.GroupBy(t => t.Part))
                    {
                        if (named.Count >= 40 || !named.Add(part.Key)) continue;
                        double[] lo, hi;
                        Box(part.ToList(), out lo, out hi);
                        var m = g.MeasureString(part.Key, label);
                        float x = px((lo[0] + hi[0]) / 2) - m.Width / 2, y = py((lo[1] + hi[1]) / 2) - m.Height / 2;
                        if (part.All(t => t.Foot.Length == 0)) { x += m.Width / 2 + 7; y += m.Height / 2 + 3; }      // beside the dot, not on it
                        using (var back = new SolidBrush(Color.FromArgb(215, 255, 255, 255))) g.FillRectangle(back, x, y, m.Width, m.Height);
                        using (var brush = new SolidBrush(Dark(group.Item2))) g.DrawString(part.Key, label, brush, x, y);
                    }
                float lx = left, ly = top + plotH + axis + 6;
                foreach (var k in new[] { Tuple.Create("added", Added), Tuple.Create("removed", Removed), Tuple.Create("changed (dashed: before)", Changed), Tuple.Create("the same", Kept) })
                {
                    using (var fill = new SolidBrush(Color.FromArgb(150, k.Item2))) g.FillRectangle(fill, lx, ly + 3, 14, 12);
                    using (var edge = new Pen(Dark(k.Item2))) g.DrawRectangle(edge, lx, ly + 3, 14, 12);
                    g.DrawString(k.Item1, normal, ink, lx + 17, ly);
                    lx += 34 + g.MeasureString(k.Item1, normal).Width;
                }
                using (var m = new MemoryStream()) { bmp.Save(m, ImageFormat.Png); return m.ToArray(); }
            }
        }

        static Color Dark(Color c) { return Color.FromArgb(c.R * 2 / 3, c.G * 2 / 3, c.B * 2 / 3); }

        /// <summary>One object from above: its outline, or a dot for a spawn or lamp.</summary>
        static void Shape(Graphics g, Thing t, Func<double, float> px, Func<double, float> py, Color c, int alpha, bool dashed, bool dots)
        {
            if (dots != (t.Foot.Length == 0)) return;
            using (var edge = new Pen(Dark(c), dashed ? 2f : 1.2f) { DashStyle = dashed ? DashStyle.Dash : DashStyle.Solid })
            using (var fill = new SolidBrush(Color.FromArgb(alpha, c)))
            {
                var points = t.Foot.Select(p => new PointF(px(p.X), py(p.Y))).ToArray();
                if (points.Length >= 3)
                {
                    if (alpha > 0) g.FillPolygon(fill, points);
                    g.DrawPolygon(edge, points);
                }
                else if (points.Length == 2) g.DrawLine(edge, points[0], points[1]);
                else
                {
                    float x = px(t.At[0]), y = py(t.At[1]);
                    if (alpha > 0) g.FillEllipse(fill, x - 5, y - 5, 10, 10);
                    g.DrawEllipse(edge, x - 5, y - 5, 10, 10);
                }
            }
        }
    }
}
