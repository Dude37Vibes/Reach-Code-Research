using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReachCode
{
    /// <summary>A model working with tools until it gives an answer: asks the model, runs the tools it calls, sends the
    /// results back. The helper agent uses it. Blocks, so call Run from a background thread; one object runs one task at a time.
    /// Run doesn't change Messages. Call must end by itself when the user stops or the time is up: a tool is never cut off from here.</summary>
    public class AgentLoop
    {
        public string System;                    // the system message
        public List<object> Messages;            // messages after the system one, in the API's form
        public List<object> Tools;               // definitions; null = the model gets no tools
        public Func<string, Dictionary<string, object>, ToolResult> Call;   // name, arguments
        public int MaxSteps = 40;                // answers with tool calls; after them one last request without tools
        public TimeSpan MaxTime = TimeSpan.FromMinutes(12);
        public Func<bool> Stopped;               // may be null; also asked from a timer's thread
        public string ConversationId;            // sent as X-Conversation-Id
        public Action<string, string> OnStep;    // kind ("model", "tool", "end"), short text; may be null

        public class Result
        {
            public string Status;   // done, stopped, steps (answered after the step limit), time, failed
            public string Text;     // done and steps: the answer. Otherwise the last thing the model wrote, or ""
            public int Steps;       // answers with tool calls, counted as in MaxSteps
            public string Error;    // failed: why. Otherwise null
        }

        internal const string EmptyAnswer = "The model gave an empty answer.";
        internal const string NoAnswer = "got no answer from the model: ";
        const int RequestMs = 20 * 60 * 1000, RetryWaitMs = 5000, MaxResult = 60000;
        const int DefaultContext = 131072;
        // Room in the model's context: above Full, old tool results are shortened until the chat is down to Goal. The space
        // between is so that this happens rarely: each time, the server has to read the chat again from the first change on.
        const double Full = 0.6, Goal = 0.45, GoalAfterRefusal = 0.3;
        const int Long = 800, Short = 400;       // characters: what is longer than Long is cut to about Short
        static readonly Regex RawCall = new Regex(@"<tool_call>\s*(?:<function=|\{).*?(?:</tool_call>|\z)", RegexOptions.Singleline);

        readonly Stopwatch clock = new Stopwatch();
        List<object> msgs;
        double size;                             // tokens in msgs and the tools: the server's count plus an estimate of what came after
        int context;                             // the server's context size; 0 = not asked yet

        // ---------------------------------------------------------------- the loop
        public Result Run()
        {
            var r = new Result { Status = "failed", Text = "" };
            clock.Restart();
            try { Go(r); }
            catch (Exception e) { if (!Ended(r)) Fail(r, e.Message); }
            Note("end", r.Status + (r.Error == null ? "" : ": " + r.Error));
            return r;
        }

        void Go(Result r)
        {
            bool hasTools = Tools != null && Tools.Count > 0, saidLast = false;
            var names = new HashSet<string>((Tools ?? new List<object>()).OfType<Dictionary<string, object>>().Select(t => Json.Str(Json.Sub(t, "function"), "name", "")));
            int empty = 0, ids = 0;
            context = 0;
            size = Length(Tools) / 3.0;
            msgs = new List<object>();
            if (!string.IsNullOrEmpty(System)) Add(Json.D("role", "system", "content", System));
            if (Messages != null) foreach (var m in Messages) Add(m);
            while (true)
            {
                if (Ended(r)) return;
                bool atLimit = hasTools && r.Steps >= MaxSteps, last = atLimit || !hasTools;
                if (atLimit && !saidLast)
                {
                    saidLast = true;
                    Add(Json.D("role", "user", "content", "That was the last tool call allowed. Give your report now from what you found."));
                }
                Note("model", !hasTools ? "answering" : atLimit ? "last answer" : "step " + (r.Steps + 1) + " of " + MaxSteps);
                var choice = Ask(r, !last);
                if (choice == null) return;

                var msg = Json.Sub(choice, "message");
                bool cut = Json.Str(choice, "finish_reason") == "length";
                var content = Json.Str(msg, "content", "");
                var reasoning = Json.Str(msg, "reasoning_content", "");
                var calls = last ? new List<Dictionary<string, object>>() : Json.Arr(msg, "tool_calls").OfType<Dictionary<string, object>>().ToList();
                // a call written into the text instead (seen when a chat full of calls gets no tools) isn't part of an answer
                bool raw = calls.Count == 0 && RawCall.IsMatch(content);
                var said = (raw ? RawCall.Replace(content, "") : content).Trim();
                if (said.Length > 0) r.Text = said;

                if (calls.Count == 0)
                {
                    bool usable = said.Length > 0 && (last || !raw);
                    if (usable || (said.Length > 0 && empty > 0)) { r.Status = atLimit ? "steps" : "done"; return; }
                    if (empty++ > 0) { Fail(r, EmptyAnswer); return; }
                    if (reasoning.Length > 0 && !cut) Add(Json.D("role", "assistant", "content", "", "reasoning_content", reasoning));
                    Add(Json.D("role", "user", "content", last ? "Your last message had no answer in it. Write your answer now, as plain text."
                        : "Your last message had no answer and no complete tool call in it. Go on with the task: call a tool, or write your final answer."));
                    continue;
                }
                empty = 0;

                // Stored cleaned up: chat templates need each call's arguments to be a JSON object, and one that isn't would
                // make the server refuse every later request.
                var todo = new List<Todo>();
                foreach (var c in calls)
                {
                    var f = Json.Sub(c, "function") ?? new Dictionary<string, object>();
                    var t = new Todo { Id = Json.Str(c, "id", ""), Name = Json.Str(f, "name", "").Trim() };
                    if (t.Id.Length == 0) t.Id = "call_" + (++ids);
                    if (t.Name.Length == 0) t.Name = "unknown";
                    t.Args = Arguments(f, out t.Wrong);
                    todo.Add(t);
                }
                if (cut) todo[todo.Count - 1].Wrong = "Your message reached the length limit, so this call may be incomplete and was not run. Do it in smaller parts.";
                var mine = Json.D("role", "assistant", "content", content, "tool_calls", todo.Select(t => (object)Json.D("id", t.Id, "type", "function",
                    "function", Json.D("name", t.Name, "arguments", Json.Write(t.Args)))).ToList());
                if (reasoning.Length > 0) mine["reasoning_content"] = reasoning;
                Add(mine);
                r.Steps++;
                foreach (var t in todo)
                {
                    if (Ended(r)) return;
                    var res = RunTool(t, names);
                    Add(Json.D("role", "tool", "tool_call_id", t.Id, "content", Text.Cap(res.Text ?? "", MaxResult)));
                    Note("tool", t.Name + " " + Text.Cap(Json.Str(t.Args, "path") ?? Json.Str(t.Args, "pattern") ?? Json.Str(t.Args, "command") ?? "", 120) + (res.IsError ? "  (error)" : ""));
                }
            }
        }

        class Todo { public string Id, Name, Wrong; public Dictionary<string, object> Args; }

        ToolResult RunTool(Todo t, HashSet<string> names)
        {
            if (!names.Contains(t.Name)) return ToolResult.Err("There is no tool called \"" + Text.Cap(t.Name, 80) + "\" here. You can use: " + string.Join(", ", names) + ".");
            if (t.Wrong != null) return ToolResult.Err(t.Wrong);
            try
            {
                var r = Call(t.Name, t.Args) ?? ToolResult.Err("The tool gave no result.");
                return r.Images.Count == 0 ? r : ToolResult.Err("Pictures can't be looked at here. Say in your answer which picture should be looked at.");
            }
            catch (Exception e) { return ToolResult.Err(e.Message); }
        }

        /// <summary>The arguments of a call; wrong says why they can't be used, for the model to read.</summary>
        static Dictionary<string, object> Arguments(Dictionary<string, object> function, out string wrong)
        {
            wrong = null;
            object v;
            function.TryGetValue("arguments", out v);
            var given = v as Dictionary<string, object>;
            if (given != null) return given;
            var s = (v as string ?? "").Trim();
            if (s.Length == 0 || s == "null") return new Dictionary<string, object>();
            string why = "they are not a JSON object";
            try { given = Json.Obj(s); } catch (Exception e) { why = Text.Cap(e.Message, 200); }
            if (given != null) return given;
            wrong = "The arguments of this call were not valid JSON, so it was not run (" + why + "). Send the call again with one complete JSON object. What arrived:\n" + Text.Cap(s, 500);
            return new Dictionary<string, object>();
        }

        // ---------------------------------------------------------------- one request to the model
        /// <summary>The model's answer (the first choice), or null when the run is over; r then says why. A busy or
        /// unreachable server and a broken answer are tried once more; a chat that is too long is sent once more, shorter.</summary>
        Dictionary<string, object> Ask(Result r, bool withTools)
        {
            bool again = false, shorter = false;
            MakeRoom(false);
            while (true)
            {
                if (Ended(r)) return null;
                var body = Json.D("model", "reach-research-code", "messages", msgs, "stream", false);
                body["max_tokens"] = 32768;      // thinking included; without a limit of its own the gateway stops a request at 16384, too little for long thought plus a big file
                if (withTools) body["tools"] = Tools;
                var headers = new Dictionary<string, string>();
                if (App.Origin != null) headers["Origin"] = App.Origin;
                if (!string.IsNullOrEmpty(ConversationId)) headers["X-Conversation-Id"] = ConversationId;
                int status = 0;
                string problem;
                try
                {
                    var left = Math.Max(1000, (MaxTime - clock.Elapsed).TotalMilliseconds + 1000);
                    var raw = App.Client.Request("POST", "/v1/chat/completions", Json.Write(body), (int)Math.Min(RequestMs, left), headers, Over);
                    if (IsStopped()) { Ended(r); return null; }     // a finished answer still counts when only the time ran out
                    Dictionary<string, object> o = null;
                    try { o = Json.Obj(raw); } catch { }
                    var choice = Json.Arr(o, "choices").FirstOrDefault() as Dictionary<string, object>;
                    if (Json.Sub(choice, "message") != null)
                    {
                        int tokens = Json.Int(Json.Sub(o, "usage"), "prompt_tokens", 0);
                        if (tokens > 0) size = tokens;
                        return choice;
                    }
                    problem = NoAnswer + Text.Cap(raw ?? "", 300);
                }
                catch (UnauthorizedAccessException e) { if (!Ended(r)) Fail(r, e.Message); return null; }
                catch (ServerError e) { status = e.Status; problem = e.Message; }
                catch (Exception e) { problem = e.Message; }
                if (Ended(r)) return null;

                if (!shorter && status >= 400 && Regex.IsMatch(problem, "exceed_context_size|context (?:size|length|window)", RegexOptions.IgnoreCase))
                {
                    shorter = true;
                    var n = Regex.Match(problem, "\"n_prompt_tokens\"\\s*:\\s*(\\d{1,9})");
                    var c = Regex.Match(problem, "\"n_ctx\"\\s*:\\s*(\\d{1,9})");
                    if (c.Success) context = int.Parse(c.Groups[1].Value);
                    size = n.Success ? int.Parse(n.Groups[1].Value) : Math.Max(size, Context());
                    if (MakeRoom(true)) { Note("model", "the chat was too long and has been shortened"); continue; }
                }
                // 0: no connection, or it broke off; 408 (no answer within the time given) isn't tried again
                if (again || !(status == 0 || status == 429 || status >= 500)) { Fail(r, problem); return null; }
                again = true;
                Note("model", "the server is busy or not ready, trying once more");
                for (int t = 0; t < RetryWaitMs && !Over(); t += 200) Thread.Sleep(200);
            }
        }

        // ---------------------------------------------------------------- room in the context
        /// <summary>Shortens what the model needs least, oldest first: tool results of earlier steps, then its own reasoning and
        /// long arguments in earlier steps, then the newest results. Never the system message, the task or an answer.
        /// Returns whether anything changed.</summary>
        bool MakeRoom(bool refused)
        {
            if (!refused && (size < 8000 || size <= Context() * Full)) return false;
            double goal = Context() * (refused ? GoalAfterRefusal : Goal), most = refused ? goal : Context() * Full, before = size;
            int newest = msgs.FindLastIndex(m => Role(m) == "assistant");
            for (int i = 0; i < newest && size > goal; i++)
                if (Role(msgs[i]) == "tool") ShortenResult(i, Short);
            for (int i = 0; i < newest && size > goal; i++)
            {
                if (Role(msgs[i]) != "assistant") continue;
                var m = new Dictionary<string, object>((Dictionary<string, object>)msgs[i]);
                m.Remove("reasoning_content");
                if (m.ContainsKey("tool_calls")) m["tool_calls"] = Json.Arr(m, "tool_calls").Select(ShortenCall).ToList();
                Replace(i, m);
            }
            var rest = Enumerable.Range(newest + 1, msgs.Count - newest - 1).Where(i => Role(msgs[i]) == "tool").ToList();
            if (size > most && rest.Count > 0)
            {
                double others = size - rest.Sum(i => Length(msgs[i])) / 3.0;
                int each = (int)Math.Max(1000, (most - others) * 3 / rest.Count);
                foreach (var i in rest) ShortenResult(i, each);
            }
            return size < before;
        }

        static string Role(object m) { return Json.Str(m as Dictionary<string, object>, "role", ""); }

        void ShortenResult(int i, int max)
        {
            var old = (Dictionary<string, object>)msgs[i];
            var text = old.ContainsKey("content") ? old["content"] as string : null;
            if (text == null || text.Length <= Math.Max(Long, max + 200)) return;
            var m = new Dictionary<string, object>(old);      // a copy: the caller's own messages stay as they are
            m["content"] = Text.Cap(text, max) + "\n[Shortened to make room. Call the tool again if you need the rest.]";
            Replace(i, m);
        }

        static object ShortenCall(object call)
        {
            var c = call as Dictionary<string, object>;
            var f = Json.Sub(c, "function");
            if (f == null || Json.Str(f, "arguments", "").Length <= Long) return call;
            Dictionary<string, object> a;
            try { a = Json.Obj(Json.Str(f, "arguments")); } catch { a = null; }
            if (a == null) return call;
            var c2 = new Dictionary<string, object>(c);
            var f2 = new Dictionary<string, object>(f);
            f2["arguments"] = Json.Write(ShortenValue(a));
            c2["function"] = f2;
            return c2;
        }

        static object ShortenValue(object v)
        {
            var s = v as string;
            if (s != null) return s.Length > Long ? Text.Cap(s, Short) : s;
            var d = v as Dictionary<string, object>;
            if (d != null) return d.ToDictionary(kv => kv.Key, kv => ShortenValue(kv.Value));
            var l = v as IEnumerable;
            return l == null ? v : l.Cast<object>().Select(ShortenValue).ToList();
        }

        /// <summary>The context size from the server; asked once in a run, and only when the chat has grown.</summary>
        int Context()
        {
            if (context > 0) return context;
            try { context = Json.Int(Json.Sub(Json.Obj(App.Client.Request("GET", "/props", null, 10000, null, Over)), "default_generation_settings"), "n_ctx", 0); }
            catch (Exception e) { Log.W("context size: " + e.Message); }
            if (context < 1024) context = DefaultContext;
            return context;
        }

        /// <summary>The text in a message or list, in characters. A token is counted as 3 of them, which is on the safe side for code and prose.</summary>
        static double Length(object v)
        {
            if (v == null) return 0;
            var s = v as string;
            if (s != null) return s.Length;
            var d = v as Dictionary<string, object>;
            if (d != null) return d.Sum(kv => kv.Key.Length + 4 + Length(kv.Value));
            var l = v as IEnumerable;
            return l == null ? 4 : l.Cast<object>().Sum(x => Length(x));
        }

        void Add(object m) { msgs.Add(m); size += Length(m) / 3.0; }
        void Replace(int i, Dictionary<string, object> m)
        {
            size -= Math.Max(0, Length(msgs[i]) - Length(m)) / 4.0;      // counted lower than when adding: also the safe side
            msgs[i] = m;
        }

        // ---------------------------------------------------------------- stop, time and notes
        bool IsStopped() { try { return Stopped != null && Stopped(); } catch { return false; } }
        bool Over() { return IsStopped() || clock.Elapsed >= MaxTime; }

        bool Ended(Result r)
        {
            if (IsStopped()) r.Status = "stopped";
            else if (clock.Elapsed >= MaxTime) r.Status = "time";
            else return false;
            return true;
        }

        static void Fail(Result r, string why) { r.Status = "failed"; r.Error = why; }

        void Note(string kind, string text)
        {
            try { if (OnStep != null) OnStep(kind, text); } catch (Exception e) { Log.W("agent step: " + e.Message); }
        }
    }
}
