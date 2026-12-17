using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReachCode
{
    /// <summary>The CS2 map builder add-on's tools. Blender runs the add-on's script, which listens on 127.0.0.1 and answers
    /// only requests with the secret made for that start. The map file goes into a Workshop Tools addon folder, and CS2's own
    /// compiler builds it. Nothing of the game itself is changed, and cs2.exe is never touched.</summary>
    public static class MapBuilder
    {
        public const string Id = "map-builder";
        public static readonly string[] ToolNames = { "map_start", "map_run", "map_view", "map_selected", "map_check", MapProps.Tool, MapAssets.Tool, "map_plan", "map_export", "map_compile", "map_play", MapVersions.Tool };
        static string LinkFile { get { return Path.Combine(Paths.Local, "blender-link.json"); } }

        public static ToolResult Call(string tool, Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            if (!Addons.Active(Id) || !Addons.Installed(Id)) return ToolResult.Err("The CS2 map builder isn't installed. The user can install it with the Reach App button at the top of the chat.");
            switch (tool)
            {
                case "map_start": return MapPlan.AfterStart(MapProject.Start(a, project, stopped), project, stopped);
                case "map_plan": return MapPlan.Call(a, project, stopped);
                case "map_run":
                    {
                        var code = Json.Str(a, "code", "");
                        if (code.Trim().Length == 0) return ToolResult.Err("No code given.");
                        var r = Ask("run", Json.D("code", code, "title", Json.Str(a, "title", ""), "picked", Json.Sub(a, "picked")), 120, stopped);
                        var error = Json.Str(r, "error");
                        var text = (error != null ? "The step failed. What Reach's own building functions did in it was taken back; what the step changed through bpy itself stays changed:\n" + error + "\n" : "Done.\n") +
                                   (Json.Str(r, "output", "").Length > 0 ? "Output:\n" + Json.Str(r, "output") + "\n" : "") + Describe(r);
                        return new ToolResult { Text = text, IsError = error != null };
                    }
                case "map_view":
                    {
                        var from = Json.Str(a, "from", "iso");
                        var r = Ask("view", Json.D("from", from), 60, stopped);
                        // a data: line is how the chat page turns a tool's picture into one the model sees
                        return ToolResult.Ok("Blender's 3D view (" + from + (from == "t" || from == "ct" ? "; zones and markers hidden" : "; T buy zone orange, CT buy zone blue, bomb site A red, B purple, spawns and lamps yellow") + "):\ndata:image/png;base64," + Json.Str(r, "png"));
                    }
                case "map_selected": return ToolResult.Ok(Json.Str(Ask("selected", Json.D(), 30, stopped), "text", ""));
                case "map_check": return MapCheck.Call(a, stopped);
                case MapProps.Tool: return MapProps.Find(a, stopped);
                case "map_export": return Export(a, project, stopped);
                case "map_compile": return MapLight.Alone(stopped, () => Compile(a, project, stopped));
                case "map_play": return MapLight.Alone(stopped, () => MapPlay.Play(a, project, stopped));
                case MapVersions.Tool: return MapVersions.Call(a, project, stopped);
            }
            return ToolResult.Err("Unknown tool: " + tool);
        }

        /// <summary>True when a step only calls the add-on's building functions (checked by the add-on in Blender).</summary>
        public static bool OnlySteps(string code)
        {
            try { return Json.Bool(Ask("check", Json.D("code", code ?? ""), 10, () => false), "simple", false); } catch { return false; }
        }

        // ---------------------------------------------------------------- Blender
        internal static string Describe(Dictionary<string, object> r)
        {
            var ents = Json.Sub(r, "entities");
            return "Map in Blender now: " + Json.Int(r, "blocks", 0) + " block(s)" +
                   (Json.Arr(r, "names").Count > 0 ? " (" + string.Join(", ", Json.Arr(r, "names").Select(Convert.ToString)) + ")" : "") +
                   (ents != null && ents.Count > 0 ? "; " + string.Join(", ", ents.Select(e => e.Value + " x " + e.Key)) : "") + "." +
                   (Json.Str(r, "selected") != null ? "\nSelected by the user in Blender: " + Json.Str(r, "selected") + "." : "") +
                   (Json.Arr(r, "broken").Count > 0 ? "\nA part of the map builder doesn't work; tell the user, and that installing the add-on again may help: " + string.Join("; ", Json.Arr(r, "broken").Select(Convert.ToString)) + "." : "") +
                   (Json.Arr(r, "look").Count > 0 ? "\nReach checked the places and found real faults. Put these right before you say it is done: " + string.Join("; ", Json.Arr(r, "look").Select(Convert.ToString)) + "." : "");
        }

        /// <summary>A Blender that Reach opened is there.</summary>
        internal static bool Linked { get { return Link() != null; } }

        internal static Dictionary<string, object> Link()
        {
            try
            {
                var d = Json.Obj(File.ReadAllText(LinkFile));
                using (var p = Process.GetProcessById(Json.Int(d, "pid", 0)))   // the number may be another program's by now
                    return p.ProcessName.StartsWith("blender", StringComparison.OrdinalIgnoreCase) || Paths.TestHome ? d : null;
            }
            catch { return null; }
        }

        internal static Dictionary<string, object> Ask(string op, Dictionary<string, object> args, int seconds, Func<bool> stopped)
        {
            var link = Link();
            if (link == null) throw new InvalidOperationException("Blender isn't open. Use map_start first.");
            using (var c = new TcpClient())
            {
                c.Connect(IPAddress.Loopback, Json.Int(link, "port", 0));
                var s = c.GetStream();
                var b = Encoding.UTF8.GetBytes(Json.Write(Json.D("secret", Json.Str(link, "secret"), "op", op, "args", args, "wait", seconds)) + "\n");
                s.Write(b, 0, b.Length);
                var data = new MemoryStream();
                var buf = new byte[65536];
                var sw = Stopwatch.StartNew();
                while (true)
                {
                    if (stopped()) throw new OperationCanceledException("Stopped by the user. The step may still finish in Blender.");
                    if (sw.Elapsed.TotalSeconds > seconds + 30) throw new TimeoutException("Blender didn't answer in time. A long step, or a menu or dialog open in it, holds it up.");
                    if (!s.DataAvailable)
                    {
                        if (c.Client.Poll(200000, SelectMode.SelectRead) && c.Client.Available == 0) throw new IOException("Blender closed the link. If it was closed, use map_start again.");
                        continue;
                    }
                    int n = s.Read(buf, 0, buf.Length);
                    if (n <= 0) throw new IOException("Blender closed the link.");
                    data.Write(buf, 0, n);
                    if (buf[n - 1] == (byte)'\n') break;
                    if (data.Length > 40 * 1024 * 1024) throw new IOException("Blender's answer is too large.");
                }
                var r = Json.Obj(Encoding.UTF8.GetString(data.ToArray()));
                if (!Json.Bool(r, "ok", false)) throw new InvalidOperationException("Blender: " + Json.Str(r, "error", "no answer"));
                return Json.Sub(r, "result");
            }
        }

        internal static ToolResult Start(Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            if (Link() != null)
                try { return ToolResult.Ok("Blender is already open and linked.\n" + Describe(Ask("status", Json.D(), 15, stopped))); }
                catch (Exception e) { return ToolResult.Err("A linked Blender is open but doesn't answer: " + e.Message + " Ask the user to look at its window."); }
            var missing = Addons.Missing(Id, "blender");
            if (missing != null) return ToolResult.Err(missing);
            var exe = Addons.FindNeeded(Id, "blender");
            string file = null;
            if (!string.IsNullOrEmpty(Json.Str(a, "file")))
            {
                file = Tools.Resolve(Json.Str(a, "file"), project);
                if (!file.EndsWith(".blend", StringComparison.OrdinalIgnoreCase) || !File.Exists(file)) return ToolResult.Err("No such .blend file: " + file);
            }
            try { File.Delete(LinkFile); } catch { }
            // --factory-startup: the same Blender for everyone, without saving over the user's own preferences;
            // --disable-autoexec: scripts inside a .blend file don't run
            var psi = new ProcessStartInfo(exe, "--factory-startup --disable-autoexec " + (file != null ? "\"" + file + "\" " : "") +
                                                "--python \"" + Path.Combine(Addons.Folder(Id), "reach_blender.py") + "\"") { UseShellExecute = false, WorkingDirectory = project };
            psi.EnvironmentVariables["REACH_BLENDER_SECRET"] = Text.RandomId(24);
            psi.EnvironmentVariables["REACH_BLENDER_LINK"] = LinkFile;
            psi.EnvironmentVariables["REACH_CS2"] = MapProps.GameFolder() ?? "";
            // its settings, recent files and caches go here, not into the user's own Blender settings
            psi.EnvironmentVariables["BLENDER_USER_RESOURCES"] = Paths.Dir(Path.Combine(Paths.Local, "blender"));
            var p = Process.Start(psi);
            for (int i = 0; i < 300; i++)
            {
                Thread.Sleep(200);
                if (stopped()) return ToolResult.Err("Stopped by the user.");
                if (p.HasExited) return ToolResult.Err("Blender closed right after starting (exit code " + p.ExitCode + ").");
                if (Link() == null) continue;
                var later = Addons.Missing(Id, "cs2", "cs2-tools");
                return ToolResult.Ok("Blender is open and linked; the user sees every step there.\n" + Describe(Ask("status", Json.D(), 30, stopped)) +
                                     (later != null ? "\nBuilding works now, but exporting and compiling need more. " + later : ""));
            }
            return ToolResult.Err("Blender started, but its link with Reach didn't come up within a minute. In Blender, Window > Toggle System Console shows why.");
        }

        // ---------------------------------------------------------------- Counter-Strike 2
        /// <summary>The CS2 folder, the addon's folder name as it is on disk and the checked map name, or an error.</summary>
        internal static ToolResult Target(Dictionary<string, object> a, out string cs2, out string addon, out string map)
        {
            addon = null;
            MapProject.Fill(a);                                            // an empty addon or map: the open project's
            map = Json.Str(a, "map", "").Trim();
            cs2 = null;
            var missing = Addons.Missing(Id, "cs2", "cs2-tools");
            if (missing != null) return ToolResult.Err(missing);
            cs2 = Path.GetFullPath(Path.Combine(Path.GetDirectoryName(Addons.FindNeeded(Id, "cs2-tools")), @"..\..\.."));   // from game\bin\win64
            var root = Path.Combine(cs2, @"content\csgo_addons");
            var have = Directory.Exists(root) ? Directory.GetDirectories(root).Select(Path.GetFileName).Where(n => n != "workshop_items").ToList() : new List<string>();
            var wanted = Json.Str(a, "addon", "").Trim();
            addon = have.FirstOrDefault(n => string.Equals(n, wanted, StringComparison.OrdinalIgnoreCase));   // only an existing folder right below root
            if (addon == null) return ToolResult.Err((wanted.Length == 0 ? "No addon named. " : "There is no addon named " + wanted + ". ") +
                (have.Count == 0 ? "The user has none yet: ask them to start the CS2 Workshop Tools and create a new addon there." : "Addons on this PC: " + string.Join(", ", have) + "."));
            if (!Regex.IsMatch(map, @"\A[a-z0-9_]{1,40}\z")) return ToolResult.Err("The map name may hold only small letters, numbers and _.");
            return null;
        }

        internal static ToolResult Export(Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            string cs2, addon, map;
            var bad = Target(a, out cs2, out addon, out map);
            if (bad != null) return bad;
            var temp = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps")), map + ".new");
            try
            {
                var blend = MapProject.BlendFor(project, map, stopped);
                string blendBackup = null;
                if (File.Exists(blend))
                {
                    blendBackup = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps", "backups")), addon + "-" + map + "-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".blend");
                    File.Copy(blend, blendBackup, true);
                }
                MapAssets.Link(project, stopped);                              // free library items in the map get their newest content
                var r = Ask("export", Json.D("path", temp, "blend", blend), 300, stopped);
                var dest = Path.Combine(Paths.Dir(Path.Combine(cs2, @"content\csgo_addons", addon, "maps")), map + ".vmap");
                string backup = null;
                if (File.Exists(dest))
                {
                    backup = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps", "backups")), addon + "-" + map + "-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".vmap");
                    File.Copy(dest, backup, true);
                }
                File.Copy(temp, dest, true);
                var items = MapAssets.Export(project, Path.Combine(cs2, @"content\csgo_addons", addon), map, (op, args, seconds) => Ask(op, args, seconds, stopped));
                var warn = Json.Arr(r, "warnings").Select(Convert.ToString).ToList();
                MapProject.Remember(addon, map, stopped);
                return ToolResult.Ok("Wrote " + dest + " (" + Json.Int(r, "blocks", 0) + " blocks, " + Json.Int(r, "entities", 0) + " entities)." +
                    (backup != null ? "\nThe map file that was there is kept as " + backup : "") + "\nBlender file: " + Json.Str(r, "blend") + (blendBackup != null ? "\nThe Blender file that was there is kept as " + blendBackup : "") +
                    (warn.Count > 0 ? "\nLook at these: " + string.Join("; ", warn) + "." : "") + items + "\nNext: map_compile. Hammer can also open the file.");
            }
            finally { try { File.Delete(temp); } catch { } }
        }

        /// <summary>A folder in the project that bakes the lighting on another PC with one double-click, or null.</summary>
        static string BakeFolder(string project, string map, string vmap, string vpk, MapLight.Files files)
        {
            try
            {
                var to = Paths.Dir(Path.Combine(project, map + "-lighting"));
                foreach (var f in new[] { "bake-lighting.ps1", "START-HERE.cmd" }) File.Copy(Path.Combine(Addons.Folder(Id), f), Path.Combine(to, f), true);
                foreach (var old in Directory.GetFiles(to, "*.vmap")) File.Delete(old);
                File.Copy(vmap, Path.Combine(to, map + ".vmap"), true);
                MapLight.CopyTo(files, to);
                File.WriteAllText(Path.Combine(to, "where-it-goes.txt"), vpk + "\r\n");
                return to;
            }
            catch (Exception e) { Log.W("bake folder: " + e.Message); return null; }
        }

        internal static ToolResult Compile(Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            string cs2, addon, map;
            var bad = Target(a, out cs2, out addon, out map);
            if (bad != null) return bad;
            var vmap = Path.Combine(cs2, @"content\csgo_addons", addon, "maps", map + ".vmap");
            if (!File.Exists(vmap)) return ToolResult.Err("No such map file: " + vmap + ". Use map_export first.");
            var vpk = Path.Combine(cs2, @"game\csgo_addons", addon, "maps", map + ".vpk");
            bool light = Json.Bool(a, "lighting", true);
            var known = MapLight.Known(a, vmap, vpk, light);
            if (known != null) return known;
            var bin = Path.Combine(cs2, @"game\bin\win64");
            var items = MapAssets.Compile(cs2, addon, map, stopped);           // first the free library items it uses
            if (stopped()) return ToolResult.Err("The compile was stopped by the user.");
            // visibility is left out: a small map doesn't need it
            var args = "-fshallow -unbufferedio -noassert -nompi -nop4 -i \"" + vmap + "\" -world -phys -nav" +
                       (light ? " -bakelighting -lightmapMaxResolution 512 -lightmapVRadQuality 0" : "");
            var began = DateTime.UtcNow.AddSeconds(-2);
            var text = new StringBuilder();
            using (var p = new Process { StartInfo = new ProcessStartInfo(Path.Combine(bin, "resourcecompiler.exe"), args) {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = bin } })
            {
                var all = new Tools.Output(p, d => { lock (text) if (text.Length < 2000000) text.Append(d).Append('\n'); });
                var sw = Stopwatch.StartNew();
                p.Start();
                p.BeginOutputReadLine(); p.BeginErrorReadLine();
                Tools.Track(p);
                try
                {
                    while (!p.WaitForExit(300))
                    {
                        bool stop = stopped();
                        if (!stop && sw.Elapsed.TotalMinutes < 60) continue;
                        Tools.KillTree(p);
                        return ToolResult.Err((stop ? "The compile was stopped by the user." : "The compile was stopped after an hour.") + MapPlay.Old(vpk, began, map));
                    }
                }
                finally { Tools.Untrack(p); }
                all.Rest(stopped);
                string log;
                lock (text) log = text.ToString();
                var logFile = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps")), map + "-compile.log");
                try { File.WriteAllText(logFile, "resourcecompiler.exe " + args + "\n" + log); } catch { }
                if (light && log.IndexOf("ray tracing not supported", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    var keep = Path.Combine(Paths.Local, "maps", map + "-compile-lighting.log");
                    try { File.Copy(logFile, keep, true); } catch { }
                    var plain = new Dictionary<string, object>(a); plain["lighting"] = false;
                    var second = Compile(plain, project, stopped);
                    var files = MapLight.Uses(vmap, vpk);
                    var folder = BakeFolder(project, map, vmap, vpk, files);
                    var sent = second.IsError ? "" : MapLight.Send(addon, map, vmap, vpk, files, stopped);
                    return new ToolResult { IsError = second.IsError, Text = MapLight.NotBaked + ": CS2's tool needs a graphics card with ray tracing, and it says this PC's card or driver can't do that. " +
                        "Trying again here won't help. " + sent + files.Note + (folder == null ? "A PC with such a card and the Workshop Tools can bake it from the same .vmap file." :
                        "By hand, on any PC with such a card, Counter-Strike 2 and the Workshop Tools: the user copies the folder " + folder +
                        " there, stops Reach Server if it runs there, double-clicks \"START-HERE.cmd\", and copies the finished " + map + ".vpk back over " + vpk + ".") + " Log: " + keep + "\nReach compiled the map without baked lighting instead:\n" + second.Text };
                }
                bool made = File.Exists(vpk) && File.GetLastWriteTimeUtc(vpk) >= began;
                bool good = p.ExitCode == 0 && made && log.IndexOf("Map build FAILED", StringComparison.OrdinalIgnoreCase) < 0;
                var head = good
                    ? "Compiled in " + (int)sw.Elapsed.TotalSeconds + " s: " + vpk + "\nTo play: start CS2 with the Workshop Tools and the addon " + addon + ", then type in its console: map " + map + "\n"
                    : "The compile didn't finish well (exit code " + p.ExitCode + (made ? "" : ", no new " + map + ".vpk") + "). If CS2 has this map open, it must be closed first." +
                      (light ? " If the messages are about lighting, try again with lighting false." : "") + "\n";
                return new ToolResult { Text = head + MapPlay.Report(log, good) + (good ? "" : MapPlay.Old(vpk, began, map)) + items + "\nFull log: " + logFile, IsError = !good };
            }
        }
    }
}
