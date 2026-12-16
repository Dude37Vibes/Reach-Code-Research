using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReachCode
{
    public class ToolResult
    {
        public string Text = "";
        public List<string> Images = new List<string>();   // data: URLs shown to the model
        public Dictionary<string, object> Display;          // extra details for the app window (diffs, output)
        public bool IsError;
        public static ToolResult Err(string t) { return new ToolResult { Text = "Error: " + t, IsError = true }; }
        public static ToolResult Ok(string t) { return new ToolResult { Text = t }; }
    }

    public class BackgroundCommand
    {
        public string Id, Command;
        public Process P;
        public StringBuilder Out = new StringBuilder();
        public int ReadPos;
        public DateTime Started = DateTime.Now;
    }

    /// <summary>The tools that run on this PC.</summary>
    public static class Tools
    {
        static readonly HashSet<string> SkipDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            ".git", "node_modules", "bin", "obj", ".vs", ".idea", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".reach", "packages", "target" };
        static readonly HashSet<string> ImageExt = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { ".png", ".jpg", ".jpeg", ".gif", ".bmp" };
        public static readonly ConcurrentDictionary<string, BackgroundCommand> Background = new ConcurrentDictionary<string, BackgroundCommand>();

        public static string Resolve(string path, string project)
        {
            if (string.IsNullOrWhiteSpace(path)) path = ".";
            path = Environment.ExpandEnvironmentVariables(path.Trim().Trim('"'));
            if (path.StartsWith("~")) path = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile) + path.Substring(1);
            path = path.Replace('/', '\\');
            if (!Path.IsPathRooted(path)) path = Path.Combine(string.IsNullOrEmpty(project) ? Environment.CurrentDirectory : project, path);
            return Path.GetFullPath(path);
        }

        internal static string Rel(string full, string project)
        {
            if (!string.IsNullOrEmpty(project))
            {
                var root = Path.GetFullPath(project).TrimEnd('\\') + "\\";
                if (full.StartsWith(root, StringComparison.OrdinalIgnoreCase)) return full.Substring(root.Length);
            }
            return full;
        }

        // ---------------- files ----------------
        public static ToolResult ReadFile(Dictionary<string, object> a, string project)
        {
            var path = Resolve(Json.Str(a, "path"), project);
            if (Directory.Exists(path)) return ListDir(a, project);
            if (!File.Exists(path)) return ToolResult.Err("No such file: " + path);
            if (ImageExt.Contains(Path.GetExtension(path))) return ViewImage(a, project);
            var info = new FileInfo(path);
            var bytes = File.ReadAllBytes(path);
            if (Text.LooksBinary(bytes)) return ToolResult.Ok(path + " is a binary file (" + info.Length.ToString("N0") + " bytes); it can't be shown as text.");
            bool crlf; Encoding enc;
            var text = Text.ReadText(path, out enc, out crlf);
            var lines = text.Split('\n');
            int offset = Math.Max(1, Json.Int(a, "offset", 1)), limit = Math.Max(1, Math.Min(4000, Json.Int(a, "limit", 2000)));
            var sb = new StringBuilder();
            int end = Math.Min(lines.Length, offset - 1 + limit);
            for (int i = offset - 1; i < end; i++)
            {
                var l = lines[i].TrimEnd('\r');
                if (l.Length > 2000) l = l.Substring(0, 2000) + " [line cut]";
                sb.Append((i + 1).ToString().PadLeft(6)).Append('\t').Append(l).Append('\n');
                if (sb.Length > 120000) { end = i + 1; sb.Append("[stopped: output too long; use offset/limit]\n"); break; }
            }
            if (lines.Length == 0 || text.Length == 0) sb.Append("(empty file)\n");
            if (end < lines.Length) sb.Append("[" + (lines.Length - end) + " more lines; read on with offset=" + (end + 1) + "]\n");
            return ToolResult.Ok(sb.ToString());
        }

        public static ToolResult ViewImage(Dictionary<string, object> a, string project)
        {
            var path = Resolve(Json.Str(a, "path"), project);
            if (!File.Exists(path)) return ToolResult.Err("No such file: " + path);
            var ext = Path.GetExtension(path).ToLowerInvariant();
            if (!ImageExt.Contains(ext)) return ToolResult.Err("Only PNG, JPG, GIF and BMP pictures can be viewed.");
            var info = new FileInfo(path);
            if (info.Length > 8 * 1024 * 1024) return ToolResult.Err("The picture is too large (over 8 MB).");
            var mime = ext == ".jpg" || ext == ".jpeg" ? "image/jpeg" : ext == ".gif" ? "image/gif" : ext == ".bmp" ? "image/bmp" : "image/png";
            var r = ToolResult.Ok("Picture " + path + " (" + info.Length.ToString("N0") + " bytes) is attached.");
            var bytes = File.ReadAllBytes(path);
            if (ext == ".bmp")   // the chat page doesn't take this kind
                using (var bmp = new System.Drawing.Bitmap(path))
                using (var ms = new MemoryStream()) { bmp.Save(ms, System.Drawing.Imaging.ImageFormat.Png); bytes = ms.ToArray(); mime = "image/png"; }
            r.Images.Add("data:" + mime + ";base64," + Convert.ToBase64String(bytes));
            return r;
        }

        public static ToolResult WriteFile(Dictionary<string, object> a, string project, Checkpoints cp)
        {
            var path = Resolve(Json.Str(a, "path"), project);
            var content = Json.Str(a, "content", "");
            bool existed = File.Exists(path), crlf = false;
            Encoding enc = new UTF8Encoding(false);
            string old = "";
            if (existed)
            {
                old = Text.ReadText(path, out enc, out crlf);
                int crlfCount = Count(old, "\r\n"), lfCount = Count(old, "\n");
                if (crlfCount * 2 > lfCount && !content.Contains("\r\n")) content = content.Replace("\n", "\r\n");
            }
            cp.Before(path);
            Text.WriteText(path, content, enc);
            cp.After(path);
            var r = ToolResult.Ok((existed ? "Replaced " : "Created ") + path + " (" + content.Split('\n').Length + " lines).");
            r.Display = Json.D("kind", "diff", "path", path, "old", Text.Cap(old, 150000), "new", Text.Cap(content, 150000), "created", !existed);
            return r;
        }

        public static ToolResult EditFile(Dictionary<string, object> a, string project, Checkpoints cp)
        {
            var path = Resolve(Json.Str(a, "path"), project);
            if (!File.Exists(path)) return ToolResult.Err("No such file: " + path + ". Use write_file to create a new file.");
            var oldText = Json.Str(a, "old_text", "");
            var newText = Json.Str(a, "new_text", "");
            bool all = Json.Bool(a, "replace_all", false);
            bool asGiven = oldText.Contains("\r\n");   // it names the line ends itself, so new_text's are meant too
            if (oldText.Length == 0) return ToolResult.Err("old_text is empty. Give the exact text to replace.");
            bool crlf; Encoding enc;
            var text = Text.ReadText(path, out enc, out crlf);
            int count = Count(text, oldText);
            // the model writes \n; a file may use \r\n (or a mix): try the file's line endings when the text as given doesn't match
            if (count == 0 && crlf && !oldText.Contains("\r\n") && oldText.Contains("\n"))
            {
                var o2 = oldText.Replace("\n", "\r\n");
                var c2 = Count(text, o2);
                if (c2 > 0) { oldText = o2; count = c2; if (!newText.Contains("\r\n")) newText = newText.Replace("\n", "\r\n"); }
            }
            int idx = text.IndexOf(oldText, StringComparison.Ordinal);
            if (count == 0 && !all)
            {
                // forgiving edit (update list 4, B9.1): match line by line ignoring trailing spaces, then indentation
                string fixedOld, fixedNew; int at;
                if (LooseMatch(text, oldText, newText, out fixedOld, out fixedNew, out at)) { oldText = fixedOld; newText = fixedNew; idx = at; count = 1; }
            }
            if (count == 0)
                return ToolResult.Err("old_text was not found in " + path + ", even ignoring spaces and indentation." + Nearest(text, oldText));
            if (!asGiven) newText = FileEnds(text, newText);
            if (count > 1 && !all) return ToolResult.Err("old_text appears " + count + " times in " + path + ". Add more surrounding lines so it is unique, or set replace_all to true.");
            cp.Before(path);
            var result = all ? text.Replace(oldText, newText) : text.Substring(0, idx) + newText + text.Substring(idx + oldText.Length);
            Text.WriteText(path, result, enc);
            cp.After(path);
            int line = text.Substring(0, idx).Count(c => c == '\n') + 1;
            var r = ToolResult.Ok("Edited " + path + " (" + (all ? count + " places" : "at line " + line) + ").");
            r.Display = Json.D("kind", "diff", "path", path, "old", oldText, "new", newText, "line", line);
            return r;
        }

        /// <summary>Finds old_text in the file comparing lines without trailing spaces, then also without leading
        /// indentation. Only a single match counts. Returns the file's exact text for that region and where it starts, and
        /// new_text re-indented by the same difference when only indentation was off.</summary>
        static bool LooseMatch(string text, string oldText, string newText, out string exactOld, out string adjustedNew, out int at)
        {
            exactOld = null; adjustedNew = newText; at = -1;
            var fileLines = text.Split('\n');   // a line may keep its \r: both comparisons ignore it
            var plainOld = oldText.Replace("\r\n", "\n");
            var oldLines = plainOld.Trim('\n').Split('\n');
            if (oldLines.Length == 0 || oldLines.All(l => l.Trim().Length == 0)) return false;
            for (int pass = 0; pass < 2; pass++)
            {
                Func<string, string> norm = pass == 0 ? (Func<string, string>)(l => l.TrimEnd()) : (l => l.Trim());
                var want = oldLines.Select(norm).ToArray();
                int found = -1, hits = 0;
                for (int i = 0; i + want.Length <= fileLines.Length; i++)
                {
                    bool ok = true;
                    for (int j = 0; j < want.Length && ok; j++) ok = norm(fileLines[i + j]) == want[j];
                    if (ok) { hits++; found = i; }
                }
                if (hits != 1) { if (hits > 1) return false; continue; }
                var region = fileLines.Skip(found).Take(want.Length).ToArray();
                at = fileLines.Take(found).Sum(l => l.Length + 1);
                exactOld = string.Join("\n", region);
                if (exactOld.EndsWith("\r")) exactOld = exactOld.Substring(0, exactOld.Length - 1);
                // line ends around old_text were left out of the comparison, so new_text's own go too
                var plainNew = newText.Replace("\r\n", "\n");
                for (int i = plainOld.Length - plainOld.TrimStart('\n').Length; i > 0 && plainNew.StartsWith("\n"); i--) plainNew = plainNew.Substring(1);
                for (int i = plainOld.Length - plainOld.TrimEnd('\n').Length; i > 0 && plainNew.EndsWith("\n"); i--) plainNew = plainNew.Substring(0, plainNew.Length - 1);
                var newLines = plainNew.Split('\n');
                if (pass == 1)
                {
                    // shift new_text's indentation by the difference between the file and what the model wrote
                    var fileIndent = Indent(region.First(l => l.Trim().Length > 0));
                    var modelIndent = Indent(oldLines.First(l => l.Trim().Length > 0));
                    newLines = newLines.Select(l => l.Trim().Length == 0 ? l
                        : l.StartsWith(modelIndent) ? fileIndent + l.Substring(modelIndent.Length) : fileIndent + l.TrimStart()).ToArray();
                }
                adjustedNew = string.Join("\n", newLines);
                return true;
            }
            return false;
        }

        /// <summary>Text to put into a file, with the line ends most of that file has.</summary>
        internal static string FileEnds(string file, string s)
        {
            return Count(file, "\r\n") * 2 > Count(file, "\n") ? s.Replace("\r\n", "\n").Replace("\n", "\r\n") : s;
        }

        static string Indent(string line) { int n = 0; while (n < line.Length && (line[n] == ' ' || line[n] == '\t')) n++; return line.Substring(0, n); }

        /// <summary>The file's lines most like old_text, with line numbers, so the next try can copy them exactly.</summary>
        static string Nearest(string text, string oldText)
        {
            var lines = text.Replace("\r\n", "\n").Split('\n');
            var want = new HashSet<string>(oldText.Replace("\r\n", "\n").Split('\n').Select(l => l.Trim()).Where(l => l.Length > 2));
            if (want.Count == 0) return "";
            int n = Math.Max(1, oldText.Split('\n').Length), best = -1, bestScore = 0;
            for (int i = 0; i < lines.Length; i++)
            {
                int score = 0;
                for (int j = i; j < Math.Min(lines.Length, i + n); j++) if (want.Contains(lines[j].Trim())) score++;
                if (score > bestScore) { bestScore = score; best = i; }
            }
            if (best < 0) return " Read the file again before retrying.";
            var sb = new StringBuilder(" The closest lines in the file are:\n");
            for (int i = Math.Max(0, best - 2); i < Math.Min(lines.Length, best + n + 2); i++) sb.Append(i + 1).Append(": ").Append(lines[i]).Append('\n');
            sb.Append("Copy them exactly into old_text.");
            return sb.ToString();
        }

        /// <summary>Keeps the start and the end of long command output (update list 4, B9.3).</summary>
        public static string HeadTail(string text, int head = 60, int tail = 120)
        {
            var lines = text.Split('\n');
            if (lines.Length <= head + tail + 1) return Text.Cap(text, 30000);
            var keep = string.Join("\n", lines.Take(head)) + "\n[... " + (lines.Length - head - tail) + " lines not shown; save the output to a file and search it to see more ...]\n" +
                       string.Join("\n", lines.Skip(lines.Length - tail));
            return Text.Cap(keep, 30000);
        }

        /// <summary>Removes the search keys and the research tool's settings from a process Reach App starts (B10.3).</summary>
        public static void StripSecrets(ProcessStartInfo psi)
        {
            foreach (var k in psi.EnvironmentVariables.Keys.Cast<string>().ToList())
                if (k.StartsWith("LDR_", StringComparison.OrdinalIgnoreCase) || k.EndsWith("_API_KEY", StringComparison.OrdinalIgnoreCase))
                    psi.EnvironmentVariables.Remove(k);
        }

        /// <summary>A short map of the project for the start of a session: folders two levels deep and the top-level
        /// functions and classes per code file (B9.6).</summary>
        public static string ProjectMap(string project)
        {
            try
            {
                if (string.IsNullOrEmpty(project) || !Directory.Exists(project)) return "";
                var sb = new StringBuilder();
                int files = 0;
                foreach (var f in Walk(project, 400).OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
                {
                    var rel = f.Substring(project.Length).TrimStart('\\', '/');
                    if (rel.Split('\\', '/').Length > 3) continue;
                    if (++files > 120) { sb.Append("  [more files not shown]\n"); break; }
                    sb.Append("  ").Append(rel);
                    var ext = Path.GetExtension(f).ToLowerInvariant();
                    if (new FileInfo(f).Length < 400000 && (ext == ".py" || ext == ".js" || ext == ".ts" || ext == ".cs" || ext == ".ps1"))
                    {
                        var names = new List<string>();
                        foreach (var line in File.ReadLines(f))
                        {
                            var m = Regex.Match(line, @"^(?:def|class|async def|function|export (?:default )?(?:async )?function|export class)\s+([A-Za-z_]\w*)|^\s{0,8}(?:public|internal|static|private)[\w\s<>\[\],]*\s(?:class|void|string|int|bool|Task\S*|object)\s+([A-Za-z_]\w*)|^function\s+([A-Za-z][\w-]*)");
                            if (m.Success) names.Add(m.Groups[1].Value + m.Groups[2].Value + m.Groups[3].Value);
                            if (names.Count >= 12) { names.Add("..."); break; }
                        }
                        if (names.Count > 0) sb.Append(": ").Append(string.Join(", ", names));
                    }
                    sb.Append('\n');
                }
                return files == 0 ? "" : "\n\n# Project map (at session start)\n" + sb.ToString();
            }
            catch { return ""; }
        }

        static int Count(string text, string part)
        {
            int count = 0, pos = 0;
            while ((pos = text.IndexOf(part, pos, StringComparison.Ordinal)) >= 0) { count++; pos += part.Length; }
            return count;
        }

        public static ToolResult ListDir(Dictionary<string, object> a, string project)
        {
            var path = Resolve(Json.Str(a, "path", "."), project);
            if (!Directory.Exists(path)) return ToolResult.Err("No such folder: " + path);
            var sb = new StringBuilder(path + "\n");
            int n = 0;
            try
            {
                foreach (var d in Directory.GetDirectories(path).OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
                {
                    if (++n > 500) break;
                    sb.Append("  ").Append(Path.GetFileName(d)).Append("\\\n");
                }
                foreach (var f in Directory.GetFiles(path).OrderBy(x => x, StringComparer.OrdinalIgnoreCase))
                {
                    if (++n > 500) { sb.Append("  [more not shown]\n"); break; }
                    sb.Append("  ").Append(Path.GetFileName(f)).Append("  (").Append(new FileInfo(f).Length.ToString("N0")).Append(" bytes)\n");
                }
            }
            catch (Exception e) { return ToolResult.Err(e.Message); }
            return ToolResult.Ok(sb.ToString());
        }

        internal static IEnumerable<string> Walk(string root, int maxFiles)
        {
            var stack = new Stack<string>();
            stack.Push(root);
            int n = 0;
            while (stack.Count > 0)
            {
                var dir = stack.Pop();
                string[] files = new string[0], dirs = new string[0];
                try { files = Directory.GetFiles(dir); dirs = Directory.GetDirectories(dir); } catch { }
                foreach (var f in files)
                {
                    if (++n > maxFiles) yield break;
                    yield return f;
                }
                foreach (var d in dirs.Reverse())
                    if (!SkipDirs.Contains(Path.GetFileName(d))) stack.Push(d);
            }
        }

        public static Regex GlobToRegex(string glob)
        {
            var g = glob.Replace('\\', '/');
            var sb = new StringBuilder("^");
            for (int i = 0; i < g.Length; i++)
            {
                var c = g[i];
                if (c == '*' && i + 1 < g.Length && g[i + 1] == '*') { sb.Append(i + 2 < g.Length && g[i + 2] == '/' ? "(?:.*/)?" : ".*"); i += (i + 2 < g.Length && g[i + 2] == '/') ? 2 : 1; }
                else if (c == '*') sb.Append("[^/]*");
                else if (c == '?') sb.Append("[^/]");
                else if (c == '{') { var j = g.IndexOf('}', i); if (j > i) { sb.Append("(?:" + string.Join("|", g.Substring(i + 1, j - i - 1).Split(',').Select(Regex.Escape)) + ")"); i = j; } else sb.Append("\\{"); }
                else sb.Append(Regex.Escape(c.ToString()));
            }
            return new Regex(sb.Append("$").ToString(), RegexOptions.IgnoreCase);
        }

        public static ToolResult Glob(Dictionary<string, object> a, string project)
        {
            var root = Resolve(Json.Str(a, "path", "."), project);
            var pattern = Json.Str(a, "pattern", "**/*");
            if (!pattern.Contains("/") && !pattern.Contains("\\")) pattern = "**/" + pattern;
            var rx = GlobToRegex(pattern);
            var hits = Walk(root, 200000).Where(f => rx.IsMatch(f.Substring(root.TrimEnd('\\').Length + 1).Replace('\\', '/')))
                .Select(f => new FileInfo(f)).OrderByDescending(f => f.LastWriteTimeUtc).Take(250).ToList();
            if (hits.Count == 0) return ToolResult.Ok("No files match " + pattern + " in " + root);
            return ToolResult.Ok(string.Join("\n", hits.Select(f => Rel(f.FullName, project))) + (hits.Count == 250 ? "\n[first 250 shown, newest first]" : ""));
        }

        public static ToolResult Grep(Dictionary<string, object> a, string project)
        {
            var root = Resolve(Json.Str(a, "path", "."), project);
            Regex rx;
            // line ends are made the same before matching, so $ works in files with Windows line ends too
            try { rx = new Regex(Json.Str(a, "pattern", "").Replace("\\r\\n", "\\n"), (Json.Bool(a, "ignore_case", false) ? RegexOptions.IgnoreCase : 0) | RegexOptions.Multiline, TimeSpan.FromSeconds(2)); }
            catch (Exception e) { return ToolResult.Err("Bad regular expression: " + e.Message); }
            var globPat = Json.Str(a, "glob");
            Regex g = string.IsNullOrEmpty(globPat) ? null : GlobToRegex(globPat.Contains("/") ? globPat : "**/" + globPat);
            int max = Math.Max(1, Math.Min(500, Json.Int(a, "max_results", 100))), ctx = Math.Max(0, Math.Min(10, Json.Int(a, "context", 0)));
            bool filesOnly = Json.Str(a, "output", "content") == "files";
            IEnumerable<string> files = File.Exists(root) ? new[] { root } : Walk(root, 100000);
            var sb = new StringBuilder();
            int hits = 0, filesHit = 0;
            foreach (var f in files)
            {
                if (g != null && !g.IsMatch((File.Exists(root) ? Path.GetFileName(f) : f.Substring(root.TrimEnd('\\').Length + 1)).Replace('\\', '/'))) continue;
                FileInfo fi;
                try { fi = new FileInfo(f); if (fi.Length > 3 * 1024 * 1024) continue; } catch { continue; }
                string text;
                try { var bytes = File.ReadAllBytes(f); if (Text.LooksBinary(bytes)) continue; text = Text.Detect(bytes).GetString(bytes).TrimStart('\uFEFF').Replace("\r\n", "\n"); } catch { continue; }
                MatchCollection ms;
                try { ms = rx.Matches(text); if (ms.Count == 0) continue; } catch (RegexMatchTimeoutException) { continue; }
                filesHit++;
                if (filesOnly) { sb.Append(Rel(f, project)).Append('\n'); if (filesHit >= max) break; continue; }
                var lines = text.Split('\n');
                var shown = new HashSet<int>();
                foreach (Match m in ms)
                {
                    int ln = text.Substring(0, m.Index).Count(c => c == '\n');
                    for (int i = Math.Max(0, ln - ctx); i <= Math.Min(lines.Length - 1, ln + ctx); i++)
                    {
                        if (!shown.Add(i)) continue;
                        var l = lines[i].TrimEnd('\r');
                        if (l.Length > 400) l = l.Substring(0, 400) + "...";
                        sb.Append(Rel(f, project)).Append(':').Append(i + 1).Append(i == ln ? ": " : "- ").Append(l).Append('\n');
                    }
                    if (++hits >= max) break;
                }
                if (hits >= max) { sb.Append("[stopped at " + max + " matches]\n"); break; }
            }
            if (filesHit == 0) return ToolResult.Ok("No matches.");
            return ToolResult.Ok(Text.Cap(sb.ToString(), 60000));
        }

        // ---------------- commands ----------------
        public static ProcessStartInfo Ps(string command, string cwd)
        {
            // Everything (output, errors, warnings) comes back as plain text lines, and the exit code is kept. What a program
            // writes to its error stream is ordinary text (test runners and compilers do that when all is well): only its exit code says it failed.
            var script = "$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; $OutputEncoding=[Text.Encoding]::UTF8;\n" +
                         "$global:__reachErr = $false\n" +
                         "& {\n" + command + "\n} *>&1 | ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { if ($_.FullyQualifiedErrorId -like 'NativeCommandError*') { $_ = $_.Exception.Message } else { $global:__reachErr = $true } }; $_ } | Out-String -Stream -Width 220\n" +
                         "if ($LASTEXITCODE) { exit $LASTEXITCODE }; if ($global:__reachErr) { exit 1 }; exit 0\n";
            var enc = Convert.ToBase64String(Encoding.Unicode.GetBytes(script));
            var psi = new ProcessStartInfo("powershell.exe", "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + enc);
            psi.WorkingDirectory = cwd;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.RedirectStandardInput = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            StripSecrets(psi);
            return psi;
        }

        /// <summary>PowerShell reports some errors (like syntax errors) as CLIXML; turn that back into text.</summary>
        public static string CleanClixml(string s)
        {
            if (s == null || !s.Contains("#< CLIXML")) return s;
            return Regex.Replace(s, @"#< CLIXML\s*\n?(<Objs.*?</Objs>)", m =>
            {
                var sb = new StringBuilder();
                foreach (Match x in Regex.Matches(m.Groups[1].Value, @"<S S=""Error"">(.*?)</S>", RegexOptions.Singleline))
                    sb.Append(WebUtility.HtmlDecode(x.Groups[1].Value).Replace("_x000D__x000A_", "\n").Replace("_x000A_", "\n").Replace("_x000D_", ""));
                return sb.ToString();
            }, RegexOptions.Singleline);
        }

        /// <summary>What a started program writes, until both its streams end. They end later than the program itself when it
        /// left another one running that holds them, so waiting for the end has a limit.</summary>
        public class Output
        {
            readonly CountdownEvent open = new CountdownEvent(2);
            public Output(Process p, Action<string> line)
            {
                DataReceivedEventHandler h = (s, e) => { if (e.Data != null) line(e.Data); else try { open.Signal(); } catch { } };
                p.OutputDataReceived += h;
                p.ErrorDataReceived += h;
            }
            /// <summary>After the program ended: waits up to 2 seconds for the rest of its output. False when something still holds it.</summary>
            public bool Rest(Func<bool> cancelled = null)
            {
                for (int i = 0; i < 20; i++)
                {
                    if (open.Wait(100)) return true;
                    if (cancelled != null && cancelled()) break;
                }
                return false;
            }
        }

        // Programs a tool is waiting for, so that closing the app ends them too.
        static readonly ConcurrentDictionary<Process, bool> Waiting = new ConcurrentDictionary<Process, bool>();
        public static void Track(Process p) { Waiting[p] = true; }
        public static void Untrack(Process p) { bool b; Waiting.TryRemove(p, out b); }

        public static void KillTree(Process p)
        {
            try
            {
                if (p.HasExited) return;
                var k = Process.Start(new ProcessStartInfo("taskkill.exe", "/T /F /PID " + p.Id) { CreateNoWindow = true, UseShellExecute = false });
                if (k != null) k.WaitForExit(10000);
            }
            catch { }
        }

        public static ToolResult RunCommand(Dictionary<string, object> a, string project, Func<bool> cancelled, Action<string> onOutput)
        {
            var command = Json.Str(a, "command", "");
            if (command.Trim().Length == 0) return ToolResult.Err("No command given.");
            var cwd = Resolve(Json.Str(a, "cwd", "."), project);
            if (!Directory.Exists(cwd)) return ToolResult.Err("No such folder: " + cwd);
            var p = new Process { StartInfo = Ps(command, cwd) };
            var outp = new StringBuilder();
            object l = new object();
            var all = new Output(p, d => { lock (l) { if (outp.Length < 2000000) outp.Append(d).Append('\n'); } if (onOutput != null) onOutput(d + "\n"); });
            p.Start();
            p.StandardInput.Close();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();

            if (Json.Bool(a, "background", false))
            {
                var id = "cmd" + Text.RandomId(3);
                var bc = new BackgroundCommand { Id = id, Command = command, P = p };
                p.OutputDataReceived += (s, e) => { if (e.Data != null) lock (bc.Out) bc.Out.Append(e.Data).Append('\n'); };
                p.ErrorDataReceived += (s, e) => { if (e.Data != null) lock (bc.Out) bc.Out.Append(e.Data).Append('\n'); };
                Background[id] = bc;
                Thread.Sleep(1500);
                return ToolResult.Ok("Started in the background with id " + id + " (process " + p.Id + "). Check it with command_output and end it with stop_command.\nFirst output:\n" + Text.Cap(outp.ToString(), 4000));
            }

            int timeout = Math.Max(1, Math.Min(600, Json.Int(a, "timeout_seconds", 120)));
            var sw = Stopwatch.StartNew();
            bool timedOut = false, stopped = false, held = false;
            Track(p);
            try
            {
                while (!p.WaitForExit(200))
                {
                    if (cancelled()) { stopped = true; break; }
                    if (sw.Elapsed.TotalSeconds > timeout) { timedOut = true; break; }
                }
                if (timedOut || stopped) KillTree(p);
                else held = !all.Rest(cancelled);
            }
            finally { Untrack(p); }
            string text;
            lock (l) text = CleanClixml(outp.ToString());
            var head = timedOut ? "Stopped after " + timeout + " seconds (time limit). For long-running commands use background: true.\n"
                     : stopped ? "Stopped by the user.\n" : "Exit code " + p.ExitCode + "\n";
            if (held) head += "(A program this command started is still running; what it writes from now on is not shown.)\n";
            var r = ToolResult.Ok(head + (text.Length == 0 ? "(no output)" : HeadTail(text)));
            r.IsError = timedOut || stopped || (!p.HasExited ? false : p.ExitCode != 0);
            r.Display = Json.D("kind", "command", "command", command, "output", Text.Cap(text, 60000), "exit", timedOut || stopped ? -1 : p.ExitCode);
            return r;
        }

        public static ToolResult CommandOutput(Dictionary<string, object> a)
        {
            BackgroundCommand bc;
            if (!Background.TryGetValue(Json.Str(a, "id", ""), out bc)) return ToolResult.Err("No background command with that id. Running: " + string.Join(", ", Background.Keys));
            string chunk;
            lock (bc.Out) { chunk = bc.Out.ToString(bc.ReadPos, bc.Out.Length - bc.ReadPos); bc.ReadPos = bc.Out.Length; }
            var state = bc.P.HasExited ? "finished with exit code " + bc.P.ExitCode : "still running (" + (int)(DateTime.Now - bc.Started).TotalSeconds + " s)";
            return ToolResult.Ok(bc.Id + " " + state + ". New output since last check:\n" + (chunk.Length == 0 ? "(none)" : HeadTail(chunk)));
        }

        public static ToolResult StopCommand(Dictionary<string, object> a)
        {
            BackgroundCommand bc;
            if (!Background.TryRemove(Json.Str(a, "id", ""), out bc)) return ToolResult.Err("No background command with that id.");
            KillTree(bc.P);
            return ToolResult.Ok("Stopped " + bc.Id + ".");
        }

        public static void StopAllBackground()
        {
            foreach (var bc in Background.Values) KillTree(bc.P);
            Background.Clear();
            foreach (var p in Waiting.Keys) KillTree(p);
        }

        // ---------------- notebook (.reach\notebook.md in the project) ----------------
        public static ToolResult NotebookRead(string project)
        {
            var f = Path.Combine(project, ".reach", "notebook.md");
            if (!File.Exists(f)) return ToolResult.Ok("The project notebook is empty. Save decisions, findings, the plan and progress with notebook_add.");
            return ToolResult.Ok(Text.Cap(File.ReadAllText(f), 40000));
        }

        public static ToolResult NotebookAdd(Dictionary<string, object> a, string project)
        {
            var dir = Path.Combine(project, ".reach");
            Directory.CreateDirectory(dir);
            var f = Path.Combine(dir, "notebook.md");
            var section = Json.Str(a, "section", "note");
            var text = Json.Str(a, "text", "").Trim();
            if (text.Length == 0) return ToolResult.Err("Nothing to save.");
            if (!File.Exists(f)) File.WriteAllText(f, "# Project notebook (kept by Reach App)\n\n", new UTF8Encoding(false));
            File.AppendAllText(f, "- [" + section + ", " + DateTime.Now.ToString("yyyy-MM-dd HH:mm") + "] " + text.Replace("\n", "\n  ") + "\n", new UTF8Encoding(false));
            return ToolResult.Ok("Saved to the project notebook.");
        }

        // ---------------- project instructions ----------------
        public static string ProjectInstructions(string project)
        {
            var sb = new StringBuilder();
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var f in new[] { Path.Combine(Paths.UserReach, "REACH.md"),
                                      Path.Combine(project ?? "", "REACH.md"), Path.Combine(project ?? "", ".reach", "REACH.md"),
                                      Path.Combine(project ?? "", "CLAUDE.md") })
                AppendInstructions(sb, f, project, seen, 0);
            return sb.ToString();
        }

        // 2.1: a line "@path" in an instructions file brings in that file too (relative to the file it is in), up to three
        // levels deep, only from inside the project folder or the user's own .reach folder, 60,000 characters in all.
        static readonly Regex ImportLine = new Regex(@"^[ \t]*@([^\s@][^\r\n]*?)[ \t]*\r?$", RegexOptions.Multiline);
        static void AppendInstructions(StringBuilder sb, string f, string project, HashSet<string> seen, int depth)
        {
            try
            {
                f = Path.GetFullPath(f);
                if (!File.Exists(f) || !seen.Add(f) || sb.Length > 60000) return;
                var text = Text.Cap(File.ReadAllText(f), 20000);
                sb.Append("\n\n## Instructions from " + f + "\n" + text);
                if (depth >= 3) return;
                foreach (Match m in ImportLine.Matches(text))
                {
                    var rel = m.Groups[1].Value.Trim().Trim('"');
                    var p = Path.GetFullPath(Path.IsPathRooted(rel) ? rel : Path.Combine(Path.GetDirectoryName(f), rel));
                    if (!InsideDir(p, project) && !InsideDir(p, Paths.UserReach)) { sb.Append("\n(not brought in: " + rel + " is outside the project and " + Paths.UserReach + ")"); continue; }
                    AppendInstructions(sb, p, project, seen, depth + 1);
                }
            }
            catch { }
        }

        static bool InsideDir(string p, string dir)
        {
            if (string.IsNullOrEmpty(dir)) return false;
            return p.StartsWith(Path.GetFullPath(dir).TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase);
        }
    }

    /// <summary>Saves each file before Reach App changes it, so changes can be undone.</summary>
    public class Checkpoints
    {
        public List<Dictionary<string, object>> Changes = new List<Dictionary<string, object>>();
        public string SessionId;
        public int Turn;
        public Action<Dictionary<string, object>> OnChange;

        string Dir { get { return Paths.Dir(Path.Combine(Paths.Checkpoints, SessionId)); } }

        public void Before(string path)
        {
            var id = "c" + Text.RandomId(4);
            bool existed = File.Exists(path);
            string backup = null;
            if (existed) { backup = Path.Combine(Dir, id + ".bak"); File.Copy(path, backup, true); }
            var ch = Json.D("id", id, "path", path, "existed", existed, "backup", backup, "turn", Turn, "time", DateTime.Now.ToString("HH:mm:ss"), "undone", false);
            lock (Changes) Changes.Add(ch);
            if (OnChange != null) OnChange(ch);
        }

        /// <summary>Remembers what the file looked like after the change, so that Undo can tell whether the user edited it since.</summary>
        public void After(string path)
        {
            try { var sha = Text.FileSha(path); lock (Changes) { var c = Newest(path); if (c != null) c["sha"] = sha; } }
            catch (Exception e) { Log.W("checkpoint: " + e.Message); }
        }
        Dictionary<string, object> Newest(string path)
        {
            return Changes.LastOrDefault(c => !Json.Bool(c, "undone", false) && string.Equals(Json.Str(c, "path"), path, StringComparison.OrdinalIgnoreCase));
        }
        string KeepUsers(string path)
        {
            var c = Newest(path);
            var sha = c == null ? null : Json.Str(c, "sha", "");
            if (string.IsNullOrEmpty(sha) || !File.Exists(path) || Text.FileSha(path) == sha) return "";
            var copy = Path.Combine(Dir, "yours-" + Text.RandomId(4) + "-" + Path.GetFileName(path));
            File.Copy(path, copy);
            return " You had changed this file yourself since; that version is kept as " + copy + ".";
        }

        // The list of changes sits beside their backups, for after a restart.
        string ListFile { get { return Path.Combine(Paths.Checkpoints, SessionId, "changes.json"); } }
        public bool Saved { get { return File.Exists(ListFile); } }
        public void Save()
        {
            try { lock (Changes) File.WriteAllText(Path.Combine(Dir, "changes.json"), Json.Write(Json.D("changes", Changes))); }
            catch (Exception e) { Log.W("save changes: " + e.Message); }
        }
        public void Load()
        {
            try { if (File.Exists(ListFile)) lock (Changes) Changes.AddRange(Json.Arr(Json.Obj(File.ReadAllText(ListFile)), "changes").OfType<Dictionary<string, object>>()); }
            catch (Exception e) { Log.W("load changes: " + e.Message); }
        }

        public string Undo(string id)
        {
            lock (Changes)
            {
                int i = Changes.FindIndex(c => Json.Str(c, "id") == id);
                if (i < 0) return "That change was not found.";
                var target = Changes[i];
                var path = Json.Str(target, "path");
                var kept = KeepUsers(path);   // if this fails, nothing is undone
                // undo this change and any later change to the same file, newest first
                for (int j = Changes.Count - 1; j >= i; j--)
                {
                    var c = Changes[j];
                    if (Json.Bool(c, "undone", false) || !string.Equals(Json.Str(c, "path"), path, StringComparison.OrdinalIgnoreCase)) continue;
                    if (Json.Bool(c, "existed", false)) File.Copy(Json.Str(c, "backup"), path, true);
                    else if (File.Exists(path)) File.Delete(path);
                    c["undone"] = true;
                    if (OnChange != null) OnChange(c);
                }
                return "Undone: " + path + kept;
            }
        }

        public string UndoTurn(int turn)
        {
            List<Dictionary<string, object>> list;
            lock (Changes) list = Changes.Where(c => Json.Int(c, "turn", -1) == turn && !Json.Bool(c, "undone", false)).ToList();
            if (list.Count == 0) return "Nothing to undo in that step.";
            var first = list.GroupBy(c => Json.Str(c, "path").ToLowerInvariant()).Select(g => g.First()).ToList();
            var kept = "";
            foreach (var c in first) { var r = Undo(Json.Str(c, "id")); int at = r.IndexOf(" You had changed", StringComparison.Ordinal); if (at >= 0) kept += "\n" + Json.Str(c, "path") + ":" + r.Substring(at); }
            return "Undid " + first.Count + " file(s)." + kept;
        }
    }
}
