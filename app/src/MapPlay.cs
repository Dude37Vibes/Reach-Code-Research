using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

namespace ReachCode
{
    /// <summary>The map builder's map_play: export, compile and open the map in Counter-Strike 2 after one approval, and the
    /// short answer about a compile that the model gets. The game is only ever started, through Steam and in the Workshop
    /// Tools' mode. Reach doesn't close it, write to it or look into it, and the only thing it asks Windows is whether a
    /// program named cs2 is running.</summary>
    public static class MapPlay
    {
        const string AppId = "730";

        // Replaced in tests, so that they start nothing.
        internal static Func<string, bool> Running = IsRunning;
        internal static Action<string, string> StartProgram = StartNow;
        internal static Func<string> Steam = FindSteam;
        internal static int WaitSeconds = 120, StaySeconds = 8;

        static bool IsRunning(string name)
        {
            var all = Process.GetProcessesByName(name);
            foreach (var p in all) p.Dispose();
            return all.Length > 0;
        }

        static void StartNow(string exe, string args)
        {
            if (Paths.TestHome) { File.AppendAllText(Path.Combine(Paths.Local, "started-outside.txt"), exe + " " + args + "\n"); return; }
            // through the shell, so Steam gets none of Reach's open files and isn't closed together with Reach
            using (Process.Start(new ProcessStartInfo(exe, args) { UseShellExecute = true, WorkingDirectory = Path.GetDirectoryName(exe) })) { }
        }

        static string FindSteam()
        {
            var at = new List<string>();
            try
            {
                using (var k = Registry.CurrentUser.OpenSubKey(@"Software\Valve\Steam"))
                    if (k != null) { at.Add(Convert.ToString(k.GetValue("SteamExe"))); at.Add(Convert.ToString(k.GetValue("SteamPath")) + "\\steam.exe"); }
            }
            catch { }
            at.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), "Steam", "steam.exe"));
            return at.Select(x => x.Replace('/', '\\')).FirstOrDefault(x => x.Length > 3 && x[1] == ':' && File.Exists(x));
        }

        /// <summary>What Steam is asked to start. -applaunch 730: Counter-Strike 2, with the options that follow. -tools: the
        /// Workshop Tools' mode. -insecure: without Valve's anti-cheat, so no protected server lets this game in. -addon: the
        /// addon the tools work on (their own start window passes it the same way). +map: load this map from it.</summary>
        internal static string Options(string addon, string map)
        {
            return "-applaunch " + AppId + " -tools -insecure -addon " + addon + " +map " + map;
        }

        // ---------------------------------------------------------------- before the approval
        /// <summary>What would make it fail for certain, said before the user is asked, or null.</summary>
        public static ToolResult Before(Dictionary<string, object> a)
        {
            if (!Addons.Active(MapBuilder.Id) || !Addons.Installed(MapBuilder.Id)) return null;   // MapBuilder.Call says so
            string cs2, addon, map;
            return Check(a, out cs2, out addon, out map);
        }

        static ToolResult Check(Dictionary<string, object> a, out string cs2, out string addon, out string map)
        {
            var bad = MapBuilder.Target(a, out cs2, out addon, out map);
            if (bad != null) return bad;
            // the name goes into the game's start options, where a space or a + would begin another option
            if (!Regex.IsMatch(addon, @"\A[A-Za-z0-9_][A-Za-z0-9_-]{0,79}\z")) return ToolResult.Err("Reach can't start the game with the addon \"" + addon + "\": its name may hold only letters, numbers, _ and -. The user can make one with a simpler name in the Workshop Tools.");
            if (addon == "addon_template") return ToolResult.Err("addon_template is what the Workshop Tools copy new addons from. Ask the user to create an addon of their own there.");
            if (!MapBuilder.Linked && !File.Exists(Source(cs2, addon, map)))
                return ToolResult.Err("Blender isn't open, and " + addon + " has no exported map named " + map + ". Open the map with map_start first (file = its .blend file).");
            if (Steam() == null) return ToolResult.Err("Steam wasn't found on this PC. Counter-Strike 2 can only be started through Steam; the user can open it once and ask again.");
            if (Held(Compiled(cs2, addon, map)))
                return ToolResult.Err("Another program holds the compiled map " + map + " open" + (Running("cs2") ? ", most likely Counter-Strike 2, which is running" : "") +
                    ", so it can't be replaced. Nothing was changed. Ask the user to type disconnect in the game's console (or to close the game), then use map_play again.");
            return null;
        }

        static string Source(string cs2, string addon, string map) { return Path.Combine(cs2, @"content\csgo_addons", addon, "maps", map + ".vmap"); }
        static string Compiled(string cs2, string addon, string map) { return Path.Combine(cs2, @"game\csgo_addons", addon, "maps", map + ".vpk"); }

        /// <summary>True when the file is there and something has it open in a way that stops the compiler from replacing it.</summary>
        static bool Held(string file)
        {
            if (!File.Exists(file)) return false;
            try { using (File.Open(file, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) return false; }
            catch (IOException) { return true; }
            catch (UnauthorizedAccessException) { return false; }      // read-only or no rights: the compile says that itself
        }

        /// <summary>The approval card: everything that will happen, in the order it happens.</summary>
        public static Dictionary<string, object> Card(Dictionary<string, object> a, string reason)
        {
            string cs2, addon, map;
            MapBuilder.Target(a, out cs2, out addon, out map);
            var source = cs2 == null || addon == null ? null : Source(cs2, addon, map);
            bool light = Json.Bool(a, "lighting", false), open = Running("cs2");
            var steps = new List<string>
            {
                MapBuilder.Linked || source == null || !File.Exists(source)
                    ? "1. Write the map from Blender into the addon " + addon + " as " + map + ", and save " + map + ".blend in the project folder. Files there with these names are kept as a copy first."
                    : "1. Blender isn't open, so use the map as it was last exported, on " + File.GetLastWriteTime(source).ToString("yyyy-MM-dd HH:mm") + ".",
                "2. Compile it with CS2's own tool, " + (light ? "with baked lighting. This can take many minutes. If this PC's graphics card can't do that, the map goes to your Reach Server for it, and the game doesn't open until it is back." : "without baked lighting: quick, but the map can look dark or flat.") + " It replaces the compiled map of that name.",
                open ? "3. Counter-Strike 2 is open now. Reach leaves it alone and tells you what to type there. If you close it before this step, Reach opens it as below."
                     : "3. Open Counter-Strike 2 through Steam with the Workshop Tools, this addon and this map." + (Running("steam") ? "" : " Steam isn't running, so it opens first and may ask you to sign in."),
                "How it opens: Steam " + Options(addon, map)
            };
            return Json.D("kind", "tool", "tool", "the map builder to export, compile and open this map in Counter-Strike 2",
                "args", Json.D("map", map, "addon", addon, "what happens", steps),
                "reason", (reason != null ? reason + " " : "") + "The game opens only for this map on your PC: in the Workshop Tools' mode and without anti-cheat (-insecure), so it can't join official or other protected servers. To play online afterwards, close it and start it from Steam as usual. Reach changes nothing in the game's own files.");
        }

        // ---------------------------------------------------------------- doing it
        public static ToolResult Play(Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            string cs2, addon, map;
            var bad = Check(a, out cs2, out addon, out map);
            if (bad != null) return bad;
            var said = new List<string>();
            if (MapBuilder.Linked)
            {
                ToolResult e;
                try { e = MapBuilder.Export(a, project, stopped); }
                catch (OperationCanceledException) { return ToolResult.Err("Stopped by the user during the export. Nothing was compiled and the game wasn't started."); }
                catch (Exception x) { return ToolResult.Err("The map could not be exported: " + x.Message + " Nothing was compiled and the game wasn't started."); }
                if (e.IsError) return e;
                said.Add(Without(e.Text, "Next: "));
            }
            else said.Add("Blender isn't open, so this is the map as it was exported on " + File.GetLastWriteTime(Source(cs2, addon, map)).ToString("yyyy-MM-dd HH:mm") + ".");
            if (stopped()) return ToolResult.Err("Stopped by the user after the export. Nothing was compiled and the game wasn't started.\n" + said[0]);

            bool light = Json.Bool(a, "lighting", false);
            var b = new Dictionary<string, object>(a); b["lighting"] = light;
            var c = MapBuilder.Compile(b, project, stopped);
            said.Add(Without(c.Text, "To play: "));
            if (c.IsError) return new ToolResult { IsError = true, Text = "The game wasn't started, because the map didn't compile.\n" + string.Join("\n", said) };
            var vpk = Compiled(cs2, addon, map);
            if (stopped()) return ToolResult.Err("Stopped by the user. The map is compiled, but the game wasn't started.\n" + string.Join("\n", said));

            if (!File.Exists(Path.Combine(cs2, @"game\csgo_addons", addon, "addoninfo.txt")))
                said.Add("The addon " + addon + " has no addoninfo.txt, so it was probably not created in the Workshop Tools. If the game doesn't open it, the user creates an addon there, and you use map_play with that one.");
            if (light && MapLight.Waits(vpk))
                return ToolResult.Ok("The game wasn't started: the map has no baked lighting yet. Once it is back, use map_play with lighting true again. To walk through it now, without baked lighting, use map_play with lighting false.\n" + string.Join("\n", said));
            if (!MapLight.Lit(vpk) && (!light || c.Text.StartsWith(MapLight.NotBaked))) said.Add("The map has no baked lighting: dark or flat is normal now, so don't change lamps because of it.");
            var type = "In its console (usually the key left of 1; if nothing opens: Settings > Game > Enable Developer Console) the user types: map " + map;
            if (Running("cs2"))
                return ToolResult.Ok("The map is ready. Counter-Strike 2 is already open, so Reach left it alone. Tell the user:\n" +
                    "- If it was opened with the Workshop Tools and the addon " + addon + ": " + type + "\n" +
                    "- If not: close it when it suits them, and you use map_play again.\n" + Ask + "\n\n" + string.Join("\n", said));
            return Open(addon, map, type, string.Join("\n", said), stopped);
        }

        static ToolResult Open(string addon, string map, string type, string said, Func<bool> stopped)
        {
            var steam = Steam();
            if (steam == null) return ToolResult.Err("The map is compiled, but Steam wasn't found, so the game wasn't started.\n" + said);
            bool steamOn = Running("steam");
            try { StartProgram(steam, Options(addon, map)); }
            catch (Exception e) { return ToolResult.Err("The map is compiled, but Steam could not be started: " + e.Message + "\n" + said); }
            var sw = Stopwatch.StartNew();
            while (!Running("cs2"))
            {
                if (stopped()) return ToolResult.Err("Stopped by the user. Steam was already asked to open the game, so it may still come up; the user can close it.\n" + said);
                if (sw.Elapsed.TotalSeconds > WaitSeconds)
                    return ToolResult.Err("The map is compiled and Steam was asked to open the game, but it isn't up after " + WaitSeconds + " seconds. Ask the user to look at Steam's window: " +
                        (steamOn ? "" : "it wasn't running before, so it may want them to sign in; ") + "it may be updating the game or showing a question. Don't start it again before they answer. Once the game is open: " + type + "\n" + said);
                Thread.Sleep(500);
            }
            var up = Stopwatch.StartNew();
            while (up.Elapsed.TotalSeconds < StaySeconds)               // a game that can't start is gone again within seconds
            {
                if (stopped()) break;
                if (!Running("cs2")) return ToolResult.Err("The map is compiled, but the game closed again right after it opened. Ask the user what it showed. They can start the Workshop Tools from Steam, choose the addon " + addon + ", and then: " + type + "\n" + said);
                Thread.Sleep(500);
            }
            return ToolResult.Ok("The map is compiled and Counter-Strike 2 is opening with the Workshop Tools, the addon " + addon + " and the map " + map + ". This can take a minute or two. Reach can't see whether the map loaded; if it isn't there once the game is up: " + type + "\n" + Ask + "\n\n" + said);
        }

        /// <summary>For the model, after the user has the map in front of them.</summary>
        internal const string Ask = "Now stop building and ask the user to walk through it and tell you what felt wrong: too dark, too narrow or too big, stuck somewhere, can't buy, can't plant? Then change only that. (Buying also ends when the buy time is over, and only a T with the bomb can plant.)";

        static string Without(string text, string start)
        {
            return string.Join("\n", (text ?? "").Split('\n').Where(x => !x.StartsWith(start, StringComparison.Ordinal))).Trim();
        }

        // ---------------------------------------------------------------- the compile's answer
        // Lines CS2's compiler writes in every good run, or that only sound like a fault.
        static readonly Regex Usual = new Regex(@"detail_prop_types|public ?key|will not sign|not signing|signing keys|leaked KeyValues|bytes leaked|^Leaking \d+ elements|physics world|Nav settings not found|error=\d|^\s*(\+-|-|>>NAVGEN: stage)\s|Re-trying vrad3", RegexOptions.IgnoreCase);
        static readonly Regex Zero = new Regex(@"\b(0|no) (failed|errors?|warnings?|missing)\b", RegexOptions.IgnoreCase);
        static readonly Regex Bad = new Regex(@"\b(error|errors|fatal|fail|fails|failed|failure|exception|crash(ed)?|unable to|cannot|can't|could not|couldn't|denied|missing|invalid|not found|leak(ed|s)?)\b", RegexOptions.IgnoreCase);
        static readonly Regex Warns = new Regex(@"\b(warning|warn)\b|\bWARNING!", RegexOptions.IgnoreCase);
        static readonly Regex Counts = new Regex(@"(\d+) compiled, (\d+) failed", RegexOptions.IgnoreCase);
        static readonly Regex Material = new Regex(@"[\w\-./\\]+\.vmat\b|material '([^']+)'|material ""([^""]+)""", RegexOptions.IgnoreCase);
        static readonly Regex NoFile = new Regex(@"missing|not found|fail|unable|could ?n.t|cannot|not load|invalid", RegexOptions.IgnoreCase);

        // What the usual messages mean, in plain words. Only said when a line of the log has the words.
        static readonly string[][] Causes = {
            new[] { @"denied|sharing violation|used by another process|ERROR_SHARING|write (temporary )?vpk|ERROR_ACCESS", "The compiled map couldn't be written. Counter-Strike 2 or the tools most likely have it open: the user types disconnect in the game's console or closes the game, then try again." },
            new[] { @"not enough (disk )?space|disk (is )?full|ERROR_DISK_FULL", "The drive with Counter-Strike 2 is full. The user has to free some space." },
            new[] { @"out of memory|bad allocation|device (lost|removed)", "The PC or its graphics card ran out of memory. The user closes other programs, then try again." },
            new[] { @"missing a required entity", "The map lacks something CS2 needs, usually spawns. Add spawns for both teams and export again." },
            new[] { @"\bleak(ed|s)?\b", "The map isn't closed: somewhere the inside touches the empty space outside. Look for a missing wall, floor or ceiling, or a gap between pieces." },
            new[] { @"degenerate|no geometry|zero[- ]area|inconsistent face|non-?planar|edge count", "A piece has a broken shape: faces with no area, open edges or too many of them. Build the piece that was changed last again with box, wall or room." },
            new[] { @"CDataModel: Failed to open|Unserialize: Unable", "The compiler couldn't read the map file. Export it again." },
            new[] { @"Bomb Damage.*fail|fail.*bomb", "The bomb site's data couldn't be made. Check that the bomb zones stand on a floor players can reach." },
        };

        /// <summary>The compile log as the model gets it: what is wrong in plain words, then a few of the compiler's own lines.</summary>
        internal static string Report(string log, bool good)
        {
            var errors = new List<string>(); var warnings = new List<string>();
            var seen = new HashSet<string>();
            int moreErrors = 0, moreWarnings = 0;
            var lines = (log ?? "").Split('\n').Select(x => x.Trim()).Where(x => x.Length > 0).ToList();
            foreach (var line in lines)
            {
                if (Usual.IsMatch(line) || Counts.IsMatch(line)) continue;
                var test = Zero.Replace(line, "");
                bool warn = Warns.IsMatch(test);
                if (!warn && !Bad.IsMatch(test)) continue;
                if (!seen.Add(Regex.Replace(line, @"\d+", "#").ToLowerInvariant())) continue;   // the same message about other numbers
                if (warn) { if (warnings.Count < 5) warnings.Add(line); else moreWarnings++; }
                else { if (errors.Count < 8) errors.Add(line); else moreErrors++; }
            }
            var all = errors.Concat(warnings).ToList();
            var why = new List<string>();
            var names = new List<string>();
            foreach (var line in all)
                if (NoFile.IsMatch(line))
                    foreach (Match m in Material.Matches(line))
                    {
                        var n = m.Groups[1].Success ? m.Groups[1].Value : m.Groups[2].Success ? m.Groups[2].Value : m.Value;
                        if (!names.Contains(n, StringComparer.OrdinalIgnoreCase) && names.Count < 5) names.Add(n);
                    }
            if (names.Count > 0) why.Add("CS2 can't use the material " + string.Join(", ", names) + ". Check the path given to material(), or take concrete, light, dark or grid.");
            foreach (var c in Causes) if (all.Any(x => Regex.IsMatch(x, c[0], RegexOptions.IgnoreCase))) why.Add(c[1]);
            if (lines.Any(x => Regex.IsMatch(x, @"loaded with 0 nav areas", RegexOptions.IgnoreCase))) why.Add("The compiler found no floor to walk on, so bots can't move. Check that the rooms have floors and enough height.");

            var count = lines.Select(x => Counts.Match(x)).LastOrDefault(m => m.Success);
            var text = new List<string>();
            if (count != null && count.Groups[2].Value != "0") text.Add(count.Groups[2].Value + " part(s) of the map failed.");
            if (why.Count > 0) text.Add("What it means:\n- " + string.Join("\n- ", why));
            if (errors.Count > 0) text.Add("Errors:\n- " + string.Join("\n- ", errors.Select(Short)) + (moreErrors > 0 ? "\n- and " + moreErrors + " more in the log" : ""));
            if (warnings.Count > 0) text.Add("Warnings:\n- " + string.Join("\n- ", warnings.Select(Short)) + (moreWarnings > 0 ? "\n- and " + moreWarnings + " more in the log" : ""));
            if (good && text.Count == 0) text.Add("No errors or warnings.");
            if (!good && errors.Count == 0) text.Add(lines.Count == 0 ? "The compiler wrote nothing." : "The compiler named no error. Its last lines:\n" + string.Join("\n", lines.Skip(Math.Max(0, lines.Count - 8)).Select(Short)));
            return string.Join("\n", text);
        }

        static string Short(string line)
        {
            // long paths into the game's folder say nothing new
            line = Regex.Replace(line, @"[A-Za-z]:[\\/][^""'|<>]*?[\\/](content|game)[\\/]csgo_addons[\\/]", "", RegexOptions.IgnoreCase);
            return line.Length > 220 ? line.Substring(0, 220) + "..." : line;
        }

        /// <summary>After a compile that failed or was stopped: what "map name" would show now, as a line of its own, or "".</summary>
        internal static string Old(string vpk, DateTime began, string map)
        {
            if (!File.Exists(vpk)) return "";
            return File.GetLastWriteTimeUtc(vpk) < began
                ? "\nThe compiled map from " + File.GetLastWriteTime(vpk).ToString("yyyy-MM-dd HH:mm") + " is still there. \"map " + map + "\" in the game shows that older one, without the latest changes."
                : "\nThe compiled file " + map + ".vpk may be incomplete. Don't let the user play it before a compile has gone well.";
        }
    }
}
