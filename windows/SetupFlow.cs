using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using System.Windows;

namespace MaaAutomatesDailies
{
    // The first-run conversation: check MAA / MuMu / game side by side, pick the emulator,
    // install the game, fix the resolution, get logged in, then two questions.
    internal sealed partial class LauncherWindow
    {
        private readonly SetupChatView setupChat = new SetupChatView();
        private readonly HashSet<string> setupSaid = new HashSet<string>();
        private bool setupChatActive;
        private bool setupGuideOffered;
        private StatusCard setupCard;
        private string setupInstanceName = "";
        private bool runAfterSetup;

        // Written when the guide starts and removed when it ends, so a guide left halfway resumes.
        private string GuidePendingPath { get { return System.IO.Path.Combine(AppFolder, ".setup-guide-pending"); } }

        private bool ShouldOfferGuide()
        {
            return !setupGuideOffered && (!File.Exists(ConfigPath) || File.Exists(GuidePendingPath));
        }

        private async void StartGuidedSetup()
        {
            if (setupChatActive || busy || closing) return;
            setupGuideOffered = true;
            setupChatActive = true;
            setupChat.Reset();
            setupSaid.Clear();
            try { File.WriteAllText(GuidePendingPath, "", new UTF8Encoding(false)); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            RefreshHomeView();
            runAfterSetup = false;
            await Execute("首次设置", GuidedSetup, false);
            setupChatActive = false;
            if (closing) return;
            RefreshHomeView();
            if (runAfterSetup) RunDailyClick();  // A run of its own, with the progress card and 停止.
        }

        private static string Reason(Exception ex)
        {
            string text = ex.Message ?? "";
            if (ex is CommandFailed)
            {
                int dot = text.IndexOf('。');
                if (text.StartsWith("退出码 ", StringComparison.Ordinal) && dot >= 0) text = text.Substring(dot + 1);
            }
            return String.IsNullOrWhiteSpace(text) ? "原因不明" : text.Trim();
        }

        private void SayOnce(string key, params string[] lines)
        {
            if (setupSaid.Add(key)) setupChat.Say(lines);
        }

        private async Task<string> GuidedSetup()
        {
            var chat = setupChat;
            await chat.Say("你好，欢迎使用 MAD。",
                "我来帮你把 MAA 准备好，大部分事情我自己做。第一次要下载模拟器和游戏，大概 30–60 分钟，期间你可以做别的事。让我们开始吧！",
                "我先看看电脑上有没有 MAA 和 MuMu 模拟器，缺的我来下载。");
            setupCard = await chat.Card("maa", "MAA", "mumu", "MuMu 模拟器", "game", "明日方舟（官服）");

            SetupReply env = null;
            while (env == null)
            {
                string failure = null;
                try { env = await Setup("prepare"); }
                catch (Exception ex) { if (closing) throw; failure = Reason(ex); }
                if (env != null) break;
                await chat.Say("没准备好：" + failure, "检查一下网络再重试。");
                await chat.Ask(new SetupOption("retry", "重试", "国内镜像和 GitHub 都再试一遍"));
                setupSaid.Clear();
                await chat.Say("好，再试一次。");
            }

            maaBox.Text = env.maa_dir ?? "";
            mumuBox.Text = env.mumu_dir ?? "";
            chosenInstance = null;
            Device[] instances = env.instances ?? new Device[0];
            FillInstances(instances);
            Device device = await PickInstance(env, instances);
            var match = devicesBox.Items.Cast<Device>().FirstOrDefault(d => d.index == device.index);
            if (match != null) devicesBox.SelectedItem = match;
            else devicesBox.Text = device.index.ToString(CultureInfo.InvariantCulture);
            RememberInstance(device.index);
            setupInstanceName = device.name ?? "";
            SaveConfig();

            await InstallGameStep(env);
            await chat.Say("MAA、模拟器和游戏都齐了。");
            await ResolutionStep(device);
            await LoginStep();

            await chat.Say("进到游戏首页了。", "最后两个问题。", "以后什么时候帮你清日常？");
            string sched = await chat.Ask(
                new SetupOption("logon", "开机后自动运行", "开机 5 分钟后跑一次；电脑一直开着的话，每天 12:30 补跑。", true),
                new SetupOption("daily", "每天 08:00", "到点自动跑，可以允许睡眠时唤醒电脑。"),
                new SetupOption("off", "不自动运行", "只在你点“立即清日常”时运行。"));
            string schedReply = sched == "logon" ? "好，以后开机 5 分钟后我自动清；电脑一直开着的话，每天 12:30 补一次。"
                : sched == "daily" ? "好，以后每天 08:00 我自动清。电脑睡着时要不要叫醒它，可以在设置里开。"
                : "好，你点“立即清日常”我再清。";
            await chat.Say(schedReply, "理智拿来刷什么？");
            string plan = await chat.Ask(
                new SetupOption("last", "上次作战", "接着刷你最近打的关；活动关关了就改刷 1-7"),
                new SetupOption("resource", "龙门币 / 经验", "龙门币关开放的日子刷 CE-6，其他日子刷 LS-6"),
                new SetupOption("1-7", "固定 1-7", "攒固源岩"));
            string planName = plan == "last" ? "上次作战" : plan == "resource" ? "龙门币 / 经验" : "固定 1-7";

            fightPlan = plan;
            useExpiringMedicine = false;
            if (sched == "daily")
            {
                scheduleMode = "daily";
                dailyTimePicker.TimeString = "08:00";
            }
            else scheduleMode = "logon";
            if (sched == "off")
            {
                SaveConfig();
                await Unschedule();  // The guide can be run again while a schedule exists.
            }
            else await Schedule();

            string when = sched == "logon" ? "每次开机 5 分钟后" : sched == "daily" ? "每天 08:00" : "你点“立即清日常”时";
            await chat.Say("都设好了！",
                when + "，我会做基建、公开招募、刷理智、信用商店、领取奖励，理智刷「" + planName + "」，做完关掉模拟器。",
                "默认不碎源石、不吃普通理智药，以后都能在「日常」里改。",
                "游戏已经开着，要现在就清一次吗？");
            string now = await chat.Ask(new SetupOption("run", "现在清一次日常"), new SetupOption("skip", "先不用，进入主界面"));

            try { File.Delete(GuidePendingPath); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            setupChatActive = false;
            RefreshHomeView();
            runAfterSetup = now == "run";
            return "首次设置完成。";
        }

        private async Task<Device> PickInstance(SetupReply env, Device[] instances)
        {
            var chat = setupChat;
            if (instances.Length == 0) throw new InvalidDataException("MuMu 里没有可用的模拟器。");
            if (instances.Length == 1)
            {
                await chat.Say(env.mumu_installed ? "MuMu 装好了，里面只有一个模拟器，就用它。"
                    : "MuMu 里只有一个模拟器「" + instances[0].name + "」，就用它。");
                return instances[0];
            }
            var intro = new List<string>();
            if (!env.mumu_installed)
            {
                if (env.maa_source == "existing") intro.Add("你的电脑上已经有 MAA 和 MuMu 了，直接用，不再另装。");
                else intro.Add("你已经有 MuMu 了，直接用。");
            }
            intro.Add("MuMu 里有 " + instances.Length + " 个模拟器，你平时用哪个玩明日方舟？");
            await chat.Say(intro.ToArray());
            var choices = instances.Select(d => new SetupOption(d.index.ToString(CultureInfo.InvariantCulture), d.name,
                (d.running ? "运行中" : "已关闭") + (d.has_arknights == true ? " · 装了明日方舟" : ""))).ToArray();
            string key = await chat.Ask(choices);
            Device picked = instances.First(d => d.index.ToString(CultureInfo.InvariantCulture) == key);
            await chat.Say("好，我看看「" + picked.name + "」里有没有明日方舟。");
            return picked;
        }

        private async Task InstallGameStep(SetupReply env)
        {
            var chat = setupChat;
            setupCard.Set("game", "busy", "正在看「" + setupInstanceName + "」里有没有游戏…");
            while (true)
            {
                string failure = null;
                var args = new List<string> { "--setup-game" };
                if (!String.IsNullOrEmpty(env.apk) && File.Exists(env.apk)) args.AddRange(new[] { "--apk", env.apk });
                try
                {
                    await Command(Python, PythonArgs("run_daily.py", args.ToArray()), false);
                    return;
                }
                catch (Exception ex) { if (closing) throw; failure = Reason(ex); }
                await chat.Say("游戏没装好：" + failure);
                await chat.Ask(new SetupOption("retry", "重试"));
            }
        }

        private async Task ResolutionStep(Device device)
        {
            var chat = setupChat;
            string dir = InstalledPath(mumuBox, "MuMu", "mumu-cli.exe", "adb.exe");
            string inst = device.index.ToString(CultureInfo.InvariantCulture);
            var check = await Setup("check-resolution", "--mumu", dir, "--instance", inst);
            if (check.ok) return;
            // Changing it restarts the emulator. Ask only when the player had it open before we started.
            if (device.running)
            {
                await chat.Say("「" + device.name + "」的分辨率是 " + check.width + "×" + check.height + "，要改成 1920×1080，MAA 才能认准画面。",
                    "改完要重启这个模拟器，你正在玩的游戏会被关掉。现在改吗？");
                bool waited = false;
                while (true)
                {
                    string answer = waited
                        ? await chat.Ask(new SetupOption("fix", "现在改"))
                        : await chat.Ask(new SetupOption("fix", "现在改"), new SetupOption("wait", "等一下"));
                    if (answer == "fix") break;
                    waited = true;
                    await chat.Say("好，你准备好了就点“现在改”。");
                }
                await chat.Say("好，我改成 1920×1080，再重启模拟器。");
            }
            var fixedRes = await Setup("fix-resolution", "--mumu", dir, "--instance", inst);
            if (!fixedRes.ok) throw new InvalidOperationException("未能将模拟器分辨率修改为 1920×1080。");
        }

        private async Task LoginStep()
        {
            var chat = setupChat;
            await chat.Say("接下来我把模拟器和明日方舟打开。");
            while (true)
            {
                setupCard = await chat.Card("emu", "模拟器", "game", "明日方舟", "login", "登录");
                setupSaid.Remove("loginAsk");
                loginProbeFile = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "mad-login-" + Guid.NewGuid().ToString("N") + ".sig");
                string failure = null;
                bool timedOut = false;
                try
                {
                    await Command(Python, PythonArgs("run_daily.py", "--setup-login", "--probe-file", loginProbeFile), false);
                    chat.Dismiss();
                    return;
                }
                catch (CommandFailed ex)
                {
                    if (closing) throw;
                    timedOut = ex.ExitCode == 3;
                    failure = Reason(ex);
                }
                catch (Exception ex) { if (closing) throw; failure = Reason(ex); }
                finally
                {
                    string tmp = loginProbeFile;
                    loginProbeFile = null;
                    try { if (!String.IsNullOrEmpty(tmp) && File.Exists(tmp)) File.Delete(tmp); }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
                chat.Dismiss();
                if (timedOut) await chat.Say("等了 30 分钟还没进到游戏首页。");
                else await chat.Say("没打开：" + failure);
                await chat.Ask(new SetupOption("retry", timedOut ? "再等一会" : "重试"));
            }
        }

        // @@MAD events while the guide is open. Returns true when the guide consumed the event.
        private bool HandleSetupEvent(Dictionary<string, object> data)
        {
            if (!setupChatActive) return false;
            object value;
            string ev = data.TryGetValue("event", out value) ? Convert.ToString(value, CultureInfo.InvariantCulture) : "";
            if (ev == "setup_row")
            {
                string row = Text(data, "row"), state = Text(data, "state"), note = Text(data, "note");
                int pct = data.TryGetValue("pct", out value) ? Convert.ToInt32(value, CultureInfo.InvariantCulture) : -1;
                if (!String.IsNullOrEmpty(setupInstanceName)) note = note.Replace("这个模拟器", "「" + setupInstanceName + "」");
                if (setupCard != null) setupCard.Set(row, state, note, pct);
                if (row == "maa" && state == "busy" && note.Contains("版本太旧"))
                    SayOnce("maaOld", "你电脑上的 MAA 版本太旧，我另装一份新的放在 MAD 自己的目录里，原来那份不动。");
                if (row == "mumu" && state == "user")
                    SayOnce("mumuWindow", "MuMu 的安装窗口弹出来了。", "请在那个窗口里点“安装”，装完不用打开它。明日方舟的安装包我先下着。");
                if (row == "game" && state == "busy" && note.StartsWith("没有", StringComparison.Ordinal))
                    SayOnce("noGame", "这个模拟器里还没有明日方舟，我来下载并装上。");
                return true;
            }
            if (ev == "setup_login")
            {
                string phase = Text(data, "phase");
                if (phase == "login" && setupSaid.Add("loginAsk"))
                {
                    setupChat.Say("到登录界面了。", "请在模拟器窗口里登录你的账号，登录后的公告和签到我来关。",
                        "账号只在模拟器里登录，MAD 不保存、不上传账号密码。");
                    AskLoggedIn();
                }
                else if (phase == "home")
                {
                    if (Text(data, "remembered") == "True") SayOnce("remembered", "这个模拟器里的游戏记住了账号，不用你登录，我直接进去了。");
                    setupChat.Dismiss();
                }
                return true;
            }
            // Download percentages from the existing progress protocol.
            if (data.TryGetValue("step", out value) && setupCard != null)
            {
                string step = Convert.ToString(value, CultureInfo.InvariantCulture);
                object done, total;
                if (setupCard.Has(step) && data.TryGetValue("done", out done) && data.TryGetValue("total", out total))
                {
                    double t = Convert.ToDouble(total, CultureInfo.InvariantCulture);
                    if (t > 0) setupCard.Set(step, null, null, (int)Math.Round(Convert.ToDouble(done, CultureInfo.InvariantCulture) * 100 / t));
                }
            }
            return true;
        }

        private async void AskLoggedIn()
        {
            string answer = await setupChat.Ask(new SetupOption("probe", "我登录好了"));
            if (answer == "probe") TriggerLoginProbe("probe");
        }

        private static string Text(Dictionary<string, object> data, string key)
        {
            object value;
            return data.TryGetValue(key, out value) && value != null ? Convert.ToString(value, CultureInfo.InvariantCulture) : "";
        }
    }
}
