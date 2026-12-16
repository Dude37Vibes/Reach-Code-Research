using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Xml;

namespace ReachCode
{
    /// <summary>
    /// Self-checking, on by default ("selfCheck": false in a settings file switches it off). It keeps track, per chat, of what
    /// was changed and whether anything was run since, and tells the model in the results of its own tools:
    /// a syntax error right after the edit that made it, the project's own test or build command while changes are unchecked,
    /// and a clear stop when the task list is ticked off with nothing checked or a larger change not looked over by a helper.
    /// It never runs the project's code by itself: syntax checks only read the file, and commands still go through the
    /// model and the user's permissions.
    /// </summary>
    public class SelfCheck
    {
        const int ReviewFiles = 4, ReviewLines = 120;
        readonly HashSet<string> open = new HashSet<string>(StringComparer.OrdinalIgnoreCase), big = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        int edits, lines;
        bool failed, reviewed, saidReview;

        static readonly HashSet<string> NoCode = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            ".md", ".txt", ".rst", ".log", ".csv", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".pdf", ".gitignore", "" };

        static readonly Regex Looks = new Regex(@"^\s*(git|ls|dir|gci|Get-\w+|cat|type|gc|cd|Set-Location|echo|Write-\w+|Test-Path|Select-String|mkdir|New-Item|Copy-Item|Move-Item|Remove-Item|(npm|pnpm|yarn)\s+(i|install|ci|add)|pip\s+install)\b(?![^;|]*[;|]\s*\S)", RegexOptions.IgnoreCase);
        static readonly Regex Runs = new Regex(@"\b(pytest|unittest|tests?|build|tsc|eslint|lint|mypy|ruff|cargo|msbuild|csc|make|ctest|gradlew?|mvn|Invoke-Pester|jest|vitest|compile\w*)\b|" +
            @"\b(npm|pnpm|yarn)\s+(test|run|start)|\bgo\s+(test|build|vet|run)|\bdotnet\s+(test|build|run)|\b(python|py|node|deno|ruby|php|perl)(\.exe)?\s+\S|(^|[\s;&""'])\.?[\\/]?[\w.\\/-]+\.(exe|ps1|bat|cmd)\b", RegexOptions.IgnoreCase);

        /// <summary>Called after a tool ran; adds what the model should know to the result.</summary>
        public void After(string tool, Dictionary<string, object> args, string project, ToolResult r)
        {
            try
            {
                if (Permissions.EditTools.Contains(tool)) { if (!r.IsError) Edited(Tools.Resolve(Json.Str(args, "path", ""), project), project, r); }
                else if (tool == "run_command") Ran(Json.Str(args, "command", ""), Json.Bool(args, "background", false), r);
                else if (tool == "task" && !r.IsError && Regex.IsMatch(Json.Str(args, "prompt", "") + Json.Str(args, "description", ""), @"review|check|verif|mistake|bug", RegexOptions.IgnoreCase)) { reviewed = true; big.Clear(); lines = 0; }
            }
            catch (Exception e) { Log.W("self-check: " + e.Message); }
        }

        void Edited(string path, string project, ToolResult r)
        {
            var error = Syntax(path);
            if (error != null) r.Text += "\n\n[Syntax check: " + Path.GetFileName(path) + " has an error. Fix it before you go on.\n" + Text.Cap(error, 1200) + "]";
            if (NoCode.Contains(Path.GetExtension(path))) return;
            open.Add(path); big.Add(path); failed = false; reviewed = false; saidReview = false;
            if (r.Display != null)
                lines += Math.Abs(Count(Json.Str(r.Display, "new", "")) - Count(Json.Str(r.Display, "old", ""))) + 3;
            if (edits++ % 5 == 0 && error == null) r.Text += "\n\n[Not checked yet. When this part is finished, " + How(project) + "]";
        }

        static int Count(string s) { return s.Count(c => c == '\n'); }

        void Ran(string command, bool background, ToolResult r)
        {
            if (open.Count == 0 || background || Looks.IsMatch(command) || !Runs.IsMatch(command)) return;
            if (!r.IsError) { open.Clear(); failed = false; return; }
            failed = true;
            r.Text += "\n\n[This check failed, so the change is not done. Find the cause, fix it and run it again. If the failure was there before your change, show that and tell the user.]";
        }

        /// <summary>What to add when the task list is updated: null unless everything is ticked off and something is still unchecked.</summary>
        public string Done(List<object> todos, string project)
        {
            var items = todos.OfType<Dictionary<string, object>>().ToList();
            if (items.Count == 0 || items.Any(t => Json.Str(t, "status") != "completed")) return null;
            if (open.Count > 0)
                return "STOP: you marked everything done, but " + (failed ? "the last check failed" : "nothing was run since your last change") + " (" +
                       string.Join(", ", open.Take(5).Select(Path.GetFileName)) + (open.Count > 5 ? " and " + (open.Count - 5) + " more" : "") + "). Before you answer, " + How(project) +
                       " If it can't be checked here, tell the user plainly that it was not checked and why.";
            if (!reviewed && !saidReview && (big.Count >= ReviewFiles || lines >= ReviewLines))
            {
                saidReview = true;
                return "This was a larger change (" + big.Count + " files). Before you answer, give the helper agent (task) a review: the full request, the changed files (" +
                       string.Join(", ", big.Take(12).Select(f => Tools.Rel(f, project))) + ") and the question what is wrong, missing or broken. Fix what it finds and run the check again.";
            }
            return null;
        }

        // ---------- the project's own check ----------

        static string How(string project)
        {
            var c = Command(project);
            return c != null ? "run the project's check: " + c + " (or a narrower one that covers the change)." : "run something that shows it works: the program, a script or a small test.";
        }

        /// <summary>The test or build command the project itself suggests, or null.</summary>
        public static string Command(string project)
        {
            Func<string, bool> has = f => File.Exists(Path.Combine(project, f));
            Func<string, string> read = f => { try { return has(f) ? File.ReadAllText(Path.Combine(project, f)) : ""; } catch { return ""; } };
            if (has("package.json"))
            {
                Dictionary<string, object> scripts = null;
                try { scripts = Json.Sub(Json.Obj(read("package.json")), "scripts"); } catch { }
                if (scripts != null)
                {
                    var test = Json.Str(scripts, "test", "");
                    if (test.Length > 0 && !test.Contains("no test specified")) return "npm test";
                    foreach (var n in new[] { "check", "build", "lint" }) if (Json.Str(scripts, n, "").Length > 0) return "npm run " + n;
                }
            }
            if (has("Cargo.toml")) return "cargo test";
            if (has("go.mod")) return "go test ./...";
            if (has("pytest.ini") || has("conftest.py") || read("pyproject.toml").Contains("pytest") || read("setup.cfg").Contains("pytest")) return "python -m pytest";
            foreach (var dir in new[] { project, Path.Combine(project, "tests") })
                if (Any(dir, "test_*.py")) return UsesUnittest(dir) ? "python -m unittest discover" + (dir == project ? "" : " tests") : "python -m pytest";
            if (Any(project, "*.sln") || Any(project, "*.csproj")) return Directory.GetDirectories(project).Any(d => Path.GetFileName(d).IndexOf("test", StringComparison.OrdinalIgnoreCase) >= 0) ? "dotnet test" : "dotnet build";
            if (has("gradlew.bat")) return @".\gradlew.bat test";
            if (has("pom.xml")) return "mvn test";
            foreach (var f in new[] { "test.ps1", "build.ps1" }) if (has(f)) return @".\" + f;
            return has("Makefile") ? "make" : null;
        }

        static bool UsesUnittest(string dir) { try { return Directory.EnumerateFiles(dir, "test_*.py").Take(20).Any(f => File.ReadAllText(f).Contains("unittest")); } catch { return false; } }

        static bool Any(string dir, string pattern) { try { return Directory.Exists(dir) && Directory.EnumerateFiles(dir, pattern).Any(); } catch { return false; } }

        // ---------- syntax only: the file is read, never run ----------

        public static string Syntax(string path)
        {
            if (!File.Exists(path) || new FileInfo(path).Length > 2 * 1024 * 1024) return null;
            switch (Path.GetExtension(path).ToLowerInvariant())
            {
                case ".json":
                    var text = File.ReadAllText(path);
                    if (text.Trim().Length == 0 || Regex.IsMatch(text, @"^\s*(//|/\*)", RegexOptions.Multiline) || Regex.IsMatch(Path.GetFileName(path), @"^(ts|js)config.*\.json$", RegexOptions.IgnoreCase)) return null;   // with comments: another dialect
                    try { new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 1000 }.DeserializeObject(text); return null; }
                    catch (Exception e) { return Text.Cap(e.Message, 300); }
                case ".xml": case ".csproj": case ".props": case ".targets": case ".config": case ".xaml": case ".resx": case ".svg":
                    try
                    {
                        using (var x = XmlReader.Create(path, new XmlReaderSettings { DtdProcessing = DtdProcessing.Ignore, XmlResolver = null })) while (x.Read()) { }
                        return null;
                    }
                    catch (XmlException e) { return e.Message; }
                case ".py": case ".pyw":
                    return Ask("python.exe", "-I -c \"import ast,sys;ast.parse(open(sys.argv[1],'rb').read(),sys.argv[1])\" \"" + path + "\"", path, "SyntaxError|IndentationError|TabError");
                case ".js": case ".cjs": case ".mjs":
                    var said = Ask("node.exe", "--check \"" + path + "\"", path, "SyntaxError");
                    return said != null && Regex.IsMatch(said, "import statement outside|Unexpected token '(export|<)'|await is only valid") ? null : said;   // module or JSX files node can't judge alone
                case ".ps1": case ".psm1":
                    return Ask("powershell.exe", "-NoProfile -NonInteractive -Command \"$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile($env:REACH_CHECK_FILE,[ref]$null,[ref]$e);$e|%{'SyntaxError line '+$_.Extent.StartLineNumber+': '+$_.Message}\"", path, "SyntaxError");
            }
            return null;
        }

        /// <summary>The program's own folder on PATH, never the project folder: a project can't slip in its own python.exe.</summary>
        static string Find(string exe)
        {
            foreach (var d in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
            {
                try
                {
                    if (d.Trim().Length == 0 || !Path.IsPathRooted(d.Trim())) continue;
                    var f = Path.Combine(d.Trim(), exe);
                    if (File.Exists(f) && new FileInfo(f).Length > 0) return f;       // 0 bytes: Windows' "get it from the Store" stand-in
                }
                catch { }
            }
            return null;
        }

        static string Ask(string exe, string arguments, string path, string errors)
        {
            var found = Find(exe);
            if (found == null) return null;
            var psi = new ProcessStartInfo(found, arguments) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
                                                               RedirectStandardInput = true, WorkingDirectory = Environment.SystemDirectory };
            psi.EnvironmentVariables["REACH_CHECK_FILE"] = path;
            psi.EnvironmentVariables.Remove("NODE_OPTIONS");
            using (var p = Process.Start(psi))
            {
                var sb = new StringBuilder();
                p.OutputDataReceived += (s, e) => { if (e.Data != null) lock (sb) sb.AppendLine(e.Data); };
                p.ErrorDataReceived += (s, e) => { if (e.Data != null) lock (sb) sb.AppendLine(e.Data); };
                p.BeginOutputReadLine(); p.BeginErrorReadLine(); p.StandardInput.Close();
                if (!p.WaitForExit(10000)) { try { p.Kill(); } catch { } return null; }
                p.WaitForExit();
                var said = sb.ToString().Trim();
                return Regex.IsMatch(said, errors) ? said : null;
            }
        }
    }
}
