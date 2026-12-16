using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;

namespace ReachCode
{
    public static class Json
    {
        static JavaScriptSerializer S()
        {
            var s = new JavaScriptSerializer();
            s.MaxJsonLength = int.MaxValue;
            s.RecursionLimit = 1000;
            return s;
        }
        public static string Write(object o) { return S().Serialize(o); }
        public static object Read(string s) { return string.IsNullOrEmpty(s) ? null : S().DeserializeObject(s); }
        public static Dictionary<string, object> Obj(string s) { return Read(s) as Dictionary<string, object>; }

        public static string Str(IDictionary<string, object> d, string k, string def = null)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v) || v == null) return def;
            return v is string ? (string)v : Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture);
        }
        public static int Int(IDictionary<string, object> d, string k, int def)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v) || v == null) return def;
            try { return Convert.ToInt32(v, System.Globalization.CultureInfo.InvariantCulture); } catch { return def; }
        }
        public static double Num(IDictionary<string, object> d, string k, double def)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v) || v == null) return def;
            try { return Convert.ToDouble(v, System.Globalization.CultureInfo.InvariantCulture); } catch { return def; }
        }
        public static bool Bool(IDictionary<string, object> d, string k, bool def)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v) || v == null) return def;
            if (v is bool) return (bool)v;
            var s = Convert.ToString(v).ToLowerInvariant();
            return s == "true" || s == "1" || s == "yes";
        }
        public static List<object> Arr(IDictionary<string, object> d, string k)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v) || v == null) return new List<object>();
            var e = v as IEnumerable;
            if (e == null || v is string) return new List<object>();
            return e.Cast<object>().ToList();
        }
        public static Dictionary<string, object> Sub(IDictionary<string, object> d, string k)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v)) return null;
            return v as Dictionary<string, object>;
        }
        public static Dictionary<string, object> D(params object[] kv)
        {
            var d = new Dictionary<string, object>();
            for (int i = 0; i + 1 < kv.Length; i += 2) d[(string)kv[i]] = kv[i + 1];
            return d;
        }
    }

    public static class Paths
    {
        // REACH_CODE_HOME (tests only, 1.2.4): when set, the program, its data, the sign-in and the settings all live
        // under that folder, and nothing outside it is touched: no shortcuts, no uninstall entry, no other copy stopped.
        // When it is not set, every path below is exactly as before.
        public static readonly string Home = ReadHome();
        public static bool TestHome { get { return Home != null; } }
        /// <summary>The user's own Reach App folder for REACH.md and commands (~\.reach; inside the test home in tests).</summary>
        public static string UserReach { get { return TestHome ? Path.Combine(Home, "profile", ".reach") : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".reach"); } }
        static string ReadHome()
        {
            var h = Environment.GetEnvironmentVariable("REACH_CODE_HOME");
            if (string.IsNullOrWhiteSpace(h)) return null;
            return Path.GetFullPath(h.Trim()).TrimEnd('\\');
        }
        public static string Roaming { get { return Dir(TestHome ? Path.Combine(Home, "roaming") : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "ReachCode")); } }
        public static string Local { get { return Dir(TestHome ? Path.Combine(Home, "local") : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ReachCode")); } }
        public static string Install { get { return TestHome ? Path.Combine(Home, "program") : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "ReachCode"); } }
        public static string Sessions { get { return Dir(Path.Combine(Local, "sessions")); } }
        public static string Checkpoints { get { return Dir(Path.Combine(Local, "checkpoints")); } }
        public static string LogFile { get { return Path.Combine(Local, "reach-code.log"); } }
        public static string Dir(string p) { Directory.CreateDirectory(p); return p; }
    }

    public static class Log
    {
        static readonly object L = new object();
        public static void W(string msg)
        {
            try
            {
                lock (L)
                {
                    var f = Paths.LogFile;
                    if (File.Exists(f) && new FileInfo(f).Length > 4000000) File.Delete(f);
                    File.AppendAllText(f, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss ") + msg + Environment.NewLine);
                }
            }
            catch { }
        }
    }

    public static class Secret
    {
        public static void Save(string file, string text)
        {
            var data = ProtectedData.Protect(Encoding.UTF8.GetBytes(text), Encoding.UTF8.GetBytes("ReachCode"), DataProtectionScope.CurrentUser);
            File.WriteAllBytes(file, data);
        }
        public static string Load(string file)
        {
            try
            {
                if (!File.Exists(file)) return null;
                return Encoding.UTF8.GetString(ProtectedData.Unprotect(File.ReadAllBytes(file), Encoding.UTF8.GetBytes("ReachCode"), DataProtectionScope.CurrentUser));
            }
            catch { return null; }
        }
    }

    public static class Text
    {
        public static string Cap(string s, int max)
        {
            if (s == null) return "";
            if (s.Length <= max) return s;
            int head = max * 2 / 3, tail = max - head;
            return s.Substring(0, head) + "\n\n[... " + (s.Length - max) + " characters cut ...]\n\n" + s.Substring(s.Length - tail);
        }
        public static string RandomId(int bytes)
        {
            var b = new byte[bytes];
            using (var r = RandomNumberGenerator.Create()) r.GetBytes(b);
            return BitConverter.ToString(b).Replace("-", "").ToLowerInvariant();
        }
        public static bool LooksBinary(byte[] data)
        {
            int n = Math.Min(data.Length, 8000);
            for (int i = 0; i < n; i++) if (data[i] == 0) return true;
            return false;
        }
        public static Encoding Detect(byte[] data, out bool bom)
        {
            bom = data.Length >= 3 && data[0] == 0xEF && data[1] == 0xBB && data[2] == 0xBF;
            if (data.Length >= 2 && data[0] == 0xFF && data[1] == 0xFE) { bom = true; return Encoding.Unicode; }
            return new UTF8Encoding(false);
        }
        public static string ReadText(string path, out bool bom, out bool crlf)
        {
            var bytes = File.ReadAllBytes(path);
            var enc = Detect(bytes, out bom);
            var s = enc.GetString(bytes);
            if (s.Length > 0 && s[0] == '﻿') s = s.Substring(1);
            crlf = s.Contains("\r\n");
            return s;
        }
        public static void WriteText(string path, string content, bool bom)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(path)));
            File.WriteAllText(path, content, new UTF8Encoding(bom));
        }
        public static string Sha(string s)
        {
            using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(Encoding.UTF8.GetBytes(s ?? ""))).Replace("-", "").Substring(0, 16);
        }
    }
}
