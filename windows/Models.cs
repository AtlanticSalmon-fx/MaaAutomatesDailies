using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows;
using Microsoft.Win32.SafeHandles;

[assembly: AssemblyTitle("MaaAutomatesDailies")]
[assembly: AssemblyProduct("MaaAutomatesDailies")]
[assembly: AssemblyVersion("0.22.4.0")]

namespace MaaAutomatesDailies
{
    internal static class Program
    {
        internal const string ProductDisplayName = "MAD方舟日常托管";

        [STAThread]
        private static int Main(string[] args)
        {
            if (args.Length > 0 && args[0] == "--resume-notification")
            {
                if (args.Length == 2) ResumeNotification(args[1]);
                return 0;
            }
            if (args.Length > 0 && args[0] == "--smoke-test")
            {
                return RunSmokeTest();
            }
            if (args.Length >= 2 && args[0] == "--export-readme-shot")
            {
                return RunExportReadmeShot(args[1]);
            }

            string location = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory).ToUpperInvariant();
            string name;
            using (var sha = SHA256.Create())
                name = @"Local\MaaAutomatesDailies-" + BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(location)));
            string marker = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, ".installed");
            FileStream installation = null;
            try
            {
                if (File.Exists(marker)) installation = File.Open(marker, FileMode.Open, FileAccess.Read, FileShare.Read);
            }
            catch (IOException ex)
            {
                int error = ex.HResult & 0xffff;
                if (error == 32 || error == 33)
                {
                    // The installer must be able to replace this executable immediately.
                    OpenWhenReady();
                }
                else
                {
                    ShowStartupDialog("无法打开程序", "无法打开程序所在目录，请稍后重试。", true);
                }
                return 0;
            }
            catch (UnauthorizedAccessException)
            {
                ShowStartupDialog("无法打开程序", "没有访问程序目录的权限，请检查后重试。", true);
                return 0;
            }

            bool first;
            using (installation)
            using (var mutex = new Mutex(true, name, out first))
            {
                if (first)
                {
                    var app = new Application();
                    Ui.InstallThinScrollBars(app);
                    app.ShutdownMode = ShutdownMode.OnMainWindowClose;
                    app.Run(new LauncherWindow(installation != null));
                }
                else if (args.Length == 1 && args[0] == "--from-notification")
                {
                    OpenWhenReady();
                }
                else
                {
                    ShowStartupDialog(ProductDisplayName, "启动器窗口已经打开了。", false);
                }
            }
            return 0;
        }

        private static void ShowStartupDialog(string title, string message, bool isAlert)
        {
            var app = new Application();
            Ui.InstallThinScrollBars(app);
            app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
            var dlg = new TacticalDialog(title, message, isAlert, "我知道了", null);
            dlg.ShowDialog();
            app.Shutdown();
        }

        private static int RunSmokeTest()
        {
            try
            {
                var app = new Application();
                Ui.InstallThinScrollBars(app);
                app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
                int code = LauncherWindow.RunOffscreenSmokeTest();
                app.Shutdown(code);
                return code;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(ex.ToString());
                return 1;
            }
        }

        private static int RunExportReadmeShot(string outputPath)
        {
            try
            {
                var app = new Application();
                Ui.InstallThinScrollBars(app);
                app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
                int code = LauncherWindow.ExportReadmeScreenshot(outputPath);
                app.Shutdown(code);
                return code;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(ex.ToString());
                return 1;
            }
        }

        private static void OpenWhenReady()
        {
            try { using (Process.Start(UpdateCommand("OpenWhenReady"))) { } }
            catch (Win32Exception launchError) { Trace.WriteLine(launchError); }
        }

        private static void ResumeNotification(string uri)
        {
            const string pattern = @"\Amaaautomatesdailies-login:resume/([0-9]{4}-[0-9]{2}-[0-9]{2})/(0|[1-9][0-9]{0,8})/([0-9a-f]{32})\z";
            Match match = Regex.Match(uri, pattern, RegexOptions.CultureInvariant);
            DateTime day;
            if (!match.Success || !DateTime.TryParseExact(match.Groups[1].Value, "yyyy-MM-dd",
                CultureInfo.InvariantCulture, DateTimeStyles.None, out day)) return;
            if (!File.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, ".installed"))) return;
            var info = UpdateCommand("ResumeLogin");
            info.Arguments += " -GameDay " + match.Groups[1].Value + " -Instance " + match.Groups[2].Value +
                " -Ticket " + match.Groups[3].Value;
            try { using (Process.Start(info)) { } }
            catch (Win32Exception ex) { Trace.WriteLine(ex.Message); }
        }

        internal static ProcessStartInfo UpdateCommand(string mode)
        {
            string script = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "app", "launcher-update.ps1");
            string ps = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            int pid;
            using (var current = Process.GetCurrentProcess()) pid = current.Id;
            return new ProcessStartInfo(ps, "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"" + script +
                "\" -Mode " + mode + " -ParentId " + pid.ToString(CultureInfo.InvariantCulture)) {
                WorkingDirectory = Environment.SystemDirectory, UseShellExecute = false, CreateNoWindow = true
            };
        }
    }

    internal sealed class Device
    {
        public int index { get; set; }
        public string name { get; set; }
        public bool running { get; set; }
        public bool? has_arknights { get; set; }
        public override string ToString() { return index + "  ·  " + name; }
    }

    internal sealed class SetupReply
    {
        public string maa_dir { get; set; }
        public string mumu_dir { get; set; }
        public Device[] instances { get; set; }
        public string installer { get; set; }
        public string error { get; set; }
        public bool ok { get; set; }
        public int width { get; set; }
        public int height { get; set; }
        public string mode { get; set; }
        public bool restarted { get; set; }
        // setup_tools.py prepare (first-run guide)
        public string maa_source { get; set; }
        public string maa_old_dir { get; set; }
        public bool mumu_installed { get; set; }
        public string apk { get; set; }
    }

    internal sealed class Configuration
    {
        public string maa_dir { get; set; }
        public string mumu_dir { get; set; }
        public int? instance { get; set; }
        public string daily_time { get; set; }
        public string schedule_mode { get; set; }
        public bool wake_to_run { get; set; }
        public bool logon_prompt_dismissed { get; set; }
        public string fight_plan { get; set; }
        public bool use_expiring_medicine { get; set; }
        public DailyOptions daily { get; set; }
        public RogueOptions rogue { get; set; }
        public ReclaimOptions reclaim { get; set; }
    }

    // The last 集成战略 / 生息演算 choices, so the home card can start the same run again.
    internal sealed class RogueOptions
    {
        public string theme { get; set; }
        public int mode { get; set; }
        public int runs { get; set; }
        public bool used { get; set; }

        public RogueOptions()
        {
            theme = "JieGarden";
            runs = 5;
        }
    }

    internal sealed class ReclaimOptions
    {
        public int mode { get; set; }
        public int minutes { get; set; }

        public ReclaimOptions() { minutes = 60; }
    }

    // The 日常 page's choices, saved as "daily" in config.local.json (read by maa_config.apply_daily_options).
    internal sealed class DailyOptions
    {
        public bool infrast { get; set; }
        public bool recruit { get; set; }
        public bool fight { get; set; }
        public bool mall { get; set; }
        public bool award { get; set; }
        public string drones { get; set; }
        public int recruit_times { get; set; }
        public bool mall_buy { get; set; }
        public bool award_mail { get; set; }
        public string fight_stage { get; set; }

        public DailyOptions()
        {
            infrast = recruit = fight = mall = award = true;
            drones = "Money";
            recruit_times = 4;
            mall_buy = true;
            fight_stage = "";
        }
    }

    internal sealed class StageMessage
    {
        public string title { get; set; }
        public string advice { get; set; }
        public string action { get; set; }
        public string notify_title { get; set; }
    }

    internal sealed class DayEntry
    {
        public string day { get; set; }
        public string status { get; set; }
        public string finished_at { get; set; }
        public string label { get; set; }
        public string warning { get; set; }
        public string failure_stage { get; set; }
        public string failure_kind { get; set; }
    }

    internal sealed class LauncherStatus
    {
        public bool running { get; set; }
        public Dictionary<string, object> active_run { get; set; }
        public bool scheduled { get; set; }
        public bool schedule_enabled { get; set; }
        public string schedule_mode { get; set; }
        public string schedule_time { get; set; }
        public string schedule_due { get; set; }
        public bool wake_to_run { get; set; }
        public string fight_plan { get; set; }
        public bool use_expiring_medicine { get; set; }
        public bool today_done { get; set; }
        public bool today_shut_down { get; set; }
        public string today_finished_at { get; set; }
        public string today_warning { get; set; }
        public bool needs_attention { get; set; }
        public string failure_stage { get; set; }
        public string failure_kind { get; set; }
        public DayEntry[] days { get; set; }
        public string summary { get; set; }
        public string report { get; set; }
    }

    internal sealed class DiagnosticsReply
    {
        public string path { get; set; }
        public string error { get; set; }
    }

    internal sealed class CommandFailed : Exception
    {
        internal readonly int ExitCode;
        internal readonly string Reason;
        internal CommandFailed(int code, string reason) : base("退出码 " + code + "。" + reason) { ExitCode = code; Reason = reason; }
    }

    // Nothing went wrong, but nothing was done either: another run is active, or the stage is closed.
    internal sealed class NotDone : Exception
    {
        internal NotDone(string message) : base(message) { }
    }

    // Each command receives its own non-inheritable job handle, held only by the GUI.
    internal sealed class CommandJob : SafeHandleZeroOrMinusOneIsInvalid
    {
        private CommandJob() : base(true) { }

        [StructLayout(LayoutKind.Sequential)]
        private struct BasicLimits
        {
            public long ProcessTime, JobTime;
            public uint Flags;
            public UIntPtr MinWorkingSet, MaxWorkingSet;
            public uint ActiveProcesses;
            public UIntPtr Affinity;
            public uint Priority, Scheduling;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ExtendedLimits
        {
            public BasicLimits Basic;
            public ulong ReadOperations, WriteOperations, OtherOperations, ReadBytes, WriteBytes, OtherBytes;
            public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
        }

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern CommandJob CreateJobObject(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(CommandJob job, int kind, ref ExtendedLimits limits, uint size);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(CommandJob job, IntPtr process);
        [DllImport("kernel32.dll")]
        private static extern bool CloseHandle(IntPtr handle);

        internal static CommandJob Create()
        {
            var job = CreateJobObject(IntPtr.Zero, null);
            if (job.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
            try { job.SetKillOnClose(true); return job; }
            catch { job.Dispose(); throw; }
        }

        internal void SetKillOnClose(bool enabled)
        {
            var limits = new ExtendedLimits();
            limits.Basic.Flags = enabled ? 0x2000u : 0u;  // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (!SetInformationJobObject(this, 9, ref limits, (uint)Marshal.SizeOf(typeof(ExtendedLimits))))
                throw new Win32Exception(Marshal.GetLastWin32Error());
        }

        internal void Assign(Process process)
        {
            if (!AssignProcessToJobObject(this, process.Handle))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "无法绑定本次操作，已取消启动。");
        }

        protected override bool ReleaseHandle() { return CloseHandle(handle); }
    }
}
