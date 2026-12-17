using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;

namespace ReachCode
{
    /// <summary>map_find: textures and props from the user's own Counter-Strike 2, shown in Blender as numbered samples.
    /// The add-on's props.py reads the game's files; here are only the request and a short answer for the model.</summary>
    public static class MapProps
    {
        public const string Tool = "map_find";

        /// <summary>The "Counter-Strike Global Offensive" folder in whichever Steam library has it, or null.</summary>
        public static string GameFolder()
        {
            try
            {
                var exe = Addons.FindNeeded(MapBuilder.Id, "cs2");
                return exe == null ? null : Path.GetFullPath(Path.Combine(Path.GetDirectoryName(exe), @"..\..\.."));   // from game\bin\win64
            }
            catch { return null; }
        }

        public static ToolResult Find(Dictionary<string, object> a, Func<bool> stopped)
        {
            var words = Json.Str(a, "words", "").Trim();
            bool texture = Json.Str(a, "kind", "prop") == "texture";
            if (words.Length == 0) return ToolResult.Err("Say what to look for, for example words \"wooden crate\".");
            var game = GameFolder();
            if (game == null) return ToolResult.Err(Addons.Missing(MapBuilder.Id, "cs2") ?? "Counter-Strike 2 was not found on this PC.");
            int page = Math.Max(1, Json.Int(a, "page", 1));
            return Answer(MapBuilder.Ask("find", Json.D("words", words, "kind", texture ? "texture" : "prop", "page", page, "game", game), 120, stopped), words, texture, page);
        }

        internal static ToolResult Answer(Dictionary<string, object> r, string words, bool texture, int page)
        {
            var hits = Json.Arr(r, "hits").OfType<Dictionary<string, object>>().ToList();
            int total = Json.Int(r, "total", 0);
            var what = texture ? "textures" : "props";
            if (hits.Count == 0)
                return ToolResult.Ok(total > 0 ? "There are no more " + what + " for \"" + words + "\"." :
                    "The user's CS2 has no " + what + " for \"" + words + "\". Try one other plain word, or ask the user.");
            var text = new StringBuilder("The user sees these " + what + " in Blender now, with their numbers");
            text.Append(Json.Bool(r, "every", true) ? ":\n" : ". Nothing fits all the words; these fit some:\n");
            foreach (var h in hits)
            {
                var size = Json.Arr(h, "size");
                text.Append(Json.Int(h, "number", 0)).Append(". ").Append(Json.Str(h, "path"));
                if (size.Count > 0) text.Append(" (").Append(string.Join(" x ", size.Select(Convert.ToString))).Append(texture ? " units a repeat)" : ")");
                if (!string.IsNullOrEmpty(Json.Str(h, "note"))) text.Append(": ").Append(Json.Str(h, "note"));
                text.Append('\n');
            }
            int last = Json.Int(hits[hits.Count - 1], "number", 0);
            if (last < total) text.Append(total - last).Append(" more with page ").Append(page + 1).Append(".\n");
            text.Append("Stop here and ask the user which number they want, unless they said you may choose. Then map_run with ")
                .Append(texture ? "mat='its path'." : "prop('its path', at, yaw).");
            return ToolResult.Ok(text.ToString());
        }
    }
}
