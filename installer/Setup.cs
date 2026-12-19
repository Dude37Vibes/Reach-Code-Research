// Reach Server Setup: installs, repairs, updates and uninstalls Reach Server on one Windows PC.
//   Reach-Server-Setup-x.y.z.exe              the install window (also Repair when Reach Server is already installed)
//   ... /update                               used by Reach's updater: installs this version quietly, restarts Reach,
//                                             and goes back to the previous version if the new one doesn't start
//   ... /uninstall                            the Windows "Apps" entry runs this
// The program files of this version are inside this exe (program.zip). Everything else is downloaded from the pinned
// sources in externals.json, each checked by SHA-256. Built with the C# compiler in .NET Framework 4.8 (build.ps1).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;
using ReachShared;

[assembly: AssemblyTitle("Reach Server Setup")]
[assembly: AssemblyProduct("Reach")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace ReachSetup
{
    public class Ext
    {
        public string Id, Name, Url, Sha256, Licence, UnpackTo, SaveAs, When, Signer;
        public long Size;
        public string LocalSource;   // a file found in "Use files from a folder"
        public string FileName { get { return Uri.UnescapeDataString(new Uri(Url).Segments.Last()); } }
    }

    /// <summary>What Reach puts in its program folder. Uninstalling removes only this, never other files in a folder the user chose.</summary>
    static class ProgramFiles
    {
        static readonly string[] Folders = { "versions", "llama", "python" };
        // the last two are removed only when everything else is gone, so a failed uninstall can be tried again
        static readonly string[] Files = { "reach.ps1", "current.txt", Engine.JournalName, "reach-server.json", "Reach Server Setup.exe" };

        static string Full(string p) { return Path.GetFullPath(p).TrimEnd('\\') + "\\"; }

        static string Plain(string path)
        {
            var n = Path.GetFileName(path);
            return n.EndsWith(".new", StringComparison.OrdinalIgnoreCase) || n.EndsWith(".old", StringComparison.OrdinalIgnoreCase) || n.EndsWith(".tmp", StringComparison.OrdinalIgnoreCase) ? n.Substring(0, n.Length - 4) : n;
        }

        /// <summary>Did Reach make this? A folder named "python" or "llama" is Reach's only with the mark the installer leaves in it.</summary>
        static bool Ours(string path)
        {
            var n = Plain(path);
            if (!Directory.Exists(path)) return Files.Contains(n, StringComparer.OrdinalIgnoreCase);
            if (!Folders.Contains(n, StringComparer.OrdinalIgnoreCase)) return false;
            if (n.Equals("versions", StringComparison.OrdinalIgnoreCase)) { Version v; return Directory.GetFileSystemEntries(path).All(e => Directory.Exists(e) && Version.TryParse(Plain(e), out v)); }
            return Directory.GetFiles(path, ".reach-*").Length > 0 || !Directory.EnumerateFileSystemEntries(path).Any();
        }

        /// <summary>The folder holds something that isn't Reach's.</summary>
        public static bool Foreign(string home)
        {
            return Directory.Exists(home) && !File.Exists(Path.Combine(home, "reach-server.json")) && Directory.GetFileSystemEntries(home).Any(e => !Ours(e));
        }

        public static string Overlap(string home, string data)
        {
            string h = Full(home), d = Full(data);
            return h.StartsWith(d, StringComparison.OrdinalIgnoreCase) || d.StartsWith(h, StringComparison.OrdinalIgnoreCase)
                ? "The program folder and the data folder must be separate: neither may be inside the other." : null;
        }

        /// <summary>Why these two folders can't be used for a new install, or null.</summary>
        public static string Problem(string home, string data)
        {
            return Overlap(home, data) ?? (Foreign(home) ? "The program folder " + home + " already holds other files. Please choose an empty or new folder." : null);
        }

        /// <summary>Returns what went wrong, or null.</summary>
        public static string Remove(string home)
        {
            string error = null;
            if (!Directory.Exists(home)) return null;
            foreach (var d in Directory.GetDirectories(home).Where(Ours)) try { Directory.Delete(d, true); } catch (Exception e) { error = e.Message; }
            if (error != null) return error;
            foreach (var f in Directory.GetFiles(home).Where(Ours).OrderBy(f => Array.FindIndex(Files, n => n.Equals(Plain(f), StringComparison.OrdinalIgnoreCase))))
                try { File.Delete(f); } catch (Exception e) { return e.Message; }
            try { if (Directory.Exists(home) && !Directory.EnumerateFileSystemEntries(home).Any()) Directory.Delete(home); } catch (Exception) { }   // an empty folder that is open somewhere may stay
            return null;
        }
    }

    public class Options
    {
        public string Home, Data, User, Password;
        public bool Firewall = true, Docker = true, Shortcuts = true, StartAfter = true, VerifyLoad = true, Register = true;
        public bool LinkLocal;   // test installs: hard-link files from "Use files from a folder" instead of copying
        public bool DockerChosen;   // the user set the Docker box themselves, so server.ini follows it; otherwise its docker line stays as it is
        public bool Repair;      // unpack llama.cpp and Python again, also when their marks say they are in place
        public int GatewayPort = 8080;
    }

    public static class Prog
    {
        public const string Product = "Reach Server";
        public const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReachServer";
        public static readonly JavaScriptSerializer Js = new JavaScriptSerializer { MaxJsonLength = 64 * 1024 * 1024 };
        public static string Version;
        public static Dictionary<string, object> Externals;

        /// <summary>The files with this name in a folder and everything below it. Folders that can't be read (a drive's own
        /// System Volume Information) and links are skipped.</summary>
        public static IEnumerable<string> FilesNamed(string folder, string name)
        {
            var todo = new Stack<string>();
            todo.Push(folder);
            while (todo.Count > 0)
            {
                var d = todo.Pop();
                string[] files, folders;
                try { files = Directory.GetFiles(d, name); folders = Directory.GetDirectories(d); }
                catch (UnauthorizedAccessException) { continue; }
                catch (IOException) { continue; }
                foreach (var f in files) yield return f;
                foreach (var f in folders)
                {
                    bool link;
                    try { link = (File.GetAttributes(f) & FileAttributes.ReparsePoint) != 0; } catch (IOException) { continue; } catch (UnauthorizedAccessException) { continue; }
                    if (!link) todo.Push(f);
                }
            }
        }

        [STAThread]
        static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try
            {
                Externals = Js.Deserialize<Dictionary<string, object>>(ReadResource("externals.json"));
                Version = ReadResource("VERSION").Trim();
            }
            catch (Exception e) { MessageBox.Show("This installer is damaged: " + e.Message, Product); return 1; }
            var a = args.Select(x => x.ToLowerInvariant()).ToArray();
            if (a.Contains("/uninstall")) return Uninstaller.Run(a.Contains("/from-temp"));
            if (a.Contains("/update")) return Updater.Run(args);
            if (a.Contains("/test")) return TestInstall.Run(args);
            Application.Run(new SetupForm());
            return 0;
        }

        public static string ReadResource(string name)
        {
            using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            using (var r = new StreamReader(s)) return r.ReadToEnd();
        }

        public static List<Ext> ExternalList()
        {
            var list = new List<Ext>();
            foreach (Dictionary<string, object> f in (System.Collections.ArrayList)Externals["files"])
                list.Add(new Ext
                {
                    Id = S(f, "id"), Name = S(f, "name"), Url = S(f, "url"), Sha256 = S(f, "sha256"), Licence = S(f, "licence"),
                    UnpackTo = S(f, "unpack_to"), SaveAs = S(f, "save_as"), When = S(f, "when"), Signer = S(f, "signer"),
                    Size = f.ContainsKey("size") ? Convert.ToInt64(f["size"]) : 0
                });
            return list;
        }

        public static string[] AllowedHosts()
        {
            return ((System.Collections.ArrayList)Externals["allowed_hosts"]).Cast<object>().Select(x => x.ToString()).ToArray();
        }

        public static string S(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v != null ? v.ToString() : null; }

        // ---------------- what is installed ----------------
        public static string InstalledHome()
        {
            using (var k = Registry.CurrentUser.OpenSubKey(UninstallKey)) return k == null ? null : k.GetValue("InstallLocation") as string;
        }

        /// <summary>What reach-server.json says: data, version, gateway_port. If that file is missing or damaged, what the Apps
        /// entry of this install says. Null when neither can be used.</summary>
        public static Dictionary<string, object> InstallInfo(string home)
        {
            using (var k = Registry.CurrentUser.OpenSubKey(UninstallKey)) return InstallInfo(home, k);
        }

        static Dictionary<string, object> InstallInfo(string home, RegistryKey entry)
        {
            try
            {
                var f = Path.Combine(home, "reach-server.json");
                var d = File.Exists(f) ? Js.Deserialize<Dictionary<string, object>>(File.ReadAllText(f)) : null;
                if (d != null && Filled(d, "data") && Filled(d, "version")) return d;
            }
            catch (ArgumentException) { }            // not JSON: after a power failure a file can be full of zeros
            catch (InvalidOperationException) { }
            if (entry == null) return null;
            var of = entry.GetValue("InstallLocation") as string;
            var r = new Dictionary<string, object> { { "data", entry.GetValue("DataLocation") as string }, { "version", entry.GetValue("DisplayVersion") as string } };
            if (of == null || !string.Equals(of.TrimEnd('\\'), home.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase) || !Filled(r, "data") || !Filled(r, "version")) return null;
            return r;
        }

        static bool Filled(Dictionary<string, object> d, string key)
        {
            object v; var s = d.TryGetValue(key, out v) ? v as string : null;
            return !string.IsNullOrWhiteSpace(s) && s.IndexOf('\0') < 0;
        }

        /// <summary>Writes a small file so that it is on the disk whole, also if the power fails now: either the old content or the new.</summary>
        public static void WriteSafely(string path, string text)
        {
            WriteSafely(path, new System.Text.UTF8Encoding(false).GetBytes(text));
        }
        public static void WriteSafely(string path, byte[] bytes)
        {
            using (var f = new FileStream(path + ".tmp", FileMode.Create, FileAccess.Write)) { f.Write(bytes, 0, bytes.Length); f.Flush(true); }
            if (File.Exists(path)) File.Replace(path + ".tmp", path, null); else File.Move(path + ".tmp", path);
        }

        /// <summary>The port Reach answers on: server.ini first (the user may have changed it there), then what the installer wrote, then 8080.</summary>
        public static int Port(string data, Dictionary<string, object> info)
        {
            int port;
            try
            {
                var section = "";
                foreach (var line in File.ReadAllLines(Path.Combine(data, @"settings\server.ini")))
                {
                    var l = line.Trim(); var i = l.IndexOf('=');
                    if (l.StartsWith(";") || l.StartsWith("#")) continue;
                    if (l.StartsWith("[") && l.EndsWith("]")) section = l.Trim('[', ']').Trim().ToLowerInvariant();
                    else if (section == "server" && i > 0 && l.Substring(0, i).Trim().ToLowerInvariant() == "gateway_port" && int.TryParse(l.Substring(i + 1).Trim(), out port) && port > 0 && port < 65536) return port;
                }
            }
            catch (Exception) { }   // no settings yet, or not readable now
            return info != null && info.ContainsKey("gateway_port") && int.TryParse(info["gateway_port"].ToString(), out port) ? port : 8080;
        }

        // ---------------- hardware ----------------
        public class Hardware { public string Gpu = "", Driver = ""; public int VramMiB; public long RamMiB; public bool Nvidia { get { return VramMiB > 0; } } }

        public static Hardware Detect()
        {
            var h = new Hardware();
            try { h.RamMiB = (long)(new Microsoft.VisualBasic.Devices.ComputerInfo().TotalPhysicalMemory / (1024 * 1024)); } catch { }
            foreach (var smi in new[] { Path.Combine(Environment.SystemDirectory, "nvidia-smi.exe"),
                                        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"NVIDIA Corporation\NVSMI\nvidia-smi.exe") })
            {
                if (!File.Exists(smi)) continue;
                try
                {
                    var o = RunCapture(smi, "--query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits", 20000);
                    var best = o.Split('\n').Select(l => l.Split(',')).Where(p => p.Length >= 3)
                                .OrderByDescending(p => { int m; int.TryParse(p[1].Trim(), out m); return m; }).FirstOrDefault();
                    if (best != null) { h.Gpu = best[0].Trim(); int.TryParse(best[1].Trim(), out h.VramMiB); h.Driver = best[2].Trim(); }
                }
                catch { }
                break;
            }
            return h;
        }

        /// <summary>Runs a program without a window and returns what it printed. When the time is up, or on Cancel, it is ended with everything it started.</summary>
        public static string RunCapture(string exe, string args, int timeoutMs, Dictionary<string, string> env = null, string stdin = null, CancellationToken cancel = default(CancellationToken))
        {
            var psi = new ProcessStartInfo(exe, args) { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true, RedirectStandardInput = stdin != null };
            if (env != null) foreach (var kv in env) psi.EnvironmentVariables[kv.Key] = kv.Value;
            using (var p = Process.Start(psi))
            {
                if (stdin != null) { p.StandardInput.WriteLine(stdin); p.StandardInput.Close(); }
                var o = p.StandardOutput.ReadToEndAsync(); var e = p.StandardError.ReadToEndAsync();
                var until = DateTime.UtcNow.AddMilliseconds(timeoutMs);
                while (!p.WaitForExit(300))
                {
                    if (DateTime.UtcNow < until && !cancel.IsCancellationRequested) continue;
                    try { Process.Start(new ProcessStartInfo("taskkill", "/T /F /PID " + p.Id) { UseShellExecute = false, CreateNoWindow = true }).WaitForExit(20000); } catch { }
                    try { if (!p.HasExited) p.Kill(); } catch { }
                    cancel.ThrowIfCancellationRequested();
                    throw new TimeoutException(Path.GetFileName(exe) + " didn't finish in time");
                }
                return o.Result + e.Result;
            }
        }

        public static string DockerExe()
        {
            var d = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"Docker\Docker\resources\bin\docker.exe");
            return File.Exists(d) ? d : null;
        }

        public static string Human(long bytes)
        {
            if (bytes >= 1L << 30) return (bytes / (double)(1L << 30)).ToString("0.0") + " GB";
            if (bytes >= 1L << 20) return (bytes / (double)(1L << 20)).ToString("0") + " MB";
            return (bytes / 1024.0).ToString("0") + " KB";
        }
    }

    // ======================================================================================== the install itself
    public class Engine
    {
        public Options O;
        public Action<string> Log = s => { };
        public Action<string, long, long> Progress = (what, done, total) => { };
        public CancellationToken Cancel;
        public Prog.Hardware Hw;
        public List<Ext> Needed;
        public bool DockerReady;
        public bool Installed;          // the new files are in place; what follows can be skipped or done later
        public bool KeepOld;            // the updater keeps the replaced files until the new version answers

        [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true)]
        static extern bool CreateHardLink(string newFile, string existingFile, IntPtr security);

        string Expand(string p) { return p.Replace("%HOME%", O.Home).Replace("%DATA%", O.Data); }
        string VersionDir(string v) { return Path.Combine(O.Home, "versions", v); }

        public static List<Ext> Choose(List<Ext> all, Prog.Hardware hw, bool docker)
        {
            return all.Where(e => e.When == "always" || (e.When == "nvidia" && hw.Nvidia) || (e.When == "no-nvidia" && !hw.Nvidia) ||
                                  (e.When == "docker" && docker && Prog.DockerExe() == null)).ToList();
        }

        /// <summary>For updates: the llama.cpp build that is installed (for NVIDIA cards or for the processor) stays, also when
        /// the card can't be read right now. Only a run of the installer by hand changes it.</summary>
        public static Prog.Hardware KeepKind(string home, Prog.Hardware found)
        {
            bool cuda = File.Exists(Path.Combine(home, @"llama\.reach-llama-cuda")), cpu = File.Exists(Path.Combine(home, @"llama\.reach-llama-cpu"));
            if (cuda) found.VramMiB = Math.Max(1, found.VramMiB); else if (cpu) found.VramMiB = 0;
            return found;
        }

        static readonly Dictionary<string, string> MainFile = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) { { "llama", "llama-server.exe" }, { "python", "python.exe" } };

        /// <summary>An archive from an earlier install that can be unpacked again. Its SHA-256 is checked before it's used.</summary>
        public bool Kept(Ext e)
        {
            var f = e.UnpackTo == null ? null : Path.Combine(O.Data, "downloads", e.FileName);
            return f != null && File.Exists(f) && new FileInfo(f).Length == e.Size;
        }

        /// <summary>The folder holds its main program. Without it (an antivirus program may remove it) the folder has to be put back.</summary>
        static bool Works(string dir) { string main; return Directory.Exists(dir) && (!MainFile.TryGetValue(Path.GetFileName(dir), out main) || File.Exists(Path.Combine(dir, main))); }

        /// <summary>This piece of a folder was unpacked there (by its mark), and the folder holds its main program.</summary>
        bool Unpacked(Ext e)
        {
            var dir = Expand(e.UnpackTo); var mark = Path.Combine(dir, ".reach-" + e.Id);
            return Works(dir) && File.Exists(mark) && File.ReadAllText(mark).Trim() == e.Sha256;
        }

        /// <summary>What is in use works, but came from another file than this install brings.</summary>
        bool Changes(Ext e, string target)
        {
            if (e.UnpackTo == null) return File.Exists(target) && File.Exists(target + ".sha256") && File.ReadAllText(target + ".sha256").Trim() != e.Sha256;
            return Works(target) && Directory.GetFiles(target, ".reach-*").Any(m => !Needed.Any(x => x.UnpackTo == e.UnpackTo && Path.GetFileName(m) == ".reach-" + x.Id && File.ReadAllText(m).Trim() == x.Sha256));
        }

        /// <summary>True when the piece is already in place (same SHA-256 as pinned), so nothing is fetched.</summary>
        public bool AlreadyThere(Ext e)
        {
            if (e.SaveAs != null)
            {
                var dest = Expand(e.SaveAs);
                if (!File.Exists(dest) || new FileInfo(dest).Length != e.Size) return false;
                var mark = dest + ".sha256";   // written after a verified install, so a reinstall doesn't re-hash 19 GB
                return File.Exists(mark) && File.ReadAllText(mark).Trim() == e.Sha256;
            }
            return e.UnpackTo != null && !O.Repair && Unpacked(e);
        }

        /// <summary>Prepares everything beside what is in use, then stops Reach, exchanges the two and, if anything goes wrong, puts the old parts back.</summary>
        public void Install()
        {
            Directory.CreateDirectory(O.Home); Directory.CreateDirectory(O.Data);
            Log("Reach Server " + Prog.Version + ": program folder " + O.Home + ", data folder " + O.Data);
            Recover();
            var before = Prog.InstallInfo(O.Home);
            bool there = before != null || File.Exists(Path.Combine(O.Home, "current.txt"));
            ready.Clear(); changed = false;
            ExtractProgram();
            var dl = Path.Combine(O.Data, "downloads");
            var started = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var left = new HashSet<string>(StringComparer.OrdinalIgnoreCase);       // folders that stay as they are
            var have = new HashSet<string>(StringComparer.OrdinalIgnoreCase);       // files checked in this run
            for (int i = 0; i < Needed.Count; i++)
            {
                var e = Needed[i];
                Cancel.ThrowIfCancellationRequested();
                if (e.Id == "docker") { InstallDocker(e, dl); continue; }
                var target = Expand(e.SaveAs ?? e.UnpackTo);
                if (left.Contains(target)) continue;
                // the first piece of a folder replaces the whole folder, so the pieces after it are unpacked again too
                if (AlreadyThere(e) && !started.Contains(target)) { Log("Already in place: " + e.Name); continue; }
                if (e.SaveAs != null && Same(target, e)) { File.WriteAllText(target + ".sha256", e.Sha256); Log("Already in place: " + e.Name); continue; }
                string file = e.SaveAs == null ? Path.Combine(dl, e.FileName) : File.Exists(target) ? target + ".new" : target;
                if (e.UnpackTo != null && !started.Contains(target))
                {
                    // all files of the folder first: a repair that can't get one leaves a folder that works as it is
                    var parts = Needed.Skip(i).Where(x => x.UnpackTo == e.UnpackTo).ToList();
                    try { foreach (var p in parts) { Fetch(p, Path.Combine(dl, p.FileName)); have.Add(p.Id); } }
                    catch (Exception x)
                    {
                        if (x is OperationCanceledException || Cancel.IsCancellationRequested || !parts.All(Unpacked)) throw;
                        Log("Kept as it is, not repaired: " + target + " (" + x.Message + ")");
                        left.Add(target);
                        continue;
                    }
                }
                if (!have.Contains(e.Id)) Fetch(e, file);
                changed |= Changes(e, target);
                if (e.UnpackTo != null)
                {
                    bool whole = !Needed.Take(i).Any(x => x.UnpackTo == e.UnpackTo);
                    if (started.Add(target)) { Begin(target, whole); ready.Add(target); }
                    Unpack(file, target + ".new", e);
                }
                else if (file == target) File.WriteAllText(target + ".sha256", e.Sha256);
                else { File.WriteAllText(target + ".sha256.new", e.Sha256); ready.Add(target); ready.Add(target + ".sha256"); }
                Log("Done: " + e.Name);
            }
            foreach (var t in started) File.Delete(Path.Combine(t + ".new", ".reach-new"));
            Cancel.ThrowIfCancellationRequested();
            if (there) Stop(Path.Combine(VersionDir(Prog.Version) + ".new", "reach-server.ps1"));
            SwapIn(before != null ? before["version"] as string : null);
            Installed = true;
            try { Finish(before); }
            catch (OperationCanceledException) { if (!KeepOld) Commit(); throw; }
            if (!KeepOld) Commit();
        }

        /// <summary>Gets the file of one piece, checked by its SHA-256: from an earlier download, from the user's own folder, or from the internet.</summary>
        void Fetch(Ext e, string file)
        {
            if (Same(file, e)) Log("Already downloaded: " + e.Name);
            else if (e.LocalSource != null)
            {
                Log("Checking " + Path.GetFileName(e.LocalSource) + " from your folder...");
                var got = Hash(e.LocalSource, e);
                if (got != e.Sha256) throw new IOException(e.LocalSource + " isn't the expected file (its SHA-256 differs). Remove it from that folder, or let the installer download it.");
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                if (O.LinkLocal && e.SaveAs != null && !File.Exists(file) && CreateHardLink(file, e.LocalSource, IntPtr.Zero)) Log("Linked it into place.");
                else
                {
                    Log("Copying it into place...");
                    CopyWithProgress(e.LocalSource, file, e.Name);
                }
            }
            else
            {
                Log("Downloading " + e.Name + " (" + Prog.Human(e.Size) + ") from " + new Uri(e.Url).Host + "...");
                Release.Download(e.Url, file, e.Size, e.Sha256, Prog.AllowedHosts(), (d, t) => Progress("Downloading " + e.Name, d, t), Cancel);
            }
        }

        /// <summary>Reach ran and this install stopped it.</summary>
        public bool Stopped;

        void Stop(string script)
        {
            Log("Stopping Reach...");
            Stopped |= Running();
            Prog.RunCapture("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + script + "\" stop", 300000, new Dictionary<string, string> { { "REACH_DATA", O.Data } });
        }

        /// <summary>A program from Reach's folder is running.</summary>
        bool Running()
        {
            var home = Path.GetFullPath(O.Home).TrimEnd('\\') + "\\";
            foreach (var p in Process.GetProcessesByName("llama-server").Concat(Process.GetProcessesByName("python")))
                using (p) try { if (p.MainModule.FileName.StartsWith(home, StringComparison.OrdinalIgnoreCase)) return true; } catch (Exception) { }   // ended just now, or another user's
            return false;
        }

        static string Ini(string data) { return Path.Combine(data, @"settings\server.ini"); }
        static readonly System.Text.Encoding Bytes = System.Text.Encoding.GetEncoding(28591);      // one letter for each byte: whatever else is in the file stays as it is

        /// <summary>Where the docker line of [research] is (-1 when there is none), and where that section's heading is.</summary>
        static int DockerLine(string[] lines, out int heading)
        {
            int at = -1; heading = -1; bool inside = false;
            for (int i = 0; i < lines.Length; i++)
            {
                var l = lines[i].Trim();
                if (l.StartsWith("[") && l.EndsWith("]")) { inside = l.Trim('[', ']').Trim().ToLowerInvariant() == "research"; if (inside) heading = i; }
                else if (inside && !l.StartsWith(";") && !l.StartsWith("#") && l.IndexOf('=') > 0 && l.Substring(0, l.IndexOf('=')).Trim().ToLowerInvariant() == "docker") at = i;
            }
            return at;
        }
        static string Value(string line) { return line.Substring(line.IndexOf('=') + 1).Trim().ToLowerInvariant(); }

        /// <summary>The settings in this data folder say that Reach leaves Docker alone.</summary>
        public static bool DockerIsOff(string data)
        {
            try { int h; var lines = Bytes.GetString(File.ReadAllBytes(Ini(data))).Split('\n'); int i = DockerLine(lines, out h); return i >= 0 && Value(lines[i]) == "off"; }
            catch (Exception) { return false; }      // no settings yet, or not readable now
        }

        /// <summary>Writes the choice about Docker into the settings: without "off" a start would find Docker and use it, with it Docker is never used.</summary>
        void SetDocker(bool on)
        {
            var ini = Ini(O.Data);
            bool there = File.Exists(ini);
            Directory.CreateDirectory(Path.GetDirectoryName(ini));
            var lines = Bytes.GetString(File.ReadAllBytes(there ? ini : Path.Combine(VersionDir(Prog.Version), @"templates\server.ini"))).Split('\n').ToList();
            int heading, at = DockerLine(lines.ToArray(), out heading);
            var end = lines[0].EndsWith("\r") ? "\r" : "";
            if (at >= 0 ? (Value(lines[at]) == "off") == !on : on) { if (there) return; }
            else if (at >= 0) lines[at] = lines[at].Substring(0, lines[at].IndexOf('=') + 1) + (on ? " auto" : " off") + end;
            else if (heading >= 0) lines.Insert(heading + 1, "docker = off" + end);
            else { if (lines.Last() != "") { lines[lines.Count - 1] += end; lines.Add(""); } lines.InsertRange(lines.Count - 1, new[] { "[research]" + end, "docker = off" + end }); }
            Prog.WriteSafely(ini, Bytes.GetBytes(string.Join("\n", lines)));
        }

        void Finish(Dictionary<string, object> before)
        {
            if (O.DockerChosen || before == null && !File.Exists(Ini(O.Data))) SetDocker(O.Docker);
            if (!string.IsNullOrEmpty(O.User)) CreateAccount();
            if (O.Shortcuts) Shortcuts();
            if (O.Firewall)
            {
                object was;
                if (before != null && before.TryGetValue("gateway_port", out was) && was.ToString() != O.GatewayPort.ToString()) Firewall(false, Convert.ToInt32(was));
                Firewall(true, O.GatewayPort);
            }
            DockerReady = O.Docker && Prog.DockerExe() != null && DockerAnswers();
            if (DockerReady) SetupDockerParts();
            else if (O.Docker) Log("Docker isn't running yet. After it has started (a restart may be needed), use \"Finish research tools setup\" in the Start menu, or start Reach: it finishes then.");
            if (!O.VerifyLoad || VerifyLoad()) return;
            // a changed llama.cpp, Python or model that doesn't work here: the parts that did are still there. The same parts, only repaired, are never undone
            if (before != null && changed)
            {
                RollBack();
                throw new InvalidOperationException("the model didn't load with the new parts, so Reach went back to " + before["version"] + ". Close other programs and run this installer again, or start Reach as it was.");
            }
            Log("The model didn't load with these settings. Reach is installed; see the lines above. Reach works out the fit again at every start, so closing other programs and starting it may be enough.");
        }

        // ---------------- exchanging the prepared parts with the ones in use
        public const string JournalName = "install-in-progress.txt";
        bool changed;             // another build of llama.cpp or Python, or another model file, than the working one in use
        readonly List<string> ready = new List<string>();     // each has its new content beside it, as <path>.new
        string Journal { get { return Path.Combine(O.Home, JournalName); } }

        string Hash(string file, Ext e) { return Release.FileSha256(file, d => { Cancel.ThrowIfCancellationRequested(); Progress("Checking " + e.Name, d, e.Size); }); }
        bool Same(string file, Ext e) { return File.Exists(file) && new FileInfo(file).Length == e.Size && Hash(file, e) == e.Sha256; }
        static bool Exists(string path) { return Directory.Exists(path) || File.Exists(path); }
        static void Delete(string path) { if (Directory.Exists(path)) Directory.Delete(path, true); else if (File.Exists(path)) File.Delete(path); }

        void Move(string from, string to)
        {
            // a program of Reach that was just stopped can hold its files a moment longer; another program that holds them
            // won't let go by itself, so the exchange stops at once and names it
            var target = from.EndsWith(".new") ? to : from;
            for (int i = 0; ; i++)
                try { if (Directory.Exists(from)) Directory.Move(from, to); else File.Move(from, to); return; }
                catch (Exception e)
                {
                    if (!(e is IOException || e is UnauthorizedAccessException)) throw;
                    if (i % 10 == 0)
                    {
                        var others = Holders.Others(from, O.Home);
                        if (others.Count > 0)
                            throw new IOException("Couldn't replace " + target + " (" + string.Join(", ", others) + (others.Count == 1 ? " has" : " have") +
                                                  " a file of it open). Close " + (others.Count == 1 ? "that program" : "those programs") + " and try again.", e);
                    }
                    if (i >= 60) throw new IOException("Couldn't replace " + target + " (" + e.Message.TrimEnd('.') + "). Is another program using it?", e);
                    Thread.Sleep(500);
                }
        }

        /// <summary>The journal is on the disk, whole, before anything is exchanged, also if the power fails now.</summary>
        void WriteJournal(IEnumerable<string> lines)
        {
            Prog.WriteSafely(Journal, string.Join("\r\n", lines) + "\r\n");
        }

        /// <summary>The journal's lines, or null when there are none to go by.</summary>
        string[] ReadJournal()
        {
            var lines = File.ReadAllLines(Journal).Where(l => l.Trim('\0', ' ') != "").ToArray();
            return lines.Length > 0 && lines[0].StartsWith("from ", StringComparison.Ordinal) && !lines.Any(l => l.IndexOf('\0') >= 0) ? lines : null;
        }

        /// <summary>No part was exchanged under a journal that isn't whole. Should a part still lie aside with nothing in its place, it goes back.</summary>
        void NoJournal()
        {
            Log("Its record can't be read, so no part had been exchanged yet.");
            foreach (var dir in new[] { O.Home, Path.Combine(O.Home, "versions"), Path.Combine(O.Data, "models") }.Where(Directory.Exists))
                foreach (var old in Directory.GetFileSystemEntries(dir, "*.old"))
                {
                    var t = old.Substring(0, old.Length - 4);
                    if (!Exists(t)) { Move(old, t); Log("Put back: " + t); }
                }
            File.Delete(Journal);
        }

        void SwapIn(string previous)
        {
            foreach (var t in ready) Delete(t + ".old");
            WriteJournal(new[] { "from " + previous }.Concat(ready));
            try
            {
                foreach (var t in ready)
                {
                    if (Exists(t)) Move(t, t + ".old");
                    Move(t + ".new", t);
                }
                WriteInstallInfo(Prog.Version);
                WriteJournal(new[] { "from " + previous }.Concat(ready).Concat(new[] { "done" }));
            }
            catch { RollBack(); throw; }
        }

        /// <summary>Puts the parts in use before this install back, and the version they belong to.</summary>
        public void RollBack()
        {
            if (!File.Exists(Journal)) return;
            var lines = ReadJournal();
            if (lines == null) { NoJournal(); return; }
            foreach (var t in lines.Skip(1).Where(l => l != "done"))
            {
                if (!Exists(t + ".old"))
                {
                    // the mark of a new model file, where the old one had none: it must not stay beside the old file
                    if (t.EndsWith(".sha256", StringComparison.Ordinal) && !Exists(t + ".new")) Delete(t);
                    continue;
                }
                if (Exists(t)) { Delete(t + ".new"); Move(t, t + ".new"); }
                Move(t + ".old", t);
                try { Delete(t + ".new"); } catch { }
            }
            var previous = lines[0].Substring(5).Trim();
            if (previous != "") WriteInstallInfo(previous);
            File.Delete(Journal);
            Log("Everything is back as it was before.");
        }

        /// <summary>The new parts are kept: the old ones go.</summary>
        public void Commit()
        {
            if (!File.Exists(Journal)) return;
            var lines = ReadJournal();
            if (lines == null) { NoJournal(); return; }
            var parts = lines.Skip(1).Where(l => l != "done").ToList();
            File.Delete(Journal);
            foreach (var t in parts) try { Delete(t + ".old"); } catch (Exception e) { Log("Left behind: " + t + ".old (" + e.Message + ")"); }
        }

        /// <summary>An earlier install that was cut off, by a power failure for example, is finished or undone first.</summary>
        void Recover()
        {
            if (!File.Exists(Journal)) return;
            Log("An earlier install was cut off.");
            var lines = ReadJournal();
            if (lines != null && lines.Last() == "done") { Commit(); return; }
            if (lines != null)       // Reach may have been started since, with parts that have to be moved now
                try { Stop(Path.Combine(O.Home, "reach.ps1")); } catch (Exception e) { Log("Reach could not be stopped first: " + e.Message); }
            RollBack();
        }

        void ExtractProgram()
        {
            var dir = VersionDir(Prog.Version);
            Log("Unpacking Reach " + Prog.Version + "...");
            if (Directory.Exists(Path.GetDirectoryName(dir)))
                foreach (var d in Directory.GetDirectories(Path.GetDirectoryName(dir), "*.new")) Delete(d);   // from installs that didn't finish
            using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("program.zip"))
            using (var z = new ZipArchive(s)) z.ExtractToDirectory(dir + ".new");
            ready.Add(dir);
            // a stable entry point for shortcuts: runs whichever version current.txt names
            Prog.WriteSafely(Path.Combine(O.Home, "reach.ps1"),
                "# Runs the current Reach version's launcher (current.txt names it). Arguments: start [-Open], stop, status, setup-docker\r\n" +
                "$v = \"$(Get-Content (Join-Path $PSScriptRoot 'current.txt') -Raw -ErrorAction SilentlyContinue)\".Trim([char]0, ' ', \"`r\", \"`n\")\r\n" +
                "$s = Join-Path $PSScriptRoot \"versions\\$v\\reach-server.ps1\"\r\n" +
                "if ($v -notmatch '^[0-9.]+$' -or -not (Test-Path $s)) {\r\n" +
                "    Write-Host \"Reach's record of its current version is missing or damaged (current.txt). Run the installer again to repair it: $PSScriptRoot\\Reach Server Setup.exe. Your chats and notebooks are not affected.\" -ForegroundColor Red\r\n" +
                "    if ($args[0] -eq 'start') { try { [void](Read-Host 'Press Enter to close') } catch {} }\r\n" +
                "    exit 1\r\n" +
                "}\r\n" +
                "& $s @args\r\n" +
                "exit $LASTEXITCODE\r\n");
            var self = Assembly.GetExecutingAssembly().Location;
            var keep = Path.Combine(O.Home, "Reach Server Setup.exe");
            if (!string.Equals(self, keep, StringComparison.OrdinalIgnoreCase)) { File.Copy(self, keep + ".new", true); ready.Add(keep); }
        }

        /// <summary>Starts the new content of a folder: empty, or a copy of what is there when only a part of it changes.</summary>
        void Begin(string target, bool whole)
        {
            Delete(target + ".new");
            Directory.CreateDirectory(target + ".new");
            File.WriteAllText(Path.Combine(target + ".new", ".reach-new"), "");
            if (whole || !Directory.Exists(target)) return;
            foreach (var f in Directory.GetFiles(target, "*", SearchOption.AllDirectories))
            {
                var to = target + ".new" + f.Substring(target.Length);
                Directory.CreateDirectory(Path.GetDirectoryName(to));
                File.Copy(f, to, true);
            }
        }

        void Unpack(string zip, string target, Ext e)
        {
            Log("Unpacking " + e.Name + "...");
            using (var z = ZipFile.OpenRead(zip))
                foreach (var en in z.Entries)
                {
                    if (string.IsNullOrEmpty(en.Name)) continue;
                    var dest = Path.GetFullPath(Path.Combine(target, en.FullName));
                    if (!dest.StartsWith(Path.GetFullPath(target) + "\\", StringComparison.OrdinalIgnoreCase)) continue;   // no paths outside the target
                    Directory.CreateDirectory(Path.GetDirectoryName(dest));
                    en.ExtractToFile(dest, true);
                }
            File.WriteAllText(Path.Combine(target, ".reach-" + e.Id), e.Sha256);
        }

        void CopyWithProgress(string from, string to, string what)
        {
            var part = to + ".part";
            using (var src = new FileStream(from, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20))
            using (var dst = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20))
            {
                var buf = new byte[1 << 20]; int n; long done = 0, total = src.Length;
                while ((n = src.Read(buf, 0, buf.Length)) > 0) { Cancel.ThrowIfCancellationRequested(); dst.Write(buf, 0, n); done += n; Progress("Copying " + what, done, total); }
            }
            if (File.Exists(to)) File.Delete(to);
            File.Move(part, to);
        }

        public void WriteInstallInfo(string current)
        {
            Prog.WriteSafely(Path.Combine(O.Home, "current.txt"), current);
            Prog.WriteSafely(Path.Combine(O.Home, "reach-server.json"), Prog.Js.Serialize(new Dictionary<string, object> {
                { "data", O.Data }, { "version", current }, { "gateway_port", O.GatewayPort } }));
            if (O.Register) Register(current);
        }

        string Python { get { return Path.Combine(O.Home, @"python\python.exe"); } }

        void CreateAccount()
        {
            Log("Creating your Reach account (" + O.User + ")...");
            var env = new Dictionary<string, string> { { "REACH_DATA", O.Data }, { "REACH_HOME", O.Home } };
            var line = Prog.Js.Serialize(new Dictionary<string, string> { { "name", O.User }, { "pw", O.Password } });
            // plain ASCII: this program writes in the Windows code page, Python reads UTF-8
            line = System.Text.RegularExpressions.Regex.Replace(line, @"[^\x00-\x7E]", m => "\\u" + ((int)m.Value[0]).ToString("x4"));
            var outp = Prog.RunCapture(Python, "-I \"" + Path.Combine(VersionDir(Prog.Version), @"app\gateway.py") + "\" --create-admin", 60000, env, line);
            O.Password = null;
            if (outp.Contains("already exists")) Log("An account already exists in this data folder, so none was added.");
            else if (!outp.Contains("account created")) throw new InvalidOperationException("The account wasn't created: " + outp.Trim());
        }

        public void Shortcuts()
        {
            var menu = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Prog.Product);
            Directory.CreateDirectory(menu);
            var ps = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            var stub = "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(O.Home, "reach.ps1") + "\" ";
            var ico = Path.Combine(VersionDir(Prog.Version), @"app\static\brand\reach.ico");
            var ini = Path.Combine(O.Data, @"settings\server.ini");
            Link(Path.Combine(menu, "Start Reach.lnk"), ps, stub + "start -Open", ico, 7);
            Link(Path.Combine(menu, "Stop Reach.lnk"), ps, stub + "stop", ico, 1);
            Link(Path.Combine(menu, "Open Reach.lnk"), "http://localhost:" + O.GatewayPort + "/", "", ico, 1);
            Link(Path.Combine(menu, "Reach settings (server.ini).lnk"), Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "notepad.exe"), "\"" + ini + "\"", ico, 1);
            Link(Path.Combine(menu, "Finish research tools setup.lnk"), ps, stub + "setup-docker", ico, 1);
            Link(Path.Combine(menu, "Uninstall Reach Server.lnk"), Path.Combine(O.Home, "Reach Server Setup.exe"), "/uninstall", ico, 1);
            Link(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Reach Server.lnk"), ps, stub + "start -Open", ico, 7);
        }

        static void Link(string lnk, string target, string args, string icon, int show)
        {
            var shellType = Type.GetTypeFromProgID("WScript.Shell");
            dynamic shell = Activator.CreateInstance(shellType);
            dynamic sc = shell.CreateShortcut(lnk);
            sc.TargetPath = target; sc.Arguments = args; sc.WindowStyle = show;
            if (File.Exists(icon)) sc.IconLocation = icon;
            sc.Save();
        }

        void Register(string version)
        {
            using (var k = Registry.CurrentUser.CreateSubKey(Prog.UninstallKey))
            {
                k.SetValue("DisplayName", Prog.Product);
                k.SetValue("DisplayVersion", version);
                k.SetValue("Publisher", "Reach (open source)");
                k.SetValue("InstallLocation", O.Home);
                k.SetValue("DataLocation", O.Data);       // a second record, should reach-server.json be damaged
                k.SetValue("DisplayIcon", Path.Combine(VersionDir(version), @"app\static\brand\reach.ico"));
                k.SetValue("UninstallString", "\"" + Path.Combine(O.Home, "Reach Server Setup.exe") + "\" /uninstall");
                k.SetValue("NoModify", 1, RegistryValueKind.DWord); k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                k.SetValue("URLInfoAbout", "https://github.com/" + Release.Repo);
            }
        }

        public static string RuleName(int port) { return "Reach Server (port " + port + ")"; }

        /// <summary>Adds or removes the one inbound rule for the gateway port, Private networks only. Windows asks for
        /// administrator permission (netsh runs elevated); if that is declined, nothing changes.</summary>
        public void Firewall(bool add, int port)
        {
            var args = add ? "advfirewall firewall add rule name=\"" + RuleName(port) + "\" dir=in action=allow protocol=TCP localport=" + port + " profile=private"
                           : "advfirewall firewall delete rule name=\"" + RuleName(port) + "\"";
            try
            {
                if (add) Process.Start(new ProcessStartInfo("netsh", "advfirewall firewall delete rule name=\"" + RuleName(port) + "\"") { Verb = "runas", UseShellExecute = true, WindowStyle = ProcessWindowStyle.Hidden }).WaitForExit();
                var p = Process.Start(new ProcessStartInfo("netsh", args) { Verb = "runas", UseShellExecute = true, WindowStyle = ProcessWindowStyle.Hidden });
                p.WaitForExit();
                Log(add ? "Other devices on your home network can now reach port " + port + " (Windows Firewall, Private networks only)." : "The firewall rule was removed.");
            }
            catch (System.ComponentModel.Win32Exception) { Log("Windows didn't give permission for the firewall rule. " + (add ? "Other devices may not be able to open Reach until it's added." : "The rule is still there.")); }
        }

        void InstallDocker(Ext e, string dl)
        {
            var file = Path.Combine(dl, e.FileName);
            Log("Downloading Docker Desktop's installer from docker.com...");
            Release.Download(e.Url, file, 0, null, Prog.AllowedHosts(), (d, t) => Progress("Downloading Docker Desktop", d, t), Cancel);
            // its file changes with every Docker release, so it is checked by its Windows signature, not a pinned hash
            var sig = Prog.RunCapture("powershell", "-NoProfile -Command \"$s = Get-AuthenticodeSignature -LiteralPath '" + file.Replace("'", "''") + "'; $s.Status.ToString() + '|' + $s.SignerCertificate.Subject\"", 120000).Trim();
            if (!sig.StartsWith("Valid|") || sig.IndexOf(e.Signer, StringComparison.OrdinalIgnoreCase) < 0)
                throw new InvalidOperationException("Docker Desktop's installer isn't validly signed by " + e.Signer + " (" + sig + "), so it wasn't run.");
            Log("Starting Docker Desktop's own installer. Accept its licence there if you agree; this window waits.");
            var p = Process.Start(new ProcessStartInfo(file, "install") { UseShellExecute = true, Verb = "runas" });
            p.WaitForExit();
            Log(p.ExitCode == 0 ? "Docker Desktop is installed. Windows may need a restart before it runs." : "Docker Desktop's installer ended with code " + p.ExitCode + ". Reach works without it (no web search or research tools); you can install Docker later and use \"Finish research tools setup\".");
        }

        bool DockerAnswers()
        {
            try { return Prog.RunCapture(Prog.DockerExe(), "info --format {{.ServerVersion}}", 20000).Trim().Length > 0 && !Prog.RunCapture(Prog.DockerExe(), "info --format {{.ServerVersion}}", 20000).Contains("error"); }
            catch { return false; }
        }

        void SetupDockerParts()
        {
            Log("Setting up the research tools in Docker (downloads about 6.5 GB of container images the first time)...");
            var r = Prog.RunCapture("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(O.Home, "reach.ps1") + "\" setup-docker", 3 * 3600 * 1000,
                                    new Dictionary<string, string> { { "REACH_DATA", O.Data } }, null, Cancel);
            Log(r.Trim().Length > 2000 ? r.Trim().Substring(r.Trim().Length - 2000) : r.Trim());
        }

        /// <summary>A short check that the model loads and answers on this PC with the settings in server.ini (by
        /// default llama.cpp sizes the split between the graphics card and system memory itself).</summary>
        bool VerifyLoad()
        {
            Log("Checking that the model loads on this PC (this takes 1-5 minutes)...");
            string r;
            try
            {
                r = Prog.RunCapture("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(VersionDir(Prog.Version), "reach-server.ps1") + "\" check-model", 20 * 60 * 1000,
                                    new Dictionary<string, string> { { "REACH_DATA", O.Data } }, null, Cancel);
            }
            catch (TimeoutException) { Log("The check took more than 20 minutes, so it was stopped. Reach is installed; the first start shows whether the model loads."); return true; }
            Log(r.Trim());
            return r.Contains("MODEL OK");
        }
    }

    // ======================================================================================== the window
    /// <summary>Which programs have files of a folder (or a file) open, by Windows' Restart Manager.</summary>
    static class Holders
    {
        [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
        struct RmUniqueProcess { public int ProcessId; public System.Runtime.InteropServices.ComTypes.FILETIME StartTime; }

        [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential, CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        struct RmProcessInfo
        {
            public RmUniqueProcess Process;
            [System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.ByValTStr, SizeConst = 256)] public string AppName;
            [System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.ByValTStr, SizeConst = 64)] public string ServiceName;
            public int AppType; public uint AppStatus; public uint SessionId;
            [System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.Bool)] public bool Restartable;
        }

        [System.Runtime.InteropServices.DllImport("rstrtmgr.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        static extern int RmStartSession(out uint session, int flags, System.Text.StringBuilder key);
        [System.Runtime.InteropServices.DllImport("rstrtmgr.dll")]
        static extern int RmEndSession(uint session);
        [System.Runtime.InteropServices.DllImport("rstrtmgr.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        static extern int RmRegisterResources(uint session, uint files, string[] names, uint apps, RmUniqueProcess[] procs, uint services, string[] serviceNames);
        [System.Runtime.InteropServices.DllImport("rstrtmgr.dll")]
        static extern int RmGetList(uint session, out uint needed, ref uint count, [System.Runtime.InteropServices.In, System.Runtime.InteropServices.Out] RmProcessInfo[] info, ref uint reasons);

        /// <summary>Programs outside Reach's own folder (home) that have a file of path open, as "name (process id)". Empty when
        /// there are none, when only Reach's own programs hold them (they are stopping), or when Windows can't tell.</summary>
        public static List<string> Others(string path, string home)
        {
            var found = new List<string>();
            try
            {
                var files = Directory.Exists(path) ? Directory.EnumerateFiles(path, "*", SearchOption.AllDirectories).Take(20000).ToArray() : new[] { path };
                if (files.Length == 0) return found;
                uint session;
                if (RmStartSession(out session, 0, new System.Text.StringBuilder(64)) != 0) return found;
                try
                {
                    if (RmRegisterResources(session, (uint)files.Length, files, 0, null, 0, null) != 0) return found;
                    uint needed, count = 0, reasons = 0;
                    var info = new RmProcessInfo[0];
                    int r = RmGetList(session, out needed, ref count, info, ref reasons);
                    if (r == 234 && needed > 0)         // ERROR_MORE_DATA: now with room for them
                    {
                        info = new RmProcessInfo[needed]; count = needed;
                        r = RmGetList(session, out needed, ref count, info, ref reasons);
                    }
                    if (r != 0) return found;
                    var root = Path.GetFullPath(home).TrimEnd('\\') + "\\";
                    foreach (var p in info.Take((int)count))
                    {
                        if (p.Process.ProcessId == Process.GetCurrentProcess().Id) continue;
                        string exe = null;
                        try { using (var pr = Process.GetProcessById(p.Process.ProcessId)) exe = pr.MainModule.FileName; } catch (Exception) { }
                        if (exe == null || exe.StartsWith(root, StringComparison.OrdinalIgnoreCase)) continue;      // Reach's own, or can't tell: wait as before
                        found.Add((string.IsNullOrEmpty(p.AppName) ? Path.GetFileName(exe) : p.AppName) + " (" + p.Process.ProcessId + ")");
                    }
                }
                finally { RmEndSession(session); }
            }
            catch (Exception) { }
            return found.Distinct().ToList();
        }
    }

    public class SetupForm : Form
    {
        readonly Panel body = new Panel { Dock = DockStyle.Fill, Padding = new Padding(24, 16, 24, 8) };
        readonly Button back = new Button { Text = "< Back", Width = 100, Height = 32 }, next = new Button { Text = "Next >", Width = 130, Height = 32 };
        int page;
        readonly Options O = new Options();
        Prog.Hardware hw;
        List<Ext> all, needed;
        bool repair, lost;         // lost: the data folder of this install isn't known, or isn't there
        // controls read across pages
        TextBox tHome, tData, tUser, tPw, tPw2; CheckBox cFire, cDocker, cDesktop; bool setting; ListView lv; Label lTotal;
        TextBox log; ProgressBar bar; Label barText; CancellationTokenSource cts;

        public SetupForm()
        {
            Text = Prog.Product + " " + Prog.Version + " Setup";
            Width = 860; Height = 640; StartPosition = FormStartPosition.CenterScreen; FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false;
            Font = new Font("Segoe UI", 9.5f);
            try { Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location); } catch { }
            var foot = new FlowLayoutPanel { Dock = DockStyle.Bottom, Height = 52, FlowDirection = FlowDirection.RightToLeft, Padding = new Padding(12, 8, 12, 8) };
            foot.Controls.Add(next); foot.Controls.Add(back);
            Controls.Add(body); Controls.Add(foot);
            back.Click += (s, e) => Show(page - 1);
            next.Click += (s, e) => Next();
            hw = Prog.Detect();
            all = Prog.ExternalList();
            var home = Prog.InstalledHome();
            repair = home != null && Directory.Exists(home);
            var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            O.Home = repair ? home : Path.Combine(local, @"Programs\Reach Server");
            var info = repair ? Prog.InstallInfo(home) : null;
            O.Repair = repair;
            O.Data = info != null ? (string)info["data"] : Path.Combine(local, "Reach");
            lost = repair && (info == null || !Directory.Exists(O.Data));
            O.GatewayPort = Prog.Port(O.Data, info);
            Show(0);
        }

        Label Title(string t) { return new Label { Text = t, Font = new Font("Segoe UI Semibold", 15f), AutoSize = true, Margin = new Padding(0, 0, 0, 10) }; }
        Label Para(string t, int w = 790) { return new Label { Text = t, AutoSize = true, MaximumSize = new Size(w, 0), Margin = new Padding(0, 0, 0, 8) }; }

        FlowLayoutPanel Page()
        {
            body.Controls.Clear();
            var f = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoScroll = true };
            body.Controls.Add(f);
            return f;
        }

        void Show(int p)
        {
            page = p;
            back.Enabled = p > 0 && p < 3; next.Enabled = true;
            if (p == 0) PageWelcome(); else if (p == 1) PageOptions(); else if (p == 2) PageDownloads(); else if (p == 3) PageInstall();
        }

        void Next()
        {
            if (page == 1 && !CheckOptions()) return;
            if (page == 3) { CancelInstall(); return; }
            if (page == 4 || next.Text == "Close") { Close(); return; }
            Show(page + 1);
        }

        void PageWelcome()
        {
            var f = Page();
            f.Controls.Add(Title(repair ? "Repair or update Reach Server" : "Install Reach Server"));
            f.Controls.Add(Para("Reach Server runs a research and coding assistant on this PC for your home network: the model, its tools and a web page that any device at home can open. It downloads the model and the other parts it needs; the next pages list every download with its size and source before anything starts."));
            string root = Path.GetPathRoot(O.Data); long free = -1;
            try { free = new DriveInfo(root).AvailableFreeSpace; } catch (Exception e) { if (!(e is IOException || e is UnauthorizedAccessException || e is ArgumentException)) throw; }   // unplugged, or a network folder
            var gpu = hw.Nvidia ? hw.Gpu + " with " + (hw.VramMiB / 1024.0).ToString("0.0") + " GB (driver " + hw.Driver + ")" : "no NVIDIA graphics card found";
            f.Controls.Add(Para("This PC:\n  Graphics: " + gpu + "\n  Memory: " + (hw.RamMiB / 1024.0).ToString("0") + " GB\n  Free space on " + root + ": " + (free < 0 ? "not available" : Prog.Human(free))));
            var warn = new List<string>();
            if (!Environment.Is64BitOperatingSystem) warn.Add("Reach needs 64-bit Windows 10 or 11.");
            if (!hw.Nvidia) warn.Add("Without an NVIDIA graphics card Reach runs on the processor only. It works, but answers are slow; at least 32 GB of memory is needed.");
            else if (hw.VramMiB < 6000) warn.Add("This graphics card has under 6 GB. Most of the model runs from system memory, so answers are slower.");
            if (hw.Nvidia) { double dv; if (double.TryParse(hw.Driver, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out dv) && dv < 551.61) warn.Add("The NVIDIA driver is older than 551.61, which CUDA 12.4 needs. Update it from nvidia.com first."); }
            if (hw.RamMiB > 0 && hw.RamMiB < 24 * 1024) warn.Add("This PC has under 24 GB of memory. The model may not fit; 32 GB or more is recommended.");
            if (free >= 0 && free < 30L << 30) warn.Add("Less than 30 GB free on " + root + ". The model alone is 19 GB, Docker's images about 7 GB more.");
            if (warn.Count > 0) { var w = Para("Please note:\n- " + string.Join("\n- ", warn)); w.ForeColor = Color.DarkRed; f.Controls.Add(w); }
            f.Controls.Add(Para("Reach is open source (MIT licence). It is an independent application that runs a local open model on your own hardware."));
        }

        void PageOptions()
        {
            var f = Page();
            f.Controls.Add(Title("Where, and your account"));
            f.Controls.Add(Para("Program folder (Reach's own files; updates replace them):"));
            tHome = Folder(f, O.Home, !repair);
            f.Controls.Add(Para("Data folder (the model, your chats, notebooks and settings; updates and uninstall leave it alone unless you choose):"));
            tData = Folder(f, O.Data, !repair || lost);
            if (lost) { var w = Para("Reach's record of its data folder is damaged, or that folder isn't there now. Please choose the folder that holds your chats: it has a folder named reach-data in it. If it's on another drive, connect that first."); w.ForeColor = Color.DarkRed; f.Controls.Add(w); }
            if (!repair || !File.Exists(Path.Combine(O.Data, @"reach-data\reach.db")))
            {
                f.Controls.Add(Para("Your Reach account (you sign in with it on every device; it's stored only on this PC):"));
                var g = new TableLayoutPanel { ColumnCount = 2, AutoSize = true };
                g.Controls.Add(new Label { Text = "User name", AutoSize = true, Anchor = AnchorStyles.Left }); tUser = new TextBox { Width = 260, Text = O.User ?? Environment.UserName.Replace(" ", "") }; g.Controls.Add(tUser);
                g.Controls.Add(new Label { Text = "Password (8+ characters)", AutoSize = true, Anchor = AnchorStyles.Left }); tPw = new TextBox { Width = 260, UseSystemPasswordChar = true }; g.Controls.Add(tPw);
                g.Controls.Add(new Label { Text = "Password again", AutoSize = true, Anchor = AnchorStyles.Left }); tPw2 = new TextBox { Width = 260, UseSystemPasswordChar = true }; g.Controls.Add(tPw2);
                f.Controls.Add(g);
            }
            else { tUser = null; f.Controls.Add(Para("Your existing account and chats in the data folder are kept.")); }
            cFire = new CheckBox { Text = "Let other devices on my home network use Reach (adds one Windows Firewall rule for port " + O.GatewayPort + ", Private networks only; Windows asks for permission)", Checked = O.Firewall, AutoSize = true, MaximumSize = new Size(790, 0) };
            f.Controls.Add(cFire);
            var hasDocker = Prog.DockerExe() != null;
            if (!O.DockerChosen) O.Docker = DockerNow();
            cDocker = new CheckBox { Text = hasDocker ? "Use Docker Desktop (found on this PC) for web search, deep research, page and PDF reading, the browser and the code sandbox" : "Install Docker Desktop for web search, deep research, page and PDF reading, the browser and the code sandbox (recommended; Docker's own installer opens and asks you to accept its licence)", Checked = O.Docker, AutoSize = true, MaximumSize = new Size(790, 0) };
            cDocker.CheckedChanged += (s, e) => { if (!setting) O.DockerChosen = true; };
            f.Controls.Add(cDocker);
            cDesktop = new CheckBox { Text = "Add Start menu and desktop shortcuts", Checked = O.Shortcuts, AutoSize = true };
            f.Controls.Add(cDesktop);
        }

        TextBox Folder(FlowLayoutPanel f, string value, bool enabled)
        {
            var row = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.LeftToRight };
            var t = new TextBox { Width = 640, Text = value, Enabled = enabled };
            var b = new Button { Text = "Browse...", Enabled = enabled, AutoSize = true };
            b.Click += (s, e) => { using (var d = new FolderBrowserDialog { SelectedPath = t.Text }) if (d.ShowDialog(this) == DialogResult.OK) t.Text = d.SelectedPath; };
            row.Controls.Add(t); row.Controls.Add(b); f.Controls.Add(row);
            return t;
        }

        bool HasChats() { return File.Exists(Path.Combine(O.Data, @"reach-data\reach.db")); }

        Action<string> tell = null;   // tests set this instead of showing a message
        void Tell(string t) { if (tell != null) tell(t); else MessageBox.Show(this, t, Text); }

        /// <summary>The Docker box as long as the user hasn't touched it: what the settings in the data folder say. A repair doesn't bring Docker back by itself.</summary>
        bool DockerNow() { return !Engine.DockerIsOff(O.Data) && (!repair || Prog.DockerExe() != null); }

        string emptyFolder;     // the folder without chats that the user was asked about

        bool CheckOptions()
        {
            O.Home = tHome.Text.Trim(); O.Data = tData.Text.Trim();
            if (!Path.IsPathRooted(O.Home) || !Path.IsPathRooted(O.Data)) { MessageBox.Show(this, "Please choose full folder paths.", Text); return false; }
            if (!repair)
            {
                // a folder with other files in it: one of our own inside, once the user has seen it
                if (ProgramFiles.Foreign(O.Home) && Path.GetFileName(O.Home.TrimEnd('\\')) != Prog.Product)
                {
                    tHome.Text = Path.Combine(O.Home, Prog.Product);
                    Tell("That folder already holds other files, so Reach would go into its own folder inside it:\n\n" + tHome.Text + "\n\nClick Next again if that's right, or choose another folder.");
                    return false;
                }
                var wrong = ProgramFiles.Problem(O.Home, O.Data);
                if (wrong != null) { Tell(wrong); return false; }
            }
            else if (lost)
            {
                var wrong = ProgramFiles.Overlap(O.Home, O.Data);
                if (wrong != null) { Tell(wrong); return false; }
                if (!Directory.Exists(Path.GetPathRoot(O.Data))) { Tell("The drive of that folder isn't connected: " + O.Data); return false; }
                if (!HasChats() && !string.Equals(emptyFolder, O.Data, StringComparison.OrdinalIgnoreCase))
                {
                    emptyFolder = O.Data;
                    Tell("There are no Reach chats in this folder:\n\n" + O.Data + "\n\nReach would start empty there, and the model would be downloaded again if it isn't there. Choose another folder, or click Next again if that's right.");
                    return false;
                }
                O.GatewayPort = Prog.Port(O.Data, Prog.InstallInfo(O.Home));
            }
            if (tUser != null && repair && HasChats()) { O.User = null; O.Password = null; }     // the folder chosen now has accounts
            else if (tUser != null)
            {
                if (!System.Text.RegularExpressions.Regex.IsMatch(tUser.Text.Trim(), @"^(?!(?i:con|prn|aux|nul|com\d|lpt\d)(\.|$))(?!(?i:local|unsorted)$)[A-Za-z0-9][A-Za-z0-9._-]{0,30}[A-Za-z0-9]$")) { MessageBox.Show(this, "Use 2-32 letters, numbers, dots, dashes or underscores for the user name, with a letter or number first and last.", Text); return false; }
                if (tPw.Text.Length < 8 || tPw.Text != tPw2.Text) { MessageBox.Show(this, "The passwords must match and be at least 8 characters.", Text); return false; }
                O.User = tUser.Text.Trim(); O.Password = tPw.Text;
            }
            if (!O.DockerChosen) { setting = true; cDocker.Checked = DockerNow(); setting = false; }     // another data folder may have been chosen
            O.Firewall = cFire.Checked; O.Docker = cDocker.Checked; O.Shortcuts = cDesktop.Checked;
            return true;
        }

        void PageDownloads()
        {
            var f = Page();
            f.Controls.Add(Title("What will be downloaded"));
            var eng = new Engine { O = O, Hw = hw };
            needed = Engine.Choose(all, hw, O.Docker);
            f.Controls.Add(Para("Each file is checked by its SHA-256 before it's used. Already have the model files (for example on a USB drive)? Use \"Use files from a folder\" and they're checked and copied instead of downloaded."));
            lv = new ListView { View = View.Details, Width = 790, Height = 270, FullRowSelect = true, HeaderStyle = ColumnHeaderStyle.Nonclickable };
            lv.Columns.Add("File", 330); lv.Columns.Add("From", 170); lv.Columns.Add("Size", 70); lv.Columns.Add("Licence", 200);
            f.Controls.Add(lv);
            lTotal = Para("");
            var pick = new Button { Text = "Use files from a folder...", AutoSize = true };
            pick.Click += (s, e) => PickFolder(eng);
            f.Controls.Add(pick); f.Controls.Add(lTotal);
            if (O.Docker) f.Controls.Add(Para("After Docker is running, it also downloads the research tools' container images (about 6.5 GB; pinned versions: Local Deep Research, SearXNG, Playwright; the code sandbox uses the current Python image) and, inside them, a few small Python packages from PyPI (mcp, mcp-server-fetch, pypdf and the sandbox's data libraries)."));
            next.Text = "Install";
            Fill(eng);
        }

        void Fill(Engine eng)
        {
            lv.Items.Clear(); long total = 0;
            foreach (var e in needed)
            {
                bool there = eng.AlreadyThere(e), kept = !there && eng.Kept(e);
                var from = there ? "already installed" : kept ? "kept file, unpacked again" : e.LocalSource != null ? "your folder" : new Uri(e.Url).Host;
                var it = new ListViewItem(new[] { e.Name, from, e.Size > 0 ? Prog.Human(e.Size) : "about 600 MB", e.Licence });
                lv.Items.Add(it);
                if (!there && !kept && e.LocalSource == null) total += e.Size > 0 ? e.Size : 600L << 20;
            }
            lTotal.Text = "Total to download: about " + Prog.Human(total) + ".";
        }

        void PickFolder(Engine eng)
        {
            using (var d = new FolderBrowserDialog { Description = "Choose a folder that holds Reach's files (model.gguf, mmproj.gguf, or the files under their published names)" })
            {
                if (d.ShowDialog(this) != DialogResult.OK) return;
                int found = 0;
                foreach (var e in needed)
                {
                    var names = new List<string> { e.FileName };
                    if (e.SaveAs != null) names.Add(Path.GetFileName(e.SaveAs));
                    foreach (var n in names)
                    {
                        var cand = Prog.FilesNamed(d.SelectedPath, n).FirstOrDefault(x => e.Size == 0 || new FileInfo(x).Length == e.Size);
                        if (cand != null) { e.LocalSource = cand; found++; break; }
                    }
                }
                MessageBox.Show(this, found == 0 ? "No matching files (same name and size) were found there." : found + " file(s) will be taken from that folder. Each is checked by its SHA-256 during the install.", Text);
                Fill(eng);
            }
        }

        void PageInstall()
        {
            var f = Page();
            f.Controls.Add(Title("Installing"));
            barText = Para(""); bar = new ProgressBar { Width = 790, Height = 20, Maximum = 1000 };
            log = new TextBox { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Width = 790, Height = 330, BackColor = Color.White };
            f.Controls.Add(barText); f.Controls.Add(bar); f.Controls.Add(log);
            next.Text = "Cancel";
            cts = new CancellationTokenSource();
            var eng = new Engine { O = O, Hw = hw, Needed = needed, Cancel = cts.Token };
            running = eng;
            eng.Log = s => BeginInvoke((Action)(() => { log.AppendText(s + Environment.NewLine); }));
            DateTime lastUi = DateTime.MinValue;
            eng.Progress = (what, done, total) =>
            {
                if ((DateTime.Now - lastUi).TotalMilliseconds < 200 && done < total) return;
                lastUi = DateTime.Now;
                BeginInvoke((Action)(() => { barText.Text = what + ": " + Prog.Human(done) + (total > 0 ? " of " + Prog.Human(total) : ""); bar.Value = total > 0 ? (int)Math.Min(1000, done * 1000 / total) : 0; }));
            };
            Task.Run(() =>
            {
                try
                {
                    eng.Install();
                    BeginInvoke((Action)(() => Done(true, null)));
                }
                catch (OperationCanceledException) { BeginInvoke((Action)(() => Done(false, eng.Installed ? "Cancelled. Reach itself is installed; the remaining steps were skipped. Run this installer again to finish them." : "Cancelled. Nothing was changed; downloads made so far are kept and resume next time."))); }
                catch (Exception e) { BeginInvoke((Action)(() => Done(false, e.Message))); }
            });
        }

        bool closeAfter; Engine running;

        /// <summary>Asks the running install to stop. It ends at the next safe point; Done then changes the button to Close.</summary>
        void CancelInstall()
        {
            cts.Cancel();
            next.Enabled = false; next.Text = "Stopping...";
        }

        void Done(bool ok, string error)
        {
            page = 4;
            next.Enabled = true;
            if (closeAfter) { Close(); return; }
            next.Text = "Close"; back.Enabled = false;
            if (ok)
            {
                log.AppendText(Environment.NewLine + "Reach Server is installed." + Environment.NewLine);
                barText.Text = "Done.";
                var start = MessageBox.Show(this, "Reach Server is installed. Start it now? (Start menu: Reach Server > Start Reach.)", Text, MessageBoxButtons.YesNo) == DialogResult.Yes;
                if (start) Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(O.Home, "reach.ps1") + "\" start -Open") { UseShellExecute = true, WindowStyle = ProcessWindowStyle.Minimized });
            }
            else
            {
                log.AppendText(Environment.NewLine + "The install stopped: " + error + Environment.NewLine); barText.Text = "Stopped.";
                if (running != null && running.Stopped) log.AppendText("Reach is stopped; start it from the Start menu." + Environment.NewLine);
            }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (page == 3 && cts != null && e.CloseReason != CloseReason.WindowsShutDown)
            {
                e.Cancel = true;   // the window stays until the install has stopped at a safe point
                if (!cts.IsCancellationRequested)
                {
                    if (MessageBox.Show(this, "Stop the install? Downloads made so far are kept.", Text, MessageBoxButtons.YesNo) != DialogResult.Yes) return;
                    if (page != 3) return;   // it ended while the question was open
                    CancelInstall();
                }
                closeAfter = true;
                return;
            }
            base.OnFormClosing(e);
        }
    }

    // ======================================================================================== /test
    /// <summary>A quiet install for testing into throwaway folders: no Start menu, desktop, Windows Apps entry,
    /// firewall rule or Docker. Reach-Server-Setup.exe /test /home=DIR /data=DIR [/port=N] [/files=DIR] [/user=NAME]
    /// [/verify] [/repair]; the account password, when /user is given, is read from the first line of standard input.
    /// Prints the log to standard output (run it with start /wait or from a script).</summary>
    public static class TestInstall
    {
        public static int Run(string[] args)
        {
            Func<string, string> arg = k => args.Where(x => x.StartsWith("/" + k + "=", StringComparison.OrdinalIgnoreCase)).Select(x => x.Substring(k.Length + 2)).FirstOrDefault();
            var O = new Options { Home = arg("home"), Data = arg("data"), Firewall = false, Docker = false, Shortcuts = false, Register = false,
                                  VerifyLoad = args.Contains("/verify"), LinkLocal = true, Repair = args.Contains("/repair"), User = arg("user") };
            if (O.Home == null || O.Data == null) { Console.Error.WriteLine("needs /home= and /data="); return 2; }
            var home = Path.GetFullPath(O.Home);
            var profile = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (home.StartsWith(Path.Combine(profile, "Programs"), StringComparison.OrdinalIgnoreCase)) { Console.Error.WriteLine("test installs never go into the real program folder"); return 2; }
            int port; if (int.TryParse(arg("port") ?? "", out port)) O.GatewayPort = port; else O.GatewayPort = Prog.Port(O.Data, Prog.InstallInfo(home));
            if (O.User != null) O.Password = Console.In.ReadLine();
            var out_ = new StreamWriter(Path.Combine(Path.GetTempPath(), "reach-test-install.log"), true) { AutoFlush = true };
            Action<string> log = s => { Console.WriteLine(s); out_.WriteLine(DateTime.Now.ToString("s") + " " + s); };
            var hw = Prog.Detect();
            var eng = new Engine { O = O, Hw = hw, Log = log, Cancel = CancellationToken.None };
            long lastPct = -1;
            eng.Progress = (what, d, total) => { if (total <= 0) return; var pct = d * 10 / total; if (pct != lastPct) { lastPct = pct; log("  " + what + ": " + (pct * 10) + "%"); } };
            eng.Needed = Engine.Choose(Prog.ExternalList(), hw, false);
            var files = arg("files");
            if (files != null)
                foreach (var e in eng.Needed)
                    foreach (var n in new[] { e.FileName, e.SaveAs != null ? Path.GetFileName(e.SaveAs) : null }.Where(x => x != null))
                    {
                        var c = Prog.FilesNamed(files, n).FirstOrDefault(x => e.Size == 0 || new FileInfo(x).Length == e.Size);
                        if (c != null) { e.LocalSource = c; break; }
                    }
            try
            {
                eng.Install();
                if (arg("port") != null)   // the test's own ports in its settings
                {
                    var ini = Path.Combine(O.Data, @"settings\server.ini");
                    Directory.CreateDirectory(Path.GetDirectoryName(ini));
                    if (!File.Exists(ini)) File.Copy(Path.Combine(O.Home, "versions", Prog.Version, @"templates\server.ini"), ini);
                    var txt = File.ReadAllText(ini).Replace("gateway_port = 8080", "gateway_port = " + O.GatewayPort).Replace("model_port = 8081", "model_port = " + (O.GatewayPort + 1))
                                                   .Replace("docker = auto", "docker = off").Replace("compose_project = reach", "compose_project = reachtest").Replace("ldr_port = 5000", "ldr_port = " + (O.GatewayPort + 2));
                    File.WriteAllText(ini, txt);
                }
                log("TEST INSTALL OK");
                return 0;
            }
            catch (Exception e) { log("TEST INSTALL FAILED: " + e.Message); return 1; }
        }
    }

    // ======================================================================================== /update
    public static class Updater
    {
        /// <summary>Started by the gateway's updater, after it checked this exe's SHA-256 against the release's
        /// manifest. Installs this version beside the current one, restarts Reach on it, and goes back to the previous
        /// version if the new one doesn't answer within 15 minutes. The result goes to reach-data\update-result.json.</summary>
        public static int Run(string[] args)
        {
            var home = Prog.InstalledHome();
            int healthMinutes = 15;
            bool testMode = args.Any(x => x.Equals("/test", StringComparison.OrdinalIgnoreCase));
            // tests only: /update /test /home=DIR [/health-minutes=N] updates a /test install, which has no Apps entry.
            // Never the real program folder; nothing in server.ini or on the page can set this.
            if (testMode)
            {
                var h = args.Where(x => x.StartsWith("/home=", StringComparison.OrdinalIgnoreCase)).Select(x => x.Substring(6)).FirstOrDefault();
                var hm = args.Where(x => x.StartsWith("/health-minutes=", StringComparison.OrdinalIgnoreCase)).Select(x => x.Substring(16)).FirstOrDefault();
                if (h == null) return 2;
                home = Path.GetFullPath(h);
                var programs = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs");
                if (home.StartsWith(programs, StringComparison.OrdinalIgnoreCase) || string.Equals(home, Prog.InstalledHome(), StringComparison.OrdinalIgnoreCase)) return 2;
                int m; if (int.TryParse(hm ?? "", out m) && m > 0) healthMinutes = m;
            }
            var info = home != null ? Prog.InstallInfo(home) : null;
            if (info == null) return 2;
            var O = new Options { Home = home, Data = (string)info["data"], Firewall = false, Docker = false, Shortcuts = false, VerifyLoad = false, Register = !testMode,
                                  GatewayPort = Prog.Port((string)info["data"], info) };
            Environment.CurrentDirectory = Path.GetTempPath();   // never hold a folder that is about to be exchanged
            var prev = (string)info["version"];
            var logFile = Path.Combine(O.Data, @"reach-data\update.log");
            Action<string> log = s => { try { File.AppendAllText(logFile, DateTime.Now.ToString("s") + " " + s + Environment.NewLine); } catch { } };
            var result = new Dictionary<string, object> { { "from", prev }, { "to", Prog.Version }, { "at", DateTime.Now.ToString("s") } };
            var hw = Engine.KeepKind(home, Prog.Detect());
            var eng = new Engine { O = O, Hw = hw, Log = log, Cancel = CancellationToken.None, KeepOld = true };
            eng.Needed = Engine.Choose(Prog.ExternalList(), hw, false);
            var stub = Path.Combine(home, "reach.ps1");
            try
            {
                log("update " + prev + " -> " + Prog.Version + ": preparing");
                eng.Install();                            // prepares everything, stops Reach, exchanges the parts; current.txt -> new
                Start(stub);
                if (Healthy(O.GatewayPort, healthMinutes)) { result["ok"] = true; log("update to " + Prog.Version + " is running"); eng.Commit(); Cleanup(home, Prog.Version, prev); }
                else
                {
                    log("the new version didn't answer within " + healthMinutes + " minutes: going back to " + prev);
                    RunStub(stub, "stop", 300000);
                    eng.RollBack();
                    Start(stub);
                    result["ok"] = false; result["error"] = "Reach " + Prog.Version + " didn't start within " + healthMinutes + " minutes, so Reach went back to " + prev + ". See update.log.";
                }
            }
            catch (Exception e)
            {
                log("update failed: " + e.Message);
                result["ok"] = false; result["error"] = e.Message;
                try { eng.RollBack(); } catch (Exception e2) { log("going back failed: " + e2.Message); result["error"] += " Going back failed too: " + e2.Message + " Run the Reach Server installer to repair it."; }
                if (!Healthy(O.GatewayPort, 0)) Start(stub);
            }
            File.WriteAllText(Path.Combine(O.Data, @"reach-data\update-result.json"), Prog.Js.Serialize(result));
            return result.ContainsKey("ok") && (bool)result["ok"] ? 0 : 1;
        }

        static void RunStub(string stub, string args, int timeoutMs)
        {
            Prog.RunCapture("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + stub + "\" " + args, timeoutMs);
        }

        static void Start(string stub)
        {
            Process.Start(new ProcessStartInfo("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + stub + "\" start") { UseShellExecute = true, WindowStyle = ProcessWindowStyle.Minimized });
        }

        static bool Healthy(int port, int minutes)
        {
            var until = DateTime.Now.AddMinutes(minutes);
            do
            {
                try
                {
                    var r = (System.Net.HttpWebRequest)System.Net.WebRequest.Create("http://127.0.0.1:" + port + "/reach/api/health");
                    r.Timeout = 5000;
                    using (var resp = (System.Net.HttpWebResponse)r.GetResponse())
                    using (var rd = new StreamReader(resp.GetResponseStream()))
                        if (rd.ReadToEnd().Contains("\"model\": \"ok\"")) return true;
                }
                catch { }
                if (minutes > 0) Thread.Sleep(5000);
            } while (DateTime.Now < until);
            return false;
        }

        static void Cleanup(string home, string keep, string previous)
        {
            foreach (var d in Directory.GetDirectories(Path.Combine(home, "versions")))
            {
                var n = Path.GetFileName(d);
                if (n != keep && n != previous) try { Directory.Delete(d, true); } catch { }
            }
        }
    }

    // ======================================================================================== /uninstall
    public static class Uninstaller
    {
        public static int Run(bool fromTemp)
        {
            Environment.CurrentDirectory = Path.GetTempPath();   // never hold a folder that is about to be removed
            var home = Prog.InstalledHome();
            if (home == null) { MessageBox.Show("Reach Server isn't installed.", Prog.Product); return 1; }
            var self = Assembly.GetExecutingAssembly().Location;
            if (!fromTemp)
            {
                // the program folder holds this exe, so a copy in TEMP does the removing
                var tmp = Path.Combine(Path.GetTempPath(), "ReachServerUninstall.exe");
                File.Copy(self, tmp, true);
                Process.Start(new ProcessStartInfo(tmp, "/uninstall /from-temp") { UseShellExecute = true });
                return 0;
            }
            var info = Prog.InstallInfo(home);
            var data = info != null ? (string)info["data"] : null;
            int port = Prog.Port(data ?? "", info), firstPort = Prog.Port("", info);
            using (var f = new Form { Text = "Uninstall Reach Server", Width = 620, Height = 300, StartPosition = FormStartPosition.CenterScreen, FormBorderStyle = FormBorderStyle.FixedDialog, Font = new Font("Segoe UI", 9.5f) })
            {
                var p = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, Padding = new Padding(20) };
                p.Controls.Add(new Label { Text = "This stops Reach and removes its program files (in " + home + "), shortcuts and firewall rule.", AutoSize = true, MaximumSize = new Size(560, 0) });
                var cModels = new CheckBox { Text = "Also delete the downloaded model files (" + (data != null ? Path.Combine(data, "models") : "?") + ")", AutoSize = true, MaximumSize = new Size(560, 0) };
                var cData = new CheckBox { Text = "Also delete my chats, notebooks, memory and settings (" + data + ")", AutoSize = true, MaximumSize = new Size(560, 0) };
                p.Controls.Add(cModels); p.Controls.Add(cData);
                var go = new Button { Text = "Uninstall", AutoSize = true, DialogResult = DialogResult.OK };
                var no = new Button { Text = "Cancel", AutoSize = true, DialogResult = DialogResult.Cancel };
                p.Controls.Add(go); p.Controls.Add(no); f.Controls.Add(p); f.AcceptButton = no; f.CancelButton = no;
                if (f.ShowDialog() != DialogResult.OK) return 1;
                try { Prog.RunCapture("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(home, "reach.ps1") + "\" stop", 300000); } catch { }
                var eng = new Engine { O = new Options { Home = home, Data = data } };
                eng.Firewall(false, port);
                if (firstPort != port) eng.Firewall(false, firstPort);
                var menu = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Prog.Product);
                try { if (Directory.Exists(menu)) Directory.Delete(menu, true); } catch { }
                try { File.Delete(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Reach Server.lnk")); } catch { }
                var left = ProgramFiles.Remove(home);
                if (left != null)
                {
                    MessageBox.Show("Some program files couldn't be removed: " + left + "\n\nYour data wasn't touched. Restart the PC and uninstall Reach Server again from Windows Settings.", Prog.Product);
                    return 1;
                }
                if (data != null && cModels.Checked) try { Directory.Delete(Path.Combine(data, "models"), true); } catch { }
                if (data != null && cData.Checked)
                    foreach (var sub in new[] { "reach-data", "notebook", "settings", "backups", "research-scripts", "searxng", "downloads" })
                        try { var d = Path.Combine(data, sub); if (Directory.Exists(d)) Directory.Delete(d, true); } catch { }
                Registry.CurrentUser.DeleteSubKeyTree(Prog.UninstallKey, false);
                MessageBox.Show("Reach Server is uninstalled." + (cData.Checked ? "" : " Your data is still in " + data + ".") +
                                " Docker Desktop and its Reach containers aren't removed; uninstall Docker Desktop from Windows Settings if you no longer need it.", Prog.Product);
            }
            return 0;
        }
    }
}
