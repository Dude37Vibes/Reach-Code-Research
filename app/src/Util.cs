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
        // REACH_CODE_HOME (tests only): when set, the program, its data, the sign-in and the settings all live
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
            if (Utf16(data)) return false;
            int n = Math.Min(data.Length, 8000);
            for (int i = 0; i < n; i++) if (data[i] == 0) return true;
            return false;
        }
        static bool Utf16(byte[] d) { return d.Length >= 2 && ((d[0] == 0xFF && d[1] == 0xFE) || (d[0] == 0xFE && d[1] == 0xFF)); }
        /// <summary>The file's own encoding, with its byte order mark if it has one. What isn't valid UTF-8 is in this PC's Windows code page.</summary>
        public static Encoding Detect(byte[] data)
        {
            if (Utf16(data)) return new UnicodeEncoding(data[0] == 0xFE, true);
            if (data.Length >= 3 && data[0] == 0xEF && data[1] == 0xBB && data[2] == 0xBF) return new UTF8Encoding(true);
            try { new UTF8Encoding(false, true).GetCharCount(data); return new UTF8Encoding(false); }
            catch (DecoderFallbackException) { return Encoding.Default; }
        }
        public static string ReadText(string path, out Encoding enc, out bool crlf)
        {
            var bytes = File.ReadAllBytes(path);
            if (LooksBinary(bytes)) throw new IOException(path + " is a binary file, so it can't be changed as text.");
            enc = Detect(bytes);
            int skip = enc.GetPreamble().Length;   // Detect only returns an encoding with a mark when the file has it
            var s = enc.GetString(bytes, skip, bytes.Length - skip);
            crlf = s.Contains("\r\n");
            return s;
        }
        /// <summary>The whole file as text, in its own encoding and without a byte order mark.</summary>
        public static string Read(string path)
        {
            var b = File.ReadAllBytes(path);
            return Detect(b).GetString(b).TrimStart('\uFEFF');
        }
        static bool Holds(Encoding enc, string content) { return enc.GetString(enc.GetBytes(content)) == content; }
        static readonly System.Text.RegularExpressions.Regex Several = new System.Text.RegularExpressions.Regex("[\u00C2-\u00DF][\u0080-\u00BF]|[\u00E0-\u00EF][\u0080-\u00BF]{2}|[\u00F0-\u00F4][\u0080-\u00BF]{3}");
        /// <summary>Stops an edit that would turn a file holding both UTF-8 and other bytes into UTF-8: every accent in it would be garbled for good.</summary>
        public static void CheckHolds(string path, string content, Encoding enc)
        {
            if (enc is UTF8Encoding || enc is UnicodeEncoding || Holds(enc, content) || !File.Exists(path)) return;
            var raw = Encoding.GetEncoding(28591).GetString(File.ReadAllBytes(path));
            var found = Several.Matches(raw).Cast<System.Text.RegularExpressions.Match>().ToList();
            // A clean Windows file can hold such a pair by chance (a capital letter before a quotation mark). What gives UTF-8 away is an
            // accent or curly quote written in it (they begin with C3 or E2), or that the pairs outnumber the other letters.
            if (found.Any(m => m.Value[0] == '\u00C3' || m.Value[0] == '\u00E2') || found.Count > raw.Count(c => c >= '\u0080') - found.Sum(m => m.Length))
                throw new IOException(path + " holds a mix of UTF-8 and other bytes. This change has letters that need UTF-8, and writing the file so would garble the accents it has. Nothing was changed. Leave those letters out, or ask the user whether the file may be repaired first.");
        }
        /// <summary>Writes in the file's own encoding; as UTF-8 when the new text has letters that encoding can't hold. Returns a sentence about that, or "".</summary>
        public static string WriteText(string path, string content, Encoding enc)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(path)));
            var said = "";
            if (!Holds(enc, content))
            {
                // Windows PowerShell 5.1 reads a script without a mark in the Windows code page
                bool mark = System.Text.RegularExpressions.Regex.IsMatch(path, @"\.(ps1|psm1|psd1)$", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                enc = new UTF8Encoding(mark);
                said = " The file was in the Windows code page, which can't hold some of the new letters, so it is now UTF-8" + (mark ? " with a byte order mark" : "") + ".";
            }
            File.WriteAllText(path, content, enc);
            return said;
        }
        /// <summary>Writes a small file so that it is whole at any moment: beside it first, then in its place.</summary>
        public static void Replace(string path, string content)
        {
            File.WriteAllText(path + ".new", content);
            if (File.Exists(path)) File.Replace(path + ".new", path, null); else File.Move(path + ".new", path);
        }
        public static string FileSha(string path)
        {
            using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(File.ReadAllBytes(path))).Replace("-", "");
        }
        public static string Sha(string s)
        {
            using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(Encoding.UTF8.GetBytes(s ?? ""))).Replace("-", "").Substring(0, 16);
        }
    }
}
