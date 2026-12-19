using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReachCode
{
    /// <summary>
    /// Code navigation for Python (an optional add-on): where a name is defined, where it is used, and problems in a file, from
    /// a language server (ty) that understands the code, not only its text. The server runs on this PC, reads the project and
    /// changes nothing. One runs per project folder; it starts with the first question and stops after ten unused minutes or
    /// with the app.
    /// </summary>
    public static class CodeNav
    {
        public const string Id = "python-navigation";
        public static readonly string[] ToolNames = { "code_definition", "code_references", "code_problems" };
        const int MaxFiles = 20000, MaxShown = 60;
        static readonly TimeSpan Unused = TimeSpan.FromMinutes(10);
        static readonly object L = new object();
        static readonly Dictionary<string, Server> servers = new Dictionary<string, Server>(StringComparer.OrdinalIgnoreCase);
        static readonly Timer sweep = new Timer(_ => Sweep(false), null, 60000, 60000);
        static readonly string[] Kinds = { "", "file", "module", "namespace", "package", "class", "method", "property", "field", "constructor", "enum", "interface", "function", "variable", "constant" };

        static CodeNav() { AppDomain.CurrentDomain.ProcessExit += (s, e) => Sweep(true); }

        static string Program { get { return Path.Combine(Addons.Folder(Id), "ty.exe"); } }

        public static void Sweep(bool all)
        {
            lock (L)
                foreach (var k in servers.Keys.ToList())
                    if (all || servers[k].Dead || DateTime.UtcNow - servers[k].Used > Unused) { servers[k].Stop(); servers.Remove(k); }
        }

        public static ToolResult Call(string tool, Dictionary<string, object> a, string project, Func<bool> cancelled)
        {
            if (!Addons.Installed(Id) || !File.Exists(Program)) return ToolResult.Err("Code navigation for Python isn't installed. The user can install it with the Reach App button at the top of the chat. Until then use grep.");
            try
            {
                Server s;
                lock (L)
                {
                    if (!servers.TryGetValue(project, out s) || s.Dead) { if (s != null) s.Stop(); servers[project] = s = new Server(Program, project); }
                    s.Used = DateTime.UtcNow;
                }
                lock (s)        // one question at a time
                {
                    s.Ready(cancelled);
                    if (tool == "code_problems") return Problems(s, Json.Str(a, "path", ""), project, cancelled);
                    return Find(s, tool == "code_references", a, project, cancelled);
                }
            }
            catch (OperationCanceledException) { return ToolResult.Err("Stopped by the user."); }
            catch (Exception e) { Log.W("code navigation: " + e.Message); return ToolResult.Err("The language server didn't answer (" + e.Message + "). Use grep instead."); }
        }

        /// <summary>A text search for one Python name: its result also gets the exact answer, so it helps whichever tool was chosen.
        /// With one definition the code that uses it; with several, where each is, to ask about the right one.</summary>
        public static void AddTo(Dictionary<string, object> args, ToolResult r, string project, Func<bool> cancelled)
        {
            if (r.IsError || !Addons.Installed(Id) || !Regex.IsMatch(r.Text, @"\.pyi?:\d+: ")) return;
            var m = Regex.Match(Json.Str(args, "pattern", ""), @"^(?:\\b)?(?:(?:async )?(?:def|class)\s+)?([A-Za-z_]\w{2,}(?:\\?\.[A-Za-z_]\w*)?)(?:\\b)?(?:\\s[*+]?)?(?:\\?\(|\[\(\])?$");
            if (!m.Success) return;
            var symbol = m.Groups[1].Value.Replace("\\", "");
            var sw = Stopwatch.StartNew();
            Func<bool> late = () => cancelled() || sw.ElapsedMilliseconds > 6000;       // an extra, so it never holds the search up for long
            var found = Call("code_definition", Json.D("symbol", symbol), project, late);
            if (found.IsError || !found.Text.StartsWith("Defined at:")) return;
            int places = found.Text.Split('\n').Count(l => l.StartsWith("- "));
            if (places > 1)
            {
                r.Text += "\n\n[" + places + " different things in this project are called " + symbol + ". For the uses of one of them, call code_references with path and line from this list, or symbol \"file.name\" or \"Class.name\":]\n" + Text.Cap(found.Text.Substring(found.Text.IndexOf('\n') + 1), 1500);
                return;
            }
            var uses = Call("code_references", Json.D("symbol", symbol), project, late);
            if (!uses.IsError) r.Text += "\n\n[From code_references, which reads the code and leaves out comments, text and other things with this name:]\n" + Text.Cap(uses.Text, 3000);
        }

        static ToolResult Problems(Server s, string given, string project, Func<bool> cancelled)
        {
            var path = Tools.Resolve(given, project);
            if (!File.Exists(path)) return ToolResult.Err("No such file: " + path);
            if (!IsPython(path)) return ToolResult.Err("Only Python files (.py, .pyi).");
            s.Open(path);
            var r = s.Ask("textDocument/diagnostic", Json.D("textDocument", Json.D("uri", Uri(path))), cancelled) as Dictionary<string, object>;
            var items = (r == null ? new List<object>() : Json.Arr(r, "items")).OfType<Dictionary<string, object>>().ToList();
            if (items.Count == 0) return ToolResult.Ok("No problems found in " + Tools.Rel(path, project) + ". That covers names, imports and types; it doesn't replace running the tests.");
            var names = new[] { "", "error", "warning", "note", "hint" };
            var lines = items.OrderBy(i => Json.Int(i, "severity", 1)).Take(MaxShown).Select(i =>
                "- line " + (Line(Json.Sub(i, "range")) + 1) + ", " + names[Math.Max(0, Math.Min(4, Json.Int(i, "severity", 1)))] + ": " + Json.Str(i, "message", "").Replace("\n", " ") + " [" + Json.Str(i, "code", "") + "]");
            return ToolResult.Ok(Tools.Rel(path, project) + ": " + items.Count + " found\n" + string.Join("\n", lines) + "\n[Read from the code without running it. Complaints about types can be harmless in code that works; unknown names and attributes seldom are.]");
        }

        static ToolResult Find(Server s, bool references, Dictionary<string, object> a, string project, Func<bool> cancelled)
        {
            var symbol = Json.Str(a, "symbol", "").Trim();
            if (symbol.Length == 0) return ToolResult.Err("Give the name to look for in symbol.");
            var name = symbol.Split('.').Last();
            var given = Json.Str(a, "path", "");
            var start = new List<Place>();
            if (given.Length > 0)
            {
                var path = Tools.Resolve(given, project);
                if (!File.Exists(path)) return ToolResult.Err("No such file: " + path);
                if (!IsPython(path)) return ToolResult.Err("Only Python files (.py, .pyi).");
                var lines = File.ReadAllLines(path);
                int line = Json.Int(a, "line", 0);
                var word = new Regex(@"(?<!\w)" + Regex.Escape(name) + @"(?!\w)");
                if (line > lines.Length) return ToolResult.Err(Tools.Rel(path, project) + " has only " + lines.Length + " lines.");
                int at = line > 0 ? line - 1 : Array.FindIndex(lines, l => word.IsMatch(l));
                if (at < 0 || !word.IsMatch(lines[at])) return ToolResult.Err("\"" + name + "\" is not " + (line > 0 ? "on line " + line : "") + " in " + Tools.Rel(path, project) + ".");
                s.Open(path);
                start.Add(new Place { File = path, Line = at, Column = word.Match(lines[at]).Index });
            }
            else
            {
                var found = (s.Ask("workspace/symbol", Json.D("query", name), cancelled) as System.Collections.IEnumerable ?? new object[0]).OfType<Dictionary<string, object>>()
                    .Where(x => Json.Str(x, "name", "").Split('.').Last() == name).ToList();
                var owner = symbol.Contains(".") ? symbol.Split('.')[symbol.Split('.').Length - 2] : null;
                foreach (var x in found)
                {
                    var p = Of(Json.Sub(x, "location"));
                    if (p == null) continue;
                    int k = Json.Int(x, "kind", 0);
                    p.Note = (k > 0 && k < Kinds.Length ? Kinds[k] : "") + (Json.Str(x, "containerName", "").Length > 0 ? " in " + Json.Str(x, "containerName", "") : "");
                    var text = p.Text();                        // some servers give the start of the whole definition, not of the name
                    var m = Regex.Match(text.Length > p.Column ? text.Substring(p.Column) : "", @"(?<!\w)" + Regex.Escape(name) + @"(?!\w)");
                    if (m.Success) p.Column += m.Index;
                    start.Add(p);
                }
                if (owner != null && start.Any(p => Owned(p, owner))) start = start.Where(p => Owned(p, owner)).ToList();
                if (start.Count == 0) return ToolResult.Ok("No class, function or variable named " + name + " is defined in this project. For a name from a library, give path and line of a place that uses it.");
                if (!references) return ToolResult.Ok(Show(start, project, "Defined at:"));
            }
            var all = new List<Place>();
            foreach (var p in start.Take(5))
            {
                s.Open(p.File);
                var q = Json.D("textDocument", Json.D("uri", Uri(p.File)), "position", Json.D("line", p.Line, "character", p.Column));
                if (references) q["context"] = Json.D("includeDeclaration", true);
                var r = s.Ask(references ? "textDocument/references" : "textDocument/definition", q, cancelled);
                var one = r as Dictionary<string, object>;
                foreach (var x in one != null ? new object[] { one } : (r as System.Collections.IEnumerable ?? new object[0]).Cast<object>())
                {
                    var f = Of(x as Dictionary<string, object>);
                    if (f != null && !all.Any(o => o.File.Equals(f.File, StringComparison.OrdinalIgnoreCase) && o.Line == f.Line)) all.Add(f);
                }
            }
            if (references)     // "import total as add": the uses of add count too, the server itself stops at the import
                foreach (var f in all.ToList())
                {
                    var m = Regex.Match(f.Text(), @"\bimport\b.*(?<!\w)" + Regex.Escape(name) + @"\s+as\s+(\w+)");
                    if (!m.Success) continue;
                    s.Open(f.File);
                    var r = s.Ask("textDocument/references", Json.D("textDocument", Json.D("uri", Uri(f.File)), "position", Json.D("line", f.Line, "character", m.Groups[1].Index), "context", Json.D("includeDeclaration", true)), cancelled);
                    foreach (var x in (r as System.Collections.IEnumerable ?? new object[0]).OfType<Dictionary<string, object>>())
                    {
                        var g = Of(x);
                        if (g != null && !all.Any(o => o.File.Equals(g.File, StringComparison.OrdinalIgnoreCase) && o.Line == g.Line)) { g.Note = "as " + m.Groups[1].Value; all.Add(g); }
                    }
                }
            if (all.Count == 0) return ToolResult.Ok("The language server finds no " + (references ? "uses" : "definition") + " of " + name + ". Check with grep.");
            return ToolResult.Ok(Show(all, project, references ? all.Count + " lines use " + symbol + " (with its definition):" : "Defined at:") +
                (start.Count > 1 ? "\n[" + start.Count + " different things have this name" + (start.Count > 5 ? ", the first 5 are covered" : "") + "; give path and line to pick one.]" : ""));
        }

        // "Cart.total": the definition of total whose enclosing class is Cart; "cart.total": the one at the top of cart.py.
        static bool Owned(Place p, string owner)
        {
            if (p.Note != null && p.Note.EndsWith(" in " + owner)) return true;
            try
            {
                var lines = File.ReadAllLines(p.File);
                int indent = lines[p.Line].TakeWhile(char.IsWhiteSpace).Count();
                if (indent == 0 && (Path.GetFileNameWithoutExtension(p.File) == owner || (Path.GetFileName(p.File) == "__init__.py" && Path.GetFileName(Path.GetDirectoryName(p.File)) == owner))) return true;
                for (int i = p.Line - 1; i >= 0 && indent > 0; i--)
                {
                    if (lines[i].Trim().Length == 0 || lines[i].TakeWhile(char.IsWhiteSpace).Count() >= indent) continue;
                    return Regex.IsMatch(lines[i], @"^\s*(class|def|async def)\s+" + Regex.Escape(owner) + @"\b");
                }
            }
            catch { }
            return false;
        }

        static string Show(List<Place> places, string project, string head)
        {
            var sb = new StringBuilder(head);
            foreach (var p in places.OrderBy(p => p.File, StringComparer.OrdinalIgnoreCase).ThenBy(p => p.Line).Take(MaxShown))
                sb.Append("\n- ").Append(Tools.Rel(p.File, project)).Append(':').Append(p.Line + 1).Append(string.IsNullOrWhiteSpace(p.Note) ? "" : " (" + p.Note.Trim() + ")").Append(": ").Append(Text.Cap(p.Text().Trim(), 200));
            if (places.Count > MaxShown) sb.Append("\n[" + (places.Count - MaxShown) + " more not shown]");
            return sb.ToString();
        }

        static bool IsPython(string path) { return Regex.IsMatch(path, @"\.pyi?$", RegexOptions.IgnoreCase); }
        static string Uri(string path) { return new Uri(path).AbsoluteUri; }
        static int Line(Dictionary<string, object> range) { var s = range == null ? null : Json.Sub(range, "start"); return s == null ? 0 : Json.Int(s, "line", 0); }

        class Place
        {
            public string File, Note; public int Line, Column;
            public string Text() { try { return System.IO.File.ReadLines(File).Skip(Line).FirstOrDefault() ?? ""; } catch { return ""; } }
        }

        static Place Of(Dictionary<string, object> location)
        {
            if (location == null) return null;
            var uri = Json.Str(location, "uri") ?? Json.Str(location, "targetUri");
            var range = Json.Sub(location, "targetSelectionRange") ?? Json.Sub(location, "range");
            Uri u;
            if (uri == null || !System.Uri.TryCreate(uri, UriKind.Absolute, out u) || !u.IsFile) return null;        // files only, not the server's built-in ones
            var start = range == null ? null : Json.Sub(range, "start");
            return new Place { File = Path.GetFullPath(System.Uri.UnescapeDataString(u.AbsolutePath).TrimStart('/').Replace('/', '\\')), Line = Line(range), Column = start == null ? 0 : Json.Int(start, "character", 0) };
        }

        /// <summary>One running language server: JSON messages with a length header over its standard input and output.</summary>
        class Server
        {
            public DateTime Used = DateTime.UtcNow;
            readonly Process p;
            readonly string root;
            readonly Dictionary<int, object> answers = new Dictionary<int, object>();
            readonly HashSet<int> waiting = new HashSet<int>();
            readonly Dictionary<string, string> opened = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            Dictionary<string, DateTime> seen;
            readonly object sendLock = new object();
            int last, version;
            bool ready, ended;

            public bool Dead { get { return ended || p.HasExited; } }

            public Server(string exe, string project)
            {
                root = project;
                var psi = new ProcessStartInfo(exe, "server") { UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = project };
                var own = Paths.Dir(Path.Combine(Path.GetDirectoryName(exe), "data"));          // its cache stays in the add-on's folder
                psi.EnvironmentVariables["LOCALAPPDATA"] = own; psi.EnvironmentVariables["XDG_CACHE_HOME"] = own;
                // with LOCALAPPDATA moved, the Windows Python manager ("python.exe" in WindowsApps) would find no Python and install one
                psi.EnvironmentVariables["PATH"] = string.Join(";", (psi.EnvironmentVariables["PATH"] ?? "").Split(';').Where(x => x.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) < 0));
                p = Process.Start(psi);
                p.ErrorDataReceived += (s, e) => { };
                p.BeginErrorReadLine();
                new Thread(Read) { IsBackground = true, Name = "code navigation" }.Start();
            }

            public void Stop() { ended = true; try { if (!p.HasExited) { p.Kill(); p.WaitForExit(5000); } } catch { } }

            public void Ready(Func<bool> cancelled)
            {
                if (!ready)
                {
                    Ask("initialize", Json.D("processId", Process.GetCurrentProcess().Id, "rootUri", Uri(root),
                        "workspaceFolders", new object[] { Json.D("uri", Uri(root), "name", Path.GetFileName(root)) },
                        "capabilities", Json.D("workspace", Json.D("configuration", true, "workspaceFolders", true, "didChangeWatchedFiles", Json.D("dynamicRegistration", true), "symbol", Json.D()),
                            "textDocument", Json.D("diagnostic", Json.D(), "definition", Json.D(), "references", Json.D()), "general", Json.D("positionEncodings", new[] { "utf-16" }))), cancelled);
                    Tell("initialized", Json.D());
                    ready = true;
                }
                Changed();
            }

            // The project's files as they are now: the server is told what was added, changed or removed since the last question.
            void Changed()
            {
                var now = new Dictionary<string, DateTime>(StringComparer.OrdinalIgnoreCase);
                foreach (var f in Tools.Walk(root, 100000)) { if (!IsPython(f) && Path.GetFileName(f) != "pyproject.toml" && Path.GetFileName(f) != "ty.toml") continue; try { now[f] = File.GetLastWriteTimeUtc(f); } catch { } if (now.Count >= MaxFiles) break; }
                if (seen != null)
                {
                    DateTime t;
                    var news = now.Where(k => !seen.TryGetValue(k.Key, out t) || t != k.Value).Select(k => (object)Json.D("uri", Uri(k.Key), "type", seen.ContainsKey(k.Key) ? 2 : 1))
                        .Concat(seen.Keys.Where(k => !now.ContainsKey(k)).Select(k => (object)Json.D("uri", Uri(k), "type", 3))).ToList();
                    if (news.Count > 0) Tell("workspace/didChangeWatchedFiles", Json.D("changes", news));
                    foreach (var f in opened.Keys.ToList()) if (!now.ContainsKey(f)) { Tell("textDocument/didClose", Json.D("textDocument", Json.D("uri", Uri(f)))); opened.Remove(f); } else Open(f);
                }
                seen = now;
            }

            public void Open(string path)
            {
                var text = File.ReadAllText(path);
                string old;
                if (opened.TryGetValue(path, out old))
                {
                    if (old == text) return;
                    Tell("textDocument/didChange", Json.D("textDocument", Json.D("uri", Uri(path), "version", ++version), "contentChanges", new object[] { Json.D("text", text) }));
                }
                else Tell("textDocument/didOpen", Json.D("textDocument", Json.D("uri", Uri(path), "languageId", "python", "version", ++version, "text", text)));
                opened[path] = text;
            }

            public void Tell(string method, object prms) { Send(Json.D("jsonrpc", "2.0", "method", method, "params", prms)); }

            public object Ask(string method, object prms, Func<bool> cancelled)
            {
                int id;
                lock (answers) { id = ++last; waiting.Add(id); }
                Send(Json.D("jsonrpc", "2.0", "id", id, "method", method, "params", prms));
                var sw = Stopwatch.StartNew();
                lock (answers)
                    try
                    {
                        while (!answers.ContainsKey(id))
                        {
                            if (Dead) throw new IOException("it stopped");
                            if (cancelled()) throw new OperationCanceledException();
                            if (sw.Elapsed.TotalSeconds > 60) throw new TimeoutException("no answer within a minute");
                            Monitor.Wait(answers, 200);
                        }
                        var r = answers[id];
                        if (r is Exception) throw (Exception)r;
                        return r;
                    }
                    finally { waiting.Remove(id); answers.Remove(id); }
            }

            void Send(object message)
            {
                var body = Encoding.UTF8.GetBytes(Json.Write(message));
                var head = Encoding.ASCII.GetBytes("Content-Length: " + body.Length + "\r\n\r\n");
                lock (sendLock) { var o = p.StandardInput.BaseStream; o.Write(head, 0, head.Length); o.Write(body, 0, body.Length); o.Flush(); }
            }

            void Read()
            {
                try
                {
                    var i = new BufferedStream(p.StandardOutput.BaseStream, 65536);
                    while (true)
                    {
                        int size = 0;
                        var line = new StringBuilder();
                        while (true)
                        {
                            int c = i.ReadByte();
                            if (c < 0) return;
                            if (c != '\n') { if (c != '\r') line.Append((char)c); continue; }
                            if (line.Length == 0) break;
                            var m = Regex.Match(line.ToString(), @"^Content-Length:\s*(\d+)", RegexOptions.IgnoreCase);
                            if (m.Success) size = int.Parse(m.Groups[1].Value);
                            line.Clear();
                        }
                        if (size <= 0 || size > 200000000) return;
                        var b = new byte[size];
                        for (int n = 0; n < size;) { int k = i.Read(b, n, size - n); if (k <= 0) return; n += k; }
                        Got(Json.Obj(Encoding.UTF8.GetString(b)));
                    }
                }
                catch (Exception e) { if (!ended) Log.W("code navigation: " + e.Message); }
                finally { ended = true; lock (answers) Monitor.PulseAll(answers); }
            }

            void Got(Dictionary<string, object> m)
            {
                if (m == null) return;
                object id;
                bool hasId = m.TryGetValue("id", out id) && id != null;
                if (m.ContainsKey("method"))
                {
                    if (!hasId) return;                         // news from the server, not needed here
                    object result = null;                       // its questions: no settings of our own, yes to the rest
                    if (Json.Str(m, "method") == "workspace/configuration") result = Json.Arr(Json.Sub(m, "params"), "items").Select(_ => (object)null).ToList();
                    Send(Json.D("jsonrpc", "2.0", "id", id, "result", result));
                    return;
                }
                if (!hasId) return;
                object r;
                m.TryGetValue("result", out r);
                var err = Json.Sub(m, "error");
                lock (answers) { int n = Convert.ToInt32(id); if (waiting.Contains(n)) answers[n] = err != null ? new IOException(Json.Str(err, "message", "error")) : r; Monitor.PulseAll(answers); }
            }
        }
    }
}
