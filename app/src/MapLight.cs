using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReachCode
{
    /// <summary>Baked lighting for a PC whose graphics card can't do ray tracing: the map goes to the Reach Server, the user starts
    /// the bake there ("Bake map lighting (CS2)" in the Start menu), and this fetches the finished map and puts it in place, also
    /// after the app was closed meanwhile. One small file per map remembers what was sent.</summary>
    public static class MapLight
    {
        const string Api = "/reach/api/bakes";
        const long MaxMap = 64000000, MaxFile = 200000000, MaxAll = 1000000000, MaxResult = 2000000000;      // the first three and MaxFiles as in bakes.py
        const int MaxFiles = 500;
        const string HowTo = "On the PC with the Reach Server, open the Start menu and click \"Bake map lighting (CS2)\". Counter-Strike 2 and its Workshop Tools must be installed there too. " +
            "During the bake the model is away, so Reach answers nobody; how long that takes can't be known beforehand, from a minute to hours. Reach comes back by itself, and this app then puts the finished map in place, also if it was closed meanwhile.";
        internal const string NotBaked = "The lighting could not be baked";
        static readonly object Gate = new object();          // one at a time: a compile, or a look at what was sent
        static Timer timer;

        static string Maps { get { return Paths.Dir(Path.Combine(Paths.Local, "maps")); } }
        static string Folder { get { return Path.Combine(Maps, "bakes"); } }
        static string FileOf(string vpk) { return Path.Combine(Folder, Text.Sha(vpk.ToLowerInvariant()) + ".json"); }
        static Dictionary<string, object> Load(string file) { try { return Json.Obj(File.ReadAllText(file)); } catch { return null; } }
        static void Save(Dictionary<string, object> r) { Paths.Dir(Folder); Text.Replace(FileOf(Json.Str(r, "vpk")), Json.Write(r)); }
        static bool Waiting(Dictionary<string, object> r) { return Json.Str(r, "state") == "sent"; }

        static string Sha(string file)
        {
            using (var h = SHA256.Create())
            using (var f = File.OpenRead(file)) return BitConverter.ToString(h.ComputeHash(f)).Replace("-", "").ToLowerInvariant();
        }

        /// <summary>What a map file holds, without the ids that are new in every export: two exports of an unchanged map are the same here.</summary>
        static string Content(byte[] data)
        {
            var text = System.Text.Encoding.GetEncoding(28591).GetString(data);
            if (text.StartsWith("<!-- dmx encoding keyvalues2 "))
                text = Regex.Replace(text, "(\"elementid\" |\"referenceID\" \"uint64\" )\"[^\"]*\"", "$1");
            using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(System.Text.Encoding.GetEncoding(28591).GetBytes(text))).Replace("-", "").ToLowerInvariant();
        }

        /// <summary>This compiled map waits for its lighting on the Reach Server.</summary>
        internal static bool Waits(string vpk) { var r = Load(FileOf(vpk)); return r != null && Waiting(r); }
        /// <summary>This compiled map is the one with baked lighting that came from the Reach Server.</summary>
        internal static bool Lit(string vpk) { return Lit(Load(FileOf(vpk)), vpk); }
        static bool Lit(Dictionary<string, object> r, string vpk) { return Json.Str(r, "state") == "placed" && File.Exists(vpk) && Sha(vpk) == Json.Str(r, "result"); }

        /// <summary>The version of the Counter-Strike 2 that holds this file, or "".</summary>
        static string Build(string vpk)
        {
            try
            {
                var cs2 = vpk.Substring(0, vpk.LastIndexOf(@"\game\csgo_addons\", StringComparison.OrdinalIgnoreCase));
                return Regex.Match(File.ReadAllText(Path.Combine(cs2, @"game\csgo\steam.inf")), @"(?m)^PatchVersion=([0-9.]+)").Groups[1].Value;
            }
            catch { return ""; }
        }

        /// <summary>Called once when the app starts: looks every minute while something is waiting.</summary>
        public static void Start() { timer = new Timer(_ => Tick(), null, 20000, 60000); }

        internal static void Tick()
        {
            if (!Monitor.TryEnter(Gate)) return;             // a compile is running, or the last look still is
            try
            {
                if (!Directory.Exists(Folder)) return;
                foreach (var f in Directory.GetFiles(Folder, "*.json"))
                {
                    var r = Load(f);
                    if (r == null || !Waiting(r)) continue;
                    var said = Look(r);
                    if (Waiting(r) && !Json.Bool(r, "tell", false)) continue;       // nothing the user has to know now
                    r["tell"] = false; r["said"] = said; Save(r);
                    Log.W("map bake: " + said);
                    App.Tell(said);
                }
            }
            catch (Exception e) { Log.W("map bake: " + e.Message); }
            finally { Monitor.Exit(Gate); }
        }

        /// <summary>Runs a compile while nothing else here touches the map.</summary>
        public static ToolResult Alone(Func<bool> stopped, Func<ToolResult> compile)
        {
            while (!Monitor.TryEnter(Gate, 300)) if (stopped()) return ToolResult.Err("Stopped by the user.");
            try { return compile(); } finally { Monitor.Exit(Gate); }
        }

        /// <summary>The answer to a compile when this same map file is on the server already, or was baked there; or when the bake is to be
        /// cancelled. Null: compile.</summary>
        public static ToolResult Known(Dictionary<string, object> a, string vmap, string vpk, bool light)
        {
            var r = Load(FileOf(vpk));
            if (Json.Bool(a, "cancel_bake", false))
            {
                if (r == null) return ToolResult.Ok("No bake of this map is waiting on the Reach Server.");
                if (!Waiting(r))
                {
                    File.Delete(FileOf(vpk));
                    return ToolResult.Ok("No bake of this map is waiting. Reach forgot the last one, so the next compile starts from the beginning; the map in the game stays as it is.");
                }
                try { Remove(r); } catch (Exception e) { return ToolResult.Err("The bake could not be cancelled: " + e.Message); }
                File.Delete(FileOf(vpk));
                return ToolResult.Ok("The bake was cancelled. If the Reach Server was baking it just now, that goes on until the compiler is done, and the result is thrown away; closing its window there ends it at once.");
            }
            if (r == null || Json.Str(r, "content") != Content(File.ReadAllBytes(vmap))) return null;
            if (light && Waiting(r))
            {
                var said = Look(r);
                if (!Waiting(r)) { r["said"] = said; Save(r); }
                if (Json.Str(r, "state") != "gone") return new ToolResult { Text = said, IsError = Json.Str(r, "state") == "failed" };
            }
            if (Lit(r, vpk))          // also without "lighting": a compile would only take the light away
                return ToolResult.Ok("This map has its baked lighting already and didn't change since: " + vpk + " To have it baked anew anyway, use cancel_bake first.\n" + Json.Str(r, "said", ""));
            return null;
        }

        // ---------------------------------------------------------------- what the map uses from the user's addon
        /// <summary>The textures and models that Reach brought into the addon and this map uses. Only the compiled files (_c): the game's own
        /// materials and models exist only in that form too, and its compiler builds maps from them. The game's files are never in here.</summary>
        public class Files
        {
            public readonly List<string> Names = new List<string>();     // below the addon's folder, with /
            public string Root, Note = "";
            public string At(string name) { return Path.Combine(Root, name.Replace('/', '\\')); }
        }
        static readonly Regex Ref = new Regex(@"[A-Za-z0-9_-]+(?:[/\\][A-Za-z0-9_. -]+)+\.v(?:mat|tex|mdl|pcf|post|snap)(?![A-Za-z0-9_])");
        static readonly Regex Sendable = new Regex(@"\A(?=.{1,160}\z)(?:materials|models)/reach_assets(?:/[a-z0-9_-]{1,64}){0,6}/[a-z0-9_-][a-z0-9_.-]{0,120}\.(?:vmat|vtex|vmdl)_c\z");    // the same as in bakes.py

        static IEnumerable<string> Refs(byte[] data, int from, int count)
        {
            return Ref.Matches(System.Text.Encoding.GetEncoding(28591).GetString(data, from, count)).Cast<Match>().Select(m => m.Value.Replace('\\', '/').ToLowerInvariant()).Where(x => !x.Contains("..")).Distinct();
        }

        /// <summary>The resources a compiled file names in its list of references (block RERL, plain text).</summary>
        static IEnumerable<string> Named(string file)
        {
            var d = File.ReadAllBytes(file);
            if (d.Length < 16) return new string[0];
            long at = 8 + (long)BitConverter.ToUInt32(d, 8), n = Math.Min(BitConverter.ToUInt32(d, 12), 64);
            for (int i = 0; i < n && at + 12 <= d.Length; i++, at += 12)
                if (BitConverter.ToUInt32(d, (int)at) == 0x4C524552)         // "RERL"
                {
                    long start = at + 4 + BitConverter.ToUInt32(d, (int)at + 4), size = BitConverter.ToUInt32(d, (int)at + 8);
                    return start + size <= d.Length ? Refs(d, (int)start, (int)size) : new string[0];
                }
            return new string[0];
        }

        public static Files Uses(string vmap, string vpk)
        {
            var f = new Files { Root = Path.GetDirectoryName(Path.GetDirectoryName(vpk)) };
            var source = Path.GetDirectoryName(Path.GetDirectoryName(vmap));
            var left = new List<string>();
            try
            {
                var map = File.ReadAllBytes(vmap);
                var todo = new Queue<string>(Refs(map, 0, map.Length));
                var seen = new HashSet<string>();
                while (todo.Count > 0)
                {
                    var name = todo.Dequeue();
                    if (!seen.Add(name)) continue;
                    var file = f.At(name + "_c");
                    bool made = File.Exists(file);
                    if (made && Sendable.IsMatch(name + "_c"))
                    {
                        f.Names.Add(name + "_c");
                        foreach (var x in Named(file)) todo.Enqueue(x);
                    }
                    else if (name.StartsWith("materials/default/")) { }      // the game's own: its compiler makes them once more beside ours
                    else if (made || File.Exists(Path.Combine(source, name.Replace('/', '\\'))) || Regex.IsMatch(name, "^(materials|models)/reach_assets/"))
                        left.Add(name + (made ? "" : " (not compiled)"));
                    // else it is the game's own, which the other PC has too
                }
            }
            catch (Exception e) { Log.W("map bake: files: " + e.Message); left.Add("some files that couldn't be read (" + e.Message + ")"); }
            if (left.Count > 0)
                f.Note = "This map also uses things from the addon that don't go along to the other PC: " + string.Join(", ", left.Take(8)) + (left.Count > 8 ? " and " + (left.Count - 8) + " more" : "") +
                         ". Their shadows and the light they reflect will be missing or wrong. Only textures and models that Reach added go along.\n";
            return f;
        }

        /// <summary>The same files for the folder that is copied by hand.</summary>
        public static void CopyTo(Files files, string folder)
        {
            var to = Path.Combine(folder, "addon-files");
            if (Directory.Exists(to)) Directory.Delete(to, true);
            foreach (var n in files.Names)
            {
                var at = Path.Combine(to, n.Replace('/', '\\'));
                Directory.CreateDirectory(Path.GetDirectoryName(at));
                File.Copy(files.At(n), at);
            }
        }

        // ---------------------------------------------------------------- sending
        /// <summary>Sends the map and its files to the Reach Server. Returns what to tell the user about it.</summary>
        public static string Send(string addon, string map, string vmap, string vpk, Files files, Func<bool> stopped)
        {
            try
            {
                var c = App.Client;
                if (c == null || string.IsNullOrEmpty(c.Server) || !c.SignedIn) return "";
                var host = new Uri(c.Server).Host;
                if (host == "localhost" || host == "127.0.0.1" || host.Equals(Environment.MachineName, StringComparison.OrdinalIgnoreCase)) return "";   // this PC
                var sizes = files.Names.Select(n => new FileInfo(files.At(n)).Length).ToList();
                long mapSize = new FileInfo(vmap).Length;
                if (mapSize > MaxMap || sizes.Count > MaxFiles || sizes.Any(s => s > MaxFile) || sizes.Sum() + mapSize > MaxAll)
                    return "The map with its textures and models is too big to send to the Reach Server (" + (sizes.Sum() + mapSize) / 1000000 + " MB in " + (sizes.Count + 1) + " files; limits: " + MaxAll / 1000000 + " MB, " + MaxFiles + " files, " + MaxFile / 1000000 + " MB for one). ";
                var content = Content(File.ReadAllBytes(vmap));
                var where = new Dictionary<string, string>();                // SHA-256 -> file
                where[Sha(vmap)] = vmap;
                var ask = Json.D("map", map, "build", Build(vpk), "size", mapSize, "sha256", where.Keys.First());
                ask["files"] = files.Names.Select((n, i) => { var sha = Sha(files.At(n)); where[sha] = files.At(n); return (object)Json.D("name", n, "size", sizes[i], "sha256", sha); }).ToList();
                var body = System.Text.Encoding.UTF8.GetBytes(Json.Write(ask));
                // the server names what it doesn't have yet, so a broken transfer goes on where it stopped and an unchanged file isn't sent again
                for (int round = 0; ; round++)
                {
                    var answer = Put("POST", Api, new MemoryStream(body), stopped);
                    var missing = Json.Arr(answer, "missing").Select(Convert.ToString).ToList();
                    if (missing.Count == 0)
                    {
                        var id = Json.Str(answer, "id", "");
                        if (!Regex.IsMatch(id, @"\A[0-9a-f]{16}\z")) throw new IOException("it gave an answer Reach doesn't know");
                        var old = Load(FileOf(vpk));
                        Save(Json.D("state", "sent", "id", id, "server", c.Server, "user", Json.Str(answer, "user"), "map", map, "addon", addon,
                                    "vmap", vmap, "vpk", vpk, "content", content));
                        if (old != null && Waiting(old)) try { Remove(old); } catch { }          // the map changed since: the new one takes its place
                        return "Reach sent the map" + (files.Names.Count > 0 ? " with " + files.Names.Count + " texture and model files" : "") + " to the Reach Server, where it waits for its lighting. Tell the user: " + HowTo +
                               (old != null && Json.Str(old, "state") == "failed" ? " (The last bake of this map failed: " + Json.Str(old, "said") + ")" : "") + "\n";
                    }
                    if (round == 3) throw new IOException("the files don't arrive whole");
                    try { foreach (var sha in missing) using (var f = File.OpenRead(where[sha])) Put("PUT", Api + "/file/" + sha, f, stopped); }
                    catch (IOException e) { if (round == 2 || stopped()) throw; Log.W("map bake: sending again: " + e.Message); Thread.Sleep(2000); }
                }
            }
            catch (Exception e) { Log.W("map bake: not sent: " + e.Message); return "The map could not be sent to the Reach Server: " + e.Message + ". What has arrived there isn't sent again next time.\n"; }
        }

        /// <summary>One request with a body, read from a stream and not kept in memory.</summary>
        static Dictionary<string, object> Put(string method, string path, Stream data, Func<bool> stopped)
        {
            var q = App.Client.Make(method, path, 300000);
            q.ContentType = "application/octet-stream";
            q.ContentLength = data.Length;
            q.AllowWriteStreamBuffering = false;
            try
            {
                using (var s = q.GetRequestStream())
                {
                    var buf = new byte[1 << 18];
                    int n;
                    while ((n = data.Read(buf, 0, buf.Length)) > 0)
                    {
                        if (stopped()) { q.Abort(); throw new IOException("stopped by the user"); }
                        s.Write(buf, 0, n);
                    }
                }
                using (var p = q.GetResponse())
                using (var rd = new StreamReader(p.GetResponseStream())) return Json.Obj(rd.ReadToEnd());
            }
            catch (WebException e) { throw new IOException(stopped() ? "stopped by the user" : Reason(e)); }
        }

        /// <summary>What the server said in its answer, or why there was none.</summary>
        static string Reason(WebException e)
        {
            var r = e.Response as HttpWebResponse;
            if (r == null) return "the Reach Server didn't answer (" + e.Message + ")";
            using (r)
                try
                {
                    using (var rd = new StreamReader(r.GetResponseStream()))
                    {
                        var said = Json.Str(Json.Obj(rd.ReadToEnd()), "error", "");
                        if (said == "unknown") return "the Reach Server is an older version that can't do this. Update it first";
                        if (said.Length > 0) return said;
                    }
                }
                catch { }
            return "the Reach Server answered " + (int)r.StatusCode;
        }

        static void Remove(Dictionary<string, object> r)
        {
            if (Json.Str(r, "server") != App.Client.Server) throw new InvalidOperationException("it is on another Reach Server (" + Json.Str(r, "server") + ").");
            try { App.Client.Request("DELETE", Api + "/" + Json.Str(r, "id"), null, 15000); }
            catch (ServerError e) { if (e.Status != 404) throw; }       // gone already
        }

        /// <summary>Asks the server about one map that was sent, and puts it in place when it is done. Changes the record's "state" when
        /// the wait is over (placed, failed, changed or gone), and sets "tell" when the user has to do something first.</summary>
        static string Look(Dictionary<string, object> r)
        {
            var map = Json.Str(r, "map");
            Dictionary<string, object> job;
            try
            {
                if (Json.Str(r, "server") != App.Client.Server) return "The map " + map + " waits on another Reach Server: " + Json.Str(r, "server") + ".";
                var all = Json.Obj(App.Client.Request("GET", Api, null, 15000));
                if (Json.Str(all, "user") != Json.Str(r, "user")) return "The map " + map + " was sent from another account. Sign in as " + Json.Str(r, "user") + " to get it.";
                job = Json.Arr(all, "jobs").OfType<Dictionary<string, object>>().FirstOrDefault(j => Json.Str(j, "id") == Json.Str(r, "id"));
            }
            catch (Exception e) { return "The map " + map + " was sent to the Reach Server, but Reach can't ask how far it is: " + e.Message; }
            if (job == null) { r["state"] = "gone"; return "The bake of " + map + " is no longer on the Reach Server (it keeps them for 14 days). Compile the map with lighting again to send it anew."; }
            var text = Json.Str(job, "text", "");
            switch (Json.Str(job, "state"))
            {
                case "waiting":
                    Once(r, text);
                    return "The map " + map + " waits on the Reach Server for its lighting. " + (text.Length > 0 ? "The last try there said: " + text + " " : "") + HowTo;
                case "baking":
                    return "The lighting of " + map + " is being baked on the Reach Server, for " + Json.Int(job, "minutes", 0) + " minute(s) now. How much is left isn't known." +
                           (Json.Str(job, "line", "").Length > 0 ? " The compiler's last line: " + Json.Str(job, "line") : "");
                case "failed":
                    r["state"] = "failed";
                    try { Remove(r); } catch { }
                    return "The lighting of " + map + " could not be baked on the Reach Server: " + text + " Compiling the map with lighting again sends it anew.";
                case "done": break;
                default: return "The Reach Server gave an answer about " + map + " that this app doesn't know. Update the Reach App.";
            }
            try { return Fetch(r, job, text); }
            catch (Exception e)
            {
                Once(r, e.Message);
                return "The lighting of " + map + " is baked, but the map isn't in place yet: " + e.Message + " Reach tries again every minute.";
            }
        }

        /// <summary>Marks a difficulty to be shown beside the clock, the first time it comes up.</summary>
        static void Once(Dictionary<string, object> r, string text)
        {
            if (Json.Str(r, "last", "") == text) return;
            r["last"] = text; r["tell"] = text.Length > 0;
            Save(r);
        }

        static string Fetch(Dictionary<string, object> r, Dictionary<string, object> job, string note)
        {
            string map = Json.Str(r, "map"), vpk = Json.Str(r, "vpk"), vmap = Json.Str(r, "vmap"), sha = Json.Str(job, "sha256", "");
            var size = (long)Json.Num(job, "size", 0);
            var temp = Path.Combine(Folder, Json.Str(r, "id") + ".vpk");
            if (!File.Exists(temp) || Sha(temp) != sha)          // still there when only the last step failed before
            {
                if (size <= 0 || size > MaxResult) throw new IOException("its size (" + size + " bytes) can't be right.");
                if (new DriveInfo(Path.GetPathRoot(temp)).AvailableFreeSpace < size + 200000000) throw new IOException("drive " + Path.GetPathRoot(temp) + " is full. Make room on it.");
                try
                {
                    using (var p = App.Client.Make("GET", Api + "/" + Json.Str(r, "id"), 60000).GetResponse())
                    using (var from = p.GetResponseStream())
                    using (var to = File.Create(temp))
                    {
                        var buf = new byte[1 << 20];
                        int n;
                        while ((n = from.Read(buf, 0, buf.Length)) > 0 && to.Length <= size) to.Write(buf, 0, n);
                    }
                }
                catch (WebException e) { throw new IOException(Reason(e) + "."); }
                if (Sha(temp) != sha) { File.Delete(temp); throw new IOException("it didn't arrive whole."); }
            }
            using (var f = File.OpenRead(temp))
            {
                var head = new byte[4];
                if (f.Read(head, 0, 4) != 4 || BitConverter.ToUInt32(head, 0) != 0x55AA1234) { f.Close(); File.Delete(temp); throw new IOException("what the Reach Server made isn't a map the game can load."); }
            }
            if (!File.Exists(vmap) || Content(File.ReadAllBytes(vmap)) != Json.Str(r, "content"))
            {
                var aside = Path.Combine(Maps, map + "-lighting-of-the-older-map.vpk");
                File.Copy(temp, aside, true);
                Done(r, "changed", temp);
                return "The lighting of " + map + " is baked, but the map was changed after it was sent. So the map in the game stays as it is. Compile it with lighting again for the new one. The older one is here: " + aside;
            }
            if (new DriveInfo(Path.GetPathRoot(vpk)).AvailableFreeSpace < size + 200000000) throw new IOException("drive " + Path.GetPathRoot(vpk) + " is full. Make room on it.");
            string backup = null;
            Directory.CreateDirectory(Path.GetDirectoryName(vpk));
            File.Copy(temp, vpk + ".new", true);
            try
            {
                if (File.Exists(vpk))
                {
                    var keep = Path.Combine(Paths.Dir(Path.Combine(Maps, "backups")), Json.Str(r, "addon") + "-" + map + "-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".vpk");
                    using (File.Open(vpk, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { }      // in use: no backup every minute
                    File.Copy(vpk, keep);
                    backup = keep;
                    File.Replace(vpk + ".new", vpk, null);
                }
                else File.Move(vpk + ".new", vpk);
            }
            catch (IOException) { throw new IOException(map + ".vpk is in use. Close the map or Counter-Strike 2."); }
            finally { try { File.Delete(vpk + ".new"); } catch { } }
            r["result"] = sha;
            Done(r, "placed", temp);
            return "The map " + map + " now has its baked lighting: " + vpk + "." + (backup != null ? " The one that was there is kept as " + backup + "." : "") +
                   (Json.Str(job, "build", "") != Build(vpk) && note.Length == 0 ? " The two PCs have different versions of Counter-Strike 2; if the map doesn't load, update both in Steam and bake again." : note.Length > 0 ? " " + note : "");
        }

        static void Done(Dictionary<string, object> r, string state, string temp)
        {
            r["state"] = state;
            try { File.Delete(temp); } catch { }
            try { Remove(r); } catch { }         // else the server removes it after some days
        }
    }
}
