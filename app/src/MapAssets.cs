using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReachCode
{
    /// <summary>The user picks textures, models and props, not the model. This is one chat's memory of it: what was shown, what the
    /// user picked after that, and whether Reach may choose itself. It holds for the free libraries (map_assets; a download is
    /// refused) and for the game's own things (map_find; the step in Blender is refused, see ForBlender). Only clicks and the
    /// user's own messages change it. What was once picked for a project can be used there again without asking.</summary>
    public class AssetChoice
    {
        public bool Auto;                                                  // the user said Reach may choose, in this chat
        public int RefusedTurn = -1;                                       // the message in which the user said no to that
        public string Kind, Query, Res = "1k";
        public List<MapAssets.Hit> Last = new List<MapAssets.Hit>();       // the numbered list on the last card
        readonly Dictionary<string, MapAssets.Hit> seen = new Dictionary<string, MapAssets.Hit>(StringComparer.OrdinalIgnoreCase);
        readonly HashSet<string> picked = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        readonly List<string> said = new List<string>();                   // the user's own messages
        internal Queue<MapAssets.Hit> First = new Queue<MapAssets.Hit>(), Second = new Queue<MapAssets.Hit>();   // still to show: Poly Haven, ambientCG
        internal string Trouble = "";
        readonly Dictionary<int, string> game = new Dictionary<int, string>();                         // map_find's samples by number
        readonly HashSet<string> gamePicked = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        bool pointed;                                                      // the last message said "this one": the sample clicked in Blender

        /// <summary>A message the user wrote. What it picks counts from now on; numbers mean the list that is on screen at this moment.</summary>
        public void Heard(string text)
        {
            if (string.IsNullOrWhiteSpace(text)) return;
            text = text.Length > 4000 ? text.Substring(0, 4000) : text;
            lock (seen)
            {
                said.Add(text);
                if (said.Count > 40) said.RemoveAt(0);
                if (Regex.IsMatch(text, @"\b(let me|i want to|i'd like to|i'll|i will)\s+(pick|choose|decide)\b", RegexOptions.IgnoreCase)) Auto = false;
                bool no = MapAssets.SaysNo(text);
                pointed = !no && Regex.Matches(text, @"[\w']+").Count <= 12 && Regex.IsMatch(text, @"\b(this|that|the (selected|marked)|the one i (clicked|selected|marked|picked|chose))\b", RegexOptions.IgnoreCase);
                if (!no) foreach (Match m in Regex.Matches(text, @"[\w./\\-]+\.(vmat|vmdl)\b", RegexOptions.IgnoreCase)) gamePicked.Add(m.Value.Replace('\\', '/').TrimStart('/'));
                foreach (var s in game)
                    if (MapAssets.Numbered(text, s.Key) || !no && Regex.IsMatch(text, @"(?<![\w-])" + Regex.Escape(Path.GetFileNameWithoutExtension(s.Value)) + @"(?![\w-])", RegexOptions.IgnoreCase) && Regex.IsMatch(s.Value, @"[\d_][^/]*\z")) gamePicked.Add(s.Value);
                foreach (var h in seen.Values)
                    if (MapAssets.Names(text, h.Key, h.Name, Last.IndexOf(h) + 1)) picked.Add(h.Key);
            }
        }

        public void Show(List<MapAssets.Hit> page)
        {
            lock (seen) { Last = page; game.Clear(); foreach (var h in page) seen[h.Key] = h; }
        }
        /// <summary>The game's things that map_find now shows as samples in Blender: lines such as "3. models/x.vmdl (40 x 40 x 60)".</summary>
        public void ShowGame(string answer)
        {
            var hits = Regex.Matches(answer ?? "", @"^(\d{1,3})\. (\S+?\.(?:vmat|vmdl))(?=[\s:]|$)", RegexOptions.Multiline).Cast<Match>().ToList();
            if (hits.Count == 0) return;
            lock (seen)
            {
                if (hits[0].Groups[1].Value == "1") game.Clear();          // later pages go on counting
                Last = new List<MapAssets.Hit>();                          // a number now means these
                foreach (var h in hits) game[int.Parse(h.Groups[1].Value)] = h.Groups[2].Value;
            }
        }

        static readonly object saving = new object();
        /// <summary>What Blender may use of the game in this project: goes with every building step, so nothing in a step can add to it.</summary>
        public Dictionary<string, object> ForBlender(string project)
        {
            var file = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps")), "picked.json");
            var key = (project ?? "").TrimEnd('\\').ToLowerInvariant();
            lock (saving) lock (seen)
            {
                Dictionary<string, object> all = null;
                try { if (File.Exists(file)) all = Json.Obj(File.ReadAllText(file)); } catch { }
                all = all ?? new Dictionary<string, object>();
                var had = Json.Arr(all, key).Select(Convert.ToString).ToList();
                var paths = had.Union(gamePicked, StringComparer.OrdinalIgnoreCase).ToList();
                if (paths.Count > had.Count)
                {
                    all[key] = paths;
                    try { Text.Replace(file, Json.Write(all)); } catch (Exception e) { Log.W("picked: " + e.Message); }
                }
                return Json.D("paths", paths, "auto", Auto, "pointed", pointed);
            }
        }

        public MapAssets.Hit Seen(string key) { MapAssets.Hit h; lock (seen) return seen.TryGetValue(key, out h) ? h : null; }
        public List<string> Keys { get { lock (seen) return seen.Keys.ToList(); } }
        public void Pick(string key) { lock (seen) picked.Add(key); }
        /// <summary>The user picked it: on the card, or in a message of their own that names it.</summary>
        public bool Chosen(string key) { lock (seen) return picked.Contains(key) || said.Any(m => MapAssets.Names(m, key, null, 0)); }
    }

    /// <summary>The map builder's map_assets: free textures and models from public libraries. The app searches and downloads,
    /// not the server: the files belong in the project folder on this PC, and Blender's window isn't held up by it.
    ///
    /// Only libraries whose items are all CC0 and that offer an address for programs without a key or account (looked at on
    /// 2026-12-16; read a library's terms again before adding one):
    /// - Poly Haven: api.polyhaven.com, terms in github.com/Poly-Haven/Public-API (ToS.md). It wants a user agent that names the
    ///   program, and its name shown where its items are shown.
    /// - ambientCG: ambientcg.com/api/v3, docs.ambientcg.com. Textures only: its few models come without size and triangle count.</summary>
    public static class MapAssets
    {
        public const string Tool = "map_assets";
        const string Agent = "Reach-Research";
        const long MaxFile = 200L << 20, MaxItem = 300L << 20, MaxProject = 4L << 30, MaxAnswer = 25L << 20, MaxPicture = 4L << 20;
        const int PerPage = 8, MaxTriangles = 300000;
        // every host Reach may talk to here, with the least time between two requests, in milliseconds
        static readonly Dictionary<string, int> Hosts = new Dictionary<string, int> {
            { "api.polyhaven.com", 1000 }, { "cdn.polyhaven.com", 200 }, { "dl.polyhaven.org", 300 },
            { "ambientcg.com", 1000 }, { "acg-media.struffelproductions.com", 200 }, { "acg-download.struffelproductions.com", 300 } };
        static readonly Dictionary<string, DateTime> next = new Dictionary<string, DateTime>(), blocked = new Dictionary<string, DateTime>();
        internal static bool Pace = true;                                  // tests switch the waiting off
        const string Credit = "Tell the user the page link. Powered by Poly Haven (https://polyhaven.com).";

        public class Part { public string Name, Url, Md5; public long Size; }
        public class Hit
        {
            public string Library, Id, Name, Page, Thumb, Kind;
            public string[] Tags = new string[0];
            public double W, H, Tall;                                      // metres; 0 = the library doesn't say
            public int Triangles;
            public Dictionary<string, List<Part>> Files;                   // by resolution; null = not looked up yet
            public byte[] Small;                                           // the preview picture, as JPEG
            public string Key { get { return Library + "/" + Id; } }
            public string Slug { get { return MapAssets.Slug(Library, Id); } }
            public string From { get { return LibraryName(Library); } }
            public long Size(string res) { List<Part> p; return Files != null && Files.TryGetValue(res, out p) ? p.Sum(x => x.Size) : 0; }
        }

        static string LibraryName(string id) { return id == "polyhaven" ? "Poly Haven" : "ambientCG"; }
        static string PageOf(string library, string id) { return (library == "polyhaven" ? "https://polyhaven.com/a/" : "https://ambientcg.com/a/") + id; }
        /// <summary>The name a map uses for it: ph_brick_wall_02, acg_bricks001.</summary>
        internal static string Slug(string library, string id) { return (library == "polyhaven" ? "ph_" : "acg_") + Regex.Replace(id.ToLowerInvariant(), "[^a-z0-9_]", "_"); }
        static string Num(double x) { return x.ToString("0.##", CultureInfo.InvariantCulture); }
        static string Count(int n) { return n.ToString("N0", CultureInfo.InvariantCulture); }
        internal static string Mb(long n) { return n < 100000 ? Math.Max(1, n / 1024) + " KB" : (n / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB"; }
        /// <summary>A library's own words are data: one short line with nothing but letters, numbers and plain marks.</summary>
        internal static string Plain(string s, int max = 60)
        {
            s = Regex.Replace(Regex.Replace(s ?? "", @"[^\p{L}\p{N} _.,()'&+-]", " "), @"\s+", " ").Trim();
            return s.Length > max ? s.Substring(0, max) : s;
        }
        internal static bool GoodId(string id) { return Regex.IsMatch(id ?? "", @"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\z"); }

        // ---------------------------------------------------------------- the web
        public class Answer : IDisposable
        {
            public int Status; public string Location, RetryAfter; public long Length = -1; public Stream Body;
            public void Dispose() { if (Body != null) Body.Dispose(); }
        }
        /// <summary>One request, without following a redirect. Replaced in tests, which never reach the net.</summary>
        internal static Func<Uri, string, Answer> Raw = Request;

        static Answer Request(Uri u, string accept)
        {
            // otherwise only the update check switches this on, and it may be off or come later
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12 | (SecurityProtocolType)12288;   // TLS 1.2 and 1.3
            var q = (HttpWebRequest)WebRequest.Create(u);
            q.UserAgent = Agent; q.Accept = accept; q.AllowAutoRedirect = false; q.Timeout = 30000; q.ReadWriteTimeout = 30000;
            if (accept == "application/json") q.AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate;
            HttpWebResponse r;
            try { r = (HttpWebResponse)q.GetResponse(); }
            catch (WebException e) { r = e.Response as HttpWebResponse; if (r == null) throw new IOException(u.Host + " could not be reached (" + e.Message + ")"); }
            return new Answer { Status = (int)r.StatusCode, Location = r.Headers["Location"], RetryAfter = r.Headers["Retry-After"], Length = r.ContentLength, Body = r.GetResponseStream() };
        }

        internal static Uri Check(string url)
        {
            Uri u;
            if (!Uri.TryCreate(url, UriKind.Absolute, out u) || u.Scheme != "https" || !u.IsDefaultPort || u.UserInfo.Length > 0 || !Hosts.ContainsKey(u.Host.ToLowerInvariant()))
                throw new IOException("Reach doesn't load from this address: " + Plain(url, 120));
            return u;
        }

        static void Wait(string host, Func<bool> stopped)
        {
            DateTime until;
            lock (next)
            {
                if (blocked.TryGetValue(host, out until) && until > DateTime.UtcNow)
                    throw new IOException(host + " asked for a pause; try again in " + (int)Math.Ceiling((until - DateTime.UtcNow).TotalSeconds) + " seconds");
                if (!next.TryGetValue(host, out until) || until < DateTime.UtcNow) until = DateTime.UtcNow;
                next[host] = until.AddMilliseconds(Hosts[host]);
            }
            while (Pace && DateTime.UtcNow < until) { Halt(stopped); Thread.Sleep(50); }
        }

        static void Halt(Func<bool> stopped) { if (stopped()) throw new OperationCanceledException("Stopped by the user."); }

        /// <summary>Loads one address into a stream: https, the fixed hosts only (each redirect is looked at again), never more than limit.</summary>
        internal static void Load(string url, string accept, long limit, Stream to, Func<bool> stopped)
        {
            for (int hop = 0; hop < 4; hop++)
            {
                var u = Check(url);
                var host = u.Host.ToLowerInvariant();
                Wait(host, stopped);
                using (var a = Raw(u, accept))
                {
                    if (a.Status >= 300 && a.Status < 400 && a.Location != null) { url = new Uri(u, a.Location).AbsoluteUri; continue; }
                    if (a.Status == 429 || a.Status == 503)
                    {
                        int s;
                        if (!int.TryParse(a.RetryAfter ?? "", out s) || s < 1) s = 60;
                        lock (next) blocked[host] = DateTime.UtcNow.AddSeconds(Math.Min(s, 86400));
                        throw new IOException(host + " asked for a pause; try again later");
                    }
                    if (a.Status != 200) throw new IOException(host + " answered with error " + a.Status);
                    if (a.Length > limit) throw new IOException("the file is larger than allowed (" + Mb(a.Length) + ", limit " + Mb(limit) + ")");
                    var buf = new byte[65536];
                    long all = 0; int n;
                    while ((n = a.Body.Read(buf, 0, buf.Length)) > 0)
                    {
                        Halt(stopped);
                        all += n;
                        if (all > limit) throw new IOException("the file is larger than allowed (limit " + Mb(limit) + ")");
                        to.Write(buf, 0, n);
                    }
                    return;
                }
            }
            throw new IOException("the address was passed on too many times");
        }

        static Dictionary<string, object> LoadJson(string url, Func<bool> stopped)
        {
            Dictionary<string, object> d = null;
            using (var m = new MemoryStream())
            {
                Load(url, "application/json", MaxAnswer, m, stopped);
                try { d = Json.Obj(Encoding.UTF8.GetString(m.ToArray())); } catch (ArgumentException) { } catch (InvalidOperationException) { }
            }
            if (d == null) throw new IOException(new Uri(url).Host + " gave an answer Reach can't read");
            return d;
        }

        // ---------------------------------------------------------------- Poly Haven
        static readonly Dictionary<string, Dictionary<string, object>> lists = new Dictionary<string, Dictionary<string, object>>();
        static readonly Dictionary<string, DateTime> listsAt = new Dictionary<string, DateTime>();
        internal static void Forget() { lock (lists) lists.Clear(); lock (next) { next.Clear(); blocked.Clear(); } }

        /// <summary>Poly Haven's list of textures or models, asked for once a day.</summary>
        static Dictionary<string, object> HavenList(string kind, Func<bool> stopped)
        {
            lock (lists)
            {
                Dictionary<string, object> d = null;
                if (lists.TryGetValue(kind, out d) && listsAt[kind] > DateTime.UtcNow.AddDays(-1)) return d;
                d = null;
                var file = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps")), "polyhaven-" + kind + "s.json");
                var at = DateTime.UtcNow;
                try { if (File.Exists(file) && File.GetLastWriteTimeUtc(file) > at.AddDays(-1)) { d = Json.Obj(File.ReadAllText(file)); at = File.GetLastWriteTimeUtc(file); } } catch { d = null; }
                if (d == null)
                {
                    d = LoadJson("https://api.polyhaven.com/assets?type=" + kind + "s", stopped);
                    at = DateTime.UtcNow;
                    try { File.WriteAllText(file, Json.Write(d)); } catch { }
                }
                listsAt[kind] = at;
                return lists[kind] = d;
            }
        }

        static double Metres(object mm) { try { return Convert.ToDouble(mm, CultureInfo.InvariantCulture) / 1000; } catch { return 0; } }

        static Hit HavenHit(string id, string kind, Dictionary<string, object> list)
        {
            var d = Json.Sub(list, id);
            if (d == null || !GoodId(id)) return null;
            if (Json.Num(d, "date_published", 0) > (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds) return null;   // not out yet
            var size = Json.Arr(d, "dimensions").Select(Metres).Concat(new double[3]).ToList();
            return new Hit { Library = "polyhaven", Id = id, Kind = kind, Name = Plain(Json.Str(d, "name", id)), Page = PageOf("polyhaven", id), Triangles = Json.Int(d, "polycount", 0),
                Thumb = "https://cdn.polyhaven.com/asset_img/thumbs/" + id + ".png?width=256&height=256",
                Tags = Json.Arr(d, "categories").Concat(Json.Arr(d, "tags")).Select(x => Plain(Convert.ToString(x), 30).ToLowerInvariant()).ToArray(),
                W = size[0], H = size[1], Tall = size[2] };
        }

        static readonly string[][] HavenMaps = { new[] { "color", @"diffuse|diff|col(or)?(_?\d+)?|coll\d+|albedo" }, new[] { "normal", "nor_gl" }, new[] { "rough", "rough(ness)?" }, new[] { "ao", "ao" }, new[] { "metal", "metal(ness|lic)?" } };

        /// <summary>The files of one Poly Haven item in each resolution Reach uses.</summary>
        static void HavenFiles(Hit h, Func<bool> stopped)
        {
            if (h.Files != null) return;
            var d = LoadJson("https://api.polyhaven.com/files/" + h.Id, stopped);
            var files = new Dictionary<string, List<Part>>();
            foreach (var res in new[] { "1k", "2k" })
            {
                var list = new List<Part>();
                if (h.Kind == "model")
                {
                    var g = Json.Sub(Json.Sub(Json.Sub(d, "gltf"), res), "gltf");
                    if (g == null) continue;
                    list.Add(PartOf("model.gltf", g));
                    var with = Json.Sub(g, "include");
                    if (with != null) foreach (var kv in with) list.Add(PartOf(kv.Key, kv.Value as Dictionary<string, object>));
                    if (list.Count > 1) files[res] = list;
                    continue;
                }
                foreach (var map in HavenMaps)
                {
                    var key = d.Keys.FirstOrDefault(k => Regex.IsMatch(k, @"\A(" + map[1] + @")\z", RegexOptions.IgnoreCase));
                    var at = key == null ? null : Json.Sub(Json.Sub(d, key), res);
                    var type = Json.Sub(at, "jpg") != null ? "jpg" : "png";
                    if (Json.Sub(at, type) != null) list.Add(PartOf(map[0] + "." + type, Json.Sub(at, type)));
                }
                if (list.Any(p => p.Name.StartsWith("color."))) files[res] = list;
            }
            h.Files = files;
        }
        static Part PartOf(string name, Dictionary<string, object> f)
        {
            return new Part { Name = name, Url = Json.Str(f, "url", ""), Size = (long)Json.Num(f, "size", 0), Md5 = Json.Str(f, "md5") };
        }

        // ---------------------------------------------------------------- ambientCG
        static List<Hit> Ambient(string rest, Func<bool> stopped)
        {
            var d = LoadJson("https://ambientcg.com/api/v3/assets?type=material&include=title,tags,dimensions,downloads,thumbnails&" + rest, stopped);
            var found = new List<Hit>();
            foreach (var a in Json.Arr(d, "assets").OfType<Dictionary<string, object>>())
            {
                var id = Json.Str(a, "id", "");
                if (!GoodId(id)) continue;
                var size = Json.Sub(a, "dimensions");                        // in centimetres, 0 = not known
                var h = new Hit { Library = "ambientcg", Id = id, Kind = "texture", Name = Plain(Json.Str(a, "title", id)), Page = PageOf("ambientcg", id), Files = new Dictionary<string, List<Part>>(),
                    Thumb = Json.Str(Json.Sub(a, "thumbnails"), "256-JPG-FFFFFF", ""), W = Json.Num(size, "width", 0) / 100, H = Json.Num(size, "height", 0) / 100,
                    Tags = Json.Arr(a, "tags").Select(x => Plain(Convert.ToString(x), 30).ToLowerInvariant()).ToArray() };
                foreach (var f in Json.Arr(a, "downloads").OfType<Dictionary<string, object>>())
                {
                    var what = Json.Str(f, "attributes", "");
                    if ((what == "1K-JPG" || what == "2K-JPG") && Json.Str(f, "extension") == "zip") h.Files[what.Substring(0, 2).ToLowerInvariant()] = new List<Part> { PartOf("download.zip", f) };
                }
                if (h.Files.Count > 0) found.Add(h);
            }
            return found;
        }

        // ---------------------------------------------------------------- searching
        /// <summary>What may go to the libraries: plain words, at most 60 characters. Anything that looks like a key, a path
        /// or a long text stays here.</summary>
        internal static string Words(string query)
        {
            var q = new StringBuilder();
            foreach (var part in Regex.Split(query.ToLowerInvariant(), @"\s+"))
            {
                if (part.Length > 30 || !Regex.IsMatch(part, @"^[(""']*(\p{L}{1,20}([-']\p{L}{1,20})*|\d{1,4})[)""'.,;:!?]*$")) continue;
                var word = Regex.Replace(part, @"[^\p{L}\p{N}]+", " ").Trim();
                if (q.Length + word.Length + 1 > 60) break;
                q.Append(q.Length > 0 ? " " : "").Append(word);
            }
            return q.ToString();
        }

        /// <summary>A new search: fills the two queues with all hits, best first; what this chat saw before goes to the end.</summary>
        internal static void Start(AssetChoice c, Func<bool> stopped)
        {
            c.First.Clear(); c.Second.Clear(); c.Trouble = "";
            var q = c.Query;                                                   // from Words: nothing else goes out
            try
            {
                var list = HavenList(c.Kind, stopped);
                var r = LoadJson("https://api.polyhaven.com/search?t=" + c.Kind + "s&q=" + Uri.EscapeDataString(q), stopped);
                var all = Json.Arr(r, "results").OfType<Dictionary<string, object>>().Take(80).Select(x => HavenHit(Json.Str(x, "slug", ""), c.Kind, list)).Where(h => h != null && h.Triangles <= MaxTriangles);
                foreach (var h in all.OrderBy(h => c.Seen(h.Key) != null)) c.First.Enqueue(h);
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { c.Trouble += "\nPoly Haven: " + e.Message + "."; }
            if (c.Kind != "texture") return;
            try
            {
                // this library wants every word to fit; with no hit, the words one by one, the last first (mostly that is the thing itself)
                foreach (var t in new[] { q }.Concat(q.Split(' ').Reverse().Where(w => w.Length > 2)).Distinct().Take(3))
                {
                    foreach (var h in Ambient("limit=60&q=" + Uri.EscapeDataString(t), stopped).OrderBy(h => c.Seen(h.Key) != null)) c.Second.Enqueue(h);
                    if (c.Second.Count > 0) break;
                }
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { c.Trouble += "\nambientCG: " + e.Message + "."; }
        }

        /// <summary>The next items of the last search; each is shown once.</summary>
        internal static List<Hit> Next(AssetChoice c, Func<bool> stopped)
        {
            var page = new List<Hit>();
            bool second = false;
            while (page.Count < PerPage && c.First.Count + c.Second.Count > 0)
            {
                Halt(stopped);
                var from = second && c.Second.Count > 0 || c.First.Count == 0 ? c.Second : c.First;
                second = !second;
                var h = from.Dequeue();
                h = c.Seen(h.Key) ?? h;                                        // with its picture and files
                if (h.Files == null)
                    try { HavenFiles(h, stopped); }
                    catch (OperationCanceledException) { throw; }
                    catch (Exception e) { c.Trouble += "\nPoly Haven: " + e.Message + "."; c.First.Clear(); continue; }   // it doesn't answer now: no 79 more tries
                if (h.Files.Count == 0) continue;
                Picture(h, stopped);
                page.Add(h);
            }
            return page;
        }

        static void Picture(Hit h, Func<bool> stopped)
        {
            if (h.Small != null) return;
            try
            {
                using (var m = new MemoryStream())
                {
                    Load(h.Thumb, "image/png,image/jpeg", MaxPicture, m, stopped);
                    CheckPicture(m, 1024);
                    using (var b = new Bitmap(m))
                    using (var s = new Bitmap(220, 220, PixelFormat.Format24bppRgb))
                    {
                        Place(s, b, new Rectangle(0, 0, 220, 220));
                        h.Small = Jpeg(s, 80);
                    }
                }
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { Log.W("library picture " + h.Key + ": " + e.Message); }        // the card has the page link instead
        }

        static void Place(Bitmap on, Image pic, Rectangle r)
        {
            using (var g = Graphics.FromImage(on))
            {
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.FillRectangle(Brushes.WhiteSmoke, r);
                double f = Math.Min((double)r.Width / pic.Width, (double)r.Height / pic.Height);
                int w = Math.Max(1, (int)(pic.Width * f)), t = Math.Max(1, (int)(pic.Height * f));
                g.DrawImage(pic, r.X + (r.Width - w) / 2, r.Y + (r.Height - t) / 2, w, t);
            }
        }

        static byte[] Jpeg(Bitmap b, long quality)
        {
            using (var m = new MemoryStream())
            using (var p = new EncoderParameters(1))
            {
                p.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, quality);
                b.Save(m, ImageCodecInfo.GetImageEncoders().First(x => x.MimeType == "image/jpeg"), p);
                return m.ToArray();
            }
        }

        /// <summary>One picture with all hits and their numbers, for the model and the chat.</summary>
        internal static string Sheet(List<Hit> page)
        {
            int cols = Math.Min(4, page.Count), rows = (page.Count + 3) / 4;
            using (var b = new Bitmap(cols * 228 + 8, rows * 252 + 8, PixelFormat.Format24bppRgb))
            {
                for (int i = 0; i < page.Count; i++)
                {
                    int x = 8 + i % 4 * 228, y = 8 + i / 4 * 252;
                    using (var g = Graphics.FromImage(b))
                    using (var font = new Font("Segoe UI", 13, GraphicsUnit.Pixel))
                    using (var big = new Font("Segoe UI", 22, FontStyle.Bold, GraphicsUnit.Pixel))
                    {
                        if (i == 0) g.Clear(Color.White);
                        if (page[i].Small == null) g.DrawString("no picture", font, Brushes.Gray, x + 75, y + 100);
                        else using (var m = new MemoryStream(page[i].Small)) using (var p = new Bitmap(m)) g.DrawImage(p, x, y, 220, 220);
                        g.FillRectangle(Brushes.Black, x, y, 34, 30);
                        g.DrawString((i + 1).ToString(), big, Brushes.White, x + 6, y);
                        var said = page[i].Name + " (" + page[i].From + ")";
                        g.DrawString(said.Length > 32 ? said.Substring(0, 31) + "..." : said, font, Brushes.Black, x, y + 224);
                    }
                }
                return "data:image/jpeg;base64," + Convert.ToBase64String(Jpeg(b, 82));
            }
        }

        /// <summary>The resolution the item has: the one asked for, else the other.</summary>
        static string ResOf(Hit h, string wanted) { return h.Files == null || h.Files.Count == 0 || h.Files.ContainsKey(wanted) ? wanted : h.Files.Keys.First(); }

        internal static string About(Hit h, string res)
        {
            res = ResOf(h, res);
            var s = "CC0, " + Mb(h.Size(res)) + " at " + res.ToUpperInvariant();
            if (h.Kind == "model") return s + ", about " + Count(h.Triangles) + " triangles" + (h.W > 0 ? ", " + Num(h.W) + " x " + Num(h.H) + " x " + Num(h.Tall) + " m" : "");
            return s + (h.W > 0 ? ", covers " + Num(h.W) + " x " + Num(h.H > 0 ? h.H : h.W) + " m" : ", real size not given");
        }

        internal static string Lines(List<Hit> page, string res)
        {
            return string.Join("\n", page.Select((h, i) => (i + 1) + ". " + h.Name + " (" + h.From + ", " + About(h, res) + ") " + h.Page + " get: " + h.Key));
        }

        // ---------------------------------------------------------------- who chose
        static readonly string[] Ordinals = { "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth" };
        const string Ends = @"(?=\s*(\W*\z|[.,;!)](?!\d)|please\b|thanks\b|for\b|as\b|and\b|looks\b))";

        /// <summary>A message with a "not" or "other" in it picks nothing: better to ask once more.</summary>
        internal static bool SaysNo(string said)
        {
            return Regex.IsMatch((said ?? "").Replace('\u2019', '\''), @"\b(not|no|none|never|neither|nor|without|except|others?|instead|another|than)\b|n't\b", RegexOptions.IgnoreCase);
        }

        /// <summary>True when the message picks this number of the things on screen: "3", "take 2 and 3 please", "number 3 looks good", "the third one".</summary>
        internal static bool Numbered(string said, int number)
        {
            said = (said ?? "").Replace('\u2019', '\'');
            if (number < 1 || SaysNo(said)) return false;
            if (Regex.IsMatch(said, @"\A\W*((i|i'd|i'll|we|we'll|let's|would|like|want|love|prefer|think|ok|okay|yes|yep|yeah|please|the|a|go|going|with|for|it's|its|is|take|use|get|pick|choose|download|picture|number|nr|option|image|texture|model|prop|one|and|\d+)\W+)*" + number + Ends, RegexOptions.IgnoreCase)) return true;
            if (Regex.Matches(said, @"[\w']+").Count > 12) return false;
            return Regex.IsMatch(said, @"(\b(number|nr\.?|option|picture|image)\s*|#)" + number + Ends, RegexOptions.IgnoreCase) ||
                   number <= Ordinals.Length && Regex.IsMatch(said, @"\bthe\s+" + Ordinals[number - 1] + @"(\s+(one|picture|texture|model|prop|option|image))?" + Ends, RegexOptions.IgnoreCase);
        }

        /// <summary>True when the user's own message picks this item: by its link, its id, its name, or its number in the list on
        /// screen (0 = it isn't in that list).</summary>
        internal static bool Names(string said, string key, string name, int number)
        {
            said = (said ?? "").Replace('\u2019', '\'');
            if (SaysNo(said)) return false;
            int cut = key.IndexOf('/');
            string library = key.Substring(0, cut), id = key.Substring(cut + 1);
            Func<string, bool> has = w => Regex.IsMatch(said, @"(?<![\w-])" + Regex.Escape(w) + @"(?![\w-])", RegexOptions.IgnoreCase);
            if (has((library == "polyhaven" ? "polyhaven.com/a/" : "ambientcg.com/a/") + id) || library == "ambientcg" && has("ambientcg.com/view?id=" + id) || has(Slug(library, id)) || has(key)) return true;
            // an ordinary word such as "dirt" is no choice of the item with that name; a name with a number or _ in it is
            bool marked = Regex.IsMatch(id, @"\d");
            if ((marked || id.Contains("_")) && has(id) || marked && id.Contains("_") && has(id.Replace('_', ' '))) return true;
            int words = Regex.Matches(said, @"[\w']+").Count;
            if (name != null && name.Length > 3 && (Regex.IsMatch(name, @"\d") || name.Contains(" ") && number > 0 && words <= 8) && has(name)) return true;
            return Numbered(said, number);
        }

        /// <summary>The item meant by "get": library/id, its page link, or the id, map name or number of one that was shown or is in the project.</summary>
        internal static string KeyOf(string get, AssetChoice c, string project)
        {
            get = (get ?? "").Trim().TrimEnd('/');
            var m = Regex.Match(get, @"\A(?:https?://)?(?:www\.)?(polyhaven|ambientcg)\.com/(?:a/|view\?id=)([A-Za-z0-9_-]+)(?:[?#&].*)?\z", RegexOptions.IgnoreCase);
            if (!m.Success) m = Regex.Match(get, @"\A(polyhaven|ambientcg)/([A-Za-z0-9_-]+)\z", RegexOptions.IgnoreCase);
            var key = m.Success && GoodId(m.Groups[2].Value) ? m.Groups[1].Value.ToLowerInvariant() + "/" + m.Groups[2].Value : null;
            foreach (var k in Have(project).Keys.Concat(c.Keys))
            {
                int cut = k.IndexOf('/');
                string id = k.Substring(cut + 1);
                if (string.Equals(k, key ?? "", StringComparison.OrdinalIgnoreCase) || key == null && (string.Equals(get, id, StringComparison.OrdinalIgnoreCase) || string.Equals(get, Slug(k.Substring(0, cut), id), StringComparison.OrdinalIgnoreCase))) return k;
            }
            int n;
            if (key == null && int.TryParse(get, out n) && n >= 1 && n <= c.Last.Count) return c.Last[n - 1].Key;
            return key;
        }

        /// <summary>The items in this project: library/id and the folder.</summary>
        static Dictionary<string, string> Have(string project)
        {
            var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var lib in new[] { "polyhaven", "ambientcg" })
            {
                var at = project == null ? null : Path.Combine(project, "assets", lib);
                if (at != null && Directory.Exists(at))
                    foreach (var f in Directory.GetDirectories(at)) if (GoodId(Path.GetFileName(f)) && File.Exists(Path.Combine(f, "reach-asset.json"))) d[lib + "/" + Path.GetFileName(f)] = f;
            }
            return d;
        }

        /// <summary>The item's own description when it is whole in the project, else null. 2k asks for the larger pictures; 1k and "" take what is there.</summary>
        static Dictionary<string, object> Ready(string key, string res, string project)
        {
            string at;
            if (!Have(project).TryGetValue(key, out at)) return null;
            try
            {
                var d = Json.Obj(File.ReadAllText(Path.Combine(at, "reach-asset.json")));
                if (Json.Int(d, "format", 0) != 1 || res == "2k" && Json.Str(d, "resolution") != "2k") return null;
                foreach (var f in Json.Arr(d, "files").OfType<Dictionary<string, object>>())
                {
                    var name = Json.Str(f, "name", "");
                    if (!Regex.IsMatch(name, @"\A[\w.-]+\z")) return null;
                    var i = new FileInfo(Path.Combine(at, name));
                    if (!i.Exists || i.Length != (long)Json.Num(f, "size", -1)) return null;
                }
                return d;
            }
            catch { return null; }
        }

        static string Wish(Dictionary<string, object> a) { var r = Json.Str(a, "resolution", "").ToLowerInvariant(); return r == "1k" || r == "2k" ? r : ""; }

        /// <summary>True when the call names an item to download, which is asked about like a building step. A search isn't.</summary>
        public static bool Downloads(string tool, Dictionary<string, object> a) { return tool == Tool && Json.Str(a, "get", "").Trim().Length > 0; }

        /// <summary>Why this item can't be fetched now (the user didn't pick it), or null. Counts in every mode.</summary>
        internal static string NotChosen(AssetChoice c, Dictionary<string, object> a, string project)
        {
            if (!Downloads(Tool, a)) return null;
            var key = KeyOf(Json.Str(a, "get"), c, project);
            if (key == null) return "Reach knows no item called " + Text.Cap(Json.Str(a, "get"), 100) + ". Search first: the user then picks from pictures.";
            if (Have(project).ContainsKey(key) || c.Chosen(key)) return null;
            if (c.Seen(key) == null) return "The user has not seen " + key + " yet, so nothing was downloaded. Search first: the user then picks from pictures. (Without a search only an item whose link or exact id the user wrote.)";
            if (c.Auto) return null;
            return "The user has not picked " + key + " yet, so nothing was downloaded. Stop here and ask them which number they want. " +
                   "Only when the user said in this chat that Reach may choose: call this tool with reach_chooses true, and the app asks them once.";
        }

        /// <summary>True when no second question is needed: it is in the project already, the user picked it after seeing what it is, or edits are accepted.</summary>
        internal static bool Settled(AssetChoice c, Dictionary<string, object> a, string project, string mode)
        {
            var key = KeyOf(Json.Str(a, "get"), c, project);
            return key != null && (Ready(key, Wish(a), project) != null || c.Chosen(key) && c.Seen(key) != null || mode == "acceptEdits");
        }

        // ---------------------------------------------------------------- fetching
        /// <summary>The item with its files looked up.</summary>
        static Hit Find(string key, AssetChoice c, Func<bool> stopped)
        {
            var h = c.Seen(key);
            if (h == null)
            {
                var id = key.Substring(key.IndexOf('/') + 1);
                if (key.StartsWith("ambientcg/")) h = Ambient("id=" + Uri.EscapeDataString(id), stopped).FirstOrDefault(x => string.Equals(x.Id, id, StringComparison.OrdinalIgnoreCase));
                else
                    foreach (var kind in new[] { "texture", "model" })
                    {
                        var list = HavenList(kind, stopped);
                        var real = list.Keys.FirstOrDefault(k => string.Equals(k, id, StringComparison.OrdinalIgnoreCase));
                        if (real != null) { h = HavenHit(real, kind, list); break; }
                    }
            }
            if (h == null) throw new IOException(LibraryName(key.Substring(0, key.IndexOf('/'))) + " has no texture or model called " + key.Substring(key.IndexOf('/') + 1));
            if (h.Triangles > MaxTriangles) throw new IOException(h.Name + " has " + Count(h.Triangles) + " triangles, too many for a CS2 map. Pick a simpler one");
            if (h.Files == null) HavenFiles(h, stopped);
            if (h.Files.Count == 0) throw new IOException(h.Name + " isn't offered in a form Reach can use (1K or 2K)");
            return h;
        }

        /// <summary>The question about one download: the picture, what it is, how large and from where.</summary>
        internal static Dictionary<string, object> Card(AssetChoice c, Dictionary<string, object> a, string project, string reason, Func<bool> stopped)
        {
            var key = KeyOf(Json.Str(a, "get"), c, project);
            var res = Wish(a) == "" ? c.Res : Wish(a);
            Hit h = null;
            try { h = Find(key, c, stopped); Picture(h, stopped); } catch (Exception e) { Log.W("library card: " + e.Message); }
            if (h == null) return Json.D("kind", "tool", "tool", "this item of a free library", "args", key, "reason", reason);
            var what = h.Name + " from " + h.From + ", " + About(h, res);
            return Json.D("kind", "choice", "title", (c.Auto && !c.Chosen(key) ? "Reach chose this " + h.Kind + ". " : "") + "Download it into your project?", "items", Items(new List<Hit> { h }, res), "single", true,
                "tool", "a free " + h.Kind + " (download into your project)", "args", what + ", " + h.Page, "reason", reason);
        }

        internal static List<object> Items(List<Hit> page, string res)
        {
            return page.Select((h, i) => (object)Json.D("n", i + 1, "name", h.Name, "library", h.From, "about", About(h, res), "link", h.Page,
                "picture", h.Small == null ? null : "data:image/jpeg;base64," + Convert.ToBase64String(h.Small))).ToList();
        }

        static string Hash(HashAlgorithm how, string file) { using (how) using (var f = File.OpenRead(file)) return BitConverter.ToString(how.ComputeHash(f)).Replace("-", "").ToLowerInvariant(); }

        static readonly object fetching = new object();
        /// <summary>Downloads one item into assets\library\id in the project. It is put together in a folder of its own first, so a
        /// broken download leaves nothing behind.</summary>
        internal static Dictionary<string, object> Fetch(Hit h, string res, string project, Func<bool> stopped)
        {
            lock (fetching)
            {
                Halt(stopped);
                var parts = h.Files[res];
                long all = parts.Sum(p => p.Size);
                if (all > MaxItem || parts.Any(p => p.Size > MaxFile)) throw new IOException(h.Name + " is too large (" + Mb(all) + ")");
                var root = Path.Combine(project, "assets");
                long have = Directory.Exists(root) ? new DirectoryInfo(root).EnumerateFiles("*", SearchOption.AllDirectories).Sum(f => f.Length) : 0;
                if (have + all > MaxProject) throw new IOException("the project's assets folder would grow over " + Mb(MaxProject) + ". The user can delete items that aren't needed in " + root);
                var temp = Path.Combine(root, ".new-" + Text.RandomId(6));
                Directory.CreateDirectory(temp);
                try
                {
                    var names = new Dictionary<string, string>(StringComparer.Ordinal);      // the library's name -> a plain name of ours
                    long came = 0;
                    for (int i = 0; i < parts.Count; i++)
                    {
                        var p = parts[i];
                        var m = Regex.Match(p.Name, @"\A(?:[\w-][\w.-]*/)*[\w-][\w.-]*\.(jpg|jpeg|png|bin|gltf|zip)\z", RegexOptions.IgnoreCase);
                        if (!m.Success) throw new IOException("the library lists a file Reach doesn't take: " + Plain(p.Name, 80));
                        var name = h.Kind == "model" ? "src" + i + "." + m.Groups[1].Value.ToLowerInvariant() : p.Name;
                        names[p.Name] = name;
                        var file = Path.Combine(temp, name);
                        using (var f = File.Create(file)) Load(p.Url, "*/*", Math.Min(MaxFile, MaxItem - came), f, stopped);
                        long size = new FileInfo(file).Length;
                        came += size;
                        if (p.Size > 0 && size != p.Size) throw new IOException("the download has the wrong size. Nothing was kept; try again");
                        if (!string.IsNullOrEmpty(p.Md5) && !string.Equals(Hash(MD5.Create(), file), p.Md5, StringComparison.OrdinalIgnoreCase))
                            throw new IOException("the download doesn't match the library's checksum. Nothing was kept; try again");
                    }
                    var info = Json.D("format", 1, "library", h.Library, "library_name", h.From, "id", h.Id, "slug", h.Slug, "name", h.Name, "kind", h.Kind, "licence", "CC0 1.0", "page", h.Page,
                        "resolution", res, "triangles", h.Triangles, "surface", Surface(h), "size_m", h.W > 0 ? new[] { h.W, h.H > 0 ? h.H : h.W } : null, "downloaded", came);
                    if (h.Kind == "model") Model(temp, names, info);
                    else
                    {
                        if (h.Library == "ambientcg") Unpack(Path.Combine(temp, "download.zip"), temp, stopped);
                        var maps = Directory.GetFiles(temp).Select(Path.GetFileName).Where(f => Regex.IsMatch(f, @"\A(color|normal|rough|ao|metal)\.(jpg|png)\z")).GroupBy(f => f.Split('.')[0]).ToDictionary(g => g.Key, g => (object)g.First());
                        if (!maps.ContainsKey("color")) throw new IOException("the download has no colour picture. Pick another one");
                        foreach (var f in maps.Values) CheckPicture(Path.Combine(temp, (string)f));
                        info["maps"] = maps;
                        Look(Path.Combine(temp, (string)maps["color"]), info);
                    }
                    Halt(stopped);
                    File.WriteAllText(Path.Combine(temp, "LICENCE-NOTE.txt"), h.Name + "\r\nfrom " + h.From + ": " + h.Page + "\r\nLicence: CC0 1.0 (public domain): https://creativecommons.org/publicdomain/zero/1.0/\r\n" +
                        "Free to use in a published map, also commercially; no credit needed.\r\nDownloaded by Reach on " + DateTime.Now.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture) + (h.Kind == "model" ? ". Reach split its pictures into one for each purpose.\r\n" : ".\r\n"));
                    info["files"] = Directory.GetFiles(temp).Select(f => (object)Json.D("name", Path.GetFileName(f), "size", new FileInfo(f).Length, "sha256", Hash(SHA256.Create(), f))).ToList();
                    var to = Paths.Dir(Path.Combine(root, h.Library, h.Id));
                    var mark = Path.Combine(to, "reach-asset.json");
                    if (File.Exists(mark)) File.Delete(mark);                  // not whole while its files are being replaced
                    foreach (var f in Directory.GetFiles(temp)) File.Copy(f, Path.Combine(to, Path.GetFileName(f)), true);
                    File.WriteAllText(mark, Json.Write(info));
                    return info;
                }
                finally { try { Directory.Delete(temp, true); } catch (Exception e) { Log.W("library temp: " + e.Message); } }
            }
        }

        /// <summary>Takes the known pictures out of an ambientCG zip, each under a name of ours: nothing in the zip decides where a file goes.</summary>
        internal static void Unpack(string zip, string to, Func<bool> stopped)
        {
            long all = 0;
            try
            {
                using (var f = File.OpenRead(zip))
                using (var z = new ZipArchive(f, ZipArchiveMode.Read))
                    foreach (var e in z.Entries)
                    {
                        var m = Regex.Match(e.FullName, @"\A[A-Za-z0-9_-]+_(Color|NormalGL|Roughness|AmbientOcclusion|Metalness)\.(jpg|png)\z");
                        if (!m.Success) continue;                              // other formats, previews, anything in a folder
                        var what = m.Groups[1].Value;
                        var file = Path.Combine(to, (what == "NormalGL" ? "normal" : what == "Roughness" ? "rough" : what == "AmbientOcclusion" ? "ao" : what == "Metalness" ? "metal" : "color") + "." + m.Groups[2].Value);
                        using (var s = e.Open())
                        using (var o = new FileStream(file, FileMode.CreateNew))
                        {
                            var buf = new byte[65536]; int n;
                            while ((n = s.Read(buf, 0, buf.Length)) > 0)
                            {
                                Halt(stopped);
                                if ((all += n) > MaxItem) throw new IOException("the packed file is larger than allowed");
                                o.Write(buf, 0, n);
                            }
                        }
                    }
            }
            catch (InvalidDataException) { throw new IOException("the packed file can't be read. Nothing was kept; try again"); }
            File.Delete(zip);
        }

        /// <summary>Refuses what isn't a JPEG or PNG of a sensible size, before anything draws it.</summary>
        static void CheckPicture(Stream s, int most)
        {
            var b = new byte[4];
            s.Position = 0;
            s.Read(b, 0, 4);
            if (!(b[0] == 0xFF && b[1] == 0xD8 || b[0] == 0x89 && b[1] == 'P' && b[2] == 'N' && b[3] == 'G')) throw new IOException("a file that should be a picture isn't one. Nothing was kept");
            s.Position = 0;
            try { using (var i = Image.FromStream(s, false, false)) if (i.Width > most || i.Height > most) throw new IOException("a picture is larger than Reach takes (" + most + ")"); }
            catch (ArgumentException) { throw new IOException("a picture can't be read. Nothing was kept"); }
            s.Position = 0;
        }
        static void CheckPicture(string file) { using (var f = File.OpenRead(file)) CheckPicture(f, 4096); }

        /// <summary>The picture's size and its average colour (the plain colour in Blender's solid view).</summary>
        static void Look(string color, Dictionary<string, object> into)
        {
            using (var b = new Bitmap(color))
            using (var s = new Bitmap(8, 8, PixelFormat.Format24bppRgb))
            {
                into["pixels"] = new[] { b.Width, b.Height };
                using (var g = Graphics.FromImage(s)) { g.InterpolationMode = InterpolationMode.HighQualityBilinear; g.DrawImage(b, 0, 0, 8, 8); }
                var all = Enumerable.Range(0, 64).Select(i => s.GetPixel(i % 8, i / 8)).ToList();
                into["average"] = new[] { Math.Round(all.Average(c => c.R) / 255, 3), Math.Round(all.Average(c => c.G) / 255, 3), Math.Round(all.Average(c => c.B) / 255, 3) };
            }
        }

        // what players hear when they walk on it or shoot it: Source's names for surfaces, with the libraries' words for them
        static readonly string[][] Surfaces = {
            new[] { "brick", "brick|bricks" }, new[] { "plaster", "plaster|stucco|drywall" }, new[] { "tile", "tile|tiles|ceramic|marble|terrazzo" }, new[] { "concrete", "concrete|cement|asphalt|pavement|paving|cobblestone" },
            new[] { "wood", "wood|wooden|planks|plank|parquet|bark|timber|plywood" }, new[] { "solidmetal", "metal|metallic|steel|iron|rust|rusty|aluminium|copper" }, new[] { "gravel", "gravel|pebbles" }, new[] { "snow", "snow" },
            new[] { "sand", "sand|beach" }, new[] { "grass", "grass|moss" }, new[] { "dirt", "dirt|soil|mud|ground|forest" }, new[] { "rock", "rock|rocks|stone|cliff" }, new[] { "carpet", "carpet|fabric|textile|cloth|leather|rug" },
            new[] { "cardboard", "cardboard|paper" }, new[] { "rubber", "rubber" }, new[] { "plastic_box", "plastic" }, new[] { "glass", "glass" } };
        internal static string Surface(Hit h)
        {
            foreach (var text in new[] { h.Name, string.Join(" ", h.Tags) })       // the name says more than the tags
            {
                var words = new HashSet<string>(Regex.Split(text.ToLowerInvariant(), @"[^a-z]+"));
                foreach (var s in Surfaces) if (s[1].Split('|').Any(words.Contains)) return s[0];
            }
            return "default";
        }

        // ---------------------------------------------------------------- models: glTF
        /// <summary>Writes the model again as model.gltf with only its shapes, under plain names, and each material's pictures as
        /// Counter-Strike 2 wants them: one picture each for colour, normal, roughness, metalness, occlusion and transparency.</summary>
        internal static void Model(string folder, Dictionary<string, string> names, Dictionary<string, object> info)
        {
            var main = Path.Combine(folder, names["model.gltf"]);
            Dictionary<string, object> g = null;
            try { g = Json.Obj(File.ReadAllText(main)); } catch (ArgumentException) { } catch (InvalidOperationException) { }
            if (g == null || Json.Arr(g, "extensionsRequired").Count > 0) throw new IOException("the model is in a form Reach can't read. Pick another one");
            Func<string, string> mine = uri =>
            {
                string n;
                if (uri == null || !names.TryGetValue(Uri.UnescapeDataString(uri), out n)) throw new IOException("the model refers to a file that isn't part of it. Nothing was kept");
                return n;
            };
            var pictures = Json.Arr(g, "images").OfType<Dictionary<string, object>>().Select(i => Path.Combine(folder, mine(Json.Str(i, "uri")))).ToList();
            foreach (var p in pictures) CheckPicture(p);
            var sources = Json.Arr(g, "textures").OfType<Dictionary<string, object>>().Select(t => Json.Int(t, "source", -1)).ToList();
            Func<Dictionary<string, object>, string, string> pic = (from, what) =>
            {
                int i = Json.Int(Json.Sub(from, what), "index", -1), s = i < 0 || i >= sources.Count ? -1 : sources[i];
                return s < 0 || s >= pictures.Count ? null : pictures[s];
            };
            var mats = Json.Arr(g, "materials").OfType<Dictionary<string, object>>().ToList();
            if (mats.Count == 0) mats.Add(new Dictionary<string, object>());
            if (mats.Count > 24) throw new IOException("the model has too many materials (" + mats.Count + "). Pick a simpler one");
            var list = new List<object>();
            for (int i = 0; i < mats.Count; i++)
            {
                var pbr = Json.Sub(mats[i], "pbrMetallicRoughness") ?? new Dictionary<string, object>();
                var maps = new Dictionary<string, object>();
                int no = i;
                Func<string, string, int, int> split = (what, from, channel) => { maps[what] = "m" + no + "_" + what + ".png"; return Split(from, channel, Path.Combine(folder, (string)maps[what])); };
                string color = pic(pbr, "baseColorTexture"), mr = pic(pbr, "metallicRoughnessTexture"), normal = pic(mats[i], "normalTexture"), ao = pic(mats[i], "occlusionTexture");
                if (color != null) split("color", color, -1);
                else
                {
                    var f = Json.Arr(pbr, "baseColorFactor").Select(x => Convert.ToDouble(x, CultureInfo.InvariantCulture)).ToList();
                    maps["color"] = "m" + i + "_color.png";
                    Flat(Path.Combine(folder, (string)maps["color"]), f.Count > 2 ? Color.FromArgb(Srgb(f[0]), Srgb(f[1]), Srgb(f[2])) : Color.White);
                }
                if (normal != null) split("normal", normal, -1);
                if (mr != null)
                {
                    split("rough", mr, 1);
                    if (Json.Num(pbr, "metallicFactor", 1) > 0 && split("metal", mr, 2) <= 12) { File.Delete(Path.Combine(folder, (string)maps["metal"])); maps.Remove("metal"); }   // no metal in it
                }
                if (ao != null) split("ao", ao, 0);
                if (Json.Str(mats[i], "alphaMode", "OPAQUE") != "OPAQUE" && color != null && HasAlpha(color)) split("trans", color, 3);
                var one = Json.D("maps", maps);
                Look(Path.Combine(folder, (string)maps["color"]), one);
                list.Add(one);
            }
            info["materials"] = list;

            foreach (var b in Json.Arr(g, "buffers").OfType<Dictionary<string, object>>()) b["uri"] = mine(Json.Str(b, "uri"));
            var clean = Json.D("asset", Json.D("version", "2.0"));
            foreach (var k in new[] { "scene", "scenes", "nodes", "meshes", "accessors", "bufferViews", "buffers" }) if (g.ContainsKey(k)) clean[k] = g[k];
            File.WriteAllText(Path.Combine(folder, "model.gltf"), Json.Write(clean));
            foreach (var p in pictures.Distinct()) File.Delete(p);
            File.Delete(main);
        }

        static int Srgb(double x) { return (int)Math.Round(255 * Math.Min(1, Math.Max(0, x <= .0031308 ? 12.92 * x : 1.055 * Math.Pow(x, 1 / 2.4) - .055))); }
        static void Flat(string file, Color c) { using (var b = new Bitmap(16, 16, PixelFormat.Format24bppRgb)) { using (var g = Graphics.FromImage(b)) g.Clear(c); b.Save(file, ImageFormat.Png); } }
        static bool HasAlpha(string file) { using (var b = new Bitmap(file)) return Image.IsAlphaPixelFormat(b.PixelFormat); }

        /// <summary>One channel of a picture (0 red, 1 green, 2 blue, 3 alpha) as a grey PNG, or its colours as they are (-1). Returns the brightest value of the channel.</summary>
        internal static int Split(string from, int channel, string to)
        {
            int most = 0;
            using (var src = new Bitmap(from))
            using (var b = new Bitmap(src.Width, src.Height, PixelFormat.Format24bppRgb))
            {
                var r = new Rectangle(0, 0, src.Width, src.Height);
                BitmapData x = src.LockBits(r, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb), y = b.LockBits(r, ImageLockMode.WriteOnly, PixelFormat.Format24bppRgb);
                byte[] one = new byte[x.Stride], two = new byte[y.Stride];
                int at = channel < 0 ? 0 : new[] { 2, 1, 0, 3 }[channel];      // in memory: blue, green, red, alpha
                for (int row = 0; row < r.Height; row++)
                {
                    System.Runtime.InteropServices.Marshal.Copy(IntPtr.Add(x.Scan0, row * x.Stride), one, 0, one.Length);
                    for (int i = 0, j = 0, k = 0; i < r.Width; i++, j += 4, k += 3)
                    {
                        if (channel < 0) { two[k] = one[j]; two[k + 1] = one[j + 1]; two[k + 2] = one[j + 2]; continue; }
                        var v = one[j + at];
                        if (v > most) most = v;
                        two[k] = two[k + 1] = two[k + 2] = v;
                    }
                    System.Runtime.InteropServices.Marshal.Copy(two, 0, IntPtr.Add(y.Scan0, row * y.Stride), two.Length);
                }
                src.UnlockBits(x); b.UnlockBits(y);
                b.Save(to, ImageFormat.Png);
            }
            return most;
        }

        // ---------------------------------------------------------------- what the model reads
        /// <summary>Tells Blender where this project's items are; what the map holds of them gets their newest content.</summary>
        internal static void Link(string project, Func<bool> stopped)
        {
            var at = Path.Combine(project, "assets");
            if (!Directory.Exists(at)) return;
            try { MapBuilder.Ask("assets_folder", Json.D("folder", at), 60, stopped); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e) { Log.W("library folder: " + e.Message); }     // Blender isn't open yet: it looks in its own project folder
        }

        /// <summary>Makes the item ready in the project and says how to use it.</summary>
        internal static ToolResult Use(string key, string res, AssetChoice c, string project, Func<bool> stopped, string before)
        {
            var d = Ready(key, res, project);
            bool had = d != null;
            if (!had)
            {
                var h = Find(key, c, stopped);
                res = ResOf(h, res == "" ? c.Res : res);
                d = Ready(key, res, project);                                  // also when it has no 2K and the 1K is there
                had = d != null;
                if (!had) d = Fetch(h, res, project, stopped);
                key = h.Key;
            }
            var folder = Path.Combine(project, "assets", key.Replace('/', '\\'));
            string slug = Json.Str(d, "slug"), say;
            Link(project, stopped);
            var m = Json.Arr(d, "size_m").Select(x => (int)Math.Round(Convert.ToDouble(x, CultureInfo.InvariantCulture) / .0254)).ToList();
            if (Json.Str(d, "kind") == "model") say = "Use it in map_run: asset('" + slug + "', at=(x, y, floor), yaw=0, scale=1)." + (m.Count > 1 ? " About " + m[0] + " x " + m[1] + " units." : "");
            else say = "Use it in map_run as a material name: mat='" + slug + "' (box, wall), floor_mat or wall_mat='" + slug + "' (room). " + (m.Count > 1 ? "One repeat covers " + m[0] + " x " + m[1] + " units." : "The library gives no size, so one repeat is taken as 2 m (79 units).");
            return ToolResult.Ok(before + (had ? "Already in the project, nothing was downloaded: " : "Downloaded " + Mb((long)Json.Num(d, "downloaded", 0)) + " from " + Json.Str(d, "library_name") + ": ") + Json.Str(d, "name") +
                " (" + Json.Str(d, "page") + ", CC0, " + Json.Str(d, "resolution", "").ToUpperInvariant() + ") in " + folder + ".\n" + say + (key.StartsWith("polyhaven") ? "\n" + Credit : ""));
        }

        // ---------------------------------------------------------------- Counter-Strike 2: writing and compiling
        static readonly Regex Ours = new Regex(@"\A(materials|models)/reach_assets/[a-z0-9_]{1,100}\.(vmat|vmdl|fbx|png)\z");
        static readonly Regex Source = new Regex(@"\\assets\\(polyhaven|ambientcg)\\[A-Za-z0-9_-]+\\[a-z0-9_]+\.(jpg|png)\z");
        static string Full(string content, string rel) { return Path.Combine(content, rel.Replace('/', '\\')); }
        static string ListOf(string content) { return Path.Combine(content, "materials", "reach_assets", "reach-files.json"); }
        /// <summary>What Reach wrote in this addon: "files" (path: its SHA-256 and what it was made from) and "maps" (map: the paths it uses).</summary>
        static Dictionary<string, object> Written(string content)
        {
            Dictionary<string, object> d = null;
            try { d = Json.Obj(File.ReadAllText(ListOf(content))); } catch { }
            return Json.D("files", Json.Sub(d, "files") ?? new Dictionary<string, object>(), "maps", Json.Sub(d, "maps") ?? new Dictionary<string, object>());
        }

        /// <summary>The library items' content files that this map used at its last export, as paths below the addon's content folder,
        /// for compiling them and for baking the map on another PC.</summary>
        internal static List<string> Files(string cs2, string addon, string map)
        {
            var content = Path.Combine(cs2, @"content\csgo_addons", addon);
            return Json.Arr(Json.Sub(Written(content), "maps"), map).Select(Convert.ToString).Where(k => Ours.IsMatch(k) && File.Exists(Full(content, k))).ToList();
        }

        /// <summary>Puts the library items the map uses into the addon: pictures, .vmat, .fbx and .vmdl, only in materials\reach_assets
        /// and models\reach_assets, and never over a file that isn't Reach's or was changed since. Returns what to tell, or "".</summary>
        internal static string Export(string project, string content, string map, Func<string, Dictionary<string, object>, int, Dictionary<string, object>> ask)
        {
            if (!Directory.Exists(Path.Combine(project, "assets")) && !Json.Sub(Written(content), "maps").ContainsKey(map)) return "";
            var temp = Path.Combine(Paths.Dir(Path.Combine(Paths.Local, "maps")), "assets-" + Text.RandomId(6));
            try
            {
                var written = Written(content);
                Dictionary<string, object> files = Json.Sub(written, "files"), maps = Json.Sub(written, "maps"), same = new Dictionary<string, object>();
                foreach (var kv in files)                                      // ours and untouched: needn't be made again when nothing changed
                    if (Ours.IsMatch(kv.Key) && File.Exists(Full(content, kv.Key)) && Hash(SHA256.Create(), Full(content, kv.Key)) == Json.Str(kv.Value as Dictionary<string, object>, "sha"))
                        same[kv.Key] = Json.Str(kv.Value as Dictionary<string, object>, "made", "");
                Directory.CreateDirectory(temp);
                var r = ask("assets_export", Json.D("folder", temp, "have", same), 300);
                var notes = Json.Arr(r, "notes").Select(Convert.ToString).ToList();
                var uses = new List<string>();
                foreach (var f in Json.Arr(r, "files").OfType<Dictionary<string, object>>())
                {
                    string rel = Json.Str(f, "to", ""), made = Json.Str(f, "made", ""), from = Json.Str(f, "from");
                    if (!Ours.IsMatch(rel)) throw new IOException("Blender named a file Reach doesn't write: " + Plain(rel, 80));
                    uses.Add(rel);
                    if (same.ContainsKey(rel) && made.Length > 0 && (string)same[rel] == made) continue;
                    var dest = Full(content, rel);
                    if (File.Exists(dest) && !same.ContainsKey(rel)) { notes.Add(rel + " is there already and isn't Reach's, or was changed by hand, so it was left as it is"); continue; }
                    Paths.Dir(Path.GetDirectoryName(dest));
                    if (from == null) File.Copy(Full(temp, rel), dest, true);
                    else
                    {
                        from = Path.GetFullPath(from);
                        if (!Source.IsMatch(from)) throw new IOException("Blender named a picture outside the project's assets folder.");
                        CheckPicture(from);
                        if (from.EndsWith(".png", StringComparison.OrdinalIgnoreCase)) File.Copy(from, dest, true); else Split(from, -1, dest);    // the game's tools take PNG and TGA
                    }
                    File.SetLastWriteTimeUtc(dest, DateTime.UtcNow);          // a copy keeps the old time, and Compile goes by it
                    files[rel] = Json.D("sha", Hash(SHA256.Create(), dest), "made", made);
                }
                if (uses.Count > 0 || maps.ContainsKey(map))
                {
                    maps[map] = uses;
                    Paths.Dir(Path.GetDirectoryName(ListOf(content)));
                    Text.Replace(ListOf(content), Json.Write(written));
                }
                return (uses.Count > 0 ? "\nFree library items in this map: " + Json.Int(r, "items", 0) + ", written to materials\\reach_assets" + (uses.Any(u => u.StartsWith("models/")) ? " and models\\reach_assets" : "") + " in the addon." : "") +
                       (notes.Count > 0 ? "\nAbout the library items: " + string.Join("; ", notes) + "." : "");
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception e)
            {
                if (e.Message.Contains("unknown request")) return "";          // a Blender that was started with an older add-on
                return "\nThe free library items could not be written into the addon: " + e.Message + " The map itself was exported; those textures and models will be missing in the game.";
            }
            finally { try { if (Directory.Exists(temp)) Directory.Delete(temp, true); } catch { } }
        }

        /// <summary>Compiles this map's library items that are new or changed, before the map, so that a fault in one is told by its
        /// name. The map's own compile then finds them ready. Returns what to tell, or "".</summary>
        internal static string Compile(string cs2, string addon, string map, Func<bool> stopped)
        {
            string content = Path.Combine(cs2, @"content\csgo_addons", addon), game = Path.Combine(cs2, @"game\csgo_addons", addon), bin = Path.Combine(cs2, @"game\bin\win64");
            var all = Files(cs2, addon, map);
            Func<string, bool> ready = k =>
            {
                var made = new FileInfo(Full(game, k + "_c"));
                // its sources are the files beside it with the same name, or that name and one more word: x.vmat, x_color.png; x.vmdl, x.fbx
                var stem = k.Substring(0, k.LastIndexOf('.'));
                return made.Exists && all.Where(s => s.StartsWith(stem + ".") || s.StartsWith(stem + "_") && s.EndsWith(".png")).All(s => File.GetLastWriteTimeUtc(Full(content, s)) <= made.LastWriteTimeUtc);
            };
            var todo = all.Where(k => (k.EndsWith(".vmat") || k.EndsWith(".vmdl")) && !ready(k)).OrderBy(k => k, StringComparer.Ordinal).ToList();
            if (todo.Count == 0) return "";
            var dir = Paths.Dir(Path.Combine(Paths.Local, "maps"));
            string names = Path.Combine(dir, "assets-files.txt"), logFile = Path.Combine(dir, map + "-assets.log"), log;
            File.WriteAllLines(names, todo.Select(k => Full(content, k)), new UTF8Encoding(false));
            var args = "-unbufferedio -noassert -nop4 -filelist \"" + names + "\"";
            var began = DateTime.UtcNow.AddSeconds(-2);
            var text = new StringBuilder();
            int code;
            using (var p = new Process { StartInfo = new ProcessStartInfo(Path.Combine(bin, "resourcecompiler.exe"), args) {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = bin } })
            {
                var output = new Tools.Output(p, d => { lock (text) if (text.Length < 2000000) text.Append(d).Append('\n'); });
                var sw = Stopwatch.StartNew();
                p.Start();
                p.BeginOutputReadLine(); p.BeginErrorReadLine();
                Tools.Track(p);
                try
                {
                    while (!p.WaitForExit(300))
                    {
                        bool stop = stopped();
                        if (!stop && sw.Elapsed.TotalMinutes < 20) continue;
                        Tools.KillTree(p);
                        return stop ? "" : "\nThe free library items took over 20 minutes to compile, so that was stopped. They may be missing in the game.";
                    }
                }
                finally { Tools.Untrack(p); }
                output.Rest(stopped);
                code = p.ExitCode;
                lock (text) log = text.ToString();
            }
            try { File.WriteAllText(logFile, "resourcecompiler.exe " + args + "\n" + string.Join("\n", todo) + "\n\n" + log); } catch { }
            var missing = todo.Where(k => !File.Exists(Full(game, k + "_c")) || File.GetLastWriteTimeUtc(Full(game, k + "_c")) < began).ToList();
            if (code == 0 && missing.Count == 0) return "\nFree library items compiled: " + todo.Count + " file(s).";
            return "\nNot all free library items compiled (exit code " + code + ")" + (missing.Count > 0 ? ". No new file for: " + string.Join(", ", missing.Take(8)) + (missing.Count > 8 ? " and " + (missing.Count - 8) + " more" : "") : "") +
                ". They may be missing or look wrong in the game.\n" + MapPlay.Report(log, false) + "\nTheir log: " + logFile;
        }
    }

    public partial class CodeService
    {
        /// <summary>A card with numbered pictures; waits for the user. items: n, name, library, about, link, picture (data: address) or null.
        /// The answer: "pick:3", "more" (show others), "reach" (Reach may choose in this chat), "deny" (none of these, or Stop), or
        /// "allow" (from the page of an older server, which can't show the pictures: never count it as a pick).</summary>
        string Choose(Chat chat, string title, List<object> items, bool more, string reason, Func<bool> stopped)
        {
            var p = new Pending { Id = "p" + Text.RandomId(6), Chat = chat.Id, Tool = MapAssets.Tool };
            p.Choices = items.OfType<Dictionary<string, object>>().Select(i => "pick:" + Json.Str(i, "n")).Concat(new[] { "more", "reach" }).ToArray();
            p.Show = Json.D("kind", "choice", "title", title, "items", items, "more", more, "reason", reason,
                "tool", "the free libraries? This page is from an older Reach Server and can't show the pictures. Update Reach Server, then ask again",
                "args", items.OfType<Dictionary<string, object>>().Select(i => Json.Str(i, "name") + ": " + Json.Str(i, "link")).ToList());
            return WaitFor(p, stopped);
        }

        const string UserPicks = "The user wants to pick the items themselves. Search, and they pick from the pictures.";

        /// <summary>Asks the user whether Reach may choose by itself in this chat. One no counts until their next message.</summary>
        bool MayChoose(Chat chat, Func<bool> stopped)
        {
            var c = chat.Assets;
            if (c.Auto) return true;
            if (c.RefusedTurn == chat.Turn) return false;
            var p = new Pending { Id = "p" + Text.RandomId(6), Chat = chat.Id, Tool = MapAssets.Tool };
            p.Show = Json.D("kind", "tool", "tool", "Reach's own choice of textures, models and props in this chat", "args", "Reach picks from the free libraries and from your game without asking you which one, and tells you what it took.",
                "reason", "You can take this back at any time: while it is on, a line above the message box says so and has a button to switch it off.");
            c.Auto = WaitFor(p, stopped) == "allow";
            if (!c.Auto) c.RefusedTurn = chat.Turn;
            return c.Auto;
        }

        ToolResult AssetTool(Chat chat, Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            if (!Addons.Active(MapBuilder.Id) || !Addons.Installed(MapBuilder.Id)) return ToolResult.Err("The CS2 map builder isn't installed. The user can install it with the Reach App button at the top of the chat.");
            try { return AssetWork(chat, chat.Assets, a, project, stopped); }
            catch (OperationCanceledException) { return ToolResult.Err(StoppedText); }
            catch (Exception e) { return ToolResult.Err("The free libraries: " + e.Message.TrimEnd('.') + "."); }
        }

        ToolResult AssetWork(Chat chat, AssetChoice c, Dictionary<string, object> a, string project, Func<bool> stopped)
        {
            var before = "";
            if (Json.Str(a, "reach_chooses", "").Length > 0)
            {
                if (!Json.Bool(a, "reach_chooses", false)) { c.Auto = false; before = "From now on the user picks each item.\n"; }
                else if (!MayChoose(chat, stopped)) return ToolResult.Err(stopped() ? StoppedText : UserPicks);
                else before = "The user lets Reach choose in this chat.\n";
            }
            var res = Json.Str(a, "resolution", "").ToLowerInvariant();
            if (res != "1k" && res != "2k") res = "";
            if (MapAssets.Downloads(MapAssets.Tool, a))
            {
                var no = MapAssets.NotChosen(c, a, project);                   // the lock itself: nothing gets past it, whatever the mode
                if (no != null) return ToolResult.Err(no);
                var key = MapAssets.KeyOf(Json.Str(a, "get"), c, project);
                var h = c.Seen(key);
                bool own = h != null && !c.Chosen(key);                        // chosen by Reach, or used here before
                var r = MapAssets.Use(key, res, c, project, stopped, before);
                if (own && c.Auto) { r.Text += "\nTell the user that you chose this one, with its link " + h.Page + "."; r.Images.Add(MapAssets.Sheet(new List<MapAssets.Hit> { h })); }
                return r;
            }
            var query = MapAssets.Words(Json.Str(a, "query", ""));
            if (query.Length == 0 && Json.Str(a, "query", "").Trim().Length > 0) return ToolResult.Err("Only plain words can be searched for, such as: red brick.");
            var kind = Json.Str(a, "kind", c.Kind ?? "texture") == "model" ? "model" : "texture";
            bool more = c.Query != null && (query.Length == 0 ? Json.Bool(a, "more", false) : string.Equals(query, c.Query, StringComparison.OrdinalIgnoreCase)) && kind == c.Kind;   // the same search again goes on where it was
            if (query.Length == 0 && !more) return before.Length > 0 ? ToolResult.Ok(before.Trim()) : ToolResult.Err("Say what to search for (query), or which item to get.");
            if (res != "") c.Res = res;
            if (!more) { c.Query = query; c.Kind = kind; MapAssets.Start(c, stopped); }
            while (true)
            {
                var page = MapAssets.Next(c, stopped);
                var trouble = c.Trouble.Length > 0 ? "\nNot everything could be reached:" + c.Trouble : "";
                c.Trouble = "";
                if (page.Count == 0)
                {
                    var asked = c.Query;
                    c.Query = null;                                            // asking again starts from the beginning
                    return ToolResult.Ok(before + "No " + (more ? "more " : "") + kind + "s found for \"" + asked + "\"." + trouble + "\nTell the user, or try simpler words (a material, object or place).");
                }
                c.Show(page);
                var shown = kind + "s for \"" + c.Query + "\":\n" + MapAssets.Lines(page, c.Res) + "\nPowered by Poly Haven (https://polyhaven.com)" + (kind == "texture" ? " and ambientCG (https://ambientcg.com)" : "") + "." + trouble;
                var sheet = MapAssets.Sheet(page);
                Func<string, bool, ToolResult> say = (t, bad) => { var x = new ToolResult { Text = before + t, IsError = bad }; x.Images.Add(sheet); return x; };
                const string Choose1 = " Look at the picture, choose what fits best and get it. Then tell the user what you took, with its link.\n";
                if (c.Auto) return say("The user lets you choose in this chat." + Choose1 + "Free " + shown, false);
                var answer = Choose(chat, "Which " + kind + " for \"" + MapAssets.Plain(c.Query) + "\"? " + (chat.Mode == "plan" ? "Plan mode is on, so nothing is downloaded yet." : "Click one to download it into your project."),
                    MapAssets.Items(page, c.Res), c.First.Count + c.Second.Count > 0, "Free for any use, also in a published map (CC0). Powered by Poly Haven" + (kind == "texture" ? " and ambientCG." : "."), stopped);
                if (stopped()) return ToolResult.Err(StoppedText);
                if (answer == "more") { more = true; continue; }
                if (answer == "reach") { c.Auto = true; return say("The user lets you choose, from now on in this chat." + Choose1 + "Free " + shown, false); }
                if (answer == "allow") return say("The user's page comes from an older Reach Server and can't show the pictures to pick from. Nothing was downloaded. Ask the user to update Reach Server, or to write the link of the one they want.\nFound: " + shown, true);
                if (!answer.StartsWith("pick:", StringComparison.Ordinal))
                    return say("The user took none of these, and nothing was downloaded. Stop and ask what they would like instead.\nShown were " + shown, false);
                var h = page[int.Parse(answer.Substring(5)) - 1];
                c.Pick(h.Key);
                var picked = "The user picked " + answer.Substring(5) + ", " + h.Name + " (" + h.Page + ").\n";
                if (chat.Mode == "plan") return ToolResult.Ok(before + picked + "Plan mode is on, so nothing was downloaded. When the user has left Plan mode: get " + h.Key + ".");
                ToolResult r;
                try { r = MapAssets.Use(h.Key, c.Res, c, project, stopped, before + picked); }
                catch (OperationCanceledException) { throw; }
                catch (Exception e) { return ToolResult.Err(picked + "But the download failed: " + e.Message.TrimEnd('.') + ". Tell the user. To try again: get " + h.Key + "."); }
                if (h.Small != null) r.Images.Add("data:image/jpeg;base64," + Convert.ToBase64String(h.Small));
                return r;
            }
        }
    }
}
