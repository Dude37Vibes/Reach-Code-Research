using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

namespace ReachCode
{
    /// <summary>Optional add-ons for the Reach App. A release's manifest.json lists them with size and SHA-256; each is a
    /// zip of files for something this app already knows how to run (Known). One that isn't installed is offered once per
    /// version: "No thanks" is remembered until the next version. They can be installed or removed at any time from the
    /// Reach App button's panel. None is installed without a click.</summary>
    public static class Addons
    {
        public static readonly string[] Known = { "map-builder", CodeNav.Id };
        static readonly object L = new object();
        static List<ReachShared.Release.Addon> listed = new List<ReachShared.Release.Addon>();   // of the running version's release
        static readonly Dictionary<string, string> errors = new Dictionary<string, string>();
        static string working;
        /// <summary>An add-on is being downloaded or installed.</summary>
        public static bool Working { get { lock (L) return working != null; } }

        public static string Root { get { return Path.Combine(Paths.Local, "addons"); } }
        public static string Folder(string id) { return Path.Combine(Root, id); }
        static string DeclinedFile { get { return Path.Combine(Paths.Roaming, "addons-declined.json"); } }
        public static bool Installed(string id) { return Known.Contains(id) && File.Exists(Path.Combine(Folder(id), "addon.json")); }
        static string InstalledSha(string id) { try { return File.ReadAllText(Path.Combine(Folder(id), "package.sha256")).Trim(); } catch { return ""; } }

        // What was installed when the app started: a chat's tools stay the same while the app runs.
        static readonly HashSet<string> active = new HashSet<string>(Known.Where(Installed));
        public static bool Active(string id) { return active.Contains(id); }

        /// <summary>The tools of the add-ons that were installed when the app started.</summary>
        public static List<object> ToolSpecs()
        {
            var list = new List<object>();
            foreach (var id in active)
                try
                {
                    foreach (var o in (System.Collections.IEnumerable)Json.Read(File.ReadAllText(Path.Combine(Folder(id), "tools.json"))))
                    {
                        var t = o as Dictionary<string, object>;
                        if (t != null && (id == CodeNav.Id ? CodeNav.ToolNames : MapBuilder.ToolNames).Contains(Json.Str(t, "name"))) list.Add(t);
                    }
                }
                catch (Exception e) { Log.W("add-on " + id + ": " + e.Message); }
            return list;
        }

        /// <summary>For the chat page: the installed add-ons whose tools needn't all be sent with every message (addon.json's
        /// "offer"): which tool is always there, what is added to its description, and the words that bring the others.</summary>
        public static List<object> Offers()
        {
            var list = new List<object>();
            foreach (var id in active)
                try
                {
                    var offer = Json.Sub(Json.Read(File.ReadAllText(Path.Combine(Folder(id), "addon.json"))) as Dictionary<string, object>, "offer");
                    if (offer == null) continue;
                    list.Add(Json.D("id", id, "tools", id == CodeNav.Id ? CodeNav.ToolNames : MapBuilder.ToolNames,
                        "first", Json.Arr(offer, "first"), "note", Json.Str(offer, "note", ""), "words", Json.Arr(offer, "words")));
                }
                catch (Exception e) { Log.W("add-on " + id + ": " + e.Message); }
            return list;
        }

        /// <summary>Called with each release that was read. Only the running version's own release counts: after an update its
        /// add-ons are offered, and one that is installed gets that release's files when updates are automatic.</summary>
        public static void FromRelease(ReachShared.Release.Info rel, string version, bool auto)
        {
            if (rel.Version != version) return;
            List<ReachShared.Release.Addon> mine;
            lock (L) { listed = rel.Addons.Where(a => a.Part == "app" && Known.Contains(a.Id)).ToList(); mine = listed.ToList(); }
            if (auto) foreach (var a in mine) if (Installed(a.Id) && InstalledSha(a.Id) != a.File.Sha256) Install(a.Id);
        }

        // ---------------- programs an add-on needs ----------------
        // addon.json's "requires" lists them: what, why, where to get it, and where it is found: "steam" paths are below
        // steamapps\common in any Steam library on any drive, "programs" paths are below Program Files (* = any folder).
        // "from" and "below" give the versions the add-on was made for. Reach only looks; the user installs them.

        public static List<string> SteamLibraries()
        {
            var steam = new List<string>();
            try { using (var k = Registry.CurrentUser.OpenSubKey(@"Software\Valve\Steam")) if (k != null) steam.Add(Convert.ToString(k.GetValue("SteamPath"))); } catch { }
            steam.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), "Steam"));
            return SteamLibraries(steam);
        }

        /// <summary>Every library Steam lists, whichever drive it is on.</summary>
        public static List<string> SteamLibraries(IEnumerable<string> steam)
        {
            var libs = new List<string>();
            foreach (var s in steam.Where(x => !string.IsNullOrEmpty(x)).Select(x => x.Replace('/', '\\')))
            {
                libs.Add(s);
                foreach (var list in new[] { @"steamapps\libraryfolders.vdf", @"config\libraryfolders.vdf" })
                    try
                    {
                        foreach (Match m in Regex.Matches(File.ReadAllText(Path.Combine(s, list)), "\"path\"\\s+\"([^\"]+)\""))
                            libs.Add(m.Groups[1].Value.Replace(@"\\", @"\"));
                    }
                    catch { }
            }
            return libs.Select(x => x.TrimEnd('\\') + "\\").Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        }

        static List<Dictionary<string, object>> Requires(string id)
        {
            try { return Json.Arr(Json.Obj(File.ReadAllText(Path.Combine(Folder(id), "addon.json"))), "requires").OfType<Dictionary<string, object>>().ToList(); }
            catch { return new List<Dictionary<string, object>>(); }
        }

        /// <summary>Where a needed program is, or null. A version the add-on was made for wins over another; an older one than
        /// "from" doesn't count, a newer one than "below" does, with a note.</summary>
        public static string Find(Dictionary<string, object> requirement, List<string> libraries, List<string> programs, out string note)
        {
            note = null;
            var d = Json.Sub(requirement, "detect") ?? new Dictionary<string, object>();
            var files = new List<string>();
            foreach (var p in Json.Arr(d, "steam").Select(Convert.ToString)) files.AddRange(libraries.Select(l => Path.Combine(l, @"steamapps\common", p.Replace('/', '\\'))));
            foreach (var p in Json.Arr(d, "programs").Select(Convert.ToString))
                foreach (var root in programs)
                {
                    var dirs = new List<string> { root };
                    var parts = p.Split('/');
                    for (int i = 0; i < parts.Length - 1; i++)
                        dirs = dirs.SelectMany(x => { try { return parts[i] == "*" ? Directory.GetDirectories(x) : new[] { Path.Combine(x, parts[i]) }; } catch { return new string[0]; } }).ToList();
                    files.AddRange(dirs.Select(x => Path.Combine(x, parts[parts.Length - 1])));
                }
            Version from, below;
            if (!Version.TryParse(Json.Str(d, "from", ""), out from)) from = null;
            if (!Version.TryParse(Json.Str(d, "below", ""), out below)) below = null;
            string newer = null;
            foreach (var f in files.Where(File.Exists))
            {
                if (from == null && below == null) return f;
                var i = FileVersionInfo.GetVersionInfo(f);
                var v = new Version(i.FileMajorPart, i.FileMinorPart);
                if (v.Major == 0) { if (newer == null) { newer = f; note = null; } continue; }   // no version in the file: use it if there is nothing better
                if (from != null && v < from) { if (newer == null) note = "version " + v + " is there, but it is too old"; continue; }
                if (below != null && v >= below) { newer = f; note = "version " + v + " is there; it may work, but this add-on was made for " + Json.Str(requirement, "name"); continue; }
                note = null;
                return f;
            }
            return newer;
        }

        static List<string> ProgramFolders()
        {
            return new[] { Environment.GetEnvironmentVariable("ProgramW6432"), Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles) }
                .Where(x => !string.IsNullOrEmpty(x)).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        }

        /// <summary>Where one needed program of an installed add-on is, or null.</summary>
        public static string FindNeeded(string id, string requirement)
        {
            string note;
            var r = Requires(id).FirstOrDefault(x => Json.Str(x, "id") == requirement);
            return r == null ? null : Find(r, SteamLibraries(), ProgramFolders(), out note);
        }

        /// <summary>The list shown in the Add-ons panel; looked up fresh each time.</summary>
        public static List<object> Requirements(string id)
        {
            var libs = SteamLibraries(); var programs = ProgramFolders();
            return Requires(id).Select(r =>
            {
                string note;
                var at = Find(r, libs, programs, out note);
                return (object)Json.D("id", Json.Str(r, "id"), "name", Json.Str(r, "name"), "why", Json.Str(r, "why"), "get", Json.Str(r, "get"), "found", at != null, "note", note);
            }).ToList();
        }

        /// <summary>For a tool's reply: what is missing of the programs it needs and where to get it, or null when all are there.</summary>
        public static string Missing(string id, params string[] needed)
        {
            var rows = Requirements(id).Cast<Dictionary<string, object>>().Where(r => !Json.Bool(r, "found", false)).ToList();
            if (!rows.Any(r => needed.Contains(Json.Str(r, "id")))) return null;
            return "Not found on this PC yet: " + string.Join(", ", rows.Select(r => Json.Str(r, "name"))) + ". The user installs these; Reach can't. Tell them:\n" +
                string.Join("\n", rows.Select(r => "- " + Json.Str(r, "name") + ": " + Json.Str(r, "get") + (Json.Str(r, "note") != null ? " (" + Json.Str(r, "note") + ")" : ""))) +
                "\nThe same list, with a Check again button, is under the Reach App button at the top of the chat, Add-ons.";
        }

        static Dictionary<string, object> Declined()
        {
            try { return Json.Obj(File.ReadAllText(DeclinedFile)) ?? new Dictionary<string, object>(); } catch { return new Dictionary<string, object>(); }
        }

        public static void Decline(string id, string version)
        {
            if (!Known.Contains(id)) return;
            lock (L) { var d = Declined(); d[id] = version; File.WriteAllText(DeclinedFile, Json.Write(d)); }
        }

        public static List<object> Rows(string version)
        {
            lock (L)
            {
                var no = Declined();
                return Known.Select(id =>
                {
                    var a = listed.FirstOrDefault(x => x.Id == id);
                    bool have = Installed(id);
                    if (a == null && !have) return null;
                    string err;
                    errors.TryGetValue(id, out err);
                    return (object)Json.D("id", id, "name", a != null ? a.Name : id, "description", a != null ? a.Description : "", "needs", a != null ? a.Needs : "",
                        "size", a != null ? a.File.Size + a.Fetches : 0, "requires", have ? Requirements(id) : new List<object>(), "installed", have, "active", Active(id), "working", working == id, "error", err,
                        "update", have && a != null && InstalledSha(id) != a.File.Sha256,
                        "offer", !have && a != null && working != id && Json.Str(no, id) != version);
                }).Where(x => x != null).ToList();
            }
        }

        public static void InstallInBackground(string id) { ThreadPool.QueueUserWorkItem(_ => Install(id)); }

        static void Install(string id)
        {
            ReachShared.Release.Addon a;
            lock (L)
            {
                a = listed.FirstOrDefault(x => x.Id == id);
                if (a == null || working != null) return;
                working = id; errors.Remove(id);
            }
            var zip = Path.Combine(Paths.Local, "update", "addon-" + id + ".zip");
            try
            {
                ReachShared.Release.Download(a.File.Url, zip, a.File.Size, a.File.Sha256, ReachShared.Release.GitHub, null, CancellationToken.None);
                Unpack(id, zip, a.File.Sha256);
                Log.W("add-on " + id + " installed");
            }
            catch (Exception e) { Log.W("add-on " + id + ": " + e.Message); lock (L) errors[id] = e.Message; }
            finally
            {
                try { File.Delete(zip); } catch { }
                lock (L) working = null;
            }
        }

        /// <summary>Checks the zip and puts its files in place in one move; on any fault the installed copy stays as it was.</summary>
        public static void Unpack(string id, string zip, string sha256)
        {
            if (!Known.Contains(id)) throw new InvalidOperationException("Unknown add-on.");
            if (ReachShared.Release.FileSha256(zip) != sha256.ToLowerInvariant()) throw new IOException("The add-on's checksum didn't match.");
            var dir = Folder(id);
            string next = dir + ".new", old = dir + ".old";
            if (Directory.Exists(next)) Directory.Delete(next, true);
            Directory.CreateDirectory(next);
            using (var z = ZipFile.OpenRead(zip))
            {
                if (z.Entries.Count > 200 || z.Entries.Sum(e => e.Length) > 50L * 1024 * 1024) throw new IOException("The add-on is larger than expected.");
                foreach (var e in z.Entries)
                {
                    // plain file names only, no folders: nothing can land outside the add-on's own folder
                    if (!Regex.IsMatch(e.FullName, @"\A[A-Za-z0-9_-]+(\.[A-Za-z0-9]+)+\z")) throw new IOException("The add-on holds an unexpected file name.");
                    e.ExtractToFile(Path.Combine(next, e.FullName));
                }
            }
            var info = Json.Obj(File.ReadAllText(Path.Combine(next, "addon.json")));
            if (Json.Str(info, "id") != id) throw new IOException("The file is a different add-on.");
            if (id == CodeNav.Id) CodeNav.Sweep(true);              // its program can't be replaced while it runs
            Fetch(Json.Sub(info, "program"), dir, next);
            File.WriteAllText(Path.Combine(next, "package.sha256"), sha256.ToLowerInvariant());
            if (Directory.Exists(old)) Directory.Delete(old, true);
            if (Directory.Exists(dir)) Directory.Move(dir, old);
            try { Directory.Move(next, dir); }
            catch { if (Directory.Exists(old)) Directory.Move(old, dir); throw; }
            try { if (Directory.Exists(old)) Directory.Delete(old, true); } catch { }
        }

        /// <summary>The program an add-on runs, when its addon.json names one: fetched from its maker's own release on GitHub and
        /// checked against the size and SHA-256 fixed in this add-on. An add-on update with the same program keeps the copy that is there.</summary>
        static void Fetch(Dictionary<string, object> program, string have, string next)
        {
            if (program == null) return;
            string file = Json.Str(program, "file", ""), sha = Json.Str(program, "sha256", "").ToLowerInvariant();
            if (!Regex.IsMatch(file, @"\A[A-Za-z0-9_-]+\.exe\z") || sha.Length != 64) throw new IOException("The add-on names its program wrongly.");
            string mark = Path.Combine(have, "program.sha256"), dest = Path.Combine(next, file), zip = Path.Combine(next, "program.zip");
            if (File.Exists(mark) && File.ReadAllText(mark).Trim() == sha && File.Exists(Path.Combine(have, file))) File.Copy(Path.Combine(have, file), dest);
            else
            {
                ReachShared.Release.Download(Json.Str(program, "url"), zip, Convert.ToInt64(program["size"]), sha, ReachShared.Release.GitHub, null, CancellationToken.None);
                using (var z = ZipFile.OpenRead(zip))
                {
                    var e = z.Entries.FirstOrDefault(x => x.Name == file);
                    if (e == null || e.Length > 200L * 1024 * 1024) throw new IOException("The program isn't in its download.");
                    e.ExtractToFile(dest);
                }
                File.Delete(zip);
            }
            File.WriteAllText(Path.Combine(next, "program.sha256"), sha);
        }

        /// <summary>Removing one also counts as "no" for this version, so it isn't offered again straight away.</summary>
        public static void Remove(string id, string version)
        {
            if (!Known.Contains(id)) return;
            Decline(id, version);
            if (id == CodeNav.Id) CodeNav.Sweep(true);
            try { if (Directory.Exists(Folder(id))) Directory.Delete(Folder(id), true); }
            catch (Exception e) { lock (L) errors[id] = "Couldn't remove it: " + e.Message; }
        }
    }
}
