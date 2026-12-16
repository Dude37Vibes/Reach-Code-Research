using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;

namespace ReachCode
{
    /// <summary>Talks to the Reach server on the home PC (the gateway on port 8080).</summary>
    public class ServerClient
    {
        public string Server;   // e.g. http://my-server-pc:8080
        public string Cookie;   // reach_session=...
        public string User;
        public Dictionary<string, object> Config;
        static string AuthFile { get { return Path.Combine(Paths.Roaming, "auth.dat"); } }

        public bool SignedIn { get { return !string.IsNullOrEmpty(Cookie); } }

        public static ServerClient LoadSaved()
        {
            var c = new ServerClient();
            var saved = Json.Obj(Secret.Load(AuthFile));
            if (saved != null)
            {
                c.Server = Json.Str(saved, "server");
                c.Cookie = Json.Str(saved, "cookie");
                c.User = Json.Str(saved, "user");
            }
            return c;
        }

        public void Save() { Secret.Save(AuthFile, Json.Write(Json.D("server", Server, "cookie", Cookie, "user", User))); }

        /// <summary>2.0: the Reach address chosen on the first-run page.</summary>
        public void SetServer(string server) { lock (this) { if (Server != server) { Server = server; Cookie = null; } Save(); } }

        /// <summary>2.0: the sign-in comes from the page (its reach_session cookie); kept here for update checks and
        /// handed back to the page after an update, so the owner stays signed in.</summary>
        public void SetCookieValue(string value)
        {
            lock (this)
            {
                var c = string.IsNullOrEmpty(value) ? null : "reach_session=" + value;
                if (c == Cookie) return;
                Cookie = c;
                Save();
            }
        }
        public string CookieValue { get { var c = Cookie ?? ""; return c.StartsWith("reach_session=") ? c.Substring("reach_session=".Length) : null; } }

        public static string NormalizeServer(string s)
        {
            s = (s ?? "").Trim().TrimEnd('/');
            if (s.Length == 0) s = "http://localhost:8080";   // the app on the server PC itself
            if (!s.StartsWith("http://") && !s.StartsWith("https://")) s = "http://" + s;
            if (!Regex.IsMatch(s, @":\d+$") && s.StartsWith("http://")) s += ":8080";
            return s;
        }

        HttpWebRequest Make(string method, string path, int timeoutMs)
        {
            var r = (HttpWebRequest)WebRequest.Create(Server + path);
            r.Method = method;
            r.Timeout = timeoutMs;
            r.ReadWriteTimeout = timeoutMs;
            r.AllowAutoRedirect = false;
            r.Proxy = null;
            r.UserAgent = "ReachCode/" + App.Version;
            if (!string.IsNullOrEmpty(Cookie)) r.Headers["Cookie"] = Cookie;
            r.Headers["X-Reach"] = "1";
            r.Headers["X-Reach-Client"] = "code";
            r.Headers["X-Reach-PC"] = Environment.MachineName;
            return r;
        }

        /// <summary>Downloads a file from the Reach server (used for app updates).</summary>
        public void Download(string path, string dest)
        {
            var r = Make("GET", path, 10 * 60 * 1000);
            using (var resp = (HttpWebResponse)r.GetResponse())
            {
                if ((int)resp.StatusCode != 200) throw new Exception("The server answered " + (int)resp.StatusCode);
                using (var src = resp.GetResponseStream())
                using (var f = File.Create(dest)) src.CopyTo(f);
            }
        }

        /// <summary>Asks the server whether this app's model request is queued behind someone else's.</summary>
        public string WaitingFor()
        {
            try
            {
                var o = Json.Obj(Request("GET", "/reach/api/busy?client=code", null, 8000));
                if (o == null || !Json.Bool(o, "waiting", false)) return null;
                var ahead = Json.Int(o, "ahead", 1);
                return Json.Str(o, "using", "another request") + (ahead > 1 ? " (" + ahead + " requests ahead)" : "");
            }
            catch { return null; }
        }

        public string Login(string server, string user, string password)
        {
            Server = NormalizeServer(server);
            Cookie = null;
            var r = Make("POST", "/reach/login", 30000);
            r.ContentType = "application/x-www-form-urlencoded";
            var body = Encoding.UTF8.GetBytes("name=" + Uri.EscapeDataString(user ?? "") + "&pw=" + Uri.EscapeDataString(password ?? ""));
            try
            {
                using (var s = r.GetRequestStream()) s.Write(body, 0, body.Length);
                using (var resp = (HttpWebResponse)r.GetResponse())
                {
                    var sc = resp.Headers["Set-Cookie"] ?? "";
                    var m = Regex.Match(sc, @"reach_session=([A-Za-z0-9_-]+)");
                    if ((int)resp.StatusCode == 303 && m.Success)
                    {
                        Cookie = "reach_session=" + m.Groups[1].Value;
                        User = user;
                        Save();
                        return null;
                    }
                    return "The server did not accept the sign-in.";
                }
            }
            catch (WebException e)
            {
                var hr = e.Response as HttpWebResponse;
                if (hr != null && (int)hr.StatusCode == 401) return "Wrong user name or password.";
                if (hr != null && (int)hr.StatusCode == 429) return "Too many wrong tries. Wait a minute and try again.";
                return "Could not reach the Reach server at " + Server + " (" + e.Message + "). Is the home PC on and Reach started?";
            }
        }

        public void Logout()
        {
            try { Request("GET", "/reach/logout", null, 10000); } catch { }
            Cookie = null;
            User = null;
            try { File.Delete(AuthFile); } catch { }
        }

        public string Request(string method, string path, string jsonBody, int timeoutMs, Dictionary<string, string> headers = null, Func<bool> stopped = null)
        {
            var r = Make(method, path, timeoutMs);
            if (headers != null) foreach (var kv in headers) r.Headers[kv.Key] = kv.Value;
            if (jsonBody != null)
            {
                r.ContentType = "application/json";
                var b = Encoding.UTF8.GetBytes(jsonBody);
                using (var s = r.GetRequestStream()) s.Write(b, 0, b.Length);
            }
            // a long request ends as soon as the user presses Stop; the server then frees the model too
            using (stopped == null ? null : new System.Threading.Timer(_ => { if (stopped()) r.Abort(); }, null, 250, 250))
            try
            {
                using (var resp = (HttpWebResponse)r.GetResponse())
                using (var rd = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                {
                    if ((int)resp.StatusCode == 303) throw new UnauthorizedAccessException("signed out");
                    return rd.ReadToEnd();
                }
            }
            catch (WebException e)
            {
                var hr = e.Response as HttpWebResponse;
                if (hr != null && (int)hr.StatusCode == 401) { throw new UnauthorizedAccessException("Your sign-in has ended. Sign in again."); }
                if (hr != null)
                {
                    using (var rd = new StreamReader(hr.GetResponseStream(), Encoding.UTF8))
                        throw new Exception("Server answered " + (int)hr.StatusCode + ": " + Text.Cap(rd.ReadToEnd(), 400));
                }
                throw new Exception("Could not reach the Reach server (" + e.Message + ").");
            }
        }

        public Dictionary<string, object> LoadConfig()
        {
            Config = Json.Obj(Request("GET", "/reach/api/code/config", null, 60000));
            return Config;
        }

        /// <summary>Runs one of the home server's tools (web search, pages, archive, browser...).</summary>
        public string RunServerTool(string sessionId, string tool, object args)
        {
            var h = new Dictionary<string, string>();
            h["X-Conversation-Id"] = "code-" + sessionId;
            h["Origin"] = Server;
            var raw = Request("POST", "/tools", Json.Write(Json.D("tool", tool, "params", args)), 4 * 3600 * 1000, h);
            var o = Json.Obj(raw);
            if (o == null) return raw;
            if (o.ContainsKey("error")) return "Error: " + Json.Str(o, "error");
            if (o.ContainsKey("plain_text_response")) return Json.Str(o, "plain_text_response");
            return raw;
        }

        /// <summary>Streams a chat completion. onDelta gets each parsed chunk. Returns when the stream ends.</summary>
        public void StreamChat(Dictionary<string, object> body, Action<Dictionary<string, object>> onDelta, Func<bool> cancelled, Action<HttpWebRequest> onRequest,
                               Action<string> onWaiting = null)
        {
            var r = Make("POST", "/v1/chat/completions", 6 * 3600 * 1000);
            r.ContentType = "application/json";
            r.Headers["Origin"] = Server;
            r.SendChunked = false;
            var b = Encoding.UTF8.GetBytes(Json.Write(body));
            r.ContentLength = b.Length;
            if (onRequest != null) onRequest(r);
            // While the model is busy with someone else's request, tell the window who it is waiting for.
            bool started = false, reported = false;
            System.Threading.Timer watch = null;
            if (onWaiting != null)
                watch = new System.Threading.Timer(_ =>
                {
                    if (started) return;
                    var who = WaitingFor();
                    if (started) return;
                    if (who != null || reported) { reported = who != null; onWaiting(who); }
                }, null, 1500, 3000);
            try
            {
                using (var s = r.GetRequestStream()) s.Write(b, 0, b.Length);
                HttpWebResponse resp;
                try { resp = (HttpWebResponse)r.GetResponse(); }
                catch (WebException e)
                {
                    var hr = e.Response as HttpWebResponse;
                    if (hr != null && (int)hr.StatusCode == 401) throw new UnauthorizedAccessException("Your sign-in has ended. Sign in again.");
                    if (hr != null) using (var rd = new StreamReader(hr.GetResponseStream())) throw new Exception("The model server answered " + (int)hr.StatusCode + ": " + Text.Cap(rd.ReadToEnd(), 600));
                    throw;
                }
                using (resp)
                using (var rd = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                {
                    string line;
                    while ((line = rd.ReadLine()) != null)
                    {
                        if (cancelled()) { r.Abort(); return; }
                        if (!line.StartsWith("data:")) continue;
                        if (!started)
                        {
                            started = true;
                            if (watch != null) watch.Dispose();
                            if (reported) onWaiting(null);
                        }
                        var data = line.Substring(5).Trim();
                        if (data == "[DONE]") return;
                        var o = Json.Obj(data);
                        if (o != null) onDelta(o);
                    }
                }
            }
            finally { started = true; if (watch != null) watch.Dispose(); }
        }
    }
}
