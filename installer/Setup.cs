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
        static readonly string[] Files = { "reach.ps1", "current.txt", "reach-server.json", "Reach Server Setup.exe" };

        static string Full(string p) { return Path.GetFullPath(p).TrimEnd('\\') + "\\"; }

        /// <summary>The folder holds something that isn't Reach's.</summary>
        public static bool Foreign(string home)
        {
            return Directory.Exists(home) && !File.Exists(Path.Combine(home, "reach-server.json")) && Directory.GetFileSystemEntries(home).Any(e =>
                !(Directory.Exists(e) ? Folders : Files).Contains(Path.GetFileName(e), StringComparer.OrdinalIgnoreCase));
        }

        /// <summary>Why these two folders can't be used for a new install, or null.</summary>
        public static string Problem(string home, string data)
        {
            string h = Full(home), d = Full(data);
            if (h.StartsWith(d, StringComparison.OrdinalIgnoreCase) || d.StartsWith(h, StringComparison.OrdinalIgnoreCase))
                return "The program folder and the data folder must be separate: neither may be inside the other.";
            return Foreign(home) ? "The program folder " + home + " already holds other files. Please choose an empty or new folder." : null;
        }

        /// <summary>Returns what went wrong, or null.</summary>
        public static string Remove(string home)
        {
            string error = null;
            foreach (var n in Folders) try { var p = Path.Combine(home, n); if (Directory.Exists(p)) Directory.Delete(p, true); } catch (Exception e) { error = e.Message; }
            foreach (var n in Files) try { File.Delete(Path.Combine(home, n)); } catch (Exception e) { error = e.Message; }
            try { if (Directory.Exists(home) && !Directory.EnumerateFileSystemEntries(home).Any()) Directory.Delete(home); } catch (Exception e) { error = e.Message; }
            return error;
        }
    }

    public class Options
    {
        public string Home, Data, User, Password;
        public bool Firewall = true, Docker = true, Shortcuts = true, StartAfter = true, VerifyLoad = true, Register = true;
        public bool LinkLocal;   // test installs: hard-link files from "Use files from a folder" instead of copying
        public int GatewayPort = 8080;
    }

    public static class Prog
    {
        public const string Product = "Reach Server";
        public const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReachServer";
        public static readonly JavaScriptSerializer Js = new JavaScriptSerializer { MaxJsonLength = 64 * 1024 * 1024 };
        public static string Version;
        public static Dictionary<string, object> Externals;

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

        public static Dictionary<string, object> InstallInfo(string home)
        {
            var f = Path.Combine(home, "reach-server.json");
            return File.Exists(f) ? Js.Deserialize<Dictionary<string, object>>(File.ReadAllText(f)) : null;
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

        public static string RunCapture(string exe, string args, int timeoutMs, Dictionary<string, string> env = null, string stdin = null)
        {
            var psi = new ProcessStartInfo(exe, args) { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true, RedirectStandardInput = stdin != null };
            if (env != null) foreach (var kv in env) psi.EnvironmentVariables[kv.Key] = kv.Value;
            using (var p = Process.Start(psi))
            {
                if (stdin != null) { p.StandardInput.WriteLine(stdin); p.StandardInput.Close(); }
                var o = p.StandardOutput.ReadToEndAsync(); var e = p.StandardError.ReadToEndAsync();
                if (!p.WaitForExit(timeoutMs)) { try { p.Kill(); } catch { } throw new TimeoutException(Path.GetFileName(exe) + " didn't finish in time"); }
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

        [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true)]
        static extern bool CreateHardLink(string newFile, string existingFile, IntPtr security);

        string Expand(string p) { return p.Replace("%HOME%", O.Home).Replace("%DATA%", O.Data); }
        string VersionDir(string v) { return Path.Combine(O.Home, "versions", v); }

        public static List<Ext> Choose(List<Ext> all, Prog.Hardware hw, bool docker)
        {
            return all.Where(e => e.When == "always" || (e.When == "nvidia" && hw.Nvidia) || (e.When == "no-nvidia" && !hw.Nvidia) ||
                                  (e.When == "docker" && docker && Prog.DockerExe() == null)).ToList();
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
            if (e.UnpackTo != null)
            {
                var mark = Path.Combine(Expand(e.UnpackTo), ".reach-" + e.Id);
                return File.Exists(mark) && File.ReadAllText(mark).Trim() == e.Sha256;
            }
            return false;
        }

        public void Install(bool firstInstall)
        {
            Directory.CreateDirectory(O.Home); Directory.CreateDirectory(O.Data);
            Log("Reach Server " + Prog.Version + ": program folder " + O.Home + ", data folder " + O.Data);
            ExtractProgram();
            var dl = Path.Combine(O.Data, "downloads");
            foreach (var e in Needed)
            {
                Cancel.ThrowIfCancellationRequested();
                if (AlreadyThere(e)) { Log("Already in place: " + e.Name); continue; }
                if (e.Id == "docker") { InstallDocker(e, dl); continue; }
                string file = e.SaveAs != null ? Expand(e.SaveAs) : Path.Combine(dl, e.FileName);
                if (e.LocalSource != null)
                {
                    Log("Checking " + Path.GetFileName(e.LocalSource) + " from your folder...");
                    var got = Release.FileSha256(e.LocalSource, d => Progress("Checking " + e.Name, d, e.Size));
                    if (got != e.Sha256) throw new IOException(e.LocalSource + " isn't the expected file (its SHA-256 differs). Remove it from that folder, or let the installer download it.");
                    Directory.CreateDirectory(Path.GetDirectoryName(file));
                    if (O.LinkLocal && e.SaveAs != null && !File.Exists(file) && CreateHardLink(file, e.LocalSource, IntPtr.Zero)) Log("Linked it into place.");
                    else if (!string.Equals(Path.GetFullPath(e.LocalSource), Path.GetFullPath(file), StringComparison.OrdinalIgnoreCase))
                    {
                        Log("Copying it into place...");
                        CopyWithProgress(e.LocalSource, file, e.Name);
                    }
                }
                else if (!(e.UnpackTo != null && File.Exists(file) && Release.FileSha256(file) == e.Sha256))
                {
                    Log("Downloading " + e.Name + " (" + Prog.Human(e.Size) + ") from " + new Uri(e.Url).Host + "...");
                    Release.Download(e.Url, file, e.Size, e.Sha256, Prog.AllowedHosts(), (d, t) => Progress("Downloading " + e.Name, d, t), Cancel);
                }
                if (e.UnpackTo != null) Unpack(file, Expand(e.UnpackTo), e);
                else File.WriteAllText(file + ".sha256", e.Sha256);
                Log("Done: " + e.Name);
            }
            WriteInstallInfo(Prog.Version);
            if (firstInstall && !string.IsNullOrEmpty(O.User)) CreateAccount();
            if (O.Shortcuts) Shortcuts();
            if (O.Register) Register();
            if (O.Firewall) Firewall(true, O.GatewayPort);
            DockerReady = O.Docker && Prog.DockerExe() != null && DockerAnswers();
            if (DockerReady) SetupDockerParts();
            else if (O.Docker) Log("Docker isn't running yet. After it has started (a restart may be needed), use \"Finish research tools setup\" in the Start menu, or start Reach: it finishes then.");
            if (O.VerifyLoad) VerifyLoad();
        }

        void ExtractProgram()
        {
            var dir = VersionDir(Prog.Version);
            Log("Unpacking Reach " + Prog.Version + "...");
            var tmp = dir + ".new";
            if (Directory.Exists(tmp)) Directory.Delete(tmp, true);
            using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("program.zip"))
            using (var z = new ZipArchive(s)) z.ExtractToDirectory(tmp);
            if (Directory.Exists(dir)) Directory.Delete(dir, true);
            Directory.Move(tmp, dir);
            // a stable entry point for shortcuts: runs whichever version current.txt names
            File.WriteAllText(Path.Combine(O.Home, "reach.ps1"),
                "# Runs the current Reach version's launcher (current.txt names it). Arguments: start [-Open], stop, status, setup-docker\r\n" +
                "$v = (Get-Content (Join-Path $PSScriptRoot 'current.txt') -Raw).Trim()\r\n" +
                "& (Join-Path $PSScriptRoot \"versions\\$v\\reach-server.ps1\") @args\r\n" +
                "exit $LASTEXITCODE\r\n");
            var self = Assembly.GetExecutingAssembly().Location;
            var keep = Path.Combine(O.Home, "Reach Server Setup.exe");
            if (!string.Equals(self, keep, StringComparison.OrdinalIgnoreCase)) File.Copy(self, keep, true);
        }

        void Unpack(string zip, string target, Ext e)
        {
            Log("Unpacking " + e.Name + "...");
            // the CUDA runtime goes into the same folder as llama.cpp, so only the first of the two clears it
            if (Directory.Exists(target) && e.Id != "cudart")
                foreach (var f in Directory.GetFiles(target)) File.Delete(f);
            Directory.CreateDirectory(target);
            using (var z = ZipFile.OpenRead(zip))
                foreach (var en in z.Entries)
                {
                    if (string.IsNullOrEmpty(en.Name)) continue;
                    var dest = Path.GetFullPath(Path.Combine(target, en.FullName));
                    if (!dest.StartsWith(Path.GetFullPath(target), StringComparison.OrdinalIgnoreCase)) continue;   // no paths outside the target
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
            File.WriteAllText(Path.Combine(O.Home, "current.txt"), current);
            File.WriteAllText(Path.Combine(O.Home, "reach-server.json"), Prog.Js.Serialize(new Dictionary<string, object> {
                { "data", O.Data }, { "version", current }, { "gateway_port", O.GatewayPort } }));
        }

        string Python { get { return Path.Combine(O.Home, @"python\python.exe"); } }

        void CreateAccount()
        {
            Log("Creating your Reach account (" + O.User + ")...");
            var env = new Dictionary<string, string> { { "REACH_DATA", O.Data }, { "REACH_HOME", O.Home } };
            var line = Prog.Js.Serialize(new Dictionary<string, string> { { "name", O.User }, { "pw", O.Password } });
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

        public void Register()
        {
            using (var k = Registry.CurrentUser.CreateSubKey(Prog.UninstallKey))
            {
                k.SetValue("DisplayName", Prog.Product);
                k.SetValue("DisplayVersion", Prog.Version);
                k.SetValue("Publisher", "Reach (open source)");
                k.SetValue("InstallLocation", O.Home);
                k.SetValue("DisplayIcon", Path.Combine(VersionDir(Prog.Version), @"app\static\brand\reach.ico"));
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
                                    new Dictionary<string, string> { { "REACH_DATA", O.Data } });
            Log(r.Trim().Length > 2000 ? r.Trim().Substring(r.Trim().Length - 2000) : r.Trim());
        }

        /// <summary>A short check that the model loads and answers on this PC with the settings in server.ini (by
        /// default llama.cpp sizes the split between the graphics card and system memory itself).</summary>
        void VerifyLoad()
        {
            Log("Checking that the model loads on this PC (this takes 1-5 minutes)...");
            var stub = Path.Combine(O.Home, "reach.ps1");
            var r = Prog.RunCapture("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(VersionDir(Prog.Version), "reach-server.ps1") + "\" check-model", 20 * 60 * 1000,
                                    new Dictionary<string, string> { { "REACH_DATA", O.Data } });
            Log(r.Trim());
            if (!r.Contains("MODEL OK")) Log("The model didn't load with these settings. Reach is installed; see the lines above. Reach works out the fit again at every start, so closing other programs and starting it may be enough.");
        }
    }

    // ======================================================================================== the window
    public class SetupForm : Form
    {
        readonly Panel body = new Panel { Dock = DockStyle.Fill, Padding = new Padding(24, 16, 24, 8) };
        readonly Button back = new Button { Text = "< Back", Width = 100, Height = 32 }, next = new Button { Text = "Next >", Width = 130, Height = 32 };
        int page;
        readonly Options O = new Options();
        Prog.Hardware hw;
        List<Ext> all, needed;
        bool repair;
        // controls read across pages
        TextBox tHome, tData, tUser, tPw, tPw2; CheckBox cFire, cDocker, cDesktop; ListView lv; Label lTotal;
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
            O.Data = info != null ? (string)info["data"] : Path.Combine(local, "Reach");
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
            if (page == 4 || next.Text == "Close") { Close(); return; }
            Show(page + 1);
        }

        void PageWelcome()
        {
            var f = Page();
            f.Controls.Add(Title(repair ? "Repair or update Reach Server" : "Install Reach Server"));
            f.Controls.Add(Para("Reach Server runs a research and coding assistant on this PC for your home network: the model, its tools and a web page that any device at home can open. It downloads the model and the other parts it needs; the next pages list every download with its size and source before anything starts."));
            var drive = new DriveInfo(Path.GetPathRoot(O.Data));
            var gpu = hw.Nvidia ? hw.Gpu + " with " + (hw.VramMiB / 1024.0).ToString("0.0") + " GB (driver " + hw.Driver + ")" : "no NVIDIA graphics card found";
            f.Controls.Add(Para("This PC:\n  Graphics: " + gpu + "\n  Memory: " + (hw.RamMiB / 1024.0).ToString("0") + " GB\n  Free space on " + drive.Name + ": " + Prog.Human(drive.AvailableFreeSpace)));
            var warn = new List<string>();
            if (!Environment.Is64BitOperatingSystem) warn.Add("Reach needs 64-bit Windows 10 or 11.");
            if (!hw.Nvidia) warn.Add("Without an NVIDIA graphics card Reach runs on the processor only. It works, but answers are slow; at least 32 GB of memory is needed.");
            else if (hw.VramMiB < 6000) warn.Add("This graphics card has under 6 GB. Most of the model runs from system memory, so answers are slower.");
            if (hw.Nvidia) { double dv; if (double.TryParse(hw.Driver, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out dv) && dv < 551.61) warn.Add("The NVIDIA driver is older than 551.61, which CUDA 12.4 needs. Update it from nvidia.com first."); }
            if (hw.RamMiB > 0 && hw.RamMiB < 24 * 1024) warn.Add("This PC has under 24 GB of memory. The model may not fit; 32 GB or more is recommended.");
            if (drive.AvailableFreeSpace < 30L << 30) warn.Add("Less than 30 GB free on " + drive.Name + ". The model alone is 19 GB, Docker's images about 7 GB more.");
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
            tData = Folder(f, O.Data, !repair);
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
            cDocker = new CheckBox { Text = hasDocker ? "Use Docker Desktop (found on this PC) for web search, deep research, page and PDF reading, the browser and the code sandbox" : "Install Docker Desktop for web search, deep research, page and PDF reading, the browser and the code sandbox (recommended; Docker's own installer opens and asks you to accept its licence)", Checked = O.Docker, AutoSize = true, MaximumSize = new Size(790, 0) };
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

        bool CheckOptions()
        {
            O.Home = tHome.Text.Trim(); O.Data = tData.Text.Trim();
            if (!Path.IsPathRooted(O.Home) || !Path.IsPathRooted(O.Data)) { MessageBox.Show(this, "Please choose full folder paths.", Text); return false; }
            if (!repair)
            {
                if (ProgramFiles.Foreign(O.Home)) tHome.Text = O.Home = Path.Combine(O.Home, Prog.Product);   // a folder with other files in it: use one of our own inside
                var wrong = ProgramFiles.Problem(O.Home, O.Data);
                if (wrong != null) { MessageBox.Show(this, wrong, Text); return false; }
            }
            if (tUser != null)
            {
                if (!System.Text.RegularExpressions.Regex.IsMatch(tUser.Text.Trim(), "^[A-Za-z0-9._-]{2,32}$")) { MessageBox.Show(this, "Use 2-32 letters, numbers, dots, dashes or underscores for the user name.", Text); return false; }
                if (tPw.Text.Length < 8 || tPw.Text != tPw2.Text) { MessageBox.Show(this, "The passwords must match and be at least 8 characters.", Text); return false; }
                O.User = tUser.Text.Trim(); O.Password = tPw.Text;
            }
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
            if (O.Docker) f.Controls.Add(Para("After Docker is running, it also downloads the research tools' container images (about 6.5 GB, pinned versions: Local Deep Research, SearXNG, Playwright, Python) and, inside them, a few small Python packages from PyPI (mcp, mcp-server-fetch, pypdf and the sandbox's data libraries)."));
            next.Text = "Install";
            Fill(eng);
        }

        void Fill(Engine eng)
        {
            lv.Items.Clear(); long total = 0;
            foreach (var e in needed)
            {
                var there = eng.AlreadyThere(e);
                var from = there ? "already installed" : e.LocalSource != null ? "your folder" : new Uri(e.Url).Host;
                var it = new ListViewItem(new[] { e.Name, from, e.Size > 0 ? Prog.Human(e.Size) : "about 600 MB", e.Licence });
                lv.Items.Add(it);
                if (!there && e.LocalSource == null) total += e.Size > 0 ? e.Size : 600L << 20;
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
                        var cand = Directory.GetFiles(d.SelectedPath, n, SearchOption.AllDirectories).FirstOrDefault(x => e.Size == 0 || new FileInfo(x).Length == e.Size);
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
            next.Click -= null;
            var eng = new Engine { O = O, Hw = hw, Needed = needed, Cancel = cts.Token };
            eng.Log = s => BeginInvoke((Action)(() => { log.AppendText(s + Environment.NewLine); }));
            DateTime lastUi = DateTime.MinValue;
            eng.Progress = (what, done, total) =>
            {
                if ((DateTime.Now - lastUi).TotalMilliseconds < 200 && done < total) return;
                lastUi = DateTime.Now;
                BeginInvoke((Action)(() => { barText.Text = what + ": " + Prog.Human(done) + (total > 0 ? " of " + Prog.Human(total) : ""); bar.Value = total > 0 ? (int)Math.Min(1000, done * 1000 / total) : 0; }));
            };
            bool firstInstall = !repair;
            Task.Run(() =>
            {
                try
                {
                    eng.Install(firstInstall);
                    BeginInvoke((Action)(() => Done(true, null)));
                }
                catch (OperationCanceledException) { BeginInvoke((Action)(() => Done(false, "Cancelled. Downloads made so far are kept and resume next time."))); }
                catch (Exception e) { BeginInvoke((Action)(() => Done(false, e.Message))); }
            });
        }

        void Done(bool ok, string error)
        {
            page = 4;
            next.Text = "Close"; back.Enabled = false;
            if (ok)
            {
                log.AppendText(Environment.NewLine + "Reach Server is installed." + Environment.NewLine);
                barText.Text = "Done.";
                var start = MessageBox.Show(this, "Reach Server is installed. Start it now? (Start menu: Reach Server > Start Reach.)", Text, MessageBoxButtons.YesNo) == DialogResult.Yes;
                if (start) Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(O.Home, "reach.ps1") + "\" start -Open") { UseShellExecute = true, WindowStyle = ProcessWindowStyle.Minimized });
            }
            else { log.AppendText(Environment.NewLine + "The install stopped: " + error + Environment.NewLine); barText.Text = "Stopped."; }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (page == 3 && cts != null && !cts.IsCancellationRequested)
            {
                if (MessageBox.Show(this, "Stop the install? Downloads made so far are kept.", Text, MessageBoxButtons.YesNo) != DialogResult.Yes) { e.Cancel = true; return; }
                cts.Cancel();
            }
            base.OnFormClosing(e);
        }
    }

    // ======================================================================================== /test
    /// <summary>A quiet install for testing into throwaway folders: no Start menu, desktop, Windows Apps entry,
    /// firewall rule or Docker. Reach-Server-Setup.exe /test /home=DIR /data=DIR [/port=N] [/files=DIR] [/user=NAME]
    /// [/verify]; the account password, when /user is given, is read from the first line of standard input.
    /// Prints the log to standard output (run it with start /wait or from a script).</summary>
    public static class TestInstall
    {
        public static int Run(string[] args)
        {
            Func<string, string> arg = k => args.Where(x => x.StartsWith("/" + k + "=", StringComparison.OrdinalIgnoreCase)).Select(x => x.Substring(k.Length + 2)).FirstOrDefault();
            var O = new Options { Home = arg("home"), Data = arg("data"), Firewall = false, Docker = false, Shortcuts = false, Register = false,
                                  VerifyLoad = args.Contains("/verify"), LinkLocal = true, User = arg("user") };
            if (O.Home == null || O.Data == null) { Console.Error.WriteLine("needs /home= and /data="); return 2; }
            var home = Path.GetFullPath(O.Home);
            var profile = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (home.StartsWith(Path.Combine(profile, "Programs"), StringComparison.OrdinalIgnoreCase)) { Console.Error.WriteLine("test installs never go into the real program folder"); return 2; }
            int port; if (int.TryParse(arg("port") ?? "", out port)) O.GatewayPort = port;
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
                        var c = Directory.GetFiles(files, n, SearchOption.AllDirectories).FirstOrDefault(x => e.Size == 0 || new FileInfo(x).Length == e.Size);
                        if (c != null) { e.LocalSource = c; break; }
                    }
            try
            {
                eng.Install(true);
                if (O.GatewayPort != 8080)   // the test's own ports in its settings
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
                                  GatewayPort = info.ContainsKey("gateway_port") ? Convert.ToInt32(info["gateway_port"]) : 8080 };
            var prev = (string)info["version"];
            var logFile = Path.Combine(O.Data, @"reach-data\update.log");
            Action<string> log = s => { try { File.AppendAllText(logFile, DateTime.Now.ToString("s") + " " + s + Environment.NewLine); } catch { } };
            var result = new Dictionary<string, object> { { "from", prev }, { "to", Prog.Version }, { "at", DateTime.Now.ToString("s") } };
            var hw = Prog.Detect();
            var eng = new Engine { O = O, Hw = hw, Log = log, Cancel = CancellationToken.None };
            eng.Needed = Engine.Choose(Prog.ExternalList(), hw, false);
            var stub = Path.Combine(home, "reach.ps1");
            try
            {
                log("update " + prev + " -> " + Prog.Version + ": preparing");
                eng.Install(false);                       // new version folder and any changed outside files; current.txt -> new
                Restart(stub);
                if (Healthy(O.GatewayPort, healthMinutes)) { result["ok"] = true; log("update to " + Prog.Version + " is running"); Cleanup(home, Prog.Version, prev); }
                else
                {
                    log("the new version didn't answer within " + healthMinutes + " minutes: going back to " + prev);
                    RunStub(stub, "stop", 300000);
                    eng.WriteInstallInfo(prev);
                    Restart(stub);
                    result["ok"] = false; result["error"] = "Reach " + Prog.Version + " didn't start within " + healthMinutes + " minutes, so Reach went back to " + prev + ". See update.log.";
                }
            }
            catch (Exception e)
            {
                log("update failed: " + e.Message);
                try { eng.WriteInstallInfo(prev); } catch { }
                result["ok"] = false; result["error"] = e.Message;
                if (!Healthy(O.GatewayPort, 0)) Restart(stub);
            }
            File.WriteAllText(Path.Combine(O.Data, @"reach-data\update-result.json"), Prog.Js.Serialize(result));
            return result.ContainsKey("ok") && (bool)result["ok"] ? 0 : 1;
        }

        static void RunStub(string stub, string args, int timeoutMs)
        {
            Prog.RunCapture("powershell", "-NoProfile -ExecutionPolicy Bypass -File \"" + stub + "\" " + args, timeoutMs);
        }

        static void Restart(string stub)
        {
            RunStub(stub, "stop", 300000);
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
            int port = info != null && info.ContainsKey("gateway_port") ? Convert.ToInt32(info["gateway_port"]) : 8080;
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
                var menu = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), Prog.Product);
                try { if (Directory.Exists(menu)) Directory.Delete(menu, true); } catch { }
                try { File.Delete(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Reach Server.lnk")); } catch { }
                var left = ProgramFiles.Remove(home);
                if (left != null) MessageBox.Show("Some program files couldn't be removed: " + left, Prog.Product);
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
