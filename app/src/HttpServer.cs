using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace ReachCode
{
    public class Request
    {
        public string Method, Path, Query, Body;
        public Dictionary<string, string> Headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public string Q(string name)
        {
            foreach (var part in (Query ?? "").Split('&'))
            {
                var i = part.IndexOf('=');
                if (i > 0 && Uri.UnescapeDataString(part.Substring(0, i)) == name)
                    return Uri.UnescapeDataString(part.Substring(i + 1).Replace("+", " "));
            }
            return null;
        }
    }

    public class Response
    {
        public int Status = 200;
        public string ContentType = "application/json; charset=utf-8";
        public byte[] Body = new byte[0];
        public Dictionary<string, string> Headers = new Dictionary<string, string>();
        public static Response JsonOf(object o, int status = 200)
        {
            return new Response { Status = status, Body = Encoding.UTF8.GetBytes(Json.Write(o)) };
        }
    }

    /// <summary>A tiny HTTP server on 127.0.0.1 for the app window. Only this PC can reach it.</summary>
    public class HttpServer
    {
        TcpListener listener;
        public int Port;
        public Func<Request, Response> Handler;
        public string Key;
        readonly List<BlockingCollection<string>> clients = new List<BlockingCollection<string>>();
        public DateTime LastClientSeen = DateTime.Now;

        public int WantedPort;   // after an update, the same port, so the open window reconnects on its own

        public void Start()
        {
            listener = null;
            // the wanted port can stay busy for a moment after the old copy exits: retry for up to 10 s
            for (int i = 0; WantedPort > 0 && i < 20 && listener == null; i++)
            {
                var l = new TcpListener(IPAddress.Loopback, WantedPort);
                try { l.Start(); listener = l; }
                catch (SocketException e) { if (i == 19) Log.W("port " + WantedPort + " busy: " + e.Message); else Thread.Sleep(500); }
            }
            if (listener == null) { listener = new TcpListener(IPAddress.Loopback, 0); listener.Start(); }
            Port = ((IPEndPoint)listener.LocalEndpoint).Port;
            var t = new Thread(() =>
            {
                while (true)
                {
                    try
                    {
                        var c = listener.AcceptTcpClient();
                        ThreadPool.QueueUserWorkItem(_ => Serve(c));
                    }
                    catch (Exception e) { Log.W("accept: " + e.Message); Thread.Sleep(200); }
                }
            });
            t.IsBackground = true;
            t.Start();
        }

        public int ClientCount { get { lock (clients) return clients.Count; } }

        public void Broadcast(object evt)
        {
            var line = "data: " + Json.Write(evt) + "\n\n";
            lock (clients) foreach (var c in clients) c.TryAdd(line);
        }

        static string ReadLine(Stream s)
        {
            var sb = new StringBuilder();
            while (true)
            {
                int b = s.ReadByte();
                if (b < 0) return sb.Length > 0 ? sb.ToString() : null;
                if (b == '\n') break;
                if (b != '\r') sb.Append((char)b);
                if (sb.Length > 16384) throw new IOException("header too long");
            }
            return sb.ToString();
        }

        void Serve(TcpClient c)
        {
            using (c)
            {
                try
                {
                    c.ReceiveTimeout = 30000;
                    var s = c.GetStream();
                    var first = ReadLine(s);
                    if (string.IsNullOrEmpty(first)) return;
                    var parts = first.Split(' ');
                    if (parts.Length < 2) return;
                    var req = new Request { Method = parts[0].ToUpperInvariant() };
                    var target = parts[1];
                    var qi = target.IndexOf('?');
                    req.Path = qi >= 0 ? target.Substring(0, qi) : target;
                    req.Query = qi >= 0 ? target.Substring(qi + 1) : "";
                    string h;
                    while (!string.IsNullOrEmpty(h = ReadLine(s)))
                    {
                        var i = h.IndexOf(':');
                        if (i > 0) req.Headers[h.Substring(0, i).Trim()] = h.Substring(i + 1).Trim();
                    }
                    if (!((IPEndPoint)c.Client.RemoteEndPoint).Address.Equals(IPAddress.Loopback)) return;
                    // the body is read before any refusal, so the refusal reaches the caller instead of a reset connection
                    string len;
                    if (req.Headers.TryGetValue("Content-Length", out len))
                    {
                        int n = int.Parse(len);
                        if (n > 50 * 1024 * 1024) return;
                        var buf = new byte[n];
                        int got = 0;
                        while (got < n) { int r = s.Read(buf, got, n - got); if (r <= 0) break; got += r; }
                        req.Body = Encoding.UTF8.GetString(buf, 0, got);
                    }
                    // Only this app's own pages may talk to it (guards against other web pages on this PC).
                    string host;
                    req.Headers.TryGetValue("Host", out host);
                    if (host != "127.0.0.1:" + Port && host != "localhost:" + Port) { Write(s, new Response { Status = 403, ContentType = "text/plain", Body = Encoding.UTF8.GetBytes("forbidden") }); return; }
                    string origin;
                    req.Headers.TryGetValue("Origin", out origin);
                    // 2.0 tool service: called by the Reach page inside the app window. Its Origin must be the Reach address
                    // exactly, and every call (not the browser's preflight) must carry this start's secret.
                    bool service = req.Path == "/mcp" || req.Path.StartsWith("/rc/");
                    if (service)
                    {
                        var allowed = ServiceOrigin == null ? null : ServiceOrigin();
                        if (allowed == null || origin != allowed) { Write(s, new Response { Status = 403, ContentType = "text/plain", Body = Encoding.UTF8.GetBytes("forbidden") }); return; }
                        if (req.Method == "OPTIONS") { Write(s, Cors(new Response { Status = 204, Body = new byte[0] }, allowed)); return; }
                        string sec;
                        req.Headers.TryGetValue("X-Reach-Code-Secret", out sec);
                        if (ServiceSecret == null || sec == null || !SameSecret(sec, ServiceSecret())) { Write(s, Cors(Response.JsonOf(Json.D("error", "forbidden"), 403), allowed)); return; }
                    }
                    else if (origin != null && origin != "http://127.0.0.1:" + Port && origin != "http://localhost:" + Port)
                    { Write(s, new Response { Status = 403, ContentType = "text/plain", Body = Encoding.UTF8.GetBytes("forbidden") }); return; }
                    if (req.Path.StartsWith("/api/"))
                    {
                        string k;
                        req.Headers.TryGetValue("X-Reach-Key", out k);
                        if ((k ?? req.Q("k")) != Key) { Write(s, Response.JsonOf(Json.D("error", "forbidden"), 403)); return; }
                        LastClientSeen = DateTime.Now;
                    }
                    if (req.Path == "/api/events") { Events(c, s); return; }
                    Response resp;
                    try { resp = Handler(req); }
                    catch (Exception e) { Log.W("handler " + req.Path + ": " + e); resp = Response.JsonOf(Json.D("error", e.Message), 500); }
                    if (service) resp = Cors(resp, origin);
                    Write(s, resp);
                }
                catch (Exception e) { if (!(e is IOException)) Log.W("serve: " + e.Message); }
            }
        }

        public Func<string> ServiceOrigin, ServiceSecret;

        static bool SameSecret(string a, string b)
        {
            if (a == null || b == null || a.Length != b.Length) return false;
            int d = 0;
            for (int i = 0; i < a.Length; i++) d |= a[i] ^ b[i];
            return d == 0;
        }

        static Response Cors(Response r, string origin)
        {
            r.Headers["Access-Control-Allow-Origin"] = origin;
            r.Headers["Vary"] = "Origin";
            r.Headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS";
            r.Headers["Access-Control-Allow-Headers"] = "Content-Type, Accept, X-Reach-Code-Secret, Mcp-Session-Id, Mcp-Protocol-Version, Mcp-Method, Mcp-Name, Last-Event-ID";
            r.Headers["Access-Control-Expose-Headers"] = "Mcp-Session-Id";
            r.Headers["Access-Control-Max-Age"] = "600";
            return r;
        }

        static void Write(Stream s, Response r)
        {
            var extra = new StringBuilder();
            foreach (var kv in r.Headers) extra.Append(kv.Key).Append(": ").Append(kv.Value).Append("\r\n");
            var head = "HTTP/1.1 " + r.Status + " " + (r.Status == 200 ? "OK" : r.Status == 202 ? "Accepted" : r.Status == 204 ? "No Content" : "Status") + "\r\n" +
                       (r.Status == 204 ? "" : "Content-Type: " + r.ContentType + "\r\n") + "Content-Length: " + r.Body.Length + "\r\n" + extra +
                       "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n";
            var hb = Encoding.ASCII.GetBytes(head);
            s.Write(hb, 0, hb.Length);
            s.Write(r.Body, 0, r.Body.Length);
            s.Flush();
        }

        void Events(TcpClient c, Stream s)
        {
            var q = new BlockingCollection<string>(10000);
            lock (clients) clients.Add(q);
            try
            {
                c.SendTimeout = 15000;
                var hb = Encoding.ASCII.GetBytes("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: keep-alive\r\n\r\n: hello\n\n");
                s.Write(hb, 0, hb.Length);
                s.Flush();
                while (true)
                {
                    string line;
                    if (!q.TryTake(out line, 15000)) line = ": ping\n\n";
                    var b = Encoding.UTF8.GetBytes(line);
                    s.Write(b, 0, b.Length);
                    s.Flush();
                    LastClientSeen = DateTime.Now;
                }
            }
            catch (Exception) { }
            finally { lock (clients) clients.Remove(q); }
        }
    }
}
