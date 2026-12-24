using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
using System.Windows.Threading;

namespace MaaAutomatesDailies
{
    internal sealed partial class LauncherWindow : Window
    {
        private static readonly string[] StepKeys = { "maa", "mumu", "game", "login", "daily" };
        private static readonly string[] StepNames = { "准备组件", "启动模拟器", "准备游戏", "登录账号", "执行日常" };

        private readonly string root = AppDomain.CurrentDomain.BaseDirectory;
        private string AppFolder { get { return System.IO.Path.Combine(root, "app"); } }
        private string Python { get { return System.IO.Path.Combine(root, "runtime", "python.exe"); } }
        private string ConfigPath { get { return System.IO.Path.Combine(AppFolder, "config.local.json"); } }

        private readonly JavaScriptSerializer json = new JavaScriptSerializer();
        private readonly Dictionary<string, StageMessage> messages;
        private readonly bool installed;

        // Main layout
        private readonly Grid mainGrid;
        private string historyReport = "";
        private bool readingHistory;

        // Settings controls (kept across page rebuilds; the instance list is data only)
        private readonly TextBox maaBox = Theme.DarkTextBox();
        private readonly TextBox mumuBox = Theme.DarkTextBox();
        private readonly ComboBox devicesBox = new ComboBox();
        private readonly TextBox outputBox = Theme.DarkTextBox(true);

        // Runtime state
        private LauncherStatus latestStatus;
        private string currentStep = "maa";
        private string currentProgressText = "正在准备组件…";
        private string currentSubReadout = "";
        private int currentProgressPercent = -1;
        private string lastErrorStage;
        private string lastErrorKind;
        private string sessionFailureStage;
        // The last line a failed command printed, shown on the failure card so an odd exit is not silent.
        private string sessionFailureDetail;
        // run_daily.py exits 75 when another run holds the lock (2 is argparse / startup errors).
        private const int AlreadyRunningExit = 75;
        private const int NotFoughtExit = 76;
        private string sessionFailureKind;
        private string failureActionMode = "retry";
        private bool waitingForLogin;
        private string loginProbeFile;
        private string scheduleMode = "logon";
        private bool wakeToRun;
        private bool logonPromptDismissed;
        private bool legacyFixedTimeConfig;
        private string fightPlan = "last";
        private bool useExpiringMedicine;

        private bool detectionStarted;
        private bool progressVisible;
        private string runTitle = "";
        private bool stopping;
        private string lastRunTitle;
        private bool lastRunSpends;  // Uses 理智药 or 源石.
        private bool failureFromLastRun;  // The failure on screen came from lastRun, not from the daily routine.
        private bool runningLastRun;
        private int configSaves;  // Counts them, to tell a status read before a save.
        private Func<Task<string>> lastRun;
        private int? chosenInstance;
        private string chosenInstall;
        private bool fillingDevices, waitingForMumu;
        private bool busy;
        private volatile bool closing;
        private CommandJob activeJob;
        private DispatcherTimer historyTimer;
        private DispatcherTimer updateTimer;
        private Process updateHelper;
        private bool updateReady;
        private DateTime lastInputUtc, nextUpdateUtc;
        private string[] savedSettings;
        private string lastResult = "";

        public LauncherWindow(bool installed)
        {
            this.installed = installed;
            messages = LoadMessages();

            Title = Program.ProductDisplayName;
            Width = 1040;
            Height = 720;
            MinWidth = 880;
            MinHeight = 600;
            ResizeMode = ResizeMode.CanResize;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;

            mainGrid = CleanChrome.BuildFrame(this, true, null, true, true);
            fightPlan = DetectDefaultFightPlan();
            BuildPersistentCards();
            BuildShell();
            mainGrid.Children.Add(shellGrid);
            mainGrid.Children.Add(setupChat);
            setupChat.Visibility = Visibility.Collapsed;

            Loaded += OnLoaded;
            Closing += OnWindowClosing;
            Closed += OnWindowClosed;
        }

        private static string NormalizeFightPlan(string plan)
        {
            if (String.IsNullOrWhiteSpace(plan)) return "last";
            string p = plan.Trim().ToLowerInvariant();
            if (p == "last" || p == "resource" || p == "1-7" || p == "stage" || p == "custom") return p;
            return "last";
        }

        private string DetectDefaultFightPlan()
        {
            try
            {
                string tasksPath = System.IO.Path.Combine(AppFolder, "daily_tasks.json");
                if (!File.Exists(tasksPath)) return "last";
                var tasks = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(tasksPath, Encoding.UTF8));
                if (tasks == null || !tasks.ContainsKey("Fight")) return "custom";
                var fight = tasks["Fight"] as Dictionary<string, object>;
                if (fight == null) return "custom";
                object stageObj, stoneObj, medObj, expObj;
                string stage = fight.TryGetValue("stage", out stageObj) ? Convert.ToString(stageObj, CultureInfo.InvariantCulture) : "";
                int stone = fight.TryGetValue("stone", out stoneObj) ? Convert.ToInt32(stoneObj, CultureInfo.InvariantCulture) : 0;
                int med = fight.TryGetValue("medicine", out medObj) ? Convert.ToInt32(medObj, CultureInfo.InvariantCulture) : 0;
                int exp = fight.TryGetValue("medicine_expire_days", out expObj) ? Convert.ToInt32(expObj, CultureInfo.InvariantCulture) : 0;
                return (stage == "1-7" && stone == 0 && med == 0 && exp == 0) ? "last" : "custom";
            }
            catch (Exception)
            {
                return "last";
            }
        }

        private void OnLoaded(object sender, RoutedEventArgs e)
        {
            ReadConfig();
            RefreshHomeView();

            historyTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(5) };
            historyTimer.Tick += async delegate { await RefreshHistory(); };
            historyTimer.Start();
            Dispatcher.BeginInvoke((Action)(async () => await RefreshHistory()));

            bool reopened = Environment.GetEnvironmentVariable("MAA_LAUNCHER_UPDATED_REOPEN") == "1";
            Environment.SetEnvironmentVariable("MAA_LAUNCHER_UPDATED_REOPEN", null);
            if (installed)
            {
                savedSettings = SettingsValues();
                lastInputUtc = DateTime.UtcNow;
                if (reopened) nextUpdateUtc = lastInputUtc.AddHours(12);
                InputManager.Current.PreProcessInput += OnPreProcessInput;
                updateTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
                updateTimer.Tick += CheckLauncherUpdate;
                updateTimer.Start();
            }
        }

        private void OnPreProcessInput(object sender, PreProcessInputEventArgs e)
        {
            if (e.StagingItem != null && e.StagingItem.Input != null)
            {
                var input = e.StagingItem.Input;
                if (input is KeyboardEventArgs || input is MouseButtonEventArgs || input is MouseWheelEventArgs)
                    lastInputUtc = DateTime.UtcNow;
            }
        }

        private Dictionary<string, StageMessage> LoadMessages()
        {
            var result = new Dictionary<string, StageMessage>(StringComparer.OrdinalIgnoreCase);
            try
            {
                string path = System.IO.Path.Combine(AppFolder, "messages.json");
                if (File.Exists(path))
                {
                    var loaded = json.Deserialize<Dictionary<string, StageMessage>>(File.ReadAllText(path, Encoding.UTF8));
                    if (loaded != null)
                        foreach (var kv in loaded) result[kv.Key] = kv.Value;
                }
            }
            catch (Exception ex) { Trace.WriteLine(ex.Message); }
            if (!result.ContainsKey("Unknown"))
            {
                result["Unknown"] = new StageMessage {
                    title = "本次运行未能完成",
                    advice = "遇到了意外问题。请先点重试；如果反复出现，请导出诊断包用于排查。",
                    action = "retry"
                };
            }
            return result;
        }

        private StageMessage MessageForStage(string stage)
        {
            StageMessage msg;
            if (!String.IsNullOrEmpty(stage) && messages.TryGetValue(stage, out msg) && msg != null)
                return msg;
            return messages["Unknown"];
        }

        private void SetProgress(string step, string label, int percent = -1, string subReadout = "")
        {
            if (Array.IndexOf(StepKeys, step) >= 0) currentStep = step;
            currentProgressText = label ?? "";
            currentProgressPercent = percent;
            currentSubReadout = subReadout ?? "";
            if (!closing) UpdateRunCard();
        }

        private void ApplyProgressDict(Dictionary<string, object> data)
        {
            if (data == null) return;
            if (HandleSetupEvent(data)) return;
            object evObj;
            if (data.TryGetValue("event", out evObj))
            {
                string ev = Convert.ToString(evObj, CultureInfo.InvariantCulture);
                if (String.Equals(ev, "error", StringComparison.OrdinalIgnoreCase))
                {
                    object stObj, kdObj;
                    if (data.TryGetValue("stage", out stObj)) lastErrorStage = Convert.ToString(stObj, CultureInfo.InvariantCulture);
                    if (data.TryGetValue("kind", out kdObj)) lastErrorKind = Convert.ToString(kdObj, CultureInfo.InvariantCulture);
                    return;
                }
                if (String.Equals(ev, "login_wait", StringComparison.OrdinalIgnoreCase))
                {
                    object phObj;
                    string phase = data.TryGetValue("phase", out phObj) ? Convert.ToString(phObj, CultureInfo.InvariantCulture) : "";
                    if (phase == "opening")
                    {
                        loginStatusText.Foreground = Ui.Ink2;
                        loginStatusText.Text = "正在打开模拟器和游戏…";
                    }
                    else if (phase == "waiting")
                    {
                        loginStatusText.Foreground = Ui.Acc;
                        loginStatusText.Text = "正在自动检测游戏首页，进入后会自动继续…";
                        loginDoneBtn.IsEnabled = true;
                    }
                    return;
                }
                if (String.Equals(ev, "login_probe", StringComparison.OrdinalIgnoreCase))
                {
                    object matchedObj, manualObj;
                    bool matched = data.TryGetValue("matched", out matchedObj) && Convert.ToBoolean(matchedObj, CultureInfo.InvariantCulture);
                    bool manual = data.TryGetValue("manual", out manualObj) && Convert.ToBoolean(manualObj, CultureInfo.InvariantCulture);
                    if (matched)
                    {
                        loginStatusText.Foreground = Ui.Acc;
                        loginStatusText.Text = "已检测到游戏首页，正在二次确认…";
                    }
                    else if (manual)
                    {
                        loginStatusText.Foreground = Ui.Err;
                        loginStatusText.Text = "还没有识别到游戏首页，请确认已关掉公告且为浅色首页主题。";
                        loginDoneBtn.IsEnabled = true;
                    }
                    return;
                }
                if (String.Equals(ev, "login_confirmed", StringComparison.OrdinalIgnoreCase))
                {
                    waitingForLogin = false;
                    SetProgress("daily", "已识别到游戏首页，正在继续执行日常…");
                    RefreshHomeView();
                    return;
                }
            }

            object stepObj, labelObj;
            string step = data.TryGetValue("step", out stepObj) ? Convert.ToString(stepObj, CultureInfo.InvariantCulture) : currentStep;
            string label = data.TryGetValue("label", out labelObj) ? Convert.ToString(labelObj, CultureInfo.InvariantCulture) : currentProgressText;
            string sub = "";
            int percent = -1;
            object doneObj, totalObj, unitObj, idxObj, cntObj;
            if (data.TryGetValue("done", out doneObj))
            {
                double done = Convert.ToDouble(doneObj, CultureInfo.InvariantCulture);
                string unit = data.TryGetValue("unit", out unitObj) ? Convert.ToString(unitObj, CultureInfo.InvariantCulture) : "MB";
                if (data.TryGetValue("total", out totalObj) && totalObj != null)
                {
                    double total = Convert.ToDouble(totalObj, CultureInfo.InvariantCulture);
                    if (total > 0)
                    {
                        sub = Math.Round(done).ToString(CultureInfo.InvariantCulture) + " / " +
                              Math.Round(total).ToString(CultureInfo.InvariantCulture) + " " + unit;
                        percent = (int)Math.Min(100, Math.Round(done * 100.0 / total));
                    }
                    else
                    {
                        sub = "已下载 " + Math.Round(done).ToString(CultureInfo.InvariantCulture) + " " + unit;
                    }
                }
                else
                {
                    sub = "已下载 " + Math.Round(done).ToString(CultureInfo.InvariantCulture) + " " + unit;
                }
            }
            else if (data.TryGetValue("index", out idxObj) && data.TryGetValue("count", out cntObj))
            {
                int idx = Convert.ToInt32(idxObj, CultureInfo.InvariantCulture);
                int cnt = Convert.ToInt32(cntObj, CultureInfo.InvariantCulture);
                if (cnt > 0)
                {
                    sub = "第 " + idx + " / " + cnt + " 项";
                    percent = (int)Math.Min(100, Math.Round(idx * 100.0 / cnt));
                }
            }
            SetProgress(step, label, percent, sub);
        }

        private void PostProgress(string jsonLine)
        {
            if (closing) return;
            try
            {
                var parsed = json.Deserialize<Dictionary<string, object>>(jsonLine);
                if (parsed == null) return;
                Dispatcher.BeginInvoke((Action)(() => ApplyProgressDict(parsed)));
            }
            catch (Exception) { }
        }

        private void TriggerLoginProbe(string command)
        {
            if (String.IsNullOrEmpty(loginProbeFile)) return;
            try
            {
                File.WriteAllText(loginProbeFile, command, new UTF8Encoding(false));
                if (command == "probe")
                {
                    loginDoneBtn.IsEnabled = false;
                    loginStatusText.Foreground = Ui.Ink2;
                    loginStatusText.Text = "正在立即检测游戏首页…";
                }
                else
                {
                    loginDoneBtn.IsEnabled = false;
                    loginCancelBtn.IsEnabled = false;
                    loginStatusText.Foreground = Ui.Ink2;
                    loginStatusText.Text = "正在取消等待…";
                }
            }
            catch (Exception ex) { Append("发送检测指令失败：" + ex.Message); }
        }

        private async Task OnFailurePrimaryClick()
        {
            ShowNotice(null, null);
            if (failureActionMode == "open_emulator")
            {
                await OpenEmulatorWindow();
                return;
            }
            if (failureActionMode == "login")
            {
                ClearFailure();
                await Execute("等你登录游戏", () => WaitForLoginAndResume(), true);
                return;
            }
            if (failureActionMode == "fix_resolution")
            {
                bool oneOff = failureFromLastRun && lastRun != null;
                if (oneOff && !ConfirmSpendAgain()) return;
                ClearFailure();
                if (oneOff) await ExecuteLastRun(() => FixResolutionAndRun(lastRun));
                else await Execute("修复模拟器分辨率", () => FixResolutionAndRun(ExecuteDailyLoop), true);
                return;
            }
            await Retry();
        }

        private void ClearFailure()
        {
            sessionFailureStage = null;
            sessionFailureKind = null;
            sessionFailureDetail = null;
            failureFromLastRun = false;
        }

        // Run what failed again: the one-off run the player started, otherwise the daily routine.
        private async Task Retry()
        {
            if (!File.Exists(ConfigPath))
            {
                RestartGuide();
                return;
            }
            if (!failureFromLastRun || lastRun == null)
            {
                ClearFailure();
                await Execute("清日常", () => RunDailyNow(), true);
                return;
            }
            if (!ConfirmSpendAgain()) return;
            ClearFailure();
            await ExecuteLastRun(lastRun);
        }

        // 理智药 and 源石 are only used after a 确定, and the failed run may have used some already.
        private bool ConfirmSpendAgain()
        {
            return !lastRunSpends || TacticalDialog.Confirm(this, "确认消耗",
                "上一次可能已经用掉了一部分理智药或源石。重试会按原来的数量重新算，用掉就退不回来。确定吗？", "确定，再刷一次", "取消");
        }

        private async Task<bool> ExecuteLastRun(Func<Task<string>> action)
        {
            runningLastRun = true;
            try { return await Execute(lastRunTitle, action, true); }
            finally { runningLastRun = false; }
        }

        // ---- Buttons on the pages (async void is fine here: Execute catches and reports failures) ----
        private async void FailurePrimaryClick() { await OnFailurePrimaryClick(); }
        private async void RetryClick() { ShowNotice(null, null); await Retry(); }
        private async void ExportClick() { await ExportDiagnostics(); }
        private async void OpenEmulatorClick() { await OpenEmulatorWindow(); }

        private void RunDailyClick()
        {
            if (!File.Exists(ConfigPath)) { RestartGuide(); return; }
            RunTask("清日常", () => RunDailyNow(), true);
        }

        private async void RunTask(string title, Func<Task<string>> action, bool daily = false, bool spends = false)
        {
            ShowNotice(null, null);
            ClearFailure();
            lastRunTitle = title;
            lastRun = daily ? null : action;
            lastRunSpends = spends;
            currentPage = "home";
            bool fromChat = chatRunPending;  // Read before the first await.
            // Runs asked for in the chat always get a run card there, even if it is collapsed meanwhile.
            var card = chatOpen || fromChat ? StartChatTask(title) : null;
            bool ok = daily ? await Execute(title, action, true) : await ExecuteLastRun(action);
            if (card != null && !closing) FinishChatTask(card, ok);
            // The assistant may be doing a request in steps: it starts the next one only after this.
            if (fromChat && !closing)
                ReportChatRun(ok ? "ok" : lastRunStopped ? "stop" : lastRunNotDone ? "skip" : "fail",
                    ok ? null : lastRunStopped || lastRunNotDone ? lastResult : "详情看首页的状态");
        }

        // Settings changes and checks: no progress card, buttons are disabled meanwhile.
        private async void RunQuiet(string title, Func<Task<string>> action)
        {
            ShowNotice(title + "…", "run");
            if (await Execute(title, action, false)) ShowNotice(lastResult, "ok");
            else if (!closing) ShowNotice(title.Replace("正在", "") + "没成功，详情看「设置 › 高级」里的运行日志。", "warn");
        }

        private void RestartGuide()
        {
            setupGuideOffered = false;
            try { File.WriteAllText(GuidePendingPath, "", new UTF8Encoding(false)); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            StartGuidedSetup();
        }

        private void RedetectClick()
        {
            RunQuiet("正在重新检测", async () => {
                string result = await Detect(true);
                if (!String.IsNullOrWhiteSpace(maaBox.Text) && !String.IsNullOrWhiteSpace(mumuBox.Text) && CurrentIndex().HasValue)
                    SaveConfig();
                return result;
            });
        }

        private void ChangeEmulatorClick()
        {
            RunQuiet("正在查找模拟器", async () => {
                await Detect(true);
                if (devicesBox.Items.Count == 0) throw new InvalidDataException("没找到模拟器。");
                if (!ChooseManagedInstance(true)) return "没有更换模拟器。";
                SaveConfig();
                await EnsureEmulatorResolution(true);
                var device = devicesBox.SelectedItem as Device;
                return "已换成「" + (device != null ? device.name : "实例 " + CurrentIndex()) + "」。";
            });
        }

        private void SaveFieldsClick()
        {
            try
            {
                SaveConfig();
                ShowNotice("已保存。", "ok");
            }
            catch (Exception ex) { ShowNotice("没保存上：" + ex.Message, "warn"); }
            Render();
        }

        private void StopRun()
        {
            if (!busy || stopping || activeJob == null) return;
            if (!TacticalDialog.Confirm(this, "停止运行", "现在停下，这一轮做到一半的事不会继续。模拟器保持打开。", "停止", "继续运行", true))
                return;
            StopRunNow();
        }

        // The chat's "停" already says what the player wants, so it skips the dialog.
        private void StopRunNow()
        {
            if (!busy || stopping || activeJob == null) return;
            stopping = true;
            UpdateRunCard();
            try { activeJob.Dispose(); }
            catch (Exception ex) { Append("停止失败：" + ex.Message); }
        }

        // One-off runs from 首页 and 刷图: a fight or collecting rewards.
        private async Task<string> RunOneOff(params string[] args)
        {
            bool needsLogin = false;
            try
            {
                await Command(Python, PythonArgs("run_daily.py", args), false);
                return "做完了。";
            }
            catch (CommandFailed ex)
            {
                if (closing || stopping) throw;
                if (ex.ExitCode == AlreadyRunningExit) throw new NotDone("已有任务正在运行，等它结束再试。");
                if (ex.ExitCode == NotFoughtExit) throw new NotDone("没有打成：这个关卡可能没开放、没解锁，或者不能代理指挥。换一关试试。");
                if (ex.ExitCode != 3) throw;
                needsLogin = true;
            }
            // C# 5: no await inside catch.
            if (needsLogin) await OpenEmulatorWindow();
            throw new NotDone("游戏要先登录：请在模拟器里登录并进到首页，再点一次。");
        }

        private async Task OpenEmulatorWindow()
        {
            try
            {
                string dir = InstalledPath(mumuBox, "MuMu", "mumu-cli.exe", "adb.exe");
                int? idx = CurrentIndex() ?? chosenInstance;
                if (!idx.HasValue)
                {
                    ShowFailureNotice("未找到已选模拟器，请先在高级设置确认。", Theme.Amber);
                    return;
                }
                string cli = System.IO.Path.Combine(dir, "mumu-cli.exe");
                string inst = idx.Value.ToString(CultureInfo.InvariantCulture);
                ShowFailureNotice("正在打开模拟器…", Ui.Ink2);
                await Task.Run(() => {
                    using (var p = Process.Start(new ProcessStartInfo(cli, "control -v " + inst + " launch") {
                        UseShellExecute = false, CreateNoWindow = true
                    })) { if (p != null) p.WaitForExit(15000); }
                    using (var p = Process.Start(new ProcessStartInfo(cli, "control -v " + inst + " show_window") {
                        UseShellExecute = false, CreateNoWindow = true
                    })) { if (p != null) p.WaitForExit(10000); }
                });
                ShowFailureNotice("已尝试打开模拟器窗口。", Ui.Acc);
            }
            catch (Exception ex)
            {
                Append("打开模拟器失败：" + ex.Message);
                ShowFailureNotice("未能自动打开模拟器，请手动启动。", Ui.Err);
            }
        }

        private async Task ExportDiagnostics()
        {
            ShowFailureNotice("正在打包诊断信息…", Ui.Ink2);
            try
            {
                string version = Assembly.GetExecutingAssembly().GetName().Version.ToString(3);
                string desktopDir = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                var info = new ProcessStartInfo(Python, "-B -X utf8 " + Quote(System.IO.Path.Combine(AppFolder, "diagnostics.py")) +
                    " --version " + Quote(version) + " --output-dir " + Quote(desktopDir)) {
                    WorkingDirectory = AppFolder,
                    UseShellExecute = false, CreateNoWindow = true,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
                };
                string stdout = await Task.Run(() => {
                    using (var p = Process.Start(info)) {
                        string res = p.StandardOutput.ReadToEnd();
                        p.WaitForExit();
                        if (p.ExitCode != 0) throw new IOException("导出诊断包失败");
                        return res;
                    }
                });
                var reply = json.Deserialize<DiagnosticsReply>(stdout);
                if (reply == null || !String.IsNullOrEmpty(reply.error) || String.IsNullOrEmpty(reply.path))
                    throw new IOException("导出诊断包失败");
                ShowFailureNotice("诊断包已保存到桌面。", Ui.Acc);
                try { Process.Start(new ProcessStartInfo("explorer.exe", "/select," + Quote(reply.path)) { UseShellExecute = true }); }
                catch (Exception) { }
            }
            catch (Exception ex)
            {
                Append("导出诊断包失败：" + ex.Message);
                ShowFailureNotice("诊断包导出失败，请稍后重试。", Ui.Err);
            }
        }

        private string ClassifyFailure(Exception ex)
        {
            if (!String.IsNullOrEmpty(lastErrorStage)) return lastErrorStage;
            string msg = ex != null ? (ex.Message ?? "") : "";
            string lower = msg.ToLowerInvariant();
            if (ex is FileNotFoundException || ex is DirectoryNotFoundException || ex is InvalidDataException ||
                msg.Contains("目录") || msg.Contains("配置") || msg.Contains("实例"))
                return "Config";
            if (lower.Contains("urlerror") || lower.Contains("httperror") || lower.Contains("timed out") ||
                lower.Contains("timeout") || lower.Contains("getaddrinfo") || lower.Contains("connection") ||
                lower.Contains("curl") || lower.Contains("ssl") || lower.Contains("rate limit") ||
                msg.Contains("网络") || msg.Contains("限流") || msg.Contains("下载不完整"))
                return "Network";
            if (waitingForMumu) return "MumuInstall";
            if (currentStep == "maa") return "Maa";
            if (currentStep == "mumu") return "Emulator";
            if (currentStep == "game") return "Game";
            if (currentStep == "login") return "Login";
            return "Unknown";
        }

        private async Task RefreshHistory()
        {
            if (closing || readingHistory) return;
            int? index = CurrentIndex() ?? chosenInstance;
            readingHistory = true;
            int saves = configSaves;
            try
            {
                string instArg = index.HasValue ? (" " + index.Value.ToString(CultureInfo.InvariantCulture)) : "";
                var info = new ProcessStartInfo(Python, "-B -X utf8 " + Quote(System.IO.Path.Combine(AppFolder, "run_history.py")) +
                    " --status" + instArg) { WorkingDirectory = AppFolder,
                    UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
                    StandardOutputEncoding = Encoding.UTF8 };
                string data = await Task.Run(() => {
                    using (var p = Process.Start(info)) {
                        string result = p.StandardOutput.ReadToEnd();
                        p.WaitForExit();
                        if (p.ExitCode != 0) throw new IOException("读取运行记录失败");
                        return result;
                    }
                });
                if (closing) return;
                var parsed = json.Deserialize<LauncherStatus>(data);
                if (parsed == null) return;
                latestStatus = parsed;
                // Settings saved while this was being read are newer than what it says.
                if (saves == configSaves && !String.IsNullOrWhiteSpace(parsed.fight_plan))
                {
                    fightPlan = NormalizeFightPlan(parsed.fight_plan);
                    useExpiringMedicine = parsed.use_expiring_medicine;
                }
                // Today's routine is done now, so its earlier failure is over. Other failures stay on screen.
                if (parsed.today_done && !failureFromLastRun &&
                    (parsed.today_shut_down || !String.Equals(sessionFailureStage, "Shutdown", StringComparison.OrdinalIgnoreCase)))
                    ClearFailure();
                if (!index.HasValue || String.IsNullOrEmpty(parsed.summary))
                {
                    historyReport = "";
                }
                else
                {
                    var matchedDev = devicesBox.Items.Cast<Device>().FirstOrDefault(d => d.index == index.Value);
                    string emuHeader = (matchedDev != null && !String.IsNullOrWhiteSpace(matchedDev.name))
                        ? matchedDev.name
                        : "当前模拟器";
                    historyReport = emuHeader + "  ·  北京时间，每日 04:00 换游戏日\r\n\r\n" +
                        (parsed.report ?? "").Replace("\n", "\r\n");
                }
                if (StatusChanged(parsed)) Render();
            }
            catch (Exception ex)
            {
                if (!closing) Append("刷新状态失败：" + ex.Message);
            }
            finally { readingHistory = false; }
        }

        private string[] SettingsValues()
        {
            int? index = CurrentIndex();
            return new[] {
                maaBox.Text, mumuBox.Text,
                index.HasValue ? index.Value.ToString(CultureInfo.InvariantCulture) : devicesBox.Text,
                SelectedDailyTime(),
                scheduleMode ?? "daily",
                wakeToRun ? "1" : "0",
                NormalizeFightPlan(fightPlan),
                useExpiringMedicine ? "1" : "0",
                json.Serialize(daily)
            };
        }

        private void CheckLauncherUpdate(object sender, EventArgs e)
        {
            if (closing) return;
            try
            {
                if (updateHelper != null && updateHelper.HasExited)
                {
                    updateHelper.Dispose();
                    updateHelper = null;
                    updateReady = false;
                }
                if (updateHelper == null)
                {
                    if (DateTime.UtcNow < nextUpdateUtc) return;
                    nextUpdateUtc = DateTime.UtcNow.AddHours(12);
                    StartUpdateCheck();
                    return;
                }
                if (!updateReady || busy || BackgroundRunning || waitingForMumu || waitingForLogin || setupChatActive || !IsEnabled ||
                    (currentPage == "advanced" && IsKeyboardFocusWithin) ||
                    (DateTime.UtcNow - lastInputUtc).TotalSeconds < 60 || !SettingsValues().SequenceEqual(savedSettings)) return;

                updateReady = false;
                byte[] reopen = Encoding.ASCII.GetBytes("REOPEN\n");
                var pipe = updateHelper.StandardInput.BaseStream;
                pipe.Write(reopen, 0, reopen.Length);
                pipe.Flush();
                Close();
            }
            catch (Exception ex) { Append("启动器更新检查暂未完成：" + ex.Message); }
        }

        private void StartUpdateCheck()
        {
            string script = System.IO.Path.Combine(AppFolder, "launcher-update.ps1");
            if (!File.Exists(script)) return;
            var info = Program.UpdateCommand("Gui");
            info.RedirectStandardInput = true;
            info.RedirectStandardOutput = true;
            var helper = new Process { StartInfo = info };
            helper.OutputDataReceived += delegate(object s, DataReceivedEventArgs args) {
                if (args.Data != "MAA_UPDATE_READY" || closing) return;
                try { Dispatcher.BeginInvoke((Action)delegate { if (updateHelper == helper) updateReady = true; }); }
                catch (InvalidOperationException) { }
            };
            try
            {
                helper.Start();
                helper.BeginOutputReadLine();
                updateHelper = helper;
            }
            catch (Win32Exception ex)
            {
                helper.Dispose();
                Append("启动器更新检查未能启动：" + ex.Message);
            }
        }

        private int? CurrentIndex()
        {
            var device = devicesBox.SelectedItem as Device;
            if (device != null && devicesBox.Text == device.ToString()) return device.index;
            int value;
            return int.TryParse((devicesBox.Text ?? "").Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out value) && value >= 0
                ? (int?)value : null;
        }

        private void RememberInstance(int? index)
        {
            chosenInstance = index;
            chosenInstall = mumuBox.Text;
        }

        private static string InstallIdentity(string path)
        {
            if (String.IsNullOrWhiteSpace(path)) return "";
            string dir = System.IO.Path.GetFullPath(Environment.ExpandEnvironmentVariables(path.Trim().Trim('"')));
            if (File.Exists(dir)) dir = System.IO.Path.GetDirectoryName(dir);
            if (Directory.Exists(System.IO.Path.Combine(dir, "nx_main"))) dir = System.IO.Path.Combine(dir, "nx_main");
            return dir.TrimEnd(System.IO.Path.DirectorySeparatorChar, System.IO.Path.AltDirectorySeparatorChar);
        }

        private void FillInstances(Device[] found)
        {
            fillingDevices = true;
            try
            {
                devicesBox.Items.Clear();
                devicesBox.Text = "";
                foreach (var d in found) devicesBox.Items.Add(d);
                if (chosenInstance.HasValue)
                {
                    var match = found.FirstOrDefault(d => d.index == chosenInstance);
                    if (match != null && String.Equals(InstallIdentity(chosenInstall), InstallIdentity(mumuBox.Text), StringComparison.OrdinalIgnoreCase))
                        devicesBox.SelectedItem = match;
                    else
                        devicesBox.Text = chosenInstance.Value.ToString(CultureInfo.InvariantCulture);
                }
                else if (found.Length == 1)
                {
                    devicesBox.SelectedIndex = 0;
                }
            }
            finally { fillingDevices = false; }
        }

        private bool ChooseManagedInstance(bool alwaysAsk = false)
        {
            var all = devicesBox.Items.Cast<Device>().ToArray();
            var withGame = all.Where(d => d.has_arknights == true).ToArray();
            if (withGame.Length == 1 && !alwaysAsk)
            {
                devicesBox.SelectedItem = withGame[0];
                RememberInstance(withGame[0].index);
                return true;
            }

            var dlg = new EmulatorPickerDialog(this, all, chosenInstance.HasValue, async delegate(Device target) {
                string dir = InstalledPath(mumuBox, "MuMu", "mumu-cli.exe", "adb.exe");
                string cli = System.IO.Path.Combine(dir, "mumu-cli.exe");
                string inst = target.index.ToString(CultureInfo.InvariantCulture);
                await Task.Run(() => {
                    using (var p = Process.Start(new ProcessStartInfo(cli, "control -v " + inst + " launch") {
                        UseShellExecute = false, CreateNoWindow = true
                    })) { if (p != null) p.WaitForExit(15000); }
                    using (var p = Process.Start(new ProcessStartInfo(cli, "control -v " + inst + " show_window") {
                        UseShellExecute = false, CreateNoWindow = true
                    })) { if (p != null) p.WaitForExit(10000); }
                    Thread.Sleep(2000);
                });
                var refreshed = await Setup("detect", "--mumu", dir);
                if (refreshed != null && refreshed.instances != null && refreshed.instances.Length > 0)
                {
                    FillInstances(refreshed.instances);
                    return refreshed.instances;
                }
                return null;
            });

            if (dlg.ShowDialog() != true || dlg.SelectedDevice == null) return false;
            var match = devicesBox.Items.Cast<Device>().FirstOrDefault(d => d.index == dlg.SelectedDevice.index);
            if (match != null) devicesBox.SelectedItem = match;
            else devicesBox.Text = dlg.SelectedDevice.index.ToString(CultureInfo.InvariantCulture);
            RememberInstance(dlg.SelectedDevice.index);
            return true;
        }

        private void ReadConfig()
        {
            if (!File.Exists(ConfigPath)) return;
            try
            {
                var cfg = json.Deserialize<Configuration>(File.ReadAllText(ConfigPath, Encoding.UTF8));
                if (cfg == null) throw new InvalidDataException("空配置");
                maaBox.Text = cfg.maa_dir ?? "";
                mumuBox.Text = cfg.mumu_dir ?? "";
                if (cfg.instance.HasValue) devicesBox.Text = cfg.instance.Value.ToString(CultureInfo.InvariantCulture);
                RememberInstance(cfg.instance);
                if (!String.IsNullOrWhiteSpace(cfg.daily_time))
                    dailyTimePicker.TimeString = cfg.daily_time;
                if (String.IsNullOrWhiteSpace(cfg.schedule_mode))
                {
                    scheduleMode = "daily";
                    legacyFixedTimeConfig = !cfg.logon_prompt_dismissed;
                }
                else
                {
                    scheduleMode = String.Equals(cfg.schedule_mode.Trim(), "logon", StringComparison.OrdinalIgnoreCase) ? "logon" : "daily";
                    legacyFixedTimeConfig = false;
                }
                wakeToRun = cfg.wake_to_run;
                logonPromptDismissed = cfg.logon_prompt_dismissed;
                fightPlan = String.IsNullOrWhiteSpace(cfg.fight_plan) ? DetectDefaultFightPlan() : NormalizeFightPlan(cfg.fight_plan);
                useExpiringMedicine = cfg.use_expiring_medicine;
                daily = cfg.daily ?? new DailyOptions();
                rogue = cfg.rogue ?? new RogueOptions();
                reclaim = cfg.reclaim ?? new ReclaimOptions();
            }
            catch (Exception ex) { Append("本机配置读取失败：" + ex.Message); }
        }

        private string InstalledPath(TextBox input, string label, params string[] files)
        {
            string value = Environment.ExpandEnvironmentVariables((input.Text ?? "").Trim().Trim('"'));
            if (!System.IO.Path.IsPathRooted(value) || !Directory.Exists(value))
                throw new InvalidDataException("请选择已安装的 " + label + " 目录。");
            string dir = System.IO.Path.GetFullPath(value);
            if (label == "MuMu" && !File.Exists(System.IO.Path.Combine(dir, "mumu-cli.exe")) &&
                Directory.Exists(System.IO.Path.Combine(dir, "nx_main")))
                dir = System.IO.Path.Combine(dir, "nx_main");
            foreach (string file in files)
                if (!File.Exists(System.IO.Path.Combine(dir, file))) throw new FileNotFoundException(label + " 目录中缺少 " + file + "。");
            input.Text = dir;
            return dir;
        }

        private void SaveConfig()
        {
            var cfg = new Configuration {
                maa_dir = InstalledPath(maaBox, "MAA", "MAA.exe", "MaaCore.dll"),
                mumu_dir = InstalledPath(mumuBox, "MuMu", "mumu-cli.exe", "adb.exe"),
                instance = CurrentIndex(),
                daily_time = SelectedDailyTime(),
                schedule_mode = scheduleMode,
                wake_to_run = (scheduleMode == "daily" && wakeToRun),
                logon_prompt_dismissed = logonPromptDismissed,
                fight_plan = NormalizeFightPlan(fightPlan),
                use_expiring_medicine = useExpiringMedicine,
                daily = daily,
                rogue = rogue,
                reclaim = reclaim
            };
            if (!cfg.instance.HasValue) throw new InvalidDataException("请选择模拟器。");
            string temp = System.IO.Path.Combine(AppFolder, ".config-" + Guid.NewGuid().ToString("N") + ".tmp");
            try
            {
                File.WriteAllText(temp, json.Serialize(cfg) + Environment.NewLine, new UTF8Encoding(false));
                if (File.Exists(ConfigPath)) File.Replace(temp, ConfigPath, null);
                else File.Move(temp, ConfigPath);
                RememberInstance(cfg.instance);
                if (updateTimer != null) savedSettings = SettingsValues();
                configSaves++;
            }
            finally { if (File.Exists(temp)) File.Delete(temp); }
        }

        private async Task<string> Detect(bool useFields)
        {
            detectionStarted = true;
            var args = new List<string> { "detect" };
            if (useFields && !String.IsNullOrWhiteSpace(maaBox.Text)) args.AddRange(new[] { "--maa", maaBox.Text.Trim() });
            if (useFields && !String.IsNullOrWhiteSpace(mumuBox.Text)) args.AddRange(new[] { "--mumu", mumuBox.Text.Trim() });
            var reply = await Setup(args.ToArray());
            if (closing) throw new OperationCanceledException();
            maaBox.Text = reply.maa_dir ?? "";
            mumuBox.Text = reply.mumu_dir ?? "";
            Device[] found = reply.instances ?? new Device[0];
            FillInstances(found);
            if (String.IsNullOrWhiteSpace(maaBox.Text) || String.IsNullOrWhiteSpace(mumuBox.Text))
                return "检测完成，部分组件尚未安装。";
            return found.Length == 0 ? "未查到模拟器。" : "检测到 " + found.Length + " 个模拟器。";
        }

        private void Step(string stepKey, string text)
        {
            if (closing) throw new OperationCanceledException();
            SetProgress(stepKey, text);
            Append(text);
        }

        private async Task EnsureEmulatorResolution(bool promptUser)
        {
            string dir = InstalledPath(mumuBox, "MuMu", "mumu-cli.exe", "adb.exe");
            int? idx = CurrentIndex() ?? chosenInstance;
            if (!idx.HasValue) return;
            string inst = idx.Value.ToString(CultureInfo.InvariantCulture);
            Step("mumu", "正在检查模拟器分辨率…");
            var check = await Setup("check-resolution", "--mumu", dir, "--instance", inst);
            if (closing) throw new OperationCanceledException();
            if (check.ok) return;
            if (promptUser)
            {
                bool ok = TacticalDialog.Confirm(this, "调整模拟器分辨率",
                    "需要把这个模拟器的分辨率改成 1920×1080 才能识别游戏画面。模拟器开着的话会重启一次，不影响游戏数据。要现在帮你改吗？",
                    "现在修改", "暂不修改");
                if (!ok)
                {
                    lastErrorStage = "Resolution";
                    lastErrorKind = "failure";
                    throw new InvalidOperationException("未修改模拟器分辨率，无法识别游戏画面。");
                }
            }
            Step("mumu", "正在将模拟器分辨率调整为 1920×1080…");
            var fixedRes = await Setup("fix-resolution", "--mumu", dir, "--instance", inst);
            if (closing) throw new OperationCanceledException();
            if (!fixedRes.ok)
            {
                lastErrorStage = "Resolution";
                lastErrorKind = "failure";
                throw new InvalidOperationException("未能将模拟器分辨率修改为 1920×1080。");
            }
        }

        // Fixes the resolution, then goes on with what it had stopped.
        private async Task<string> FixResolutionAndRun(Func<Task<string>> then)
        {
            await EnsureEmulatorResolution(false);
            SaveConfig();
            return await then();
        }

        private async Task<string> RunDailyNow()
        {
            SaveConfig();
            await EnsureEmulatorResolution(true);
            return await ExecuteDailyLoop();
        }

        private async Task<string> WaitForLoginAndResume()
        {
            SaveConfig();
            waitingForLogin = true;
            loginProbeFile = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "mad-login-" + Guid.NewGuid().ToString("N") + ".sig");
            loginStatusText.Foreground = Ui.Ink2;
            loginStatusText.Text = "正在打开模拟器和游戏…";
            loginDoneBtn.IsEnabled = false;
            loginCancelBtn.IsEnabled = true;
            currentPage = "home";
            RefreshHomeView();
            try
            {
                await Command(Python, PythonArgs("run_daily.py", "--wait-login", "--probe-file", loginProbeFile), false);
                sessionFailureStage = null;
                sessionFailureKind = null;
                return "今天的日常已完成。";
            }
            catch (CommandFailed ex)
            {
                if (closing) throw;
                if (ex.ExitCode == AlreadyRunningExit) throw new NotDone("已有任务正在运行，等它结束再试。");
                if (ex.ExitCode == 3)
                {
                    lastErrorStage = "Login";
                    lastErrorKind = "login";
                }
                throw;
            }
            finally
            {
                waitingForLogin = false;
                string tmp = loginProbeFile;
                loginProbeFile = null;
                if (!String.IsNullOrEmpty(tmp))
                {
                    try { if (File.Exists(tmp)) File.Delete(tmp); }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            }
        }

        private async Task<string> ExecuteDailyLoop()
        {
            Step("maa", "正在检查 MAA 更新…");
            bool needsLogin = false;
            try
            {
                await DailyCommand(false);
                sessionFailureStage = null;
                sessionFailureKind = null;
                return "今天的日常已完成。";
            }
            catch (CommandFailed ex)
            {
                if (closing) throw;
                if (ex.ExitCode == AlreadyRunningExit) throw new NotDone("已有任务正在运行，等它结束再试。");
                if (ex.ExitCode == 3) needsLogin = true;
                else throw;
            }
            if (needsLogin) return await WaitForLoginAndResume();
            return "今天的日常已完成。";
        }

        private async Task<string> RunDaily(bool check)
        {
            SaveConfig();
            if (!check) return await ExecuteDailyLoop();
            await DailyCommand(true);
            return "配置与版本检查已完成。";
        }

        private Task<string> DailyCommand(bool check)
        {
            return Command(Python, PythonArgs("run_daily.py", check ? new[] { "--check" } : new string[0]), false);
        }

        private string SelectedDailyTime()
        {
            return dailyTimePicker.TimeString;
        }

        private async Task<string> Schedule()
        {
            SaveConfig();
            string time = SelectedDailyTime();
            string modeArg = String.Equals(scheduleMode, "logon", StringComparison.OrdinalIgnoreCase) ? "Logon" : "Daily";
            bool wakeArg = (modeArg == "Daily" && wakeToRun);
            string ps = System.IO.Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            const string command = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $ErrorActionPreference='Stop'; " +
                "$wake = ($env:MAA_LAUNCHER_WAKE_TO_RUN -eq '1'); " +
                "& (Join-Path (Get-Location) 'register-task.ps1') -PythonPath $env:MAA_LAUNCHER_PYTHON -DailyTime $env:MAA_LAUNCHER_DAILY_TIME -ScheduleMode $env:MAA_LAUNCHER_SCHEDULE_MODE -WakeToRun:$wake";
            await Command(ps, new[] { "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-EncodedCommand", Convert.ToBase64String(Encoding.Unicode.GetBytes(command)) }, false, time, modeArg, wakeArg);
            return modeArg == "Logon"
                ? "定时任务已设为开机后自动运行（每日 12:30 兜底）。"
                : "定时任务已设为每日 " + time + (wakeArg ? "（允许睡眠唤醒）。" : "。");
        }

        private async Task<string> Unschedule()
        {
            string ps = System.IO.Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            const string command = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $ErrorActionPreference='Stop'; " +
                "& (Join-Path (Get-Location) 'register-task.ps1') -UnregisterThisInstallation";
            await Command(ps, new[] { "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-EncodedCommand", Convert.ToBase64String(Encoding.Unicode.GetBytes(command)) }, false);
            return "已关闭自动运行，只在你点“立即清日常”时运行。";
        }

        private string[] PythonArgs(string module, params string[] args)
        {
            return new[] { "-B", "-u", "-X", "utf8", System.IO.Path.Combine(AppFolder, module) }.Concat(args).ToArray();
        }

        private async Task<SetupReply> Setup(params string[] args)
        {
            string last = await Command(Python, PythonArgs("setup_tools.py", args), true);
            var reply = json.Deserialize<SetupReply>(last);
            if (reply == null) throw new InvalidDataException("安装工具没有返回结果。");
            if (!String.IsNullOrEmpty(reply.error)) throw new InvalidDataException(reply.error);
            return reply;
        }

        private static string Quote(string arg)
        {
            var escaped = new StringBuilder("\"");
            int slashes = 0;
            foreach (char c in arg)
            {
                if (c == '\\') { slashes++; continue; }
                if (c == '"') escaped.Append('\\', 2 * slashes + 1);
                else escaped.Append('\\', slashes);
                escaped.Append(c);
                slashes = 0;
            }
            return escaped.Append('\\', 2 * slashes).Append('"').ToString();
        }

        private async Task<string> Command(string exe, string[] args, bool jsonResult, string scheduleTime = null, string schedMode = null, bool wake = false)
        {
            if (closing) throw new OperationCanceledException();
            using (var job = CommandJob.Create())
            {
                activeJob = job;
                bool exited = false;
                try
                {
                    string result = await Task.Run(() => RunCommand(exe, args, jsonResult, job, () => exited = true, scheduleTime, schedMode, wake));
                    // A stopped process tree can still end with exit code 0.
                    if (closing || stopping) throw new OperationCanceledException();
                    return result;
                }
                finally
                {
                    activeJob = null;
                    if (!closing && exited && !job.IsClosed) job.SetKillOnClose(false);
                }
            }
        }

        private string RunCommand(string exe, string[] args, bool jsonResult, CommandJob job, Action onExit, string scheduleTime, string schedMode, bool wake)
        {
            if (!File.Exists(exe)) throw new FileNotFoundException("运行文件缺失，请完整解压程序包：" + exe);
            const string gate = "import subprocess,sys\nsys.exit(subprocess.call(sys.argv[1:],stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW) " +
                "if sys.stdin.buffer.read(1)==bytes([1]) else 125)";
            var gatedArgs = new[] { "-I", "-S", "-B", "-c", gate, exe }.Concat(args);
            var info = new ProcessStartInfo(Python, String.Join(" ", gatedArgs.Select(Quote))) {
                WorkingDirectory = AppFolder, UseShellExecute = false, CreateNoWindow = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
            };
            info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            info.EnvironmentVariables["MAA_LAUNCHER_PYTHON"] = Python;
            info.EnvironmentVariables["MAA_LAUNCHER_GUI"] = "1";
            if (scheduleTime != null) info.EnvironmentVariables["MAA_LAUNCHER_DAILY_TIME"] = scheduleTime;
            if (schedMode != null) info.EnvironmentVariables["MAA_LAUNCHER_SCHEDULE_MODE"] = schedMode;
            info.EnvironmentVariables["MAA_LAUNCHER_WAKE_TO_RUN"] = wake ? "1" : "0";
            using (var process = new Process { StartInfo = info })
            {
                string last = "", error = "";
                var outputEnded = new TaskCompletionSource<bool>();
                var errorEnded = new TaskCompletionSource<bool>();
                process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) {
                    if (e.Data == null) outputEnded.TrySetResult(true);
                    else if (e.Data.Length != 0)
                    {
                        if (e.Data.StartsWith("@@MAD ", StringComparison.Ordinal))
                        {
                            PostProgress(e.Data.Substring(6));
                            return;
                        }
                        last = e.Data;
                        if (!jsonResult) PostLine(last);
                    }
                };
                process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) {
                    if (e.Data == null) errorEnded.TrySetResult(true);
                    else if (e.Data.Length != 0)
                    {
                        if (e.Data.StartsWith("@@MAD ", StringComparison.Ordinal))
                        {
                            PostProgress(e.Data.Substring(6));
                            return;
                        }
                        error = e.Data;
                        PostLine(error);
                    }
                };
                process.Start();
                using (var input = process.StandardInput)
                {
                    job.Assign(process);
                    input.BaseStream.WriteByte(1);
                    input.BaseStream.Flush();
                }
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                while (!process.WaitForExit(60000)) { }
                onExit();
                if (!Task.WaitAll(new Task[] { outputEnded.Task, errorEnded.Task }, 1000))
                {
                    process.CancelOutputRead();
                    process.CancelErrorRead();
                }
                if (process.ExitCode != 0)
                {
                    string reason = String.IsNullOrWhiteSpace(error) ? last : error;
                    if (jsonResult && last.StartsWith("{"))
                    {
                        var result = json.Deserialize<SetupReply>(last);
                        if (result != null && !String.IsNullOrEmpty(result.error)) reason = result.error;
                    }
                    if (args.Contains(System.IO.Path.Combine(AppFolder, "run_daily.py")) && process.ExitCode == AlreadyRunningExit)
                        reason = "另一项日常任务正在运行。";
                    throw new CommandFailed(process.ExitCode, reason);
                }
                return last;
            }
        }

        private async Task<bool> Execute(string active, Func<Task<string>> action, bool showProgressView)
        {
            if (busy || closing) return false;
            busy = true;
            stopping = false;
            progressVisible = showProgressView;
            runTitle = active;
            lastErrorStage = null;
            lastErrorKind = null;
            lastRunStopped = false;
            lastRunNotDone = false;
            if (showProgressView) SetProgress("maa", "正在准备…");
            RefreshHomeView();
            Append(active);
            bool ok = false;
            try
            {
                string result = await action();
                if (closing) return false;
                ClearFailure();
                Append(result);
                lastResult = result;
                ok = true;
            }
            catch (Exception ex)
            {
                if (closing) return false;
                Append(ex.Message);
                if (stopping)
                {
                    lastRunStopped = true;
                    lastResult = "已停止。";
                    ShowNotice("已停止。模拟器还开着，需要的话可以手动关掉。", "ok");
                }
                else if (ex is NotDone)
                {
                    lastRunNotDone = true;
                    lastResult = ex.Message;
                    ShowNotice(ex.Message, "warn");
                }
                else if (showProgressView || setupChatActive)
                {
                    sessionFailureStage = ClassifyFailure(ex);
                    sessionFailureDetail = FailureDetail(ex);
                    failureFromLastRun = runningLastRun;
                    sessionFailureKind = String.IsNullOrEmpty(lastErrorKind) ? "failure" : lastErrorKind;
                }
            }
            finally
            {
                busy = false;
                stopping = false;
                // Ours has ended; until the next status check nothing says that another one is active.
                if (progressVisible && latestStatus != null)
                {
                    latestStatus.running = false;
                    statusSignature = null;
                }
                progressVisible = false;
                lastInputUtc = DateTime.UtcNow;
                if (!closing) RefreshHomeView();
            }
            if (!closing) await RefreshHistory();
            return ok;
        }

        private void PostLine(string value)
        {
            if (closing) return;
            try { Dispatcher.BeginInvoke((Action)(() => Append(value))); }
            catch (InvalidOperationException) { }
        }

        private void Append(string value)
        {
            if (closing) return;
            if (outputBox.Text.Length > 90000) outputBox.Text = outputBox.Text.Substring(30000);
            outputBox.AppendText(value + Environment.NewLine);
            outputBox.ScrollToEnd();
            WriteLauncherLog(value);
        }

        private static string FailureDetail(Exception ex)
        {
            var failed = ex as CommandFailed;
            if (failed == null || String.IsNullOrWhiteSpace(failed.Reason)) return null;
            string[] lines = failed.Reason.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            string line = lines.Length == 0 ? "" : lines[lines.Length - 1].Trim();
            if (line.Length > 160) line = line.Substring(0, 160) + "…";
            return "退出码 " + failed.ExitCode + (line.Length == 0 ? "" : "：" + line);
        }

        // The run log also goes to logs\launcher.log so a diagnostics package carries it.
        // Over 1 MB the older half is dropped. Logging must never break the launcher.
        private static readonly string LauncherLogPath = System.IO.Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"MAA-Daily\logs\launcher.log");

        private static void WriteLauncherLog(string value)
        {
            try
            {
                Directory.CreateDirectory(System.IO.Path.GetDirectoryName(LauncherLogPath));
                var info = new FileInfo(LauncherLogPath);
                if (info.Exists && info.Length > 1024 * 1024)
                {
                    string text = File.ReadAllText(LauncherLogPath, Encoding.UTF8);
                    int cut = text.IndexOf('\n', text.Length / 2);
                    File.WriteAllText(LauncherLogPath, cut < 0 ? "" : text.Substring(cut + 1), new UTF8Encoding(false));
                }
                File.AppendAllText(LauncherLogPath, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " + value + Environment.NewLine, new UTF8Encoding(false));
            }
            catch (Exception) { }
        }

        private void OpenLogDirectory()
        {
            try
            {
                string logs = System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"MAA-Daily\logs");
                Directory.CreateDirectory(logs);
                Process.Start(new ProcessStartInfo(logs) { UseShellExecute = true });
            }
            catch (Exception ex) { Append(ex.Message); }
        }

        private void OpenFeedbackPage()
        {
            try
            {
                Process.Start(new ProcessStartInfo("https://mad.kalts.it/#feedback") { UseShellExecute = true });
            }
            catch (Exception ex) { Append("打开反馈页面失败：" + ex.Message); }
        }

        private void OnWindowClosing(object sender, CancelEventArgs e)
        {
            if (busy && !closing)
            {
                bool abort = TacticalDialog.Confirm(this, "确认关闭",
                    setupChatActive ? "首次设置还没做完，关闭会中断它，下次打开时接着做。" : "「" + RunTitle() + "」还没结束，关闭会中断它。", "中断并关闭", "继续运行", true);
                if (!abort)
                {
                    e.Cancel = true;
                    return;
                }
            }
            closing = true;
        }

        private void OnWindowClosed(object sender, EventArgs e)
        {
            closing = true;
            StopChat();
            if (historyTimer != null) historyTimer.Stop();
            if (activeJob != null) activeJob.Dispose();
            if (updateTimer != null)
            {
                updateTimer.Stop();
                InputManager.Current.PreProcessInput -= OnPreProcessInput;
            }
            if (updateHelper != null)
            {
                try { updateHelper.StandardInput.BaseStream.Close(); }
                catch (IOException) { }
                finally { updateHelper.Dispose(); }
            }
        }

        // Off-screen render of every page and home state (CI runs this on Windows via --smoke-test).
        private static DayEntry[] SampleDays()
        {
            return new[] {
                new DayEntry { day = "2026-12-01", status = "done", finished_at = "12:35", label = "已完成" },
                new DayEntry { day = "2026-12-02", status = "done", finished_at = "12:38", label = "已完成" },
                new DayEntry { day = "2026-12-03", status = "done_partial", finished_at = "12:40", warning = "活动关已关闭，改刷了 1-7", label = "跳过作战" },
                new DayEntry { day = "2026-12-04", status = "failed", label = "未完成" },
                new DayEntry { day = "2026-12-05", status = "done", finished_at = "12:41", label = "已完成" },
                new DayEntry { day = "2026-12-06", status = "done", finished_at = "12:42", label = "已完成" },
                new DayEntry { day = "2026-12-07", status = "empty", label = "未运行" }
            };
        }

        private static LauncherWindow SampleWindow()
        {
            var win = new LauncherWindow(false);
            win.setupGuideOffered = true;  // No config on the build machine: show the pages, not the guide.
            win.latestStatus = new LauncherStatus {
                schedule_enabled = true, schedule_mode = "logon", schedule_time = "12:30", fight_plan = "last",
                days = SampleDays(), summary = "x", report = "12/06 已完成（12:42）"
            };
            win.historyReport = "MuMu 12  ·  北京时间，每日 04:00 换游戏日\r\n\r\n12/06 已完成（12:42）";
            return win;
        }

        private static void RenderOffscreen(LauncherWindow win, string tag, double width, double height, string png = null)
        {
            win.Render();
            var rootEl = (FrameworkElement)win.Content;
            rootEl.Measure(new Size(width, height));
            rootEl.Arrange(new Rect(0, 0, width, height));
            rootEl.UpdateLayout();
            double dpi = png == null ? 96.0 : 144.0;
            var bmp = new RenderTargetBitmap((int)Math.Ceiling(width * dpi / 96.0), (int)Math.Ceiling(height * dpi / 96.0), dpi, dpi, PixelFormats.Pbgra32);
            bmp.Render(rootEl);
            if (bmp.PixelWidth <= 0 || bmp.PixelHeight <= 0)
                throw new InvalidOperationException("Zero bitmap for " + tag);
            if (png == null) return;
            string fullOut = System.IO.Path.GetFullPath(png);
            string dir = System.IO.Path.GetDirectoryName(fullOut);
            if (!String.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            var encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(bmp));
            using (var stream = File.Create(fullOut)) encoder.Save(stream);
        }

        // Every vertical scrollbar on screen must be the thin one (Ui.InstallThinScrollBars), and the
        // long chat must actually overflow so its bar is drawn.
        private static UiButton FindButton(DependencyObject root, string prefix)
        {
            var b = root as UiButton;
            if (b != null && b.Text != null && b.Text.StartsWith(prefix, StringComparison.Ordinal)) return b;
            int n = VisualTreeHelper.GetChildrenCount(root);
            for (int i = 0; i < n; i++)
            {
                var found = FindButton(VisualTreeHelper.GetChild(root, i), prefix);
                if (found != null) return found;
            }
            return null;
        }

        private static void CheckThinScrollBars(DependencyObject root)
        {
            int vertical = 0, scrolling = 0;
            var pending = new Stack<DependencyObject>();
            pending.Push(root);
            while (pending.Count > 0)
            {
                var node = pending.Pop();
                var bar = node as System.Windows.Controls.Primitives.ScrollBar;
                if (bar != null && bar.Orientation == Orientation.Vertical && bar.Visibility == Visibility.Visible)
                {
                    vertical++;
                    if (bar.ActualWidth > 10.5)
                        throw new InvalidOperationException("A vertical scrollbar is " + bar.ActualWidth + " wide; the thin style did not apply.");
                    if (bar.Maximum > 0) scrolling++;
                }
                for (int i = 0; i < VisualTreeHelper.GetChildrenCount(node); i++) pending.Push(VisualTreeHelper.GetChild(node, i));
            }
            if (vertical < 2 || scrolling < 1)
                throw new InvalidOperationException("Expected the page and chat scrollbars; found " + vertical + ", " + scrolling + " scrolling.");
        }

        private static bool HasText(DependencyObject node, string text)
        {
            var block = node as TextBlock;
            if (block != null && block.Text == text) return true;
            int count = VisualTreeHelper.GetChildrenCount(node);
            for (int i = 0; i < count; i++)
                if (HasText(VisualTreeHelper.GetChild(node, i), text)) return true;
            return false;
        }

        internal static int RunOffscreenSmokeTest()
        {
            smokeTest = true;
            var win = SampleWindow();
            foreach (string page in new[] { "home", "daily", "fight", "rogue", "reclaim", "history", "prefs", "advanced" })
            {
                win.currentPage = page;
                RenderOffscreen(win, page, 1040, 720);
            }
            win.currentPage = "daily";
            RenderOffscreen(win, "daily-run", 1040, 720);
            if (!HasText((DependencyObject)win.Content, "立即清日常"))
                throw new InvalidOperationException("The 日常 page has no 立即清日常 button.");
            foreach (string task in new[] { "infrast", "recruit", "fight", "mall", "award" })
            {
                win.openTask = task;
                RenderOffscreen(win, "daily-" + task, 1040, 720);
            }
            win.latestStatus.schedule_mode = "daily";
            RenderOffscreen(win, "daily-time", 1040, 720);
            win.currentPage = "fight";
            win.fightByTimes = true;
            win.fightMedicine = 1;
            RenderOffscreen(win, "fight-times", 1040, 720);
            win.rogue = new RogueOptions { theme = "Sami", mode = 1, runs = 20, used = true };
            win.reclaim = new ReclaimOptions { mode = 1, minutes = 240 };
            win.currentPage = "rogue";
            RenderOffscreen(win, "rogue-ingots", 1040, 720);
            win.currentPage = "reclaim";
            RenderOffscreen(win, "reclaim-craft", 1040, 720);

            // Home states
            win.currentPage = "home";
            win.latestStatus.today_done = true;
            win.latestStatus.today_shut_down = true;
            win.latestStatus.today_finished_at = "12:42";
            RenderOffscreen(win, "home-done", 1040, 720);
            win.latestStatus.today_done = false;
            win.sessionFailureStage = "Emulator";
            win.logOpen = true;
            RenderOffscreen(win, "home-failed", 1040, 720);
            win.sessionFailureStage = null;
            win.waitingForLogin = true;
            RenderOffscreen(win, "home-login", 1040, 720);
            win.waitingForLogin = false;
            win.busy = true;
            win.progressVisible = true;
            win.runTitle = "清日常";
            win.SetProgress("game", "正在下载游戏客户端", 63, "1134 / 1800 MB");
            RenderOffscreen(win, "home-running", 1040, 720);
            win.currentPage = "fight";
            RenderOffscreen(win, "fight-banner", 1040, 720);
            win.busy = false;
            win.progressVisible = false;
            win.daily = new DailyOptions { infrast = false, recruit = false, fight = false, mall = false, award = false };
            win.currentPage = "home";
            RenderOffscreen(win, "home-empty", 1040, 720);
            win.chatOpen = true;
            win.chatMessages.Add(new ChatMessage { Me = true, Text = "吃2瓶药刷1-7" });
            win.chatMessages.Add(new ChatMessage { Kind = "ask", Text = "刷 1-7 到理智用完，会用掉最多 2 瓶理智药。确定吗？", ConfirmId = "sample" });
            win.chatMessages.Add(new ChatMessage { Kind = "task", Text = "清日常", State = "ok", Ended = DateTime.Now.AddMinutes(18), Detail = "公招 4★×2 · 1-7 刷了 12 次" });
            win.chatMessages.Add(new ChatMessage { Kind = "task", Text = "刷 1-7", State = "run", Step = 2, Percent = 50 });
            RenderOffscreen(win, "home-chat", 1040, 720);
            for (int i = 0; i < 12; i++)
            {
                win.chatMessages.Add(new ChatMessage { Me = true, Text = "再刷" + (i + 1) + "次" });
                win.chatMessages.Add(new ChatMessage { Text = "好的，开始刷 1-7 " + (i + 1) + " 次。" });
            }
            RenderOffscreen(win, "home-chat-long", 1040, 720);
            CheckThinScrollBars((DependencyObject)win.Content);
            // The open log sits over the page above the input bar, never taller than the cap.
            double sheet = win.chatSheetHost.ActualHeight;
            if (sheet < 100 || sheet > ChatSheetMaxHeight + 0.5)
                throw new InvalidOperationException("chat log height " + sheet + " outside 100.." + ChatSheetMaxHeight);
            // The input bar and the open chat stay on other pages too.
            win.currentPage = "daily";
            RenderOffscreen(win, "daily-chat", 1040, 720);
            if (win.chatList == null || FindButton((DependencyObject)win.Content, "发送") == null)
                throw new InvalidOperationException("chat missing on 日常");
            win.currentPage = "home";
            RenderOffscreen(win, "home-chat-long-again", 1040, 720);
            // New messages go into the chat card in place; 正在想… goes away when the answer comes.
            var listBefore = win.chatList;
            int shown = listBefore.Children.Count;
            win.SetThinking(true);
            RenderOffscreen(win, "home-chat-thinking", 1040, 720);
            win.AddChat(false, "好的，开始刷 CE-6 2 次。");
            if (win.chatList == null || win.chatList.Children.Count == 0)
                throw new InvalidOperationException("chat list missing after a reply");
            if (win.chatThinking || win.chatThinkingBubble != null)
                throw new InvalidOperationException("正在想… stayed after the reply");
            listBefore = win.chatList;
            shown = listBefore.Children.Count;
            win.AddChat(false, "刷 CE-6 2 次 做完了。");
            // One bubble, plus a time line when the minute changed.
            if (win.chatList != listBefore || win.chatList.Children.Count < shown + 1 || win.chatList.Children.Count > shown + 2)
                throw new InvalidOperationException("a new message rebuilt the chat instead of adding one bubble");
            win.chatOpen = false;
            RenderOffscreen(win, "home-chat-collapsed", 1040, 720);
            if (win.chatPeek.Visibility != Visibility.Visible || win.chatPeekText.Text != "助手：刷 CE-6 2 次 做完了。" ||
                win.chatPeekDot.Visibility == Visibility.Visible)
                throw new InvalidOperationException("collapsed chat does not show the latest reply");
            if (win.chatStopChip.Visibility == Visibility.Visible && !win.busy)
                throw new InvalidOperationException("停止 chip shows with nothing running");
            win.AddChat(false, "清日常 做完了。");
            if (win.chatUnread != 1 || win.chatPeekDot.Visibility != Visibility.Visible)
                throw new InvalidOperationException("collapsed chat does not mark new messages");
            win.OpenChat();
            if (!win.chatOpen || win.chatUnread != 0) throw new InvalidOperationException("chat did not reopen");
            win.chatOpen = false;

            // First-run chat and the dialogs
            win.setupChatActive = true;
            RenderOffscreen(win, "setup", 1040, 720);
            RenderOffscreen(win, "narrow", 880, 600);

            var dlg = new TacticalDialog("确认消耗", "这次会用掉 1 瓶普通理智药、0 颗源石，用掉就退不回来。确定吗？", false, "确定，开始刷", "取消");
            var dlgEl = (FrameworkElement)dlg.Content;
            dlgEl.Measure(new Size(440, double.PositiveInfinity));
            dlgEl.Arrange(new Rect(0, 0, 440, Math.Max(140, dlgEl.DesiredSize.Height)));
            dlgEl.UpdateLayout();

            var picker = new EmulatorPickerDialog(null, new[] {
                new Device { index = 0, name = "MuMu 12 主力", running = true, has_arknights = true },
                new Device { index = 1, name = "小号模拟器", running = false, has_arknights = null }
            }, false, null);
            var pickEl = (FrameworkElement)picker.Content;
            pickEl.Measure(new Size(520, double.PositiveInfinity));
            pickEl.Arrange(new Rect(0, 0, 520, Math.Max(220, pickEl.DesiredSize.Height)));
            pickEl.UpdateLayout();
            return 0;
        }

        internal static int ExportReadmeScreenshot(string outputPath)
        {
            var win = SampleWindow();
            win.sampleConfigured = true;  // Look like a set-up install, not the build machine.
            win.chosenInstance = 0;
            win.rogue.used = true;
            win.latestStatus.today_done = true;
            win.latestStatus.today_shut_down = true;
            win.latestStatus.today_finished_at = "12:42";
            win.latestStatus.days[6] = new DayEntry { day = "2026-12-07", status = "done", finished_at = "12:42", label = "已完成" };
            win.currentPage = "home";
            RenderOffscreen(win, "readme", 1040, 720, outputPath);
            return 0;
        }
    }
}
