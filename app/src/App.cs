using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Reach App")]
[assembly: AssemblyProduct("Reach App")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace ReachCode
{
    /// <summary>Reach App: one window showing the Reach site (the same page as in a browser), plus a tool service
    /// on 127.0.0.1 that only the Research/Code chats inside this window can use (files, search and commands on this PC).</summary>
    public static class App
    {
        public const string Version = "1.0.0";
        public static HttpServer Svc;                 // local pages (first run, offline) and the tool service
        public static ServerClient Client;
        public static CodeService Code;
        static NotifyIcon tray;
        public static string ServiceSecret;                // per start: the page sends it with every tool-service call

        [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

        [STAThread]
        public static int Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            var exe = Assembly.GetExecutingAssembly().Location;
            if (args.Contains("--uninstall")) return Uninstall();
            bool portable = args.Contains("--portable") || File.Exists(Path.Combine(Path.GetDirectoryName(exe), "portable.txt"));
            if (!portable && !string.Equals(Path.GetDirectoryName(exe), Paths.Install, StringComparison.OrdinalIgnoreCase)) return Install(exe);

            int ai = Array.IndexOf(args, "--after-update");
            afterUpdate = ai >= 0;
            if (afterUpdate)
            {
                int pid;
                if (ai + 1 < args.Length && int.TryParse(args[ai + 1], out pid))
                    try { Process.GetProcessById(pid).WaitForExit(30000); } catch { }
                ThreadPool.QueueUserWorkItem(_ =>
                {
                    for (int i = 0; i < 20; i++) { try { if (File.Exists(exe + ".old")) File.Delete(exe + ".old"); break; } catch { Thread.Sleep(1000); } }
                });
            }

            bool created;
            // a test copy (REACH_CODE_HOME) has its own lock, so it never hands off to, or blocks, the user's own copy
            var lockName = "ReachCode-" + Environment.UserName + (Paths.TestHome ? "-test-" + Paths.Home.ToLowerInvariant().GetHashCode().ToString("x8") : "");
            var mutex = new Mutex(true, lockName, out created);
            var showFile = ShowFile;
            if (!created)
            {
                try { File.WriteAllText(showFile, DateTime.Now.Ticks.ToString()); } catch { }   // the running copy brings its window forward
                return 0;
            }
            if (Asked(showFile) == "quit") try { File.Delete(showFile); } catch { }   // was meant for an earlier copy
            Log.W("Reach App " + Version + " starting" + (afterUpdate ? " (just updated)" : ""));

            var why = WebViewFiles.Prepare();
            if (why != null) { MessageBox.Show(why, "Reach App", MessageBoxButtons.OK, MessageBoxIcon.Error); return 4; }
            var missing = WebViewFiles.RuntimeMissing();
            if (missing != null)
            {
                if (MessageBox.Show(missing, "Reach App", MessageBoxButtons.OKCancel, MessageBoxIcon.Information) == DialogResult.OK)
                    try { Process.Start(WebViewFiles.RuntimeUrl); } catch { }
                return 5;
            }

            Client = ServerClient.LoadSaved();
            ServiceSecret = Text.RandomId(24);
            Code = new CodeService();
            Svc = new HttpServer { Key = Text.RandomId(16) };
            Svc.Handler = Route;
            Svc.ServiceOrigin = () => Origin;
            Svc.ServiceSecret = () => ServiceSecret;
            Svc.Start();
            var runFile = Path.Combine(Paths.Local, "running.txt");
            // tests only (REACH_CODE_HOME): where the local pages and the window's debugging port are, so a script can
            // drive the window. A normal install writes nothing here and opens no debugging port.
            if (Paths.TestHome) File.WriteAllText(runFile, "http://127.0.0.1:" + Svc.Port + "/?k=" + Svc.Key + "\ndevtools=" + TestDevtoolsPort + "\npid=" + Process.GetCurrentProcess().Id);
            else try { File.Delete(runFile); } catch { }

            tray = new NotifyIcon { Text = "Reach App", Visible = true };
            try { tray.Icon = Icon.ExtractAssociatedIcon(exe); } catch { tray.Icon = SystemIcons.Application; }
            var menu = new ContextMenu();
            menu.MenuItems.Add("Open Reach App", (s, e) => ShowWindow());
            menu.MenuItems.Add("Quit", (s, e) => Quit());
            tray.ContextMenu = menu;
            tray.DoubleClick += (s, e) => ShowWindow();

            var timer = new System.Windows.Forms.Timer { Interval = 2000 };
            long shown = 0;
            timer.Tick += (s, e) =>
            {
                if (Asked(showFile) == "quit") { Quit(); return; }
                try { long t; if (File.Exists(showFile) && long.TryParse(File.ReadAllText(showFile), out t) && t != shown) { shown = t; ShowWindow(); } } catch { }
                UpdateTick();
            };
            timer.Start();
            RunWindow();
            GC.KeepAlive(mutex);
            return 0;
        }

        // Kept apart so the WebView2 types are only loaded after WebViewFiles.Prepare() has set up where they come from.
        [MethodImpl(MethodImplOptions.NoInlining)]
        static void RunWindow()
        {
            Window = MainWindow.Create();
            Application.Run(Window.Form);
            Quit();
        }

        public static MainWindow Window;
        public const int TestDevtoolsPort = 18099;
        public static void ShowWindow()
        {
            if (Window == null) return;
            var f = Window.Form;
            if (f.InvokeRequired) { f.BeginInvoke(new Action(ShowWindow)); return; }
            f.Show();
            if (f.WindowState == FormWindowState.Minimized) f.WindowState = FormWindowState.Normal;
            f.Activate();
        }

        public static void Quit(bool forUpdate = false)
        {
            if (Paths.TestHome && !forUpdate) try { File.Delete(Path.Combine(Paths.Local, "running.txt")); } catch { }
            try { Code.StopAll(); } catch { }
            Tools.StopAllBackground();
            if (tray != null) tray.Visible = false;
            Application.ExitThread();
            Environment.Exit(0);
        }

        // ---------------- server address (first run) ----------------
        public static string Server { get { return Client.Server; } }
        public static string Origin { get { try { var u = new Uri(Client.Server); return u.Scheme + "://" + u.Authority; } catch { return null; } } }

        /// <summary>True when the Reach site answers (any HTTP answer counts; only a failed connection doesn't).</summary>
        public static bool Reachable(string server)
        {
            try
            {
                var r = (System.Net.HttpWebRequest)System.Net.WebRequest.Create(server.TrimEnd('/') + "/reach/login");
                r.Timeout = 4000; r.ReadWriteTimeout = 4000; r.Proxy = null; r.AllowAutoRedirect = false;
                using (r.GetResponse()) return true;
            }
            catch (System.Net.WebException e) { return e.Response != null; }
            catch { return false; }
        }

        // ---------------- updates ----------------
        // At start and every few hours the app reads the latest release of Reach's GitHub repository (only that
        // repository, over HTTPS). A newer Reach App is downloaded, checked against the size and SHA-256 in the
        // release's manifest.json, and installed when no command is running: the app restarts and opens the same Reach
        // address again. Settings > Updates: automatic (default), ask first, or off.
        static bool afterUpdate;
        static string updState = "", updVersion, updFile, updError;
        static DateTime updLastCheck = DateTime.MinValue;
        static volatile bool updChecking, updApproved;
        static bool Installed { get { return string.Equals(Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location), Paths.Install, StringComparison.OrdinalIgnoreCase); } }
        public static string UpdateState { get { return updState; } }
        public static string UpdateError { get { return updError; } }
        public static string UpdateVersion { get { return updVersion; } }
        /// <summary>auto, ask or off, from Settings.</summary>
        public static string UpdateMode
        {
            get { try { var f = Path.Combine(Paths.Roaming, "update-mode.txt"); var m = File.Exists(f) ? File.ReadAllText(f).Trim() : "auto"; return m == "ask" || m == "off" ? m : "auto"; } catch { return "auto"; } }
            set { File.WriteAllText(Path.Combine(Paths.Roaming, "update-mode.txt"), value == "ask" || value == "off" ? value : "auto"); }
        }

        static void UpdateTick()
        {
            if (UpdateMode == "off") return;
            if (!updChecking && updState != "ready" && updState != "installing" && (DateTime.Now - updLastCheck).TotalHours >= 3)
            {
                updLastCheck = DateTime.Now;
                updChecking = true;
                ThreadPool.QueueUserWorkItem(_ => { try { CheckForUpdate(); } finally { updChecking = false; } });
            }
            // never in the middle of a reply, also not between two of its tool calls; "Install now" only waits for the reply to end
            if (updState == "ready" && (updApproved ? Code.IdleFor(TimeSpan.FromSeconds(15)) : UpdateMode == "auto" && Code.IdleFor(TimeSpan.FromMinutes(5)))) ApplyUpdate();
        }

        public static void CheckNow() { updLastCheck = DateTime.MinValue; }
        /// <summary>"Install now" in ask-first mode.</summary>
        public static void ApproveUpdate() { updApproved = true; }

        static void SetUpd(string state, string error = null)
        {
            updState = state; updError = error;
            if (error != null) Log.W("update: " + state + ": " + error);
        }

        static void CheckForUpdate()
        {
            try
            {
                var rel = ReachShared.Release.Latest();
                try { Addons.FromRelease(rel, Version, UpdateMode == "auto"); } catch (Exception e) { Log.W("add-ons: " + e.Message); }
                if (rel.App == null || ReachShared.Release.CompareVersions(rel.Version, Version) <= 0) { if (updState != "") SetUpd(""); return; }
                updVersion = rel.Version;
                if (!Installed) { SetUpd("available"); return; }   // portable copies are updated by hand
                SetUpd("downloading");
                var dir = Paths.Dir(Path.Combine(Paths.Local, "update"));
                var dest = Path.Combine(dir, "ReachApp-" + rel.Version + ".exe");
                if (!File.Exists(dest) || ReachShared.Release.FileSha256(dest) != rel.App.Sha256)
                    ReachShared.Release.Download(rel.App.Url, dest, rel.App.Size, rel.App.Sha256, ReachShared.Release.GitHub, null, CancellationToken.None);
                foreach (var old in Directory.GetFiles(dir, "ReachApp-*.exe")) if (!string.Equals(old, dest, StringComparison.OrdinalIgnoreCase)) try { File.Delete(old); } catch { }
                updFile = dest;
                SetUpd("ready");
            }
            catch (Exception e) { Log.W("update check: " + e.Message); SetUpd("failed", e.Message); }
        }

        /// <summary>Puts the new program in place of the running one. It is copied beside it first, so a full disk or a locked
        /// file leaves the old one as it was; after that only names change.</summary>
        internal static void SwapExe(string exe, string newFile)
        {
            string old = exe + ".old", next = exe + ".new";
            try
            {
                File.Copy(newFile, next, true);
                if (File.Exists(old)) File.Delete(old);
                File.Move(exe, old);   // Windows lets a running program be renamed, not overwritten
                try { File.Move(next, exe); }
                catch
                {
                    if (File.Exists(exe)) File.Delete(exe);
                    File.Move(old, exe);
                    throw;
                }
            }
            catch { try { File.Delete(next); } catch { } throw; }
        }

        static void ApplyUpdate()
        {
            var exe = Assembly.GetExecutingAssembly().Location;
            try
            {
                SetUpd("installing");
                Log.W("installing update " + updVersion);
                SwapExe(exe, updFile);
                if (!Paths.TestHome) try { using (var k = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReachCode")) k.SetValue("DisplayVersion", updVersion); } catch { }
                Process.Start(new ProcessStartInfo(exe, "--after-update " + Process.GetCurrentProcess().Id) { UseShellExecute = true });
                Thread.Sleep(300);
                Quit(true);
            }
            catch (Exception e)
            {
                Log.W("update install: " + e.Message);
                SetUpd("failed", "Could not install the update: " + e.Message);
                updLastCheck = DateTime.Now;
            }
        }

        // ---------------- install / uninstall ----------------
        static int Install(string exe)
        {
            if (!Paths.TestHome)
            {
                var ok = MessageBox.Show("Install Reach App for " + Environment.UserName + " on this PC?\n\nIt is installed in your user folder (no administrator rights needed), " +
                                         "with shortcuts on the desktop and in the Start menu.", "Reach App Setup", MessageBoxButtons.OKCancel, MessageBoxIcon.Information);
                if (ok != DialogResult.OK) return 1;
            }
            try
            {
                foreach (var p in Process.GetProcessesByName("ReachCode"))
                {
                    if (p.Id == Process.GetCurrentProcess().Id) continue;
                    if (Paths.TestHome)   // a test install stops only a copy running from its own program folder
                    {
                        string where = null;
                        try { where = Path.GetDirectoryName(p.MainModule.FileName); } catch { }
                        if (!string.Equals(where, Paths.Install, StringComparison.OrdinalIgnoreCase)) continue;
                    }
                    try { p.Kill(); p.WaitForExit(5000); } catch { }
                }
                Directory.CreateDirectory(Paths.Install);
                var target = Path.Combine(Paths.Install, "ReachCode.exe");
                File.Copy(exe, target, true);
                if (Paths.TestHome) { Log.W("test install in " + Paths.Install + " (REACH_CODE_HOME): no shortcuts, no uninstall entry"); Process.Start(target); return 0; }
                Shortcut(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Reach App.lnk"), target);
                var startDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Reach App");
                Directory.CreateDirectory(startDir);
                Shortcut(Path.Combine(startDir, "Reach App.lnk"), target);
                using (var k = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReachCode"))
                {
                    k.SetValue("DisplayName", "Reach App");
                    k.SetValue("DisplayVersion", Version);
                    k.SetValue("Publisher", "Reach");
                    k.SetValue("DisplayIcon", target);
                    k.SetValue("InstallLocation", Paths.Install);
                    k.SetValue("UninstallString", "\"" + target + "\" --uninstall");
                    k.SetValue("NoModify", 1);
                    k.SetValue("NoRepair", 1);
                }
                Process.Start(target);
                return 0;
            }
            catch (Exception e)
            {
                MessageBox.Show("Setup could not finish: " + e.Message, "Reach App Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 2;
            }
        }

        static void Shortcut(string lnk, string target)
        {
            var t = Type.GetTypeFromProgID("WScript.Shell");
            var sh = Activator.CreateInstance(t);
            var sc = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, sh, new object[] { lnk });
            var st = sc.GetType();
            st.InvokeMember("TargetPath", BindingFlags.SetProperty, null, sc, new object[] { target });
            st.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, sc, new object[] { Path.GetDirectoryName(target) });
            st.InvokeMember("IconLocation", BindingFlags.SetProperty, null, sc, new object[] { target + ",0" });
            st.InvokeMember("Description", BindingFlags.SetProperty, null, sc, new object[] { "Reach App" });
            st.InvokeMember("Save", BindingFlags.InvokeMethod, null, sc, null);
        }

        static string ShowFile { get { return Path.Combine(Paths.Local, "show.txt"); } }
        static string Asked(string file) { try { return File.Exists(file) ? File.ReadAllText(file).Trim() : ""; } catch { return ""; } }

        /// <summary>Ends the other copies of this app that run from its own program folder.</summary>
        internal static void StopCopies(string folder)
        {
            int me = Process.GetCurrentProcess().Id;
            foreach (var p in Process.GetProcesses())
                try
                {
                    if (p.Id == me || !p.ProcessName.StartsWith("Reach", StringComparison.OrdinalIgnoreCase)) continue;
                    if (!p.MainModule.FileName.StartsWith(folder.TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase)) continue;
                    // asked first, so it ends its commands itself; it alone is ended otherwise, never a program the user still has open in it
                    File.WriteAllText(ShowFile, "quit");
                    if (!p.WaitForExit(8000)) { p.Kill(); p.WaitForExit(5000); }
                }
                catch { }   // already gone, or not ours to look at
            try { File.Delete(ShowFile); } catch { }
        }

        /// <summary>A running program can't delete its own file: a hidden command tries for half a minute after it exits.</summary>
        internal static void RemoveLater(string folder)
        {
            Process.Start(new ProcessStartInfo("cmd.exe", "/d /c for /l %i in (1,1,30) do @if exist \"" + folder + "\" (ping -n 2 127.0.0.1 >nul & rmdir /s /q \"" + folder + "\")")
                { CreateNoWindow = true, UseShellExecute = false, WorkingDirectory = Environment.SystemDirectory });
        }

        static int Uninstall()
        {
            if (Paths.TestHome)   // a test uninstall removes only its own program folder, inside REACH_CODE_HOME
            {
                if (!Paths.Install.StartsWith(Paths.Home + "\\", StringComparison.OrdinalIgnoreCase)) return 3;
                StopCopies(Paths.Install);
                RemoveLater(Paths.Install);
                return 0;
            }
            if (MessageBox.Show("Remove Reach App from this PC?\n\nYour sessions stay saved in your Reach account.", "Reach App", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return 1;
            try { File.Delete(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Reach App.lnk")); } catch { }
            try { Directory.Delete(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Reach App"), true); } catch { }
            try { Registry.CurrentUser.DeleteSubKeyTree(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReachCode", false); } catch { }
            StopCopies(Paths.Install);
            MessageBox.Show("Reach App was removed.", "Reach App");
            RemoveLater(Paths.Install);   // last: this program has to be closed for its own file to go
            return 0;
        }

        // ---------------- folder picker ----------------
        static string PickFolder(string start)
        {
            string result = null;
            var t = new Thread(() =>
            {
                using (var owner = new Form { TopMost = true, ShowInTaskbar = false, Width = 0, Height = 0, StartPosition = FormStartPosition.CenterScreen })
                using (var dlg = new FolderBrowserDialog { Description = "Choose the project folder for Reach App", ShowNewFolderButton = true })
                {
                    if (!string.IsNullOrEmpty(start) && Directory.Exists(start)) dlg.SelectedPath = start;
                    owner.Show();
                    owner.Activate();
                    if (dlg.ShowDialog(owner) == DialogResult.OK) result = dlg.SelectedPath;
                }
            });
            t.SetApartmentState(ApartmentState.STA);
            t.Start();
            t.Join();
            return result;
        }

        static List<string> Recent()
        {
            try { return Json.Arr(Json.Obj(File.ReadAllText(Path.Combine(Paths.Roaming, "recent.json"))), "projects").Select(x => Convert.ToString(x)).Where(Directory.Exists).ToList(); }
            catch { return new List<string>(); }
        }

        static void AddRecent(string p)
        {
            var list = Recent();
            list.RemoveAll(x => string.Equals(x, p, StringComparison.OrdinalIgnoreCase));
            list.Insert(0, p);
            File.WriteAllText(Path.Combine(Paths.Roaming, "recent.json"), Json.Write(Json.D("projects", list.Take(12).ToList())));
        }

        // ---------------- local pages and the tool service ----------------
        static Response Static(string name, string type)
        {
            using (var st = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            {
                if (st == null) return new Response { Status = 404, ContentType = "text/plain", Body = Encoding.UTF8.GetBytes("not found") };
                var ms = new MemoryStream(); st.CopyTo(ms);
                return new Response { ContentType = type, Body = ms.ToArray() };
            }
        }

        static Response Route(Request r)
        {
            if (r.Path == "/mcp" || r.Path.StartsWith("/rc/")) return Code.Handle(r);
            var b = Json.Obj(r.Body) ?? new Dictionary<string, object>();
            switch (r.Path)
            {
                case "/": case "/setup": case "/offline": return Static("ui.local.html", "text/html; charset=utf-8");
                case "/icon.png": return Static("brand.icon.png", "image/png");
                case "/wordmark.png": return Static("brand.wordmark.png", "image/png");
                case "/api/state":
                    return Response.JsonOf(Json.D("server", Client.Server, "version", Version, "page", r.Q("page") ?? ""));
                case "/api/server":
                    {
                        var s = ServerClient.NormalizeServer(Json.Str(b, "server", ""));
                        if (!Reachable(s)) return Response.JsonOf(Json.D("ok", false, "error", "Reach didn't answer at " + s + ". Check the address and that Reach is running."));
                        Client.SetServer(s);
                        Window.GoToReach();
                        return Response.JsonOf(Json.D("ok", true));
                    }
                case "/api/retry":
                    if (Server != null && Reachable(Server)) { Window.GoToReach(); return Response.JsonOf(Json.D("ok", true)); }
                    return Response.JsonOf(Json.D("ok", false, "error", "Reach still doesn't answer at " + (Server ?? "(no address)") + "."));
                case "/api/changeServer":
                    Window.ShowLocal("setup");
                    return Response.JsonOf(Json.D("ok", true));
            }
            return new Response { Status = 404, ContentType = "text/plain", Body = Encoding.UTF8.GetBytes("not found") };
        }
    }
}
