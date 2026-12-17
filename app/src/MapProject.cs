using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;

namespace ReachCode
{
    /// <summary>map_start's projects: a map is one .blend file in the project folder, set up for CS2, that Blender opens
    /// ready to work and saves after every step. A new map is made after a short talk (its name, and the Workshop Tools addon
    /// when there are several); "continue" opens it again. Another map is opened in the same Blender, after the one open is
    /// saved. map_start without name and file only looks: it never starts or switches Blender, so it asks no approval.
    /// The map name and the addon are remembered in the file (project.py) and read back as data, checked like arguments.</summary>
    public static class MapProject
    {
        static readonly object Gate = new object();                       // one start or switch at a time
        static readonly HashSet<string> Offered = new HashSet<string>(StringComparer.OrdinalIgnoreCase);   // files offered to become a project
        static readonly Regex MapName = new Regex(@"\A[a-z0-9_]{1,40}\z");
        static readonly Regex AddonName = new Regex(@"\A[A-Za-z0-9_][A-Za-z0-9_ .-]{0,79}\z");

        // Replaced in tests: the user's Workshop Tools addons, or null when CS2 or its tools aren't there.
        internal static Func<List<string>> AddonsHere = FindAddons;

        /// <summary>True for a map_start that can only look (Permissions: no approval needed).</summary>
        public static bool OnlyLooks(string tool, Dictionary<string, object> a)
        {
            return tool == "map_start" && (a == null || Json.Str(a, "name", "").Trim().Length == 0 && Json.Str(a, "file", "").Trim().Length == 0);
        }

        public static ToolResult Start(Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            a = a ?? new Dictionary<string, object>();
            lock (Gate)
            {
                var name = Json.Str(a, "name", "").Trim();
                var file = Json.Str(a, "file", "").Trim();
                if (name.Length > 0) return Make(name, Json.Str(a, "addon", "").Trim(), Json.Bool(a, "keep", false), project, stopped);
                if (file.Length > 0) return Open(file, project, stopped);
                return Look(project, stopped);
            }
        }

        // ---------------------------------------------------------------- looking
        static ToolResult Look(string project, Func<bool> stopped)
        {
            if (MapBuilder.Link() != null)
            {
                Dictionary<string, object> r;
                try { r = MapBuilder.Ask("status", Json.D(), 15, stopped); }
                catch (OperationCanceledException) { throw; }
                catch (Exception e) { return ToolResult.Err("A linked Blender is open but doesn't answer: " + e.Message + " Ask the user to look at its window."); }
                return ToolResult.Ok("Blender is already open and linked.\n" + MapBuilder.Describe(r) + About(Info(stopped)));
            }
            if (string.IsNullOrEmpty(project) || !Directory.Exists(project)) return ToolResult.Ok("Blender isn't open, and there is no project folder to keep a map in. Ask the user to open a folder in the Reach App first.");
            var maps = Maps(project);
            if (maps.Count == 0) return ToolResult.Ok("Blender isn't open, and the project folder has no map yet. " + AskNew("a new map"));
            if (maps.Count == 1)
                return ToolResult.Ok("Blender isn't open. The map in the project folder: " + maps[0].Name + ", changed " + When(maps[0]) + ". To continue it: map_start with file \"" +
                                     maps[0].Name + "\". " + AskNew("Only for a new map"));
            return ToolResult.Ok("Blender isn't open. Maps in the project folder, newest first:\n" + string.Join("\n", maps.Take(20).Select(f => "- " + f.Name + ", changed " + When(f))) +
                                 (maps.Count > 20 ? "\n- and " + (maps.Count - 20) + " more" : "") +
                                 "\nAsk the user which one to continue, unless they said it; then map_start with file. " + AskNew("Only for a new map"));
        }

        /// <summary>What the model asks the user in one message before map_start with name.</summary>
        static string AskNew(string when)
        {
            var have = AddonsHere();
            var addon = have == null || have.Count == 0 ? " They have no Workshop Tools addon yet; it is needed only for export, later."
                      : have.Count == 1 ? " It goes into their addon " + have[0] + ", the only one."
                      : ", and which of their Workshop Tools addons it is for: " + string.Join(", ", have.Take(30)) + ".";
            return when + ", ask the user in one message: the map's name (small letters, numbers and _, such as my_map)" + (have != null && have.Count > 1 ? "" : ".") + addon +
                   " Then map_start with name" + (have != null && have.Count > 1 ? " and addon" : "") + ".";
        }

        /// <summary>The .blend files right in the project folder, newest first.</summary>
        internal static List<FileInfo> Maps(string project)
        {
            try
            {
                if (string.IsNullOrEmpty(project) || !Directory.Exists(project)) return new List<FileInfo>();
                return new DirectoryInfo(project).GetFiles("*.blend").Where(f => f.Extension.Equals(".blend", StringComparison.OrdinalIgnoreCase))
                    .OrderByDescending(f => f.LastWriteTimeUtc).ToList();
            }
            catch (Exception e) { Log.W("map projects: " + e.Message); return new List<FileInfo>(); }
        }

        static string When(FileInfo f) { return f.LastWriteTime.ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture); }

        // ---------------------------------------------------------------- a new map
        static ToolResult Make(string name, string addon, bool keep, string project, Func<bool> stopped)
        {
            if (!MapName.IsMatch(name))
            {
                var like = Regex.Replace(Regex.Replace(name.ToLowerInvariant(), @"[\s\-]+", "_"), @"[^a-z0-9_]", "");
                return ToolResult.Err("The map name may hold only small letters, numbers and _ (at most 40)" + (MapName.IsMatch(like) ? ", such as " + like : "") + ". Nothing was made.");
            }
            if (string.IsNullOrEmpty(project) || !Directory.Exists(project)) return ToolResult.Err("There is no project folder to keep the map in. Ask the user to open a folder in the Reach App first.");
            var path = Path.Combine(Path.GetFullPath(project), name + ".blend");
            if (File.Exists(path))
                return ToolResult.Err(name + ".blend is in the project folder already, and Reach never writes over a map. To continue it: map_start with file \"" + name +
                                      ".blend\". For a new map: another name. Nothing was made.");
            string chosen;
            var bad = PickAddon(addon, out chosen);
            if (bad != null) return bad;
            string began = "";
            if (MapBuilder.Link() == null)
            {
                var s = MapBuilder.Start(new Dictionary<string, object>(), project, stopped);
                if (s.IsError) return s;
                began = "Blender is open and linked; the user sees every step there. ";
                keep = false;
            }
            Dictionary<string, object> r;
            try { r = MapBuilder.Ask("project", Json.D("make", path, "name", name, "addon", chosen ?? "", "keep", keep), 120, stopped); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { return ToolResult.Err("The map " + name + " wasn't made: " + Plain(e) + "." + (began.Length > 0 ? " Blender is open without a map file." : "")); }
            var left = Json.Str(r, "left", "");
            var kept = Checked(Json.Sub(r, "project") ?? new Dictionary<string, object>(), "addon", AddonName);
            var later = chosen == null ? Addons.Missing(MapBuilder.Id, "cs2", "cs2-tools") : null;
            return ToolResult.Ok(began + "Made the map " + name + " and opened it in Blender: " + Json.Str(r, "file", path) + "." +
                (left.Length > 0 ? " The map open before, " + Path.GetFileName(left) + ", was saved first." : "") +
                (keep ? " What was in Blender is in it." : "") +
                " It is set up for CS2: 1 unit is 1 Hammer unit, the grid and snapping go 16, 32, 64 and up, new objects go into the collection Map, and it is saved after every step." +
                (kept.Length > 0 ? " Export, compile and play use the addon " + kept + " unless the user names another." :
                 chosen != null ? " Name the addon " + chosen + " at export: Reach can't keep that name in the file." :
                 " It has no Workshop Tools addon; export needs one later." + (later != null ? " " + later : "")) +
                "\n" + MapBuilder.Describe(r));
        }

        static ToolResult PickAddon(string wanted, out string chosen)
        {
            chosen = null;
            var have = AddonsHere();
            if (wanted.Length > 0)
            {
                chosen = (have ?? new List<string>()).FirstOrDefault(n => string.Equals(n, wanted, StringComparison.OrdinalIgnoreCase));
                if (chosen != null) return null;
                return ToolResult.Err("There is no Workshop Tools addon named " + wanted + ". " + (have == null || have.Count == 0
                    ? "The user has none yet: make the map without addon; export needs one later." : "Their addons: " + string.Join(", ", have.Take(30)) + ". Ask which one.") + " Nothing was made.");
            }
            if (have == null || have.Count == 0) return null;
            if (have.Count == 1) { chosen = have[0]; return null; }
            return ToolResult.Err("Which Workshop Tools addon is the map for? The user has several: " + string.Join(", ", have.Take(30)) + ". Ask them, then map_start with name and addon. Nothing was made.");
        }

        static List<string> FindAddons()
        {
            if (Addons.Missing(MapBuilder.Id, "cs2", "cs2-tools") != null) return null;
            var cs2 = Path.GetFullPath(Path.Combine(Path.GetDirectoryName(Addons.FindNeeded(MapBuilder.Id, "cs2-tools")), @"..\..\.."));   // as MapBuilder.Target
            var root = Path.Combine(cs2, @"content\csgo_addons");
            return Directory.Exists(root) ? Directory.GetDirectories(root).Select(Path.GetFileName).Where(n => n != "workshop_items" && n != "addon_template")
                                                     .OrderBy(n => n, StringComparer.OrdinalIgnoreCase).ToList() : new List<string>();
        }

        // ---------------------------------------------------------------- opening one
        static ToolResult Open(string file, string project, Func<bool> stopped)
        {
            var path = Tools.Resolve(file, project);
            if (!path.EndsWith(".blend", StringComparison.OrdinalIgnoreCase) || !File.Exists(path))
            {
                var here = Maps(project);
                return ToolResult.Err("No such .blend file: " + path + "." + (here.Count > 0 ? " Maps in the project folder: " + string.Join(", ", here.Take(20).Select(f => f.Name)) + "." : ""));
            }
            if (MapBuilder.Link() == null)
            {
                var s = MapBuilder.Start(Json.D("file", path), project, stopped);
                if (s.IsError) return s;
                var info = Info(stopped);
                if (info != null && !Same(Json.Str(info, "file", ""), path))
                    return ToolResult.Err("Blender is open, but it couldn't open " + Path.GetFileName(path) + ": the file may be damaged." + Older(path) + " Nothing was changed in it.");
                return ToolResult.Ok("Opened " + Path.GetFileName(path) + ". " + s.Text + About(info));
            }
            Dictionary<string, object> r;
            try { r = MapBuilder.Ask("project", Json.D("open", path), 300, stopped); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { return ToolResult.Err(Plain(e) + "." + (Plain(e).Contains("damaged") ? Older(path) : "")); }
            var left = Json.Str(r, "left", "");
            return ToolResult.Ok((Json.Bool(r, "already", false) ? "Blender has " + Path.GetFileName(path) + " open already." :
                                  "Blender now shows " + Path.GetFileName(path) + (left.Length > 0 ? "; the map open before, " + Path.GetFileName(left) + ", was saved first." : ".")) +
                                 "\n" + MapBuilder.Describe(r) + About(r));
        }

        static string Older(string path)
        {
            return File.Exists(path + "1") ? " Blender keeps the state before its last save beside it as " + Path.GetFileName(path) + "1; the user can copy that to a new name ending in .blend and open it." : "";
        }

        // ---------------------------------------------------------------- what the file remembers
        /// <summary>The open map's project: file, project (or null), dirty, save_error; null when Blender can't say.</summary>
        static Dictionary<string, object> Info(Func<bool> stopped)
        {
            if (MapBuilder.Link() == null) return null;
            try { return MapBuilder.Ask("project", Json.D(), 15, stopped); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { Log.W("map project: " + e.Message); return null; }
        }

        /// <summary>The project's memory as the model reads it, checked again: it comes from a file.</summary>
        static string About(Dictionary<string, object> info)
        {
            if (info == null) return "";
            var file = Json.Str(info, "file", "") ?? "";
            var p = Json.Sub(info, "project");
            if (p == null)
            {
                lock (Offered) if (!Offered.Add(file)) return "";
                return "\n" + (file.Length == 0 ? "This map isn't saved in a file." : Path.GetFileName(file) + " isn't a Reach map project, so Reach doesn't save it after each step.") +
                       " Offer the user once to make it one: with a name from them, map_start with name and keep true saves it as that name in the project folder" +
                       (file.Length > 0 ? "; the old file stays as it was last saved." : ".");
            }
            var map = Checked(p, "map", MapName);
            var addon = Checked(p, "addon", AddonName);
            var last = Clean(Json.Str(p, "last", ""), 100);
            var when = Regex.IsMatch(Json.Str(p, "when", "") ?? "", @"\A\d{4}-\d\d-\d\d \d\d:\d\d\z") ? Json.Str(p, "when") : "";
            var error = Clean(Json.Str(info, "save_error", ""), 200);
            return "\nMap file: " + file + ", saved after every step" + (error.Length > 0 ? " (the last save failed: " + error + ")" : "") + "." +
                   (map.Length > 0 ? " Export, compile and play use the map name " + map + (addon.Length > 0 ? " and the addon " + addon : "") + " unless the user names others." : "") +
                   (last.Length > 0 ? "\nThe last step in it: \"" + last + "\"" + (when.Length > 0 ? ", " + when : "") + "." : "");
        }

        static string Checked(Dictionary<string, object> p, string key, Regex rx)
        {
            var v = Json.Str(p, key, "") ?? "";
            return rx.IsMatch(v) ? v : "";
        }

        static string Clean(string s, int most)
        {
            s = Regex.Replace(Regex.Replace(s ?? "", @"[\x00-\x1f\x7f""]", " "), @"\s+", " ").Trim();
            return s.Length <= most ? s : s.Substring(0, most);
        }

        /// <summary>For map_export and map_compile, before the approval card: an empty addon or map is filled in from the open project,
        /// so that the card shows what is used and the run uses the same. Still empty: Target's error, and no card.</summary>
        public static ToolResult Before(string tool, Dictionary<string, object> a)
        {
            if (tool != "map_export" && tool != "map_compile" || a == null) return null;
            if (!Addons.Active(MapBuilder.Id) || !Addons.Installed(MapBuilder.Id)) return null;    // MapBuilder.Call says so
            Fill(a);
            if (tool == "map_compile" && Json.Bool(a, "cancel_bake", false)) return null;
            if (Json.Str(a, "addon", "").Trim().Length > 0 && Json.Str(a, "map", "").Trim().Length > 0) return null;
            string cs2, addon, map;
            return MapBuilder.Target(a, out cs2, out addon, out map);
        }

        /// <summary>Fills in an empty addon or map name from the open project, for export, compile and play.</summary>
        internal static void Fill(Dictionary<string, object> a)
        {
            if (a == null) return;
            bool addon = Json.Str(a, "addon", "").Trim().Length == 0, map = Json.Str(a, "map", "").Trim().Length == 0;
            if (!addon && !map) return;
            var info = Info(() => false);
            var p = info == null ? null : Json.Sub(info, "project");
            if (p == null) return;
            var had = Checked(p, "addon", AddonName);
            var name = Checked(p, "map", MapName);
            if (addon && had.Length > 0) a["addon"] = had;
            if (map && name.Length > 0) a["map"] = name;
        }

        /// <summary>After an export: the project remembers the addon and map name it went to.</summary>
        internal static void Remember(string addon, string map, Func<bool> stopped)
        {
            try { MapBuilder.Ask("project", Json.D("remember", Json.D("addon", addon, "map", map)), 30, stopped); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { Log.W("map project: " + e.Message); }
        }

        /// <summary>Where map_export keeps the Blender file: the open project itself, else (as before) map.blend in the project folder.</summary>
        internal static string BlendFor(string project, string map, Func<bool> stopped)
        {
            var info = Info(stopped);
            var file = info == null ? "" : Json.Str(info, "file", "") ?? "";
            if (Json.Sub(info, "project") != null && file.EndsWith(".blend", StringComparison.OrdinalIgnoreCase) && File.Exists(file)) return file;
            return Path.Combine(project, map + ".blend");
        }

        // ---------------------------------------------------------------- what is kept per map
        /// <summary>The open map's name for what is kept per map (versions, plan): its project file's name; "" when the open map
        /// isn't a project; null when Blender isn't open or can't say.</summary>
        internal static string OpenKey(Func<bool> stopped)
        {
            var info = Info(stopped);
            if (info == null) return null;
            return Json.Sub(info, "project") == null ? "" : Key(Json.Str(info, "file", ""));
        }

        internal static string Key(string file)
        {
            var s = Regex.Replace(Path.GetFileNameWithoutExtension(file ?? ""), @"[^\w\- ]", "_").Trim(' ', '.');
            return s.Length > 60 ? s.Substring(0, 60) : s;
        }

        /// <summary>The plan of the open map: a project has map-plan-name.json. The older map-plan.json (1.8.0) is read for a map that
        /// isn't a project, and for a project without a plan of its own only when the folder holds just this one map; it is then
        /// written to the project's own file and itself left as it is. Returns the file to read; write: the file to write.</summary>
        internal static string PlanFiles(string project, Func<bool> stopped, out string write)
        {
            var shared = Path.Combine(project, MapPlan.FileName);
            var maps = Maps(project);
            var key = OpenKey(stopped);
            if (key == null && maps.Count == 1) key = File.Exists(Own(project, Key(maps[0].Name))) ? Key(maps[0].Name) : "";   // Blender closed: the one map
            if (string.IsNullOrEmpty(key)) { write = shared; return shared; }
            write = Own(project, key);
            return File.Exists(write) || !File.Exists(shared) || maps.Count != 1 ? write : shared;
        }

        static string Own(string project, string key) { return Path.Combine(project, "map-plan-" + key + ".json"); }

        static bool Same(string a, string b)
        {
            try { return a.Length > 0 && string.Equals(Path.GetFullPath(a).TrimEnd('\\'), Path.GetFullPath(b).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase); }
            catch { return false; }
        }

        static string Plain(Exception e) { return Regex.Replace(e.Message, @"^(Blender: )?(\w+(Error|Exception): )?", "").TrimEnd('.'); }
    }
}
