// Shared by the Reach Server installer and the Reach App: finding the latest release of this repository, and
// downloading files with resume, retries, a host allow-list and a SHA-256 check. .NET Framework 4.8, no packages.
//
// Trust: releases come only from the GitHub repository named in Repo, over HTTPS. A release's manifest.json gives
// each installer's size and SHA-256; files from outside this repository (llama.cpp, the model, Python) are pinned by
// SHA-256 in externals.json, which ships inside the program files. Nothing is ever fetched from an address that a
// web page, a response or a setting supplied.
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Threading;
using System.Web.Script.Serialization;

namespace ReachShared
{
    public static class Release
    {
        public const string Repo = "Dude37Vibes/Reach-Code-Research";
        // the model's source; a download from huggingface.co must start in this repository
        const string HuggingFacePath = "/mradermacher/Qwen3.6-35B-A3B-Fable-5-Distill-heretic-GGUF/resolve/";
        static readonly string[] GitHubHosts = { "api.github.com", "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com" };

        static Release()
        {
            ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12 | (SecurityProtocolType)12288;   // TLS 1.2 and 1.3
        }

        public class Asset { public string Name, Url; public long Size; public string Sha256; }
        /// <summary>An optional add-on of a release: a zip for one part of Reach ("app" or "server").</summary>
        public class Addon { public string Id, Name, Description, Needs, Part; public Asset File; public long Fetches; }
        public class Info { public string Version, Tag, Notes; public Asset Server, App; public List<Addon> Addons = new List<Addon>(); public Dictionary<string, object> Manifest; }

        /// <summary>An address outside Reach's list. Trying again can't help, so it isn't retried.</summary>
        public class RefusedHostException : Exception
        {
            public readonly string Host;
            public RefusedHostException(Uri u) : base("Reach refused to contact " + u.Host + (u.Scheme != "https" ? " without HTTPS" : "") + ": it isn't on Reach's list of download servers.") { Host = u.Host; }
        }

        /// <summary>The server answered, with an error.</summary>
        public class HttpException : Exception
        {
            public readonly int Code;
            public HttpException(int code, string host) : base("HTTP " + code + " from " + host) { Code = code; }
        }

        class WrongFileException : IOException { public WrongFileException(string m) : base(m) { } }

        /// <summary>What the user can do about a failed download.</summary>
        static string Advice(Exception e)
        {
            if (e is WrongFileException) return "The file on the server isn't the one this version of Reach expects. Try again later, or get the newest installer.";
            if (e is HttpException) return "The server answered with an error. Try again later; the part already downloaded is kept.";
            int win32 = e is IOException && (e.HResult & 0xFFFF0000) == 0x80070000 ? e.HResult & 0xFFFF : 0;
            if (win32 == 112 || win32 == 39) return "The drive is full. Free some space and try again; the part already downloaded is kept.";
            if (win32 == 32 || win32 == 33) return "Another program has the file open. Close it, or restart the PC, and try again.";
            if (e is UnauthorizedAccessException) return "Windows doesn't let Reach write there. Check the folder's permissions and any security program.";
            return "Check the internet connection and try again; the part already downloaded is kept.";
        }

        /// <summary>May this address be contacted? first is the address the download started from. Every source uses the
        /// exact host list, except Hugging Face: it hands downloads to servers that differ by region and change over
        /// time, so a download that started in the pinned repository there may be redirected to huggingface.co, *.huggingface.co or
        /// *.hf.co. What was downloaded is only accepted if its size and SHA-256 match the pinned ones.</summary>
        static bool Allowed(Uri u, Uri first, string[] hosts)
        {
            if (u.Scheme != "https" || !u.IsDefaultPort) return false;
            var h = u.Host.ToLowerInvariant();
            if (first.Host.ToLowerInvariant() != "huggingface.co") return Array.IndexOf(hosts, h) >= 0;
            if (Array.IndexOf(hosts, "huggingface.co") < 0 || !first.AbsolutePath.StartsWith(HuggingFacePath, StringComparison.Ordinal)) return false;
            return h == "huggingface.co" || h.EndsWith(".huggingface.co", StringComparison.Ordinal) || h.EndsWith(".hf.co", StringComparison.Ordinal);
        }

        static HttpWebRequest Req(string url, Uri first, string[] hosts)
        {
            var u = new Uri(url);
            if (!Allowed(u, first, hosts)) throw new RefusedHostException(u);
            var r = (HttpWebRequest)WebRequest.Create(u);
            r.UserAgent = "Reach-Updater";
            r.AllowAutoRedirect = false;   // redirects are followed by hand, so every hop is checked against the list
            r.Timeout = 30000; r.ReadWriteTimeout = 60000;
            return r;
        }

        static HttpWebResponse Get(string url, string[] hosts, long from = 0, string accept = null)
        {
            var first = new Uri(url);
            for (int hop = 0; hop < 6; hop++)
            {
                var r = Req(url, first, hosts);
                if (accept != null) r.Accept = accept;
                if (from > 0) r.AddRange(from);
                HttpWebResponse resp;
                try { resp = (HttpWebResponse)r.GetResponse(); }
                catch (WebException e) { if (e.Response == null) throw; resp = (HttpWebResponse)e.Response; }
                int code = (int)resp.StatusCode;
                if (code >= 300 && code < 400 && resp.Headers["Location"] != null)
                {
                    url = new Uri(new Uri(url), resp.Headers["Location"]).AbsoluteUri;   // AbsoluteUri keeps %-escapes; ToString() would break signed links
                    resp.Close();
                    continue;
                }
                if (code >= 400) { resp.Close(); throw new HttpException(code, new Uri(url).Host); }
                return resp;
            }
            throw new WebException("Too many redirects.");
        }

        public static string GetText(string url, string[] hosts, string accept = null)
        {
            using (var resp = Get(url, hosts, 0, accept))
            using (var rd = new StreamReader(resp.GetResponseStream())) return rd.ReadToEnd();
        }

        /// <summary>The latest published release of Repo, with its manifest. Throws if it can't be read.</summary>
        public static Info Latest()
        {
            var js = new JavaScriptSerializer { MaxJsonLength = 16 * 1024 * 1024 };
            var rel = js.Deserialize<Dictionary<string, object>>(GetText("https://api.github.com/repos/" + Repo + "/releases/latest", GitHubHosts, "application/vnd.github+json"));
            var info = new Info { Tag = rel["tag_name"] as string, Notes = rel.ContainsKey("body") ? rel["body"] as string : "" };
            string manifestUrl = null;
            var urls = new Dictionary<string, string>();
            foreach (Dictionary<string, object> a in (System.Collections.ArrayList)rel["assets"])
            {
                var name = a["name"] as string; var url = a["browser_download_url"] as string;
                urls[name] = url;
                if (name == "manifest.json") manifestUrl = url;
            }
            if (manifestUrl == null) throw new InvalidOperationException("The latest release has no manifest.json.");
            info.Manifest = js.Deserialize<Dictionary<string, object>>(GetText(manifestUrl, GitHubHosts));
            info.Version = info.Manifest["version"] as string;
            foreach (Dictionary<string, object> f in (System.Collections.ArrayList)info.Manifest["files"])
            {
                var name = f["name"] as string;
                if (!urls.ContainsKey(name)) continue;
                var asset = new Asset { Name = name, Url = urls[name], Size = Convert.ToInt64(f["size"]), Sha256 = ((string)f["sha256"]).ToLowerInvariant() };
                if ((f["part"] as string) == "server") info.Server = asset; else if ((f["part"] as string) == "app") info.App = asset;
            }
            // add-ons came later than the first releases; a fault in their list must never stop the update itself
            try { ReadAddons(info, urls); } catch { info.Addons.Clear(); }
            return info;
        }

        public static void ReadAddons(Info info, Dictionary<string, string> urls)
        {
            object list;
            if (!info.Manifest.TryGetValue("addons", out list)) return;
            foreach (Dictionary<string, object> a in (System.Collections.ArrayList)list)
            {
                var file = a["file"] as string;
                if (file == null || !urls.ContainsKey(file)) continue;
                info.Addons.Add(new Addon { Id = a["id"] as string, Name = a["name"] as string, Part = a["part"] as string,
                    Description = a["description"] as string, Needs = a["needs"] as string, Fetches = a.ContainsKey("fetches") ? Convert.ToInt64(a["fetches"]) : 0,
                    File = new Asset { Name = file, Url = urls[file], Size = Convert.ToInt64(a["size"]), Sha256 = ((string)a["sha256"]).ToLowerInvariant() } });
            }
        }

        public static string[] GitHub { get { return GitHubHosts; } }

        public static string FileSha256(string path, Action<long> progress = null)
        {
            using (var sha = SHA256.Create())
            using (var f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20))
            {
                var buf = new byte[1 << 20]; int n; long done = 0;
                while ((n = f.Read(buf, 0, buf.Length)) > 0) { sha.TransformBlock(buf, 0, n, null, 0); done += n; if (progress != null) progress(done); }
                sha.TransformFinalBlock(buf, 0, 0);
                return BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant();
            }
        }

        /// <summary>Downloads url to dest. A partial file (dest.part) is resumed; 3 attempts with growing waits; the
        /// finished file must match size (when known) and sha256 (when given) or it is deleted and an error thrown.
        /// progress(bytesDone, bytesTotal).</summary>
        public static void Download(string url, string dest, long size, string sha256, string[] hosts, Action<long, long> progress, CancellationToken cancel)
        {
            var part = dest + ".part";
            Directory.CreateDirectory(Path.GetDirectoryName(dest));
            Exception last = null;
            bool startedOver = false;
            for (int attempt = 1; attempt <= 3; attempt++)
            {
                try
                {
                    long have = File.Exists(part) ? new FileInfo(part).Length : 0;
                    if (size > 0 && have > size) { File.Delete(part); have = 0; }
                    if (size <= 0 || have < size)
                    {
                        using (var resp = Get(url, hosts, have))
                        {
                            bool resumed = resp.StatusCode == HttpStatusCode.PartialContent;
                            if (!resumed) have = 0;
                            long whole = resp.ContentLength >= 0 ? have + resp.ContentLength : -1;
                            long total = size > 0 ? size : (resp.ContentLength > 0 ? resp.ContentLength + have : 0);
                            using (var src = resp.GetResponseStream())
                            using (var dst = new FileStream(part, resumed ? FileMode.Append : FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20))
                            {
                                var buf = new byte[1 << 20]; int n;
                                while ((n = src.Read(buf, 0, buf.Length)) > 0)
                                {
                                    cancel.ThrowIfCancellationRequested();
                                    dst.Write(buf, 0, n); have += n;
                                    if (progress != null) progress(have, total);
                                }
                            }
                            if (whole >= 0 && have != whole) throw new IOException("the download stopped early (" + have + " of " + whole + " bytes)");
                        }
                    }
                    if (size > 0 && new FileInfo(part).Length != size) throw new IOException("the download stopped early (" + new FileInfo(part).Length + " of " + size + " bytes)");
                    if (!string.IsNullOrEmpty(sha256))
                    {
                        var got = FileSha256(part);
                        if (got != sha256.ToLowerInvariant())
                        {
                            File.Delete(part);
                            throw new WrongFileException("the file's SHA-256 didn't match (got " + got.Substring(0, 12) + "..., expected " + sha256.Substring(0, 12) + "...)");
                        }
                    }
                    if (File.Exists(dest)) File.Delete(dest);
                    File.Move(part, dest);
                    return;
                }
                catch (OperationCanceledException) { throw; }
                catch (RefusedHostException e)
                {
                    throw new IOException("Couldn't download " + Path.GetFileName(dest) + ": " + new Uri(url).Host + " sent the download to " + e.Host +
                                          ", which isn't on Reach's list of download servers, so Reach refused it. This is a fault in Reach, not in your internet connection. " +
                                          "Please report it at https://github.com/" + Repo + "/issues with this server name: " + e.Host, e);
                }
                catch (HttpException e)
                {
                    last = e;
                    // 416: the part on disk is as long as the file or longer, so it can't be resumed
                    if (e.Code == 416 && !startedOver) { startedOver = true; File.Delete(part); attempt--; continue; }
                }
                catch (Exception e) { last = e; }
                if (attempt < 3) cancel.WaitHandle.WaitOne(attempt * 5000);
                cancel.ThrowIfCancellationRequested();
            }
            throw new IOException("Couldn't download " + Path.GetFileName(dest) + " from " + new Uri(url).Host + ": " + last.Message.TrimEnd('.') + ". " + Advice(last), last);
        }

        public static int CompareVersions(string a, string b)
        {
            Version va, vb;
            if (!System.Version.TryParse(a ?? "", out va)) va = new Version(0, 0);
            if (!System.Version.TryParse(b ?? "", out vb)) vb = new Version(0, 0);
            return va.CompareTo(vb);
        }
    }
}
