using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32;

namespace ReachCode
{
    /// <summary>The Reach App's part of a problem report: the end of its log, the last map compile and what this PC is. The page
    /// shows it before it is saved, and the server takes names and keys out of it (report.py). Nothing is sent to anyone.</summary>
    public static class Report
    {
        const int Lines = 2000, Most = 2000000;

        [StructLayout(LayoutKind.Sequential)]
        struct Memory { public uint Size, Load; public ulong Total, Free, A, B, C, D, E; }
        [DllImport("kernel32.dll")] static extern bool GlobalMemoryStatusEx(ref Memory m);

        public static Dictionary<string, object> Make()
        {
            var files = new Dictionary<string, object>();
            Add(files, "app.log", Paths.LogFile);
            try
            {
                var maps = new DirectoryInfo(Path.Combine(Paths.Local, "maps"));
                var last = maps.Exists ? maps.GetFiles("*-compile*.log").OrderByDescending(f => f.LastWriteTimeUtc).FirstOrDefault() : null;
                if (last != null) Add(files, "map-compile.log", last.FullName);
            }
            catch (Exception e) { Log.W("problem report: " + e.Message); }
            return Json.D("version", App.Version, "addons", Addons.Known.Where(Addons.Installed).Select(i => (object)Json.D("id", i, "version", Addons.Active(i) ? "in use" : "installed, not in use yet")).ToList(),
                "pc", Pc(), "hide", new List<object> { Environment.UserName, Environment.MachineName }, "files", files);
        }

        static void Add(Dictionary<string, object> files, string name, string path)
        {
            try
            {
                if (!File.Exists(path)) return;
                using (var f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    f.Seek(Math.Max(0, f.Length - Most), SeekOrigin.Begin);
                    using (var r = new StreamReader(f, Encoding.UTF8, true))
                    {
                        var all = r.ReadToEnd().Replace("\r\n", "\n").Split('\n');
                        files[name] = string.Join("\n", all.Skip(Math.Max(0, all.Length - Lines)));
                    }
                }
            }
            catch (Exception e) { files[name] = "It couldn't be read: " + e.Message; }
        }

        static string Pc()
        {
            var s = new StringBuilder();
            try
            {
                using (var k = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion"))
                    if (k != null) s.AppendLine("Windows: " + k.GetValue("ProductName") + ", build " + k.GetValue("CurrentBuild") + "." + k.GetValue("UBR"));
                using (var k = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"))
                    if (k != null) foreach (var n in k.GetSubKeyNames().Where(n => n.Length == 4 && n.All(char.IsDigit)))
                        using (var g = k.OpenSubKey(n)) if (g != null && g.GetValue("DriverDesc") != null) s.AppendLine("Graphics: " + g.GetValue("DriverDesc") + ", driver " + g.GetValue("DriverVersion"));
            }
            catch (Exception e) { s.AppendLine("(" + e.GetType().Name + ")"); }
            var m = new Memory { Size = (uint)Marshal.SizeOf(typeof(Memory)) };
            if (GlobalMemoryStatusEx(ref m)) s.AppendLine("Memory: " + m.Total / 1073741824 + " GB, free " + m.Free / 1073741824 + " GB");
            try { var d = new DriveInfo(Path.GetPathRoot(Paths.Local)); s.AppendLine("Drive with the app's data: " + d.AvailableFreeSpace / 1073741824 + " GB free of " + d.TotalSize / 1073741824 + " GB"); } catch { }
            return s.ToString().Trim();
        }
    }
}
