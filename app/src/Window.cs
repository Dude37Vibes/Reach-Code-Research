using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ReachCode
{
    /// <summary>The WebView2 files travel inside ReachCode.exe (so an update is still one signed file). The two .NET
    /// parts are loaded straight from the exe, never from disk; the native loader is written beside the app's data and
    /// checked against the copy inside the exe at every start: a changed file is replaced, and if it can't be, the app
    /// refuses to start.</summary>
    public static class WebViewFiles
    {
        public const string RuntimeUrl = "https://developer.microsoft.com/microsoft-edge/webview2/";
        static readonly Dictionary<string, Assembly> loaded = new Dictionary<string, Assembly>(StringComparer.OrdinalIgnoreCase);
        public static string LoaderDir;

        static byte[] Res(string name)
        {
            using (var st = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            {
                if (st == null) return null;
                var ms = new MemoryStream(); st.CopyTo(ms); return ms.ToArray();
            }
        }

        static string Sha(byte[] b) { using (var s = SHA256.Create()) return BitConverter.ToString(s.ComputeHash(b)).Replace("-", ""); }

        /// <summary>Null when ready, otherwise a message for the user.</summary>
        public static string Prepare()
        {
            AppDomain.CurrentDomain.AssemblyResolve += (s, e) =>
            {
                var name = new AssemblyName(e.Name).Name;
                lock (loaded)
                {
                    Assembly a;
                    if (loaded.TryGetValue(name, out a)) return a;
                    var bytes = Res("wv2." + name + ".dll");
                    if (bytes == null) return null;
                    a = Assembly.Load(bytes);
                    loaded[name] = a;
                    return a;
                }
            };
            try
            {
                var want = Res("wv2.WebView2Loader.dll");
                if (want == null) return "This copy of Reach App is incomplete (the WebView2 loader is missing). Download it again from Reach.";
                LoaderDir = Paths.Dir(Path.Combine(Paths.Local, "webview2-loader"));
                var file = Path.Combine(LoaderDir, "WebView2Loader.dll");
                if (!File.Exists(file) || Sha(File.ReadAllBytes(file)) != Sha(want))
                {
                    if (File.Exists(file)) Log.W("WebView2Loader.dll differed from the copy inside the app: replaced");
                    File.WriteAllBytes(file, want);
                }
                if (Sha(File.ReadAllBytes(file)) != Sha(want)) return "Reach App's WebView2 loader file was changed and couldn't be replaced, so Reach App won't start. Restart the PC and try again.";
                return null;
            }
            catch (Exception e) { return "Reach App couldn't prepare its window: " + e.Message; }
        }

        /// <summary>Null when the WebView2 runtime is on this PC, otherwise a message for the user.</summary>
        public static string RuntimeMissing()
        {
            try { return Probe(); }
            catch (Exception e) { Log.W("WebView2 runtime: " + e.Message); return Missing(); }
        }

        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
        static string Probe()
        {
            CoreWebView2Environment.SetLoaderDllFolderPath(LoaderDir);
            try
            {
                var v = CoreWebView2Environment.GetAvailableBrowserVersionString();
                if (string.IsNullOrEmpty(v)) return Missing();
                Log.W("WebView2 runtime " + v);
                return null;
            }
            catch (WebView2RuntimeNotFoundException) { return Missing(); }
        }

        static string Missing()
        {
            return "Reach App needs Microsoft's WebView2 Runtime, which isn't on this PC.\n\n" +
                   "It's a free download from Microsoft (" + RuntimeUrl + "): choose the \"Evergreen Bootstrapper\". " +
                   "Then start Reach App again.\n\nOpen Microsoft's download page now?";
        }
    }

    /// <summary>The app window: the Reach site in an embedded web view. Only the Reach address is shown inside it;
    /// every other address opens in the default browser, so the tool service's secret is never on a foreign page.</summary>
    public class MainWindow
    {
        public Form Form;
        WebView2 view;
        bool ready;
        string bootId;
        string pendingTarget;

        static string BoundsFile { get { return Path.Combine(Paths.Local, "window.json"); } }

        public static MainWindow Create()
        {
            var w = new MainWindow();
            w.Build();
            return w;
        }

        void Build()
        {
            Form = new Form { Text = "Reach App", StartPosition = FormStartPosition.Manual, Size = new Size(1400, 900), MinimumSize = new Size(640, 480) };
            try { Form.Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location); } catch { }
            RestoreBounds();
            view = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = Color.FromArgb(18, 18, 20) };
            Form.Controls.Add(view);
            Form.FormClosing += (s, e) => SaveBounds();
            Form.Load += async (s, e) => await Init();
        }

        void RestoreBounds()
        {
            try
            {
                var d = Json.Obj(File.ReadAllText(BoundsFile));
                var r = new Rectangle(Json.Int(d, "x", 100), Json.Int(d, "y", 60), Json.Int(d, "w", 1400), Json.Int(d, "h", 900));
                if (Screen.AllScreens.Any(sc => sc.WorkingArea.IntersectsWith(r)) && r.Width >= 640 && r.Height >= 480) Form.Bounds = r;
                else Form.StartPosition = FormStartPosition.CenterScreen;
                if (Json.Bool(d, "max", false)) Form.WindowState = FormWindowState.Maximized;
            }
            catch { Form.StartPosition = FormStartPosition.CenterScreen; }
        }

        void SaveBounds()
        {
            try
            {
                var r = Form.WindowState == FormWindowState.Normal ? Form.Bounds : Form.RestoreBounds;
                File.WriteAllText(BoundsFile, Json.Write(Json.D("x", r.X, "y", r.Y, "w", r.Width, "h", r.Height, "max", Form.WindowState == FormWindowState.Maximized)));
            }
            catch { }
        }

        string LocalBase { get { return "http://127.0.0.1:" + App.Svc.Port; } }

        async Task Init()
        {
            try
            {
                // the page's own profile: under the app's data folder (REACH_CODE_HOME in tests), never the user's Edge profile
                var data = Paths.Dir(Path.Combine(Paths.Local, "webview"));
                var opts = new CoreWebView2EnvironmentOptions();
                if (Paths.TestHome) opts.AdditionalBrowserArguments = "--remote-debugging-port=" + App.TestDevtoolsPort + " --remote-allow-origins=http://127.0.0.1:" + App.TestDevtoolsPort;
                var env = await CoreWebView2Environment.CreateAsync(null, data, opts);
                await view.EnsureCoreWebView2Async(env);
                var core = view.CoreWebView2;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.AreDevToolsEnabled = Paths.TestHome;
                core.Settings.IsGeneralAutofillEnabled = false;
                core.Settings.IsPasswordAutosaveEnabled = false;
                core.NavigationStarting += OnNavigationStarting;
                core.NewWindowRequested += (s, e) => { e.Handled = true; OpenOutside(e.Uri); };
                core.NavigationCompleted += OnNavigationCompleted;
                core.DocumentTitleChanged += (s, e) => { var t = core.DocumentTitle; Form.Text = string.IsNullOrEmpty(t) || t.StartsWith("http") ? "Reach App" : t + " - Reach App"; };
                ready = true;
                if (App.Server == null) ShowLocal("setup");
                else await GoToReachAsync();
            }
            catch (Exception e)
            {
                Log.W("window: " + e);
                MessageBox.Show("Reach App couldn't open its window: " + e.Message, "Reach App", MessageBoxButtons.OK, MessageBoxIcon.Error);
                App.Quit();
            }
        }

        /// <summary>Runs before the page's own scripts, in every document of the view. It tells the Reach page where the
        /// tool service is, only when the document's own address is the Reach address, and adds the service to the page's
        /// tool servers (an entry Reach's account sync leaves out, see reach.js).</summary>
        string BootScript()
        {
            var origin = App.Origin ?? "";
            var info = Json.Write(Json.D("port", App.Svc.Port, "secret", App.ServiceSecret, "version", App.Version, "origin", origin, "addons", Addons.Offers()));
            return "(function(){try{if(location.origin!==" + Json.Write(origin) + ")return;" +
                   "var I=" + info + ";Object.defineProperty(window,'__REACH_CODE',{value:Object.freeze(I),writable:false,configurable:false});" +
                   "var c=JSON.parse(localStorage.getItem('LlamaUi.config')||'{}');if(!c||typeof c!=='object')c={};" +
                   "var L=[];try{L=JSON.parse(c.mcpServers||'[]');}catch(e){}if(!Array.isArray(L))L=[];" +
                   "L=L.filter(function(s){return s&&s.id!=='reach-code-pc';});" +
                   "L.push({id:'reach-code-pc',name:'reach-code-pc',displayName:'Reach App (this PC)',url:'http://127.0.0.1:'+I.port+'/mcp'," +
                   "enabled:true,useProxy:false,headers:JSON.stringify({'X-Reach-Code-Secret':I.secret})});" +
                   "c.mcpServers=JSON.stringify(L);localStorage.setItem('LlamaUi.config',JSON.stringify(c));" +
                   // the app shows its own approval cards (with the exact command or diff), so the page doesn't ask a second time
                   "var T=" + Json.Write(CodeService.ListedTools()) + ",A=JSON.parse(localStorage.getItem('LlamaUi.alwaysAllowedTools')||'[]');if(!Array.isArray(A))A=[];" +
                   "for(var i=0;i<T.length;i++){var k='mcp-reach-code-pc:'+T[i];if(A.indexOf(k)<0)A.push(k);}localStorage.setItem('LlamaUi.alwaysAllowedTools',JSON.stringify(A));" +
                   "}catch(e){console.warn('[reach code] boot',e);}})();";
        }

        bool IsReach(string uri)
        {
            var o = App.Origin;
            if (o == null || uri == null) return false;
            return uri.Equals(o, StringComparison.OrdinalIgnoreCase) || uri.StartsWith(o + "/", StringComparison.OrdinalIgnoreCase);
        }
        bool IsLocal(string uri) { return uri != null && uri.StartsWith(LocalBase + "/", StringComparison.OrdinalIgnoreCase); }

        void OnNavigationStarting(object s, CoreWebView2NavigationStartingEventArgs e)
        {
            var u = e.Uri ?? "";
            if (IsReach(u) || IsLocal(u) || u.StartsWith("about:", StringComparison.OrdinalIgnoreCase) || u.StartsWith("data:", StringComparison.OrdinalIgnoreCase)) return;
            e.Cancel = true;                 // links to other sites open in the default browser
            OpenOutside(u);
        }

        static void OpenOutside(string u)
        {
            // a test copy never opens the user's real browser: it notes the address instead
            if (Paths.TestHome) { try { File.AppendAllText(Path.Combine(Paths.Local, "opened-outside.txt"), u + "\n"); } catch { } return; }
            if (u != null && (u.StartsWith("http://", StringComparison.OrdinalIgnoreCase) || u.StartsWith("https://", StringComparison.OrdinalIgnoreCase)))
                try { Process.Start(u); } catch (Exception ex) { Log.W("open outside: " + ex.Message); }
        }

        async void OnNavigationCompleted(object s, CoreWebView2NavigationCompletedEventArgs e)
        {
            var u = view.CoreWebView2.Source ?? "";
            if (!e.IsSuccess && IsReach(pendingTarget ?? u) && e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
            {
                Log.W("Reach didn't load: " + e.WebErrorStatus);
                ShowLocal("offline");
                return;
            }
            if (e.IsSuccess && IsReach(u)) await SyncCookie();
        }

        /// <summary>The page's sign-in is kept by the app too (for update checks, and so an update keeps you signed in).</summary>
        async Task SyncCookie()
        {
            try
            {
                var list = await view.CoreWebView2.CookieManager.GetCookiesAsync(App.Origin);
                var c = list.FirstOrDefault(x => x.Name == "reach_session");
                App.Client.SetCookieValue(c == null ? null : c.Value);
            }
            catch (Exception e) { Log.W("cookie sync: " + e.Message); }
        }

        void SetCookieFromApp()
        {
            var v = App.Client.CookieValue;
            if (string.IsNullOrEmpty(v) || App.Origin == null) return;
            var host = new Uri(App.Origin).Host;
            var cm = view.CoreWebView2.CookieManager;
            var ck = cm.CreateCookie("reach_session", v, host, "/");
            ck.IsHttpOnly = true;
            ck.SameSite = CoreWebView2CookieSameSiteKind.Lax;
            cm.AddOrUpdateCookie(ck);
        }

        public void GoToReach()
        {
            if (Form.InvokeRequired) { Form.BeginInvoke(new Action(GoToReach)); return; }
            var t = GoToReachAsync();
        }

        async Task GoToReachAsync()
        {
            if (!ready) return;
            var server = App.Server;
            bool up = await Task.Run(() => App.Reachable(server));
            if (!up) { ShowLocal("offline"); return; }
            // the boot script names the Reach address: refresh it when the address changes
            if (bootId != null) view.CoreWebView2.RemoveScriptToExecuteOnDocumentCreated(bootId);
            bootId = await view.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync(BootScript());
            SetCookieFromApp();
            pendingTarget = server.TrimEnd('/') + "/";
            view.CoreWebView2.Navigate(pendingTarget);
        }

        public void ShowLocal(string page)
        {
            if (Form.InvokeRequired) { Form.BeginInvoke(new Action<string>(ShowLocal), page); return; }
            if (!ready) return;
            pendingTarget = null;
            view.CoreWebView2.Navigate(LocalBase + "/" + page + "?k=" + App.Svc.Key);
        }

        /// <summary>The project folder picker, on the window's thread, owned by the window.</summary>
        public string PickFolder(string start)
        {
            if (Form.InvokeRequired) return (string)Form.Invoke(new Func<string, string>(PickFolder), start);
            using (var dlg = new FolderBrowserDialog { Description = "Choose the project folder for Reach App", ShowNewFolderButton = true })
            {
                if (!string.IsNullOrEmpty(start) && Directory.Exists(start)) dlg.SelectedPath = start;
                return dlg.ShowDialog(Form) == DialogResult.OK ? dlg.SelectedPath : null;
            }
        }
    }
}
