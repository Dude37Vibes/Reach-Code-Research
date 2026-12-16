using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;

namespace ReachCode
{
    public enum Verdict { Allow, Ask, Deny }

    public class Decision
    {
        public Verdict V;
        public string Reason;
        public Decision(Verdict v, string reason) { V = v; Reason = reason; }
    }
    /// <summary>Permission modes and rules: ask, accept edits, auto and plan.</summary>
    public static class Permissions
    {
        public static readonly string[] Modes = { "ask", "acceptEdits", "plan", "auto", "bypass" };

        public static readonly HashSet<string> ReadTools = new HashSet<string> {
            "read_file", "list_dir", "glob", "grep", "search_project", "code_definition", "code_references", "code_problems", "view_image", "notebook_read", "notebook_add", "todo_write",
            "ask_user", "exit_plan_mode", "command_output", "stop_command" };
        public static readonly HashSet<string> EditTools = new HashSet<string> { "write_file", "edit_file", "multi_edit" };
        public static readonly HashSet<string> ComputerTools = new HashSet<string> {
            "computer_screenshot", "computer_click", "computer_type", "computer_key", "computer_scroll" };

        // The map builder's tools that start a program, run Python in Blender or write files (map_view only looks).
        public static readonly HashSet<string> MapTools = new HashSet<string> { "map_start", "map_run", "map_export", "map_compile" };

        // What auto mode stops and asks about.
        static readonly Regex[] Risky = {
            new Regex(@"\b(Remove-Item|ri|rm|rmdir|rd|del|erase)\b", RegexOptions.IgnoreCase),
            new Regex(@"\bgit\s+(push|reset\s+--hard|clean|checkout\s+--|restore|rebase|filter-branch|branch\s+-D|stash\s+drop|commit\s+--amend)", RegexOptions.IgnoreCase),
            new Regex(@"--force\b|\s-f\s*$", RegexOptions.IgnoreCase),
            new Regex(@"\b(Format-Volume|format\s+[a-z]:|diskpart|bcdedit|cipher\s+/w|Clear-Disk|Initialize-Disk)\b", RegexOptions.IgnoreCase),
            new Regex(@"\b(Stop-Computer|Restart-Computer|shutdown|logoff)\b", RegexOptions.IgnoreCase),
            new Regex(@"\b(reg\s+(add|delete|import)|Set-ItemProperty|New-ItemProperty|Remove-ItemProperty)\b|HKLM:|HKEY_LOCAL_MACHINE", RegexOptions.IgnoreCase),
            new Regex(@"\b(Invoke-WebRequest|iwr|Invoke-RestMethod|irm|curl|wget)\b.*(-Method\s+(Post|Put|Patch|Delete)|-Body|-InFile|--data|\s-d\s|\s-F\s|--upload|-T\s)", RegexOptions.IgnoreCase),
            new Regex(@"\b(Send-MailMessage|npm\s+publish|twine\s+upload|dotnet\s+nuget\s+push|gh\s+(pr\s+(create|merge)|release|repo\s+(create|delete)))\b", RegexOptions.IgnoreCase),
            new Regex(@"\b(Stop-Process|spps|taskkill|kill)\b", RegexOptions.IgnoreCase),
            new Regex(@"\b(Set-ExecutionPolicy|icacls|takeown|net\s+(user|localgroup)|New-LocalUser|Add-LocalGroupMember|netsh|Set-NetFirewall|New-NetFirewallRule)\b", RegexOptions.IgnoreCase),
            new Regex(@"\|\s*(iex|Invoke-Expression)\b|\b(iex|Invoke-Expression)\s*\(", RegexOptions.IgnoreCase),
            new Regex(@"\b(winget|choco|scoop|msiexec)\b|\bUninstall-|\bStart-Process\b.*-Verb\s+RunAs", RegexOptions.IgnoreCase),
        };

        /// <summary>2.0: commands that could delete, overwrite, send or change something important always ask.</summary>
        public static bool IsRisky(string command) { foreach (var rx in Risky) if (rx.IsMatch(command ?? "")) return true; return false; }
        /// <summary>"Always allow" is offered only for commands on the reading list (they can still ask, for example in a folder with
        /// unusual Git settings). It counts for this chat, this exact text and this folder.</summary>
        public static bool ReadOnlyCommand(string command) { return !IsRisky(command) && ReadCommand.Text(command); }
        public static string AlwaysKey(Dictionary<string, object> args, string project)
        {
            return "run_command(" + Json.Str(args, "command", "") + ") in " + Tools.Resolve(Json.Str(args, "cwd", "."), project).TrimEnd('\\').ToLowerInvariant();
        }

        public static string Specifier(string tool, Dictionary<string, object> args, string project)
        {
            if (tool == "run_command") return Json.Str(args, "command", "");
            if (EditTools.Contains(tool) || tool == "read_file" || tool == "view_image") return Tools.Resolve(Json.Str(args, "path", ""), project);
            if (tool.StartsWith("computer_")) return tool.Substring(9);
            return "";
        }

        internal static bool RuleMatches(string rule, string tool, string spec)
        {
            rule = (rule ?? "").Trim();
            if (rule.Length == 0) return false;
            var m = Regex.Match(rule, @"^([A-Za-z0-9_-]+)(?:\((.*)\))?$");
            if (!m.Success) return false;
            var name = m.Groups[1].Value;
            var names = new List<string> { name };
            var lower = name.ToLowerInvariant();
            if (lower == "bash" || lower == "powershell" || lower == "command") names.Add("run_command");
            if (lower == "edit" || lower == "write" || EditTools.Contains(lower)) names.AddRange(EditTools);   // a rule for one way of changing a file covers all
            if (lower == "read" || lower == "read_file") { names.Add("read_file"); names.Add("view_image"); }
            if (lower == "computer") names.AddRange(ComputerTools);
            if (lower == "web") return tool.StartsWith("web_") || tool.StartsWith("browser_") || tool.StartsWith("page_");
            if (lower.StartsWith("mcp__") && tool.StartsWith(name + "__", StringComparison.OrdinalIgnoreCase)) return true;   // a whole MCP server
            if (!names.Contains(tool)) return false;
            if (!m.Groups[2].Success || m.Groups[2].Value == "*" || m.Groups[2].Value.Length == 0) return true;
            var pattern = m.Groups[2].Value.Replace(":*", "*");
            var rx = "^" + Regex.Escape(pattern).Replace(@"\*", ".*").Replace(@"\?", ".") + "$";
            return Regex.IsMatch(spec ?? "", rx, RegexOptions.IgnoreCase | RegexOptions.Singleline);
        }

        public static bool InsideAllowed(string path, string project, IEnumerable<string> extraDirs)
        {
            if (string.IsNullOrEmpty(path)) return false;
            var full = Path.GetFullPath(path).TrimEnd('\\') + "\\";
            foreach (var d in new[] { project }.Concat(extraDirs ?? new string[0]))
            {
                if (string.IsNullOrEmpty(d)) continue;
                var root = Path.GetFullPath(d).TrimEnd('\\') + "\\";
                if (full.StartsWith(root, StringComparison.OrdinalIgnoreCase)) return true;
            }
            return false;
        }

        public static bool IsProtected(string path)
        {
            if (string.IsNullOrEmpty(path)) return false;
            var full = Path.GetFullPath(path);
            foreach (var p in new[] { Paths.Roaming, Paths.Install, Path.Combine(Paths.Local, "sessions"), Addons.Root })
                if (full.StartsWith(Path.GetFullPath(p).TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase) ||
                    full.Equals(Path.GetFullPath(p), StringComparison.OrdinalIgnoreCase)) return true;
            return full.EndsWith("\\.reach\\settings.json", StringComparison.OrdinalIgnoreCase);
        }

        public static Decision Decide(string tool, Dictionary<string, object> args, string mode, string project, Settings settings, List<string> sessionAllow)
        {
            var spec = Specifier(tool, args, project);

            // The app's own settings and sign-in are off limits to the model, in every mode.
            if (EditTools.Contains(tool) && IsProtected(spec))
                return new Decision(Verdict.Deny, "Reach App's own settings and sign-in can't be changed by the model. Ask the user to change them in the app.");
            if (tool == "run_command" && Regex.IsMatch(spec, @"ReachCode|\\\.reach\\settings\.json", RegexOptions.IgnoreCase) && mode != "bypass")
                return new Decision(Verdict.Ask, "This command mentions Reach App's own files.");

            bool acts = EditTools.Contains(tool) || MapTools.Contains(tool) || ComputerTools.Contains(tool) || tool == "run_command" || tool.StartsWith("mcp__");
            foreach (var r in settings.Deny) if (RuleMatches(r, tool, spec)) return new Decision(Verdict.Deny, "Blocked by the rule " + r + ".");
            if (mode != "bypass")
                foreach (var r in settings.AskRules) if (RuleMatches(r, tool, spec)) return new Decision(Verdict.Ask, "The rule " + r + " says to ask.");
            if (acts && settings.Broken != null)
                return new Decision(Verdict.Ask, "Reach can't read the settings file " + settings.Broken + ", so its rules don't count. Until it is put right, everything asks.");
            if (mode == "plan" && EditTools.Contains(tool))
                return new Decision(Verdict.Deny, "Plan mode is on: don't change files yet. Finish researching, then present your plan to the user.");
            if (mode != "bypass")
            {
                // Git starts programs named in its own folder, also from commands that only read.
                if (EditTools.Contains(tool) && Regex.IsMatch(spec, @"\\(\.git|git~\d+)(\\|$)", RegexOptions.IgnoreCase))
                    return new Decision(Verdict.Ask, "This changes Git's own files. Git can start programs named there.");
                if (mode == "plan" && (tool == "run_command" || MapTools.Contains(tool)))
                    return new Decision(tool == "run_command" && ReadCommand.IsFree(args, project, settings) ? Verdict.Allow : Verdict.Ask, null);   // allow rules don't widen Plan mode
            }
            foreach (var r in settings.Allow) if (RuleMatches(r, tool, spec)) return new Decision(Verdict.Allow, null);
            if (tool == "run_command" && sessionAllow.Contains(AlwaysKey(args, project))) return new Decision(Verdict.Allow, null);

            if (MapTools.Contains(tool)) return new Decision(Verdict.Ask, null);
            // tools of MCP servers on this PC can do anything their program does: treat them like commands
            if (tool.StartsWith("mcp__"))
            {
                if (mode == "bypass" || mode == "auto") return new Decision(Verdict.Allow, null);
                return new Decision(Verdict.Ask, null);
            }
            if (ReadTools.Contains(tool) || (!EditTools.Contains(tool) && tool != "run_command" && !ComputerTools.Contains(tool)))
                return new Decision(Verdict.Allow, null);   // reading, searching, web tools, task list, questions

            switch (mode)
            {
                case "bypass":
                    return new Decision(Verdict.Allow, null);
                case "auto":
                    if (EditTools.Contains(tool) && !InsideAllowed(spec, project, settings.AdditionalDirectories))
                        return new Decision(Verdict.Ask, "This changes a file outside the project folder.");
                    if (tool == "run_command")
                        foreach (var rx in Risky) if (rx.IsMatch(spec)) return new Decision(Verdict.Ask, "Auto mode stops here: this command could delete, overwrite, send or change something important.");
                    return new Decision(Verdict.Allow, null);
                case "plan":
                    return new Decision(tool == "computer_screenshot" ? Verdict.Allow : Verdict.Ask, null);
                case "acceptEdits":
                    if (EditTools.Contains(tool))
                        return InsideAllowed(spec, project, settings.AdditionalDirectories) ? new Decision(Verdict.Allow, null)
                            : new Decision(Verdict.Ask, "This file is outside the project folder.");
                    if (tool == "run_command" && ReadCommand.IsFree(args, project, settings)) return new Decision(Verdict.Allow, null);
                    return new Decision(Verdict.Ask, null);
                default: // ask
                    if (tool == "run_command" && ReadCommand.IsFree(args, project, settings)) return new Decision(Verdict.Allow, null);
                    return new Decision(Verdict.Ask, null);
            }
        }

        /// <summary>The rule an "always allow" click adds.</summary>
        public static string SuggestRule(string tool, Dictionary<string, object> args, string project, bool broad)
        {
            if (tool == "run_command")
            {
                var cmd = Json.Str(args, "command", "").Trim();
                if (!broad) return "run_command(" + cmd + ")";
                var words = Regex.Split(cmd, @"\s+").Where(w => w.Length > 0).Take(2).ToArray();
                var prefix = words.Length >= 2 && !words[1].StartsWith("-") && !words[1].Contains("\\") && !words[1].Contains("/") ? words[0] + " " + words[1] : (words.Length > 0 ? words[0] : "");
                return "run_command(" + prefix + "*)";
            }
            if (EditTools.Contains(tool))
            {
                var path = Tools.Resolve(Json.Str(args, "path", ""), project);
                var dir = Path.GetDirectoryName(path);
                return broad ? "edit_file(" + dir + "\\*)" : "edit_file(" + path + ")";
            }
            if (ComputerTools.Contains(tool)) return "computer";
            if (tool.StartsWith("mcp__") && broad) { var parts = tool.Split(new[] { "__" }, StringSplitOptions.None); if (parts.Length >= 3) return "mcp__" + parts[1]; }
            return tool;
        }
    }

    public class Settings
    {
        public string DefaultMode = "ask";
        public List<string> Allow = new List<string>(), AskRules = new List<string>(), Deny = new List<string>(), AdditionalDirectories = new List<string>();
        public string Server;
        public string Broken;                                         // a settings file that is there but can't be read
        // What the project's own settings file would allow: counts only after the user has seen it (a project can come from anyone).
        public List<string> ProjectAllow = new List<string>(), ProjectDirectories = new List<string>();
        public string ProjectKey;
        public bool SelfCheck = true;                                 // "selfCheck": false switches the automatic checks off
        public class Hook { public string Event, Matcher, Command, Source; }
        public List<Hook> Hooks = new List<Hook>();                    // 2.1: none unless a settings file lists some

        public static string UserFile { get { return Path.Combine(Paths.Roaming, "settings.json"); } }
        public static string ProjectFile(string project) { return Path.Combine(project, ".reach", "settings.json"); }

        static Dictionary<string, object> ReadFile(string f)
        {
            try { return File.Exists(f) ? Json.Obj(File.ReadAllText(f)) : null; } catch { return null; }
        }

        static string ApprovedFile { get { return Path.Combine(Paths.Roaming, "project-rules-approved.json"); } }
        static List<string> Approved()
        {
            try { return Json.Arr(Json.Obj(File.ReadAllText(ApprovedFile)), "approved").Select(x => Convert.ToString(x)).ToList(); } catch { return new List<string>(); }
        }
        /// <summary>The user has seen this project's own rules and said yes to exactly these.</summary>
        public void ApproveProject()
        {
            var a = Approved();
            if (!a.Contains(ProjectKey)) a.Add(ProjectKey);
            try { Directory.CreateDirectory(Paths.Roaming); File.WriteAllText(ApprovedFile, Json.Write(Json.D("approved", a))); } catch (Exception e) { Log.W("project rules: " + e.Message); }
            UseProject();
        }
        void UseProject()
        {
            Allow.AddRange(ProjectAllow); AdditionalDirectories.AddRange(ProjectDirectories);
            ProjectAllow.Clear(); ProjectDirectories.Clear();
        }

        public static Settings Load(string project)
        {
            var s = new Settings();
            var files = new List<string> { UserFile };
            if (!string.IsNullOrEmpty(project)) files.Add(ProjectFile(project));
            foreach (var f in files)
            {
                bool own = f == UserFile;
                var d = ReadFile(f);
                if (d == null) { if (File.Exists(f) && s.Broken == null) s.Broken = f; continue; }
                if (own)
                {
                    s.DefaultMode = Json.Str(d, "defaultMode", s.DefaultMode);
                    s.Server = Json.Str(d, "server", s.Server);
                }
                s.SelfCheck = Json.Bool(d, "selfCheck", s.SelfCheck);
                var perms = Json.Sub(d, "permissions") ?? d;
                (own ? s.Allow : s.ProjectAllow).AddRange(Json.Arr(perms, "allow").Select(x => Convert.ToString(x)));
                s.AskRules.AddRange(Json.Arr(perms, "ask").Select(x => Convert.ToString(x)));
                s.Deny.AddRange(Json.Arr(perms, "deny").Select(x => Convert.ToString(x)));
                (own ? s.AdditionalDirectories : s.ProjectDirectories).AddRange(Json.Arr(perms, "additionalDirectories").Select(x => Convert.ToString(x)));
                var hk = Json.Sub(d, "hooks");
                if (hk != null)
                    foreach (var ev in new[] { "PreToolUse", "PostToolUse" })
                        foreach (var o in Json.Arr(hk, ev).OfType<Dictionary<string, object>>())
                        {
                            var cmd = Json.Str(o, "command");
                            if (!string.IsNullOrWhiteSpace(cmd)) s.Hooks.Add(new Hook { Event = ev, Matcher = Json.Str(o, "matcher", ""), Command = cmd, Source = f });
                        }
            }
            if (!Permissions.Modes.Contains(s.DefaultMode)) s.DefaultMode = "ask";
            if (s.ProjectAllow.Count + s.ProjectDirectories.Count > 0)
            {
                using (var sha = System.Security.Cryptography.SHA256.Create())
                    s.ProjectKey = BitConverter.ToString(sha.ComputeHash(System.Text.Encoding.UTF8.GetBytes(Path.GetFullPath(project).TrimEnd('\\').ToLowerInvariant() + "\n" + Json.Write(s.ProjectAllow) + "\n" + Json.Write(s.ProjectDirectories)))).Replace("-", "");
                if (Approved().Contains(s.ProjectKey)) s.UseProject();
            }
            return s;
        }

        /// <summary>Adds one value to a list in a settings file (used by "always allow" and the settings screen).</summary>
        public static void AddTo(string file, string list, string value)
        {
            var d = ReadFile(file) ?? new Dictionary<string, object>();
            var perms = Json.Sub(d, "permissions");
            if (perms == null) { perms = new Dictionary<string, object>(); d["permissions"] = perms; }
            var items = Json.Arr(perms, list).Select(x => Convert.ToString(x)).ToList();
            if (!items.Contains(value)) items.Add(value);
            perms[list] = items;
            Directory.CreateDirectory(Path.GetDirectoryName(file));
            File.WriteAllText(file, FormatJson(Json.Write(d)));
        }

        public static Dictionary<string, object> Raw(string file) { return ReadFile(file) ?? new Dictionary<string, object>(); }

        public static void SaveRaw(string file, Dictionary<string, object> d)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(file));
            File.WriteAllText(file, FormatJson(Json.Write(d)));
        }

        public static string FormatJson(string json)
        {
            var sb = new System.Text.StringBuilder();
            int indent = 0; bool quoted = false;
            for (int i = 0; i < json.Length; i++)
            {
                var ch = json[i];
                if (ch == '"')
                {
                    int bs = 0;
                    for (int j = i - 1; j >= 0 && json[j] == '\\'; j--) bs++;
                    if (bs % 2 == 0) quoted = !quoted;
                }
                if (quoted) { sb.Append(ch); continue; }
                switch (ch)
                {
                    case '{': case '[': sb.Append(ch).Append('\n').Append(' ', (++indent) * 2); break;
                    case '}': case ']': sb.Append('\n').Append(' ', (--indent) * 2).Append(ch); break;
                    case ',': sb.Append(ch).Append('\n').Append(' ', indent * 2); break;
                    case ':': sb.Append(": "); break;
                    default: sb.Append(ch); break;
                }
            }
            return sb.ToString();
        }
    }
}
