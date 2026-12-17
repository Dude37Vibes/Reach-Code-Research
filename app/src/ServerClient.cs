using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;

namespace ReachCode
{
    /// <summary>A request the server refused or never answered. Status: the HTTP status, 408 when no answer came in the
    /// time given, 0 when there was no connection.</summary>
    public class ServerError : Exception
    {
        public readonly int Status;
        public ServerError(int status, string message) : base(message) { Status = status; }
    }

    /// <summary>Talks to the Reach server on the home PC (the gateway on port 8080).</summary>
    public class ServerClient
    {
        public string Server;   // e.g. http://my-server-pc:8080
        public string Cookie;   // reach_session=...
        public string User;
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

        /// <summary>The Reach address chosen on the first-run page.</summary>
        public void SetServer(string server) { lock (this) { if (Server != server) { Server = server; Cookie = null; } Save(); } }

        /// <summary>The sign-in comes from the page (its reach_session cookie); kept here for update checks and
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

        internal HttpWebRequest Make(string method, string path, int timeoutMs)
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

        public string Request(string method, string path, string jsonBody, int timeoutMs, Dictionary<string, string> headers = null, Func<bool> stopped = null)
        {
            var r = Make(method, path, timeoutMs);
            if (headers != null) foreach (var kv in headers) r.Headers[kv.Key] = kv.Value;
            // a long request ends as soon as the user presses Stop, also while connecting; the server then frees the model too
            using (stopped == null ? null : new System.Threading.Timer(_ => { if (stopped()) r.Abort(); }, null, 250, 250))
            try
            {
                if (jsonBody != null)
                {
                    r.ContentType = "application/json";
                    var b = Encoding.UTF8.GetBytes(jsonBody);
                    using (var s = r.GetRequestStream()) s.Write(b, 0, b.Length);
                }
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
                        throw new ServerError((int)hr.StatusCode, "Server answered " + (int)hr.StatusCode + ": " + Text.Cap(rd.ReadToEnd(), 400));
                }
                throw new ServerError(e.Status == WebExceptionStatus.Timeout ? 408 : 0, "Could not reach the Reach server (" + e.Message + ").");
            }
        }

    }
}
