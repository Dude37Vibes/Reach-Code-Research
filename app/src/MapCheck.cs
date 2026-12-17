using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;

namespace ReachCode
{
    /// <summary>map_check: how the map in Blender would play. Blender reads the shapes once and calculates in a thread beside
    /// its window (playcheck.py), so every request here is a short one: start, then ask now and then whether it is done.</summary>
    public static class MapCheck
    {
        const int MaxSeconds = 200;     // playcheck.py gives up by itself before this

        public static ToolResult Call(Dictionary<string, object> a, Func<bool> stopped)
        {
            var r = MapBuilder.Ask("playcheck_start", Json.D("marks", Json.Str(a, "marks", "show")), 60, stopped);
            if (Json.Str(r, "text") != null) return ToolResult.Ok(Json.Str(r, "text"));      // the marks were only taken away
            int id = Json.Int(r, "id", 0);
            var sw = Stopwatch.StartNew();
            while (sw.Elapsed.TotalSeconds < MaxSeconds)
            {
                for (int i = 0; i < 5 && !stopped(); i++) Thread.Sleep(100);
                if (stopped()) { Stop(id); return ToolResult.Err("Stopped by the user. The map was not changed."); }
                try { r = MapBuilder.Ask("playcheck_result", Json.D("id", id), 30, stopped); }
                catch (OperationCanceledException) { continue; }                             // stopped: the next round says so
                catch (InvalidOperationException e)
                {
                    // the check goes on while a menu or dialog is open in Blender
                    if (e.Message.IndexOf("still busy", StringComparison.Ordinal) >= 0) continue;
                    throw;
                }
                if (Json.Bool(r, "busy", false)) continue;
                var error = Json.Str(r, "error");
                return error != null ? ToolResult.Err(error) : ToolResult.Ok(Json.Str(r, "text", ""));
            }
            Stop(id);
            return ToolResult.Err("The check took too long and was stopped. The map was not changed. If a menu or dialog is open in Blender, ask the user to close it, then try again.");
        }

        static void Stop(int id)
        {
            try { MapBuilder.Ask("playcheck_stop", Json.D("id", id), 5, () => false); } catch (Exception e) { Log.W("map_check: " + e.Message); }
        }
    }
}
