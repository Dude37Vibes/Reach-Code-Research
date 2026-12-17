using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

namespace ReachCode
{
    /// <summary>The commands that run without asking, because all they can do is read. An exact list: a command, a word or an
    /// option that isn't on it asks. Asking once too often is a nuisance; running the wrong thing is a hole.</summary>
    public static class ReadCommand
    {
        static HashSet<string> Set(string words) { return new HashSet<string>(words.Split(' ')); }
        static HashSet<string> Any(string words) { return new HashSet<string>(words.Split(' '), StringComparer.OrdinalIgnoreCase); }

        // As the whole command, letter for letter: "python -v" runs something, "python -V" doesn't. Not dotnet: its version
        // question starts the SDK that the project's global.json names. Not npm: it reads the project's settings before it answers.
        static readonly HashSet<string> Whole = new HashSet<string> { "python -V", "python --version", "node -v", "node --version",
            "git --version", "whoami", "hostname", "pwd", "Get-Location", "Get-Date", "git remote", "git remote -v", "git branch" };

        // PowerShell commands that read files, with the parameters that only choose what is read or shown.
        static readonly HashSet<string> List = Any("Get-ChildItem gci ls dir"), Content = Any("Get-Content gc cat type"), Item = Any("Get-Item Test-Path Resolve-Path"), Find = Any("Select-String");
        static readonly HashSet<string> ListOptions = Any("-Path -LiteralPath -Filter -Include -Exclude -Recurse -Depth -Force -Name -File -Directory -Hidden -ReadOnly"),
            ContentOptions = Any("-Path -LiteralPath -TotalCount -Head -First -Tail -Last -Raw -Encoding -Force -ReadCount"), ItemOptions = Any("-Path -LiteralPath -PathType -Force"),
            FindOptions = Any("-Path -LiteralPath -Pattern -SimpleMatch -CaseSensitive -Context -List -AllMatches -NotMatch -Quiet -Include -Exclude -Encoding");

        const string Shown = "--stat --shortstat --numstat --summary --name-only --name-status -p --patch -u --no-color --no-ext-diff --no-textconv --minimal --patience --histogram -w -b --ignore-all-space --ignore-space-change --ignore-blank-lines --word-diff -M -C --full-index --abbrev -z";
        static readonly Dictionary<string, HashSet<string>> Git = new Dictionary<string, HashSet<string>> {
            { "status", Set("-s --short -b --branch --porcelain --long -u -uno -unormal -uall --ignored -z") },
            { "diff", Set(Shown + " --cached --staged --check --exit-code --quiet --merge-base --") },
            { "show", Set(Shown + " -s --no-patch --oneline --abbrev-commit --") },
            { "log", Set(Shown + " -s --no-patch --oneline --abbrev-commit --graph --all --branches --tags --remotes --decorate --no-decorate --merges --no-merges --reverse --first-parent --follow -n -i --date-order --topo-order --") },
            { "branch", Set("-a -r -v -vv --all --remotes --list --show-current --no-color") },
            { "rev-parse", Set("--abbrev-ref --short --show-toplevel --show-prefix --show-cdup --is-inside-work-tree --verify --symbolic-full-name") },
            { "ls-files", Set("-c -d -m -o -s -t -v -z --cached --deleted --modified --others --stage --unmerged --exclude-standard --full-name --") },
            { "blame", Set("-L -w -s -e -l -t -n -f -M -C --") } };
        // options with a value that only filters or shapes the output
        static readonly Regex GitValue = new Regex(@"^(-\d{1,6}|-n\d{1,6}|-U\d{1,4}|-L\d+,\+?\d+|--(max-count|skip|unified|abbrev)=\d{1,6}|--(since|until|after|before|author|committer|grep|date|diff-filter|porcelain)=[\w.:/+-]+|--(pretty|format)=(oneline|short|medium|full|fuller|reference|raw))$");

        /// <summary>True when this call can only read: the command's text, the folder it starts in, and for Git that folder's own configuration.</summary>
        public static bool IsFree(Dictionary<string, object> args, string project, Settings settings)
        {
            try
            {
                var cwd = Tools.Resolve(Json.Str(args, "cwd", "."), project);
                if (!Permissions.InsideAllowed(cwd, project, settings.AdditionalDirectories)) return false;
                var command = Json.Str(args, "command", "").Trim();
                if (!Text(command)) return false;
                if (command.StartsWith("git ", StringComparison.Ordinal)) return command == "git --version" || PlainRepository(cwd);
                // a rule about reading files also counts for a command that reads them
                if (!Whole.Contains(command) && settings.Deny.Concat(settings.AskRules).Any(r => Regex.IsMatch(r ?? "", @"^\s*(read|read_file)\s*(\(|$)", RegexOptions.IgnoreCase))) return false;
                return true;
            }
            catch (Exception e) { Log.W("read command: " + e.Message); return false; }
        }

        /// <summary>The text alone.</summary>
        public static bool Text(string command)
        {
            command = (command ?? "").Trim(' ');
            if (command.Length == 0 || command.Length > 1000) return false;
            // Letters and digits of any language; of the rest only these. That leaves out every quote, dash and blank PowerShell also
            // takes for an ordinary one, line ends, % $ ; & | < > ( ) { } @ ` and #.
            if (!command.All(c => char.IsLetterOrDigit(c) || " -_.,:/\\*?=+~^[]!".IndexOf(c) >= 0)) return false;
            if (Whole.Contains(command)) return true;
            var w = command.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            var rest = w.Skip(1).ToArray();
            if (w[0] == "git") return GitText(rest);
            var options = List.Contains(w[0]) ? ListOptions : Content.Contains(w[0]) ? ContentOptions : Item.Contains(w[0]) ? ItemOptions : Find.Contains(w[0]) ? FindOptions : null;
            return options != null && rest.All(x => x[0] == '-' ? options.Contains(x) : x.Split(',').All(LocalPath));
        }

        /// <summary>Not another computer, not a PowerShell drive or provider (Env:, HKLM:, FileSystem::), not a device.</summary>
        static bool LocalPath(string p)
        {
            return !Regex.IsMatch(p, @"^[\\/]{2}") && (p.IndexOf(':') < 0 || Regex.IsMatch(p, @"^[A-Za-z]:[\\/][^:]*$"));
        }

        static bool GitText(string[] w)
        {
            HashSet<string> options;
            if (w.Length == 0 || !Git.TryGetValue(w[0], out options)) return false;
            bool paths = false;
            foreach (var x in w.Skip(1))
            {
                if (Regex.IsMatch(x, @"^[\\/]{2}")) return false;
                if (paths || x[0] != '-') { if (w[0] == "branch") return false; continue; }   // "git branch name" makes a branch
                if (x == "--") paths = true;
                if (!options.Contains(x) && !(w[0] != "branch" && GitValue.IsMatch(x))) return false;
            }
            return true;
        }

        // ---------------- what a copied project can bring along ----------------
        // Git reads a repository's own configuration, and some settings name programs that even "git status" starts. Only a
        // configuration made of these settings is plain; anything else asks.
        static readonly Regex Setting = new Regex(@"^\s*(([a-z][a-z0-9]*)\s*=\s*([^\\""]*))$", RegexOptions.IgnoreCase);
        static readonly Regex Section = new Regex(@"^\s*\[\s*([a-z][a-z0-9-]*)(\s+""[^""\\]*"")?\s*\]\s*$", RegexOptions.IgnoreCase);
        static readonly HashSet<string> PlainSettings = Any("core.repositoryformatversion core.filemode core.bare core.logallrefupdates core.symlinks core.ignorecase core.precomposeunicode core.autocrlf core.eol core.safecrlf core.longpaths " +
            "remote.url remote.pushurl remote.fetch remote.prune branch.remote branch.merge branch.rebase branch.description user.name user.email pull.rebase pull.ff push.default push.autosetupremote init.defaultbranch lfs.repositoryformatversion color.ui");

        static bool PlainRepository(string cwd)
        {
            for (var d = new DirectoryInfo(cwd); d != null; d = d.Parent)
            {
                if (IsLink(d)) return false;                                            // Git goes on from where the link points to
                // Every folder up to the drive counts: Git passes over a .git folder that isn't a repository and goes on looking.
                var git = Path.Combine(d.FullName, ".git");
                if (File.Exists(git)) return false;                                     // a worktree or submodule: its configuration is elsewhere
                if (Directory.Exists(git) && !PlainGitFolder(git)) return false;
                if (File.Exists(Path.Combine(d.FullName, "HEAD"))) return false;        // the folder itself may be a repository
            }
            return true;
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode, Pack = 4)]
        struct FindData
        {
            public uint Attributes; public long Created, Accessed, Written; public uint SizeHigh, SizeLow, Tag, Reserved;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Name;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string Short;
        }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr FindFirstFileW(string path, out FindData data);
        [DllImport("kernel32.dll")] static extern bool FindClose(IntPtr h);

        /// <summary>A junction or symbolic link. Folders that a cloud drive manages carry the same attribute, but not this kind of tag.</summary>
        internal static bool IsLink(DirectoryInfo d)
        {
            if (d.Parent == null || (d.Attributes & FileAttributes.ReparsePoint) == 0) return false;
            FindData f;
            var h = FindFirstFileW(d.FullName.TrimEnd('\\'), out f);
            if (h == new IntPtr(-1)) return true;
            FindClose(h);
            return (f.Tag & 0x20000000) != 0;
        }

        static bool PlainGitFolder(string git)
        {
            if (File.Exists(Path.Combine(git, "commondir")) || File.Exists(Path.Combine(git, "config.worktree")) || Directory.Exists(Path.Combine(git, "modules"))) return false;
            if (Directory.Exists(Path.Combine(git, "hooks")) && Directory.GetFiles(Path.Combine(git, "hooks"), "post-index-change*").Any(f => !f.EndsWith(".sample", StringComparison.OrdinalIgnoreCase))) return false;   // the one hook "git status" runs
            if (Directory.GetFiles(git, "sharedindex.*").Length > 0) return false;
            if (File.Exists(Path.Combine(git, @"objects\info\alternates"))) return false;   // objects kept elsewhere, maybe on another computer
            var index = Path.Combine(git, "index");
            if (File.Exists(index) && HoldsRepository(File.ReadAllBytes(index))) return false;
            var config = Path.Combine(git, "config");
            if (!File.Exists(config)) return true;
            var section = "";
            foreach (var line in File.ReadAllText(config).Split('\n').Select(x => x.TrimEnd('\r')))
            {
                if (Regex.IsMatch(line, @"^\s*([#;].*)?$")) continue;
                var m = Section.Match(line);
                if (m.Success) { section = m.Groups[1].Value; continue; }
                m = Setting.Match(line);
                if (!m.Success || !PlainSettings.Contains(section + "." + m.Groups[2].Value)) return false;
            }
            return true;
        }

        /// <summary>Another repository inside this one (mode 160000): Git also looks in there, with that one's configuration.</summary>
        static bool HoldsRepository(byte[] index)
        {
            for (int i = 0; i + 3 < index.Length; i++) if (index[i] == 0 && index[i + 1] == 0 && index[i + 2] == 0xE0 && index[i + 3] == 0) return true;
            return false;
        }
    }
}
