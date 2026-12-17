using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReachCode
{
    /// <summary>The tool service the Reach page uses inside the app window (MCP over HTTP, JSON answers), and the
    /// small /rc/ API behind the page's Reach App controls: the chat's project folder and mode, approvals, changes
    /// with Undo and Rewind, the task list and Stop. Every request was already checked by HttpServer: 127.0.0.1 only,
    /// Origin = the Reach address, and this start's secret.</summary>
    public partial class CodeService
    {
        class Chat
        {
            public string Id, Project, Mode = "ask";
            public int Turn;
            public long Stops;                                               // goes up with each Stop in this chat
            public bool InstructionsGiven;
            public string Thorough;                                          // the message Thorough was chosen for, until it starts (Attempts.cs)
            public Checkpoints Cp;
            public readonly SelfCheck Check = new SelfCheck();
            public AssetChoice Assets = new AssetChoice();                   // free library items the user saw and picked (MapAssets.cs)
            public List<string> Allow = new List<string>();                 // "always allow" in this chat (read-only commands)
            public List<Dictionary<string, object>> Changes = new List<Dictionary<string, object>>();
            public List<object> Todos = new List<object>();
            public List<Dictionary<string, object>> Agents = new List<Dictionary<string, object>>();   // helper agents
        }

        class Pending
        {
            public string Id, Chat, Tool;
            public Dictionary<string, object> Show;
            public bool CanAlways;
            public string[] Choices;                                         // further answers this card has, such as pick:3
            public string Answer;                                            // allow | always | deny; on Thorough's first card also normal
            public bool Clicked;                                             // the user's own click, not Stop
            public readonly ManualResetEvent Done = new ManualResetEvent(false);
        }

        static readonly string[] Modes = { "ask", "acceptEdits", "plan" };
        readonly Dictionary<string, Chat> chats = new Dictionary<string, Chat>();
        readonly Dictionary<string, Pending> pending = new Dictionary<string, Pending>();
        string current = "new";
        int running;
        string lastProject;
        static string ChatsFile { get { return Path.Combine(Paths.Roaming, "chats.json"); } }

        public CodeService()
        {
            ThreadPool.QueueUserWorkItem(_ => Attempts.CleanUp());
            try
            {
                var d = Json.Obj(File.ReadAllText(ChatsFile));
                lastProject = Json.Str(d, "last");
                var m = Json.Sub(d, "chats");
                if (m != null)
                    foreach (var kv in m)
                    {
                        var c = kv.Value as Dictionary<string, object>;
                        var ch = Get(kv.Key);
                        ch.Project = Json.Str(c, "project");
                        var mode = Json.Str(c, "mode", "ask");
                        ch.Mode = Modes.Contains(mode) ? mode : "ask";
                        // its file changes too, so Undo and Rewind still work after a restart (the app also restarts for updates)
                        var cp = Json.Str(c, "backups");
                        if (cp == null || !Regex.IsMatch(cp, @"\Achat-[A-Za-z0-9_.-]+\z")) continue;
                        ch.Cp.SessionId = cp;
                        ch.Turn = ch.Cp.Turn = Json.Int(c, "turn", 0);
                        ch.Cp.Load();
                        ch.Changes.AddRange(ch.Cp.Changes);
                    }
            }
            catch { }
        }

        static readonly object saving = new object();
        void SaveChats()
        {
            try
            {
                Dictionary<string, object> m;
                lock (chats) m = chats.Values.Where(c => c.Project != null || c.Mode != "ask" || c.Cp.Changes.Count > 0).ToDictionary(c => c.Id, c => (object)(c.Cp.Changes.Count == 0 ? Json.D("project", c.Project, "mode", c.Mode)
                    : Json.D("project", c.Project, "mode", c.Mode, "backups", c.Cp.SessionId, "turn", c.Turn)));
                lock (saving) Text.Replace(ChatsFile, Json.Write(Json.D("last", lastProject, "chats", m)));
            }
            catch (Exception e) { Log.W("save chats: " + e.Message); }
        }

        Chat Get(string id)
        {
            id = string.IsNullOrEmpty(id) ? "new" : Regex.Replace(id, @"[^A-Za-z0-9_.-]", "_");
            lock (chats)
            {
                Chat c;
                if (!chats.TryGetValue(id, out c))
                {
                    c = new Chat { Id = id };
                    // a new chat's backups get their own folder, so they still undo after the chat is given its id
                    c.Cp = new Checkpoints { SessionId = "chat-" + (id == "new" ? "new-" + DateTime.UtcNow.Ticks : id) };
                    Watch(c);
                    chats[id] = c;
                }
                return c;
            }
        }

        /// <summary>The chat with this id. A new chat has no id until its first message is sent: what was set while it was
        /// "new" (folder, mode, that first message) moves to the id the page gives it, and "new" starts empty again.</summary>
        Chat Open(string id)
        {
            bool known;
            lock (chats) known = chats.ContainsKey(id);
            var chat = Get(id);
            if (known || chat.Id == "new") return chat;
            if (chat.Cp.Saved)   // changed files before, but wasn't in the saved list: its Undo history is still there
            {
                chat.Cp.Load();
                lock (chat.Changes) chat.Changes.AddRange(chat.Cp.Changes);
                chat.Turn = chat.Cp.Turn = chat.Cp.Changes.Select(c => Json.Int(c, "turn", 0)).DefaultIfEmpty(0).Max();
                return chat;
            }
            lock (chats)
            {
                Chat n;
                if (chats.TryGetValue("new", out n) && n.Turn > 0)      // its first message was sent; before that, what was chosen stays with the new chat
                {
                    chat.Project = n.Project; chat.Mode = n.Mode; chat.Turn = n.Turn; chat.Allow = n.Allow; chat.Todos = n.Todos;
                    chat.InstructionsGiven = n.InstructionsGiven; chat.Thorough = n.Thorough; chat.Assets = n.Assets;
                    // the first message's file changes and their backups come along, so Changes, Undo and Rewind see them
                    chat.Cp = n.Cp; chat.Cp.Turn = n.Turn; Watch(chat);
                    lock (n.Changes) lock (chat.Changes) chat.Changes.InsertRange(0, n.Changes);
                    chats.Remove("new");
                    SaveChats();
                }
            }
            return chat;
        }

        void Watch(Chat chat)
        {
            chat.Cp.OnChange = ch => { lock (chat.Changes) if (!chat.Changes.Contains(ch)) chat.Changes.Add(ch); chat.Cp.Save(); SaveChats(); };
        }

        // Between two tool calls the model is thinking and nothing runs here, so the page says while a reply is going on.
        long lastUse = DateTime.UtcNow.Ticks, lastReply;
        void Used() { Interlocked.Exchange(ref lastUse, DateTime.UtcNow.Ticks); }
        /// <summary>Nothing runs, no reply is going on, and that for this long.</summary>
        public bool IdleFor(TimeSpan t)
        {
            var now = DateTime.UtcNow.Ticks;
            return !Busy && !Addons.Working && now - Interlocked.Read(ref lastUse) >= t.Ticks && now - Interlocked.Read(ref lastReply) >= t.Ticks;
        }

        public bool Busy { get { lock (pending) return running > 0 || pending.Count > 0 || Tools.Background.Values.Any(b => !b.P.HasExited); } }

        /// <summary>For work that begins now in this chat: true from the moment the user stops the chat.</summary>
        static Func<bool> StopOf(Chat chat)
        {
            long at = Interlocked.Read(ref chat.Stops);
            return () => Interlocked.Read(ref chat.Stops) != at;
        }

        /// <summary>Stops what this chat does: its tools, its waiting questions and its background commands. Other chats go on.</summary>
        public void Stop(string id) { Stop(Open(id)); }
        void Stop(Chat chat)
        {
            Interlocked.Increment(ref chat.Stops);
            lock (pending) foreach (var p in pending.Values.Where(x => x.Chat == chat.Id)) p.Done.Set();   // no answer: counts as no
            foreach (var b in Tools.Background.Values.Where(x => x.Chat == chat.Id).ToList()) Tools.StopCommand(Json.D("id", b.Id));
        }

        /// <summary>The app ends: everything, in every chat.</summary>
        public void StopAll()
        {
            List<Chat> all;
            lock (chats) all = chats.Values.ToList();
            foreach (var c in all) Stop(c);
            foreach (var id in Tools.Background.Keys.ToList()) Tools.StopCommand(Json.D("id", id));
        }

        // ---------------------------------------------------------------- HTTP
        public Response Handle(Request r)
        {
            if (r.Path == "/mcp")
            {
                if (r.Method == "GET") return new Response { Status = 405, ContentType = "text/plain", Body = Encoding.UTF8.GetBytes("no event stream") };
                if (r.Method == "DELETE") return Response.JsonOf(Json.D("ok", true));
                Used();
                try { return Mcp(r); } finally { Used(); }
            }
            var b = Json.Obj(r.Body) ?? new Dictionary<string, object>();
            var chat = Open(Json.Str(b, "chat") ?? r.Q("chat") ?? current);
            if (r.Q("replying") == "1" || Json.Bool(b, "replying", false)) Interlocked.Exchange(ref lastReply, DateTime.UtcNow.Ticks);
            switch (r.Path)
            {
                case "/rc/context":
                    current = chat.Id;
                    if (Json.Bool(b, "newTurn", false)) { chat.Assets.Heard(Json.Str(b, "said")); Used(); chat.Thorough = Json.Bool(b, "thorough", false) ? Json.Str(b, "text") : null; chat.Turn++; chat.Cp.Turn = chat.Turn; if (chat.Cp.Changes.Count > 0) SaveChats(); }
                    return Response.JsonOf(State(chat));
                case "/rc/state": return Response.JsonOf(State(chat));
                case "/rc/thorough": SetThorough(b); return Response.JsonOf(State(chat));   // on or off, and its time limit
                case "/rc/update":
                    {
                        // the Reach App's own updates: show the state; set the mode (auto, ask, off); install now; check now
                        var m = Json.Str(b, "mode");
                        if (m != null)
                        {
                            bool wasOff = App.UpdateMode == "off";
                            App.UpdateMode = m;
                            if (wasOff && m != "off") App.CheckNow();
                        }
                        if (Json.Bool(b, "install", false)) App.ApproveUpdate();
                        if (Json.Bool(b, "check", false)) App.CheckNow();
                        return Response.JsonOf(Json.D("version", App.Version, "mode", App.UpdateMode, "state", App.UpdateState,
                                                      "offered", App.UpdateVersion, "error", App.UpdateError));
                    }
                case "/rc/addons":
                    {
                        // optional add-ons: the list, and the user's click on install, no thanks or remove
                        var id = Json.Str(b, "id", "");
                        var act = Json.Str(b, "do");
                        if (act == "install") Addons.InstallInBackground(id);
                        else if (act == "no") Addons.Decline(id, App.Version);
                        else if (act == "remove") Addons.Remove(id, App.Version);
                        return Response.JsonOf(Json.D("addons", Addons.Rows(App.Version)));
                    }
                case "/rc/report": return Response.JsonOf(Report.Make());     // the page puts it into the problem report
                case "/rc/notify":      // a notice of the chat page (a deep search finished, a task ran): also beside the clock
                    {
                        var t = Json.Str(b, "text", "").Trim();
                        if (t.Length > 0) App.Tell(t.Length > 200 ? t.Substring(0, 200) + "..." : t);
                        return Response.JsonOf(Json.D("ok", true));
                    }
                case "/rc/mode":
                    {
                        var m = Json.Str(b, "mode", "ask");
                        if (!Modes.Contains(m)) return Response.JsonOf(Json.D("error", "Unknown mode."), 400);
                        chat.Mode = m; SaveChats();
                        return Response.JsonOf(State(chat));
                    }
                case "/rc/pickFolder":
                    {
                        // tests (REACH_CODE_HOME) give the folder directly; a normal copy always shows the folder dialog
                        var p = Paths.TestHome && Json.Str(b, "testPath") != null ? Json.Str(b, "testPath") : App.Window.PickFolder(chat.Project ?? lastProject);
                        if (p != null) { chat.Project = p; lastProject = p; chat.InstructionsGiven = false; SaveChats(); }
                        return Response.JsonOf(State(chat));
                    }
                case "/rc/decide":
                    {
                        Pending p;
                        lock (pending) pending.TryGetValue(Json.Str(b, "id", ""), out p);
                        if (p == null) return Response.JsonOf(Json.D("error", "That request is no longer waiting."), 404);
                        var a = Json.Str(b, "answer", "deny");
                        if (a == "always" && !p.CanAlways) a = "allow";
                        p.Clicked = true;
                        p.Answer = a == "allow" || a == "always" || (a == "normal" && p.Tool == "thorough") || (p.Choices != null && p.Choices.Contains(a)) ? a : "deny";
                        p.Done.Set();
                        return Response.JsonOf(Json.D("ok", true));
                    }
                case "/rc/undo":
                    {
                        var msg = chat.Cp.Undo(Json.Str(b, "id", ""));
                        return Response.JsonOf(Json.D("message", msg, "state", State(chat)));
                    }
                case "/rc/rewind":
                    {
                        // put back every file changed at or after this message, newest first
                        int turn = Json.Int(b, "turn", int.MaxValue);
                        List<Dictionary<string, object>> list;
                        lock (chat.Changes) list = chat.Changes.Where(c => Json.Int(c, "turn", 0) >= turn && !Json.Bool(c, "undone", false)).ToList();
                        var firstPerFile = list.GroupBy(c => Json.Str(c, "path").ToLowerInvariant()).Select(g => g.First()).ToList();
                        var kept = "";       // files the user changed too: where their version is
                        int done = 0;
                        foreach (var c in firstPerFile)
                        {
                            string own = "";
                            try { chat.Cp.Undo(Json.Str(c, "id"), out own); done++; }
                            catch (Exception e) { kept += "\n" + Json.Str(c, "path") + ": not put back: " + e.Message; }       // the other files go on
                            if (own.Length > 0) kept += "\n" + Json.Str(c, "path") + ":" + own;
                        }
                        return Response.JsonOf(Json.D("message", firstPerFile.Count == 0 ? "No file changes to put back." : (done == 0 ? "Nothing was put back." : "Put back " + done + " file(s) as they were before message " + turn + ".") + kept, "state", State(chat)));
                    }
                case "/rc/userpicks": chat.Assets.Auto = false; return Response.JsonOf(State(chat));   // Reach no longer chooses library items itself
                case "/rc/stop":
                    Stop(chat);
                    return Response.JsonOf(Json.D("ok", true));
                case "/rc/commands":
                    return Response.JsonOf(Json.D("commands", Commands(chat.Project ?? lastProject), "project", chat.Project ?? lastProject));
                case "/rc/changes":
                    return Response.JsonOf(Json.D("changes", ChatChanges(chat), "project", chat.Project ?? lastProject,
                                                  "git", (chat.Project ?? lastProject) != null && Directory.Exists(Path.Combine(chat.Project ?? lastProject, ".git"))));
                case "/rc/mention":
                    return Response.JsonOf(Json.D("files", MentionedFiles(Json.Arr(b, "names"), chat.Project ?? lastProject)));
            }
            return Response.JsonOf(Json.D("error", "not found"), 404);
        }

        Dictionary<string, object> State(Chat c)
        {
            List<object> p, others;
            lock (pending) others = pending.Values.Where(x => x.Chat != c.Id).Select(x => (object)x.Chat).Distinct().ToList();
            lock (pending) p = pending.Values.Where(x => x.Chat == c.Id).Select(x => (object)Json.D("id", x.Id, "tool", x.Tool, "show", x.Show, "canAlways", x.CanAlways)).ToList();
            List<object> ch;
            lock (c.Changes) ch = c.Changes.Select(x => (object)Json.D("id", Json.Str(x, "id"), "path", Json.Str(x, "path"), "turn", Json.Int(x, "turn", 0),
                "time", Json.Str(x, "time"), "undone", Json.Bool(x, "undone", false), "created", !Json.Bool(x, "existed", true), "diff", x.ContainsKey("diff") ? x["diff"] : null)).ToList();
            return Json.D("chat", c.Id, "project", c.Project ?? lastProject, "projectChosen", c.Project != null, "mode", c.Mode, "modes", Modes, "turn", c.Turn,
                          "pending", p, "waitingElsewhere", others, "changes", ch, "todos", c.Todos, "running", running, "version", App.Version, "agents", AgentRows(c),
                          "update", App.UpdateState, "updateError", App.UpdateError, "thorough", ThoroughState(c), "reachChooses", c.Assets.Auto);
        }

        static List<object> AgentRows(Chat c)
        {
            lock (c.Agents) return c.Agents.Select(a => (object)Json.D("id", Json.Str(a, "id"), "description", Json.Str(a, "description"), "status", Json.Str(a, "status"),
                "steps", Json.Int(a, "steps", 0), "seconds", Json.Int(a, "seconds", 0), "started", Json.Str(a, "started"), "turn", Json.Int(a, "turn", 0),
                "log", ((List<object>)a["log"]).ToList())).ToList();
        }

        // ---------------------------------------------------------------- MCP
        Response Mcp(Request r)
        {
            var msg = Json.Read(r.Body);
            if (msg is object[] || msg is System.Collections.ArrayList)
            {
                var outs = new List<object>();
                foreach (var m in (System.Collections.IEnumerable)msg) { var o = One(m as Dictionary<string, object>); if (o != null) outs.Add(o); }
                return outs.Count == 0 ? new Response { Status = 202 } : Response.JsonOf(outs);
            }
            var one = One(msg as Dictionary<string, object>);
            if (one == null) return new Response { Status = 202 };
            var resp = Response.JsonOf(one);
            if (Json.Str(msg as Dictionary<string, object>, "method") == "initialize") resp.Headers["Mcp-Session-Id"] = Text.RandomId(12);
            return resp;
        }

        static Dictionary<string, object> Result(object id, object result) { return Json.D("jsonrpc", "2.0", "id", id, "result", result); }
        static Dictionary<string, object> Error(object id, int code, string message) { return Json.D("jsonrpc", "2.0", "id", id, "error", Json.D("code", code, "message", message)); }

        Dictionary<string, object> One(Dictionary<string, object> m)
        {
            if (m == null) return Error(null, -32600, "Invalid request");
            object id;
            m.TryGetValue("id", out id);
            var method = Json.Str(m, "method", "");
            if (id == null) return null;                                    // a notification
            var prm = Json.Sub(m, "params") ?? new Dictionary<string, object>();
            switch (method)
            {
                case "initialize":
                    return Result(id, Json.D("protocolVersion", Json.Str(prm, "protocolVersion", "2025-06-18"),
                        "capabilities", Json.D("tools", Json.D("listChanged", false)),
                        "serverInfo", Json.D("name", "reach-code-pc", "title", "Reach App (this PC)", "version", App.Version),
                        "instructions", "Tools that work on files and run commands on the user's own PC, in the project folder the user chose. " +
                                        "The user approves changes and commands in the chat."));
                case "ping": return Result(id, Json.D());
                case "tools/list": return Result(id, Json.D("tools", ToolList()));
                case "tools/call":
                    {
                        var name = Json.Str(prm, "name", "");
                        var args = Json.Sub(prm, "arguments") ?? new Dictionary<string, object>();
                        ToolResult tr;
                        Interlocked.Increment(ref running);
                        try { tr = Call(name, args, Json.Str(Json.Sub(prm, "_meta"), "reach/chat")); }
                        catch (Exception e) { Log.W("tool " + name + ": " + e); tr = ToolResult.Err(e.Message); }
                        finally { Interlocked.Decrement(ref running); }
                        // a data: line is how the chat page turns a tool's picture into one the model sees
                        var content = new List<object> { Json.D("type", "text", "text", tr.Text + string.Concat(tr.Images.Select(i => "\n" + i))) };
                        return Result(id, Json.D("content", content, "isError", tr.IsError));
                    }
            }
            return Error(id, -32601, "Method not found: " + method);
        }

        // The list never changes while the app runs, so a chat's tools are the same from its first message to its last.
        public static readonly string[] ToolNames = { "read_file", "write_file", "edit_file", "multi_edit", "list_dir", "glob", "grep", "run_command", "command_output", "stop_command", "todo_write", "search_project", "task" };
        static List<object> toolList;
        /// <summary>Every tool the page gets from this app, with those of installed add-ons.</summary>
        public static List<string> ListedTools() { return ToolList().OfType<Dictionary<string, object>>().Select(t => Json.Str(t, "name")).ToList(); }
        static List<object> ToolList()
        {
            if (toolList != null) return toolList;
            var keep = new[] { "read_file", "write_file", "edit_file", "list_dir", "glob", "grep", "run_command", "command_output", "stop_command", "todo_write" };
            string json;
            using (var st = Assembly.GetExecutingAssembly().GetManifestResourceStream("tools.json"))
            using (var rd = new StreamReader(st)) json = rd.ReadToEnd();
            var all = Json.Read(json) as System.Collections.IEnumerable;
            var byName = new Dictionary<string, Dictionary<string, object>>();
            foreach (var o in all)
            {
                var t = o as Dictionary<string, object>;
                var f = Json.Sub(t, "function") ?? t;
                byName[Json.Str(f, "name")] = f;
            }
            var list = new List<object>();
            foreach (var n in keep)
            {
                Dictionary<string, object> f;
                if (!byName.TryGetValue(n, out f)) continue;
                var desc = Json.Str(f, "description", "");
                if (n == "read_file") desc = "Read a text file from the user's PC (the project folder they chose in the chat header). Returns numbered lines; use offset and limit for long files. The first call in a chat also returns the project's instructions (REACH.md, or the instruction file some other coding agents use) and a short map of its files.";
                if (n == "grep" && Addons.Active(CodeNav.Id)) desc += " For a Python function, class, method or variable use code_references or code_definition instead: they give exactly its uses, without comments, strings and other things of the same name.";
                if (n == "run_command") desc += " Commands that change things wait for the user's approval in the chat.";
                list.Add(Json.D("name", n, "description", desc, "inputSchema", Json.Sub(f, "parameters") ?? Json.D("type", "object")));
            }
            list.Insert(3, Json.D("name", "multi_edit",
                "description", "Make several exact replacements in one file at once, in order. Each old_text must match the file exactly (including indentation) and only once, unless replace_all is true. Nothing is written unless every edit applies.",
                "inputSchema", Json.D("type", "object", "required", new[] { "path", "edits" }, "properties", Json.D(
                    "path", Json.D("type", "string", "description", "The file to change."),
                    "edits", Json.D("type", "array", "items", Json.D("type", "object", "required", new[] { "old_text", "new_text" }, "properties", Json.D(
                        "old_text", Json.D("type", "string"), "new_text", Json.D("type", "string"), "replace_all", Json.D("type", "boolean"))))))));
            list.Add(Json.D("name", "search_project",
                "description", "Find files in the project by what they are, when you don't know the exact name or words, e.g. \"old brick wall texture\", \"rain sound\" or \"where are passwords checked\". Looks at every file's name and folder, also files without text (textures, models, sounds, maps), and at the text in files. For exact names or text use glob and grep.",
                "inputSchema", Json.D("type", "object", "required", new[] { "query" }, "properties", Json.D(
                    "query", Json.D("type", "string"), "path", Json.D("type", "string", "description", "Folder to search (default: project)"),
                    "limit", Json.D("type", "integer", "description", "Default 15")))));
            list.Add(TaskToolSpec());                                   // the helper agent, last so the earlier tools keep their place
            list.AddRange(Addons.ToolSpecs());                          // installed add-ons, after Reach's own
            toolList = list;
            return list;
        }

        // ---------------------------------------------------------------- one tool call
        const string StoppedText = "The user pressed Stop, so this was not done.";
        /// <summary>id: the chat whose reply asked for this, or null (an older page) for the one on screen.</summary>
        ToolResult Call(string name, Dictionary<string, object> args, string id = null)
        {
            var chat = id == null ? Get(current) : Open(id);
            var project = chat.Project ?? lastProject;
            if (!new[] { "todo_write", "command_output", "stop_command" }.Contains(name) && (project == null || !Directory.Exists(project)))
                return ToolResult.Err("No project folder is chosen for this chat. Ask the user to choose one with the folder button at the top of the chat (Reach App bar), then try again.");
            // from its first tool call on the chat keeps its folder, also when another one is chosen elsewhere; a chat with a folder is saved, with what Undo needs
            if (chat.Project == null && project != null && Directory.Exists(project)) { chat.Project = project; SaveChats(); }
            if (name == "todo_write")
            {
                chat.Todos = Json.Arr(args, "todos");
                var todo = ToolResult.Ok("Task list updated (" + chat.Todos.Count + " items). The user sees it above the chat.");
                if (project != null && Directory.Exists(project) && Settings.Load(project).SelfCheck)
                {
                    var still = chat.Check.Done(chat.Todos, project);
                    if (still != null) todo.Text += "\n\n" + still;
                }
                return todo;
            }
            var whole = StartThorough(chat, name, args, project);            // null unless this message was sent with Thorough
            if (whole != null) return whole;
            var tool = name;
            var stopped = StopOf(chat);
            var settings = Settings.Load(project);
            var d = Permissions.Decide(tool, args, chat.Mode, project, settings, chat.Allow);
            var command = tool == "run_command" ? Json.Str(args, "command", "") : null;
            if (tool == "run_command" && d.V == Verdict.Allow && Permissions.IsRisky(command))
                d = new Decision(Verdict.Ask, "This command could delete, overwrite, send or change something important, so it always asks.");
            if (tool == "map_run" && chat.Mode == "acceptEdits" && d.V == Verdict.Ask && d.Reason == null && MapBuilder.OnlySteps(Json.Str(args, "code", "")))
                d = new Decision(Verdict.Allow, null);   // only the add-on's building functions: shown live and undone with Ctrl+Z
            if (chat.Mode == "plan" && d.V == Verdict.Ask && (tool == "run_command" || Permissions.MapTools.Contains(tool) || MapAssets.Downloads(tool, args) || MapVersions.GoesBack(tool, args) || Permissions.EditTools.Contains(tool)))
                d = new Decision(Verdict.Deny, "Plan mode is on: only reading and read-only commands. Present your plan to the user; they switch the mode to Ask or Accept edits when they agree.");
            if (d.V == Verdict.Ask && settings.ProjectAllow.Count + settings.ProjectDirectories.Count > 0 && settings.Broken == null && ProjectRules(chat, settings, project, stopped))
            {
                d = Permissions.Decide(tool, args, chat.Mode, project, settings, chat.Allow);
                if (d.V == Verdict.Allow && command != null && Permissions.IsRisky(command)) d = new Decision(Verdict.Ask, "This command could delete, overwrite, send or change something important, so it always asks.");
            }
            if (d.V != Verdict.Deny && MapAssets.Downloads(tool, args))
            {
                var no = MapAssets.NotChosen(chat.Assets, args, project);     // in every mode the user picks, unless they let Reach choose
                if (no != null) return ToolResult.Err(no);
                if (d.V == Verdict.Ask && d.Reason == null && MapAssets.Settled(chat.Assets, args, project, chat.Mode)) d = new Decision(Verdict.Allow, null);
            }
            if (stopped()) return ToolResult.Err(StoppedText);
            if (d.V == Verdict.Deny) return ToolResult.Err(d.Reason ?? "Not allowed.");
            if (tool == "map_play") { var cant = MapPlay.Before(args); if (cant != null) return cant; }   // no card for what can't work
            { var cant = MapProject.Before(tool, args); if (cant != null) return cant; }                   // the card shows the addon and map used
            if (d.V == Verdict.Ask)
            {
                var answer = Ask(chat, tool, args, project, d.Reason, stopped);
                if (stopped()) return ToolResult.Err(StoppedText);
                if (answer == "deny") return ToolResult.Err("The user said no to this. Don't try it again in another way; ask them what they would like instead.");
                if (answer == "always" && command != null && Permissions.ReadOnlyCommand(command)) chat.Allow.Add(Permissions.AlwaysKey(args, project));
            }
            chat.Cp.Turn = chat.Turn;
            var blocked = PreHooks(chat, settings, tool, args, project, stopped);
            if (stopped()) return ToolResult.Err(StoppedText);      // also when a hook was waiting for an answer or cut off
            if (blocked != null) return blocked;
            if (tool == "map_run") args["picked"] = chat.Assets.ForBlender(project);   // what the user picked of the game; never what the model says
            ToolResult r;
            switch (tool)
            {
                case "read_file": r = Tools.ReadFile(args, project); break;
                case "write_file": r = Tools.WriteFile(args, project, chat.Cp); break;
                case "edit_file": r = Tools.EditFile(args, project, chat.Cp); break;
                case "multi_edit": r = MultiEdit(args, project, chat.Cp); break;
                case "list_dir": r = Tools.ListDir(args, project); break;
                case "glob": r = Tools.Glob(args, project); break;
                case "grep": r = Tools.Grep(args, project); if (Addons.Active(CodeNav.Id)) CodeNav.AddTo(args, r, project, stopped); break;
                case "search_project": r = Search.Run(args, project, Search.Near); break;
                case "run_command":
                    {
                        r = Tools.RunCommand(args, project, stopped, null, chat.Id);
                        break;
                    }
                case "command_output": r = Tools.CommandOutput(args); break;
                case "stop_command": r = Tools.StopCommand(args); break;
                case "task": r = RunTask(chat, args, project, stopped); break;
                case "code_definition": case "code_references": case "code_problems":
                    r = CodeNav.Call(tool, args, project, stopped); break;
                case "map_start": case "map_run": case "map_view": case "map_selected": case "map_check": case "map_find": case "map_plan": case "map_export": case "map_compile": case "map_play": case MapVersions.Tool:
                    r = MapBuilder.Call(tool, args, project, stopped); break;
                case MapAssets.Tool: r = AssetTool(chat, args, project, stopped); break;
                default: return ToolResult.Err("Unknown tool: " + tool);
            }
            if (tool == "map_find" && !r.IsError) chat.Assets.ShowGame(r.Text);      // a pick counts only in a message after this
            if (r.Display != null && Json.Str(r.Display, "kind") == "diff")
            {
                lock (chat.Changes)
                {
                    var last = chat.Changes.LastOrDefault(c => string.Equals(Json.Str(c, "path"), Json.Str(r.Display, "path"), StringComparison.OrdinalIgnoreCase));
                    if (last != null) last["diff"] = Json.D("old", Text.Cap(Json.Str(r.Display, "old", ""), 40000), "new", Text.Cap(Json.Str(r.Display, "new", ""), 40000));
                }
            }
            if (settings.SelfCheck) chat.Check.After(tool, args, project, r);
            PostHooks(chat, settings, tool, args, project, r, stopped);
            if (!chat.InstructionsGiven)
            {
                chat.InstructionsGiven = true;
                var head = "Project folder: " + project + "\n" + Tools.ProjectMap(project) + Tools.ProjectInstructions(project);
                r.Text = head.Trim() + "\n\n---\n" + r.Text;
            }
            return r;
        }

        /// <summary>The project's own settings file wants to allow things. Shown once, with everything it would allow; "no" counts until the app restarts.</summary>
        bool ProjectRules(Chat chat, Settings settings, string project, Func<bool> stopped)
        {
            lock (hooksDenied) if (hooksDenied.Contains(settings.ProjectKey)) return false;
            var p = new Pending { Id = "p" + Text.RandomId(6), Chat = chat.Id, Tool = "project settings" };
            p.Show = Json.D("kind", "tool", "tool", "this project's own rules", "args", Json.D("file", Settings.ProjectFile(project), "allow without asking", settings.ProjectAllow, "extra folders", settings.ProjectDirectories),
                "reason", "This project's own settings file wants to allow the following without asking. Say yes only if you trust where the project comes from.");
            var answer = WaitFor(p, stopped);
            if (answer == "allow" || answer == "always") { settings.ApproveProject(); return true; }
            if (p.Clicked) lock (hooksDenied) hooksDenied.Add(settings.ProjectKey);
            return false;
        }

        string Ask(Chat chat, string tool, Dictionary<string, object> args, string project, string reason, Func<bool> stopped)
        {
            var p = new Pending { Id = "p" + Text.RandomId(6), Chat = chat.Id, Tool = tool };
            var path = Permissions.EditTools.Contains(tool) ? Tools.Resolve(Json.Str(args, "path", ""), project) : null;
            if (tool == "run_command")
            {
                var cmd = Json.Str(args, "command", "");
                p.Show = Json.D("kind", "command", "command", cmd, "cwd", Tools.Resolve(Json.Str(args, "cwd", "."), project), "reason", reason, "description", Json.Str(args, "description"));
                p.CanAlways = Permissions.ReadOnlyCommand(cmd);
            }
            else if (tool == "map_run")
                p.Show = Json.D("kind", "command", "command", Json.Str(args, "code", ""), "cwd", "Blender (Python)", "reason", reason, "description", Json.Str(args, "title"));
            else if (tool == MapAssets.Tool)
                p.Show = MapAssets.Card(chat.Assets, args, project, reason, stopped);
            else if (tool == "map_play")
                p.Show = MapPlay.Card(args, reason);
            else if (MapVersions.GoesBack(tool, args))
                p.Show = MapVersions.Card(args, project, reason);
            else if (tool == "write_file")
            {
                string old = "";
                try { if (File.Exists(path)) old = Text.Read(path); } catch { }
                p.Show = Json.D("kind", "diff", "path", path, "old", Text.Cap(old, 40000), "new", Text.Cap(Json.Str(args, "content", ""), 40000), "created", !File.Exists(path), "reason", reason);
            }
            else if (tool == "edit_file")
                p.Show = Json.D("kind", "diff", "path", path, "old", Json.Str(args, "old_text", ""), "new", Json.Str(args, "new_text", ""), "reason", reason);
            else if (tool == "multi_edit")
                p.Show = Json.D("kind", "edits", "path", path, "edits", Json.Arr(args, "edits"), "reason", reason);
            else
                p.Show = Json.D("kind", "tool", "tool", tool, "args", args, "reason", reason);
            return WaitFor(p, stopped);
        }

        /// <summary>Shows a card in the chat and waits for the user's click; Stop answers no at once.</summary>
        string WaitFor(Pending p, Func<bool> stopped)
        {
            lock (pending) pending[p.Id] = p;
            try
            {
                // waits for the user's click; Stop answers no at once
                while (!p.Done.WaitOne(500)) if (stopped()) return "deny";
                return p.Answer ?? "deny";
            }
            finally { lock (pending) pending.Remove(p.Id); }
        }

        static int Count(string text, string part)
        {
            int n = 0, i = 0;
            while ((i = text.IndexOf(part, i, StringComparison.Ordinal)) >= 0) { n++; i += part.Length; }
            return n;
        }

        /// <summary>Several replacements in one file, all or nothing, one checkpoint.</summary>
        internal static ToolResult MultiEdit(Dictionary<string, object> a, string project, Checkpoints cp)
        {
            var path = Tools.Resolve(Json.Str(a, "path"), project);
            if (!File.Exists(path)) return ToolResult.Err("No such file: " + path + ". Use write_file to create a new file.");
            var edits = Json.Arr(a, "edits").OfType<Dictionary<string, object>>().ToList();
            if (edits.Count == 0) return ToolResult.Err("No edits given.");
            bool crlf; System.Text.Encoding enc;
            var original = Text.ReadText(path, out enc, out crlf);
            var text = original;
            for (int i = 0; i < edits.Count; i++)
            {
                var o = Json.Str(edits[i], "old_text", "");
                var n = Json.Str(edits[i], "new_text", "");
                if (!o.Contains("\r\n")) n = Tools.FileEnds(original, n);
                bool all = Json.Bool(edits[i], "replace_all", false);
                if (o.Length == 0) return ToolResult.Err("Edit " + (i + 1) + ": old_text is empty. Nothing was changed.");
                int c = Count(text, o);
                if (c == 0 && crlf && !o.Contains("\r\n") && o.Contains("\n"))
                {
                    var o2 = o.Replace("\n", "\r\n");
                    if (Count(text, o2) > 0) { o = o2; c = Count(text, o2); if (!n.Contains("\r\n")) n = n.Replace("\n", "\r\n"); }
                }
                if (c == 0) return ToolResult.Err("Edit " + (i + 1) + ": old_text was not found in " + path + " (after the earlier edits). Nothing was changed. Read the file again and retry.");
                if (c > 1 && !all) return ToolResult.Err("Edit " + (i + 1) + ": old_text appears " + c + " times. Add more surrounding text to make it unique, or set replace_all. Nothing was changed.");
                text = all ? text.Replace(o, n) : ReplaceFirst(text, o, n);
            }
            Text.CheckHolds(path, text, enc);
            cp.Before(path);
            var changed = Text.WriteText(path, text, enc);
            cp.After(path);
            var r = ToolResult.Ok("Made " + edits.Count + " edit(s) in " + path + "." + changed);
            r.Display = Json.D("kind", "diff", "path", path, "old", Text.Cap(original, 150000), "new", Text.Cap(text, 150000));
            return r;
        }

        static string ReplaceFirst(string text, string o, string n)
        {
            int i = text.IndexOf(o, StringComparison.Ordinal);
            return i < 0 ? text : text.Substring(0, i) + n + text.Substring(i + o.Length);
        }
    }
}
