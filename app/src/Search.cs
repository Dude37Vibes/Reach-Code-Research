using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;

namespace ReachCode
{
    /// <summary>
    /// The search_project tool: finds files by what they are, when the exact name or words aren't known. Every file counts by
    /// its name and folder (textures, models, sounds, maps and other files that hold no text too), text files also by what is
    /// in them. The Reach server ranks by meaning when that is switched on there; otherwise words alone decide.
    /// </summary>
    public static class Search
    {
        const int MaxNames = 20000, MaxPieces = 24, PieceChars = 600;
        static readonly HashSet<string> Small = new HashSet<string>(("a an and are as at be by did do does file files find for from has have how i in is it its me my of on or our " +
            "show that the their there they this to was we were what when where which who why will with you your about any").Split(' '));

        /// <summary>The words of a name or sentence: split at signs and at CamelCase, lower case, plural s dropped.</summary>
        public static List<string> Words(string s)
        {
            s = Regex.Replace(s ?? "", @"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ");
            return Regex.Split(s.ToLowerInvariant(), @"[^\p{L}\p{N}]+").Where(w => w.Length > 1)
                .Select(w => w.Length > 3 && w.EndsWith("s") && !w.EndsWith("ss") ? w.Substring(0, w.Length - 1) : w).ToList();
        }

        /// <summary>"materials/walls/brick_old_01_diff.png" becomes "materials walls brick old diff png": numbered variants share one name.</summary>
        static string NameText(string rel)
        {
            return string.Join(" ", Words(rel).Where(w => !w.All(char.IsDigit)));
        }

        static double Share(List<string> query, string text)
        {
            return query.Count == 0 ? 0 : query.Count(text.Contains) / (double)query.Count;
        }

        class Hit { public string Text, Show; public double Share, Score; public List<string> Files; }

        /// <param name="near">Question and texts in, how near each text is (or null) out; null when the server can't.</param>
        public static ToolResult Run(Dictionary<string, object> a, string project, Func<string, List<string>, double?[]> near)
        {
            var query = Json.Str(a, "query", "").Trim();
            if (query.Length == 0) return ToolResult.Err("Say what to look for.");
            var root = Tools.Resolve(Json.Str(a, "path", "."), project);
            if (!Directory.Exists(root)) return ToolResult.Err("No such folder: " + root);
            int limit = Math.Max(1, Math.Min(50, Json.Int(a, "limit", 15)));
            var q = Words(query).Where(w => !Small.Contains(w)).Distinct().ToList();
            if (q.Count == 0) q = Words(query).Distinct().ToList();

            var files = Tools.Walk(root, 100000).ToList();
            int cut = root.TrimEnd('\\').Length + 1;
            var names = files.GroupBy(f => NameText(f.Substring(cut))).Select(g => new Hit { Text = g.Key, Files = g.OrderBy(f => f).ToList(), Share = Share(q, g.Key) })
                .Where(h => h.Text.Length > 0).OrderByDescending(h => h.Share).Take(MaxNames).ToList();       // likely ones first: they are ranked first
            var pieces = Pieces(files, cut, q);

            var rankedNames = Score(query, names, near);
            var rankedPieces = Score(query, pieces, near);
            if (rankedNames < 0) rankedPieces = -1;
            var sb = new StringBuilder();
            var top = Best(names, limit);
            if (top.Count > 0) sb.AppendLine("By name and folder:");
            foreach (var h in top)
                sb.AppendLine("- " + string.Join(", ", h.Files.Take(3).Select(f => Tools.Rel(f, project))) + (h.Files.Count > 3 ? " and " + (h.Files.Count - 3) + " more like it" : ""));
            var inside = Best(pieces, Math.Min(limit, 8));
            if (inside.Count > 0) sb.AppendLine("In the text of files:");
            foreach (var h in inside) sb.AppendLine("- " + Tools.Rel(h.Files[0], project) + h.Show);
            if (sb.Length == 0) sb.AppendLine("Nothing found for that in " + root + ". Try other words, or glob and grep.");
            if (rankedNames < 0) sb.Append("[Matched on words only: search by meaning is off or not available on the Reach server.]");
            else if (rankedNames < names.Count) sb.Append("[" + (names.Count - rankedNames) + " of " + names.Count + " names are not compared by meaning yet. The server goes on with them; ask again in a minute for a fuller answer.]");
            return ToolResult.Ok(sb.ToString().TrimEnd());
        }

        // The places in text files that hold most of the question's words. Time and size are limited, for large projects.
        static List<Hit> Pieces(List<string> files, int cut, List<string> q)
        {
            var found = new List<Hit>();
            var clock = Stopwatch.StartNew();
            foreach (var f in files)
            {
                if (clock.ElapsedMilliseconds > 8000) break;
                string text;
                try
                {
                    var fi = new FileInfo(f);
                    if (fi.Length > 1024 * 1024 || fi.Length == 0) continue;
                    var bytes = File.ReadAllBytes(f);
                    if (Text.LooksBinary(bytes)) continue;
                    text = Text.Detect(bytes).GetString(bytes).TrimStart('\uFEFF');
                }
                catch { continue; }
                var low = text.ToLowerInvariant();
                if (Share(q, low) == 0) continue;
                var lines = text.Split('\n');
                Hit best = null;
                for (int i = 0; i < lines.Length; i += 8)
                {
                    var part = string.Join("\n", lines.Skip(i).Take(12));
                    var share = Share(q, part.ToLowerInvariant());
                    if (share == 0 || (best != null && share <= best.Share)) continue;
                    if (part.Length > PieceChars) part = part.Substring(0, PieceChars);
                    var first = lines.Skip(i).Take(12).Select((l, n) => new { l, n }).OrderByDescending(x => Share(q, x.l.ToLowerInvariant())).First();
                    var line = first.l.Trim();
                    best = new Hit { Share = share, Files = new List<string> { f }, Text = f.Substring(cut) + "\n" + part,
                                     Show = ":" + (i + first.n + 1) + ": " + (line.Length > 200 ? line.Substring(0, 200) + "..." : line) };
                    if (share >= 1) break;
                }
                if (best != null) found.Add(best);
            }
            return found.OrderByDescending(h => h.Share).Take(MaxPieces).ToList();
        }

        // Sets every score; returns how many were compared by meaning, -1 when the server can't.
        static int Score(string query, List<Hit> hits, Func<string, List<string>, double?[]> near)
        {
            double?[] n = null;
            if (hits.Count > 0 && near != null) { try { n = near(query, hits.Select(h => h.Text).ToList()); } catch { } }
            if (n != null && n.Length != hits.Count) n = null;
            double top = n == null ? 0 : n.Max() ?? 0;
            for (int i = 0; i < hits.Count; i++)
            {
                var m = n == null ? null : n[i];
                bool close = m.HasValue && m.Value >= 0.56 && m.Value >= top - 0.1;
                hits[i].Score = hits[i].Share == 0 && !close ? 0 : 0.5 * hits[i].Share + (m ?? 0.4);
            }
            return n == null ? -1 : n.Count(x => x.HasValue);
        }

        static List<Hit> Best(List<Hit> hits, int limit)
        {
            return hits.Where(h => h.Score > 0).OrderByDescending(h => h.Score).Take(limit).ToList();
        }

        /// <summary>Asks the Reach server how near the texts are to the question; null when it has that switched off or is too old to know.</summary>
        public static double?[] Near(string query, List<string> texts)
        {
            var o = Json.Obj(App.Client.Request("POST", "/reach/api/rank", Json.Write(Json.D("query", query, "texts", texts)), 90000));
            object s;
            if (o == null || !o.TryGetValue("scores", out s) || s == null) return null;
            return ((System.Collections.IEnumerable)s).Cast<object>().Select(x => x == null ? (double?)null : Convert.ToDouble(x)).ToArray();
        }
    }
}
