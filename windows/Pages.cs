using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;

namespace MaaAutomatesDailies
{
    // A whole card that acts as one button (the quick actions on 首页).
    internal sealed class ActionCard : Clickable
    {
        internal ActionCard(string label, string title, string note, Action onClick)
        {
            Clicked = onClick;
            CornerRadius = new CornerRadius(12);
            BorderThickness = new Thickness(1);
            Padding = new Thickness(20);
            var title2 = Ui.Text(title, 16, Ui.Ink);
            title2.FontWeight = FontWeights.Medium;
            Child = Ui.Stack(4, Ui.Lbl(label), title2, Ui.Sub(note));
            System.Windows.Automation.AutomationProperties.SetName(this, label + "：" + title);
            Paint();
        }

        protected override void Paint()
        {
            Background = Ui.Card;
            BorderBrush = Focused ? Ui.Acc : IsEnabled && IsMouseOver ? Ui.LineHover : Ui.Line;
        }
    }

    internal sealed partial class LauncherWindow
    {
        private static readonly string[][] DailyTasks = {
            new[] { "infrast", "基建" }, new[] { "recruit", "公开招募" }, new[] { "fight", "刷理智" },
            new[] { "mall", "信用商店" }, new[] { "award", "领取奖励" }
        };
        private static readonly string[][] FightStages = {
            new[] { "1-7", "固源岩" }, new[] { "CE-6", "龙门币" }, new[] { "LS-6", "作战记录" }, new[] { "AP-5", "采购凭证" },
            new[] { "CA-5", "技巧概要" }, new[] { "SK-5", "碳" }, new[] { "LAST", "游戏里最近打的" }
        };
        private static readonly Regex StagePattern = new Regex(@"^[A-Z0-9]{1,4}(-[A-Z0-9]{1,3}){1,2}$");
        private const string WeekDays = "日一二三四五六";

        // Kept across page rebuilds
        private readonly TextBox otherStageBox = new TextBox { Width = 220 };
        private readonly CompactTimePicker dailyTimePicker = new CompactTimePicker();
        private Border runCard;
        private Border loginCard;
        private readonly TextBlock runTitleText = Ui.H2("");
        private readonly TextBlock runDetailText = Ui.Sub("");
        private readonly TextBlock runSubText = Ui.Lbl("");
        private readonly ThinBar runBar = new ThinBar(8);
        private readonly ThinBar[] stepBars = new ThinBar[5];
        private readonly TextBlock[] stepLabels = new TextBlock[5];
        private UiButton stopBtn;
        private readonly TextBlock loginStatusText = Ui.Sub("");
        private UiButton loginDoneBtn;
        private UiButton loginCancelBtn;

        // Page state
        private DailyOptions daily = new DailyOptions();
        private string openTask;
        private bool logOpen;
        private string fightTarget = "1-7";
        private bool fightByTimes;
        private int fightTimes = 3, fightMedicine, fightStone;
        private readonly List<KeyValuePair<string, Seg>> stageSegs = new List<KeyValuePair<string, Seg>>();
        private UiButton fightGoBtn;
        private TextBlock stageErrorText;

        // ==================== Persistent cards ====================
        private void BuildPersistentCards()
        {
            InitChat();
            Ui.StyleField(otherStageBox);
            otherStageBox.TextChanged += delegate { SyncStageChoice(); };
            Ui.StyleField(maaBox);
            Ui.StyleField(mumuBox);
            outputBox.IsReadOnly = true;
            outputBox.Background = Ui.Side;
            outputBox.Foreground = Ui.Ink2;
            outputBox.BorderThickness = new Thickness(0);
            outputBox.Padding = new Thickness(12);
            outputBox.FontFamily = Theme.MonoFont;
            outputBox.FontSize = 12.5;
            outputBox.Height = 200;
            outputBox.TextWrapping = TextWrapping.Wrap;
            outputBox.VerticalScrollBarVisibility = ScrollBarVisibility.Auto;

            var steps = new UniformGrid { Columns = 5 };
            for (int i = 0; i < 5; i++)
            {
                stepBars[i] = new ThinBar();
                stepLabels[i] = Ui.Text(StepNames[i], 13, Ui.Ink3);
                var cell = Ui.Stack(8, stepBars[i], stepLabels[i]);
                cell.Margin = new Thickness(i == 0 ? 0 : 5, 0, i == 4 ? 0 : 5, 0);
                steps.Children.Add(cell);
            }
            stopBtn = new UiButton("停止", ButtonKind.Normal, false, false, StopRun);
            var head = new DockPanel();
            DockPanel.SetDock(stopBtn, Dock.Right);
            head.Children.Add(stopBtn);
            head.Children.Add(Ui.Stack(2, Ui.Lbl("正在运行"), runTitleText));
            var log = new UiButton("运行日志", ButtonKind.Normal, true, false, () => { logOpen = !logOpen; Render(); });
            var watch = new UiButton("打开模拟器窗口", ButtonKind.Normal, true, false, () => OpenEmulatorClick());
            runCard = Ui.CardBox(Ui.Stack(12, head, steps, runDetailText, runBar, runSubText, Ui.Row(log, watch)));

            loginDoneBtn = new UiButton("我已经到首页了", ButtonKind.Primary, false, false, () => TriggerLoginProbe("probe"));
            loginCancelBtn = new UiButton("取消等待", ButtonKind.Normal, false, false, () => TriggerLoginProbe("cancel"));
            var open = new UiButton("打开模拟器窗口", ButtonKind.Normal, false, false, () => OpenEmulatorClick());
            loginCard = Ui.CardBox(Ui.Stack(12, Ui.Tag("需要你操作一下", Ui.Warn), Ui.H2("请在模拟器里登录明日方舟"),
                Ui.Sub("登录后关掉公告，停在能看到「终端」的首页，这里会自动接着跑。"), loginStatusText,
                Ui.Row(loginDoneBtn, loginCancelBtn, open)), "warn");
        }

        private void UpdateRunCard()
        {
            int active = Math.Max(0, Array.IndexOf(StepKeys, currentStep));
            for (int i = 0; i < 5; i++)
            {
                stepBars[i].Set(i < active ? 100 : i == active ? 45 : 0);
                stepLabels[i].Foreground = i <= active ? Ui.Ink : Ui.Ink3;
            }
            runTitleText.Text = RunTitle();
            runDetailText.Text = String.IsNullOrEmpty(currentProgressText) ? StepNames[active] + "…" : currentProgressText;
            runBar.Visibility = currentProgressPercent >= 0 ? Visibility.Visible : Visibility.Collapsed;
            runBar.Set(currentProgressPercent);
            string sub = currentSubReadout ?? "";
            if (currentProgressPercent >= 0) sub = currentProgressPercent.ToString(CultureInfo.InvariantCulture) + "%" + (sub.Length > 0 ? " · " + sub : "");
            runSubText.Text = sub;
            runSubText.Visibility = sub.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
            stopBtn.Visibility = busy ? Visibility.Visible : Visibility.Collapsed;
            stopBtn.IsEnabled = !stopping;
            UpdateBanner();
            UpdateChatTask();
        }

        // ==================== 首页 ====================
        private string HomeState()
        {
            if (waitingForLogin) return "login";
            if (RunVisible) return "running";
            if (!String.IsNullOrEmpty(FailureStage())) return "failed";
            if (EmulatorMissing()) return "noemu";
            if (latestStatus != null && latestStatus.today_done) return "done";
            return "pending";
        }

        private string FailureStage()
        {
            if (!String.IsNullOrEmpty(sessionFailureStage)) return sessionFailureStage;
            return latestStatus != null && latestStatus.needs_attention ? latestStatus.failure_stage : null;
        }

        // The README screenshot is drawn on the build machine, which has no config: it sets sampleConfigured.
        private bool sampleConfigured;
        private bool Configured { get { return sampleConfigured || File.Exists(ConfigPath); } }

        private bool CanStart { get { return !busy && !BackgroundRunning && !waitingForLogin && Configured; } }

        private UIElement HomePage()
        {
            var now = DateTime.Now;
            var header = new DockPanel();
            var sched = Ui.Lbl(ScheduleSummary());
            sched.VerticalAlignment = VerticalAlignment.Bottom;
            DockPanel.SetDock(sched, Dock.Right);
            header.Children.Add(sched);
            header.Children.Add(Ui.Stack(4, Ui.H1("今天"), Ui.Sub(now.Month + " 月 " + now.Day + " 日 周" + WeekDays[(int)now.DayOfWeek] +
                " · 每天 04:00（北京时间）换游戏日")));

            string state = HomeState();
            var page = Ui.Stack(18, header, StatusCard(state));
            if (logOpen && (state == "running" || state == "failed"))
                page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("运行日志"), outputBox), "", 16));

            var quick = new UniformGrid { Columns = 3 };
            bool can = CanStart;
            var q1 = new ActionCard("刷图", "1-7 用完理智", "不吃药、不碎石",
                () => RunTask("刷 1-7", () => RunOneOff("--fight", "1-7"))) { IsEnabled = can };
            var q2 = new ActionCard("只领奖励", daily.award_mail ? "任务奖励和邮件" : "任务奖励", "一两分钟，模拟器不关",
                () => RunTask("领取奖励", () => RunOneOff("--award"))) { IsEnabled = can };
            var q3 = rogue.used
                ? new ActionCard("上次的集成战略", RogueThemeName(rogue.theme), ModeName(RogueModes, rogue.mode) + " · " + rogue.runs + " 局，一键开始",
                    StartRogue) { IsEnabled = can }
                : new ActionCard("集成战略", "选个主题开打", "刷等级、源石锭或凹开局", () => Go("rogue"));
            q1.Margin = new Thickness(0, 0, 5, 0);
            q2.Margin = new Thickness(5, 0, 5, 0);
            q3.Margin = new Thickness(5, 0, 0, 0);
            quick.Children.Add(q1);
            quick.Children.Add(q2);
            quick.Children.Add(q3);
            page.Children.Add(quick);

            var two = new UniformGrid { Columns = 2 };
            var tasks = Ui.Stack(0);
            foreach (var t in DailyTasks)
            {
                bool on = TaskOn(t[0]);
                var row = new DockPanel { Margin = new Thickness(0, 5, 0, 5) };
                var right = Ui.Text(on ? TaskSummary(t[0]) : "不做", 14, Ui.Ink2);
                right.TextAlignment = TextAlignment.Right;
                right.Margin = new Thickness(12, 0, 0, 0);
                DockPanel.SetDock(right, Dock.Right);
                row.Children.Add(right);
                row.Children.Add(Ui.Text(t[1], 14, on ? Ui.Ink : Ui.Ink3));
                tasks.Children.Add(row);
            }
            var left = Ui.CardBox(Ui.Stack(12, TitleRow("日常会做什么", "修改", () => Go("daily")), tasks));
            var weekCard = Ui.CardBox(Ui.Stack(12, TitleRow("最近 7 天", "明细", () => Go("history")), WeekStrip()));
            left.Margin = new Thickness(0, 0, 5, 0);
            weekCard.Margin = new Thickness(5, 0, 0, 0);
            two.Children.Add(left);
            two.Children.Add(weekCard);
            page.Children.Add(two);
            return page;
        }

        private UIElement StatusCard(string state)
        {
            if (state == "running")
            {
                UpdateRunCard();
                return runCard;
            }
            if (state == "login") return loginCard;
            if (state == "failed")
            {
                var msg = MessageForStage(FailureStage());
                failureActionMode = String.IsNullOrEmpty(msg.action) ? "retry" : msg.action;
                string primary = failureActionMode == "open_emulator" ? "打开模拟器" : failureActionMode == "login" ? "去登录"
                    : failureActionMode == "fix_resolution" ? "帮我改回来" : "重试";
                var buttons = Ui.Row(new UiButton(primary, ButtonKind.Primary, false, false, () => FailurePrimaryClick()) { IsEnabled = !busy });
                if (failureActionMode == "open_emulator" && !String.Equals(FailureStage(), "Shutdown", StringComparison.OrdinalIgnoreCase))
                    buttons.Children.Add(new UiButton("重试", ButtonKind.Normal, false, false, () => RetryClick()) { IsEnabled = !busy, Margin = new Thickness(0, 0, 10, 8) });
                buttons.Children.Add(new UiButton("导出诊断包", ButtonKind.Normal, false, false, () => ExportClick()) { Margin = new Thickness(0, 0, 10, 8) });
                buttons.Children.Add(new UiButton("问题反馈", ButtonKind.Normal, false, false, OpenFeedbackPage) { Margin = new Thickness(0, 0, 10, 8) });
                buttons.Children.Add(new UiButton(logOpen ? "收起运行日志" : "运行日志", ButtonKind.Normal, false, false,
                    () => { logOpen = !logOpen; Render(); }) { Margin = new Thickness(0, 0, 10, 8) });
                var failedBody = Ui.Stack(12, Ui.Tag(failureFromLastRun ? "没做完" : "没清完", Ui.Err), Ui.H2(msg.title), Ui.Sub(msg.advice));
                if (!String.IsNullOrEmpty(sessionFailureDetail)) failedBody.Children.Add(Ui.Text(sessionFailureDetail, 13, Ui.Ink3));
                failedBody.Children.Add(buttons);
                return Ui.CardBox(failedBody, "err");
            }
            if (state == "noemu")
                return Ui.CardBox(Ui.Stack(12, Ui.Tag("还不能运行", Ui.Warn), Ui.H2("找不到之前选的模拟器"),
                    Ui.Sub("可能是 MuMu 被卸载或换了位置。重新检测一次，或者重新走一遍准备流程。"),
                    Ui.Row(new UiButton("重新检测", ButtonKind.Primary, false, false, () => RedetectClick()) { IsEnabled = !busy },
                           new UiButton("重新走一遍准备流程", ButtonKind.Normal, false, false, RestartGuide) { IsEnabled = !busy })), "warn");
            if (state == "done")
            {
                string at = latestStatus.today_finished_at;
                string warning = latestStatus.today_warning;
                var body = Ui.Stack(6, Ui.Tag("已完成" + (String.IsNullOrEmpty(at) ? "" : " · " + at), Ui.Acc),
                    Ui.Text("今天的日常清完了", 24, Ui.Ink, true),
                    Ui.Sub(String.IsNullOrEmpty(warning) ? latestStatus.today_shut_down ? "模拟器已关闭。" : "模拟器可能还开着，需要的话手动关一下。" : "作战跳过了：" + warning));
                return WideCard(body, new UiButton("再刷点图", ButtonKind.Normal, false, false, () => Go("fight")));
            }
            var names = DailyTasks.Where(t => TaskOn(t[0])).Select(t => t[1]).ToArray();
            if (names.Length == 0)
                return Ui.CardBox(Ui.Stack(12, Ui.Tag("日常是空的", Ui.Warn), Ui.H2("日常里一项都没勾选"),
                    Ui.Sub("到「日常」页勾上想做的事，再回来开始。"),
                    Ui.Row(new UiButton("去勾选", ButtonKind.Normal, false, false, () => Go("daily")))), "warn");
            bool first = latestStatus == null || latestStatus.days == null || latestStatus.days.All(d => d.status == "empty");
            var pending = Ui.Stack(6, Ui.Text(first ? "准备好了，来清第一次日常吧" : "今天还没清日常", 24, Ui.Ink, true),
                Ui.Sub("会依次做：" + String.Join("、", names) + "，做完自动关模拟器。"));
            return WideCard(pending, new UiButton("立即清日常", ButtonKind.Primary, false, true, RunDailyClick) { IsEnabled = CanStart });
        }

        private static Border WideCard(UIElement text, UIElement button)
        {
            var grid = new Grid();
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var fe = (FrameworkElement)button;
            fe.VerticalAlignment = VerticalAlignment.Center;
            fe.Margin = new Thickness(20, 0, 0, 0);
            Grid.SetColumn(fe, 1);
            grid.Children.Add(text);
            grid.Children.Add(fe);
            return Ui.CardBox(Ui.Stack(0, grid), "", 26);
        }

        private static DockPanel TitleRow(string title, string button, Action onClick)
        {
            var row = new DockPanel();
            var btn = new UiButton(button, ButtonKind.Normal, true, false, onClick);
            DockPanel.SetDock(btn, Dock.Right);
            row.Children.Add(btn);
            var h = Ui.H3(title);
            h.VerticalAlignment = VerticalAlignment.Center;
            row.Children.Add(h);
            return row;
        }

        private UIElement WeekStrip()
        {
            var days = latestStatus != null ? latestStatus.days : null;
            if (days == null || days.Length == 0 || days.All(d => d.status == "empty"))
                return Ui.Sub("还没有记录。第一次清完日常后，每天的结果会显示在这里。");
            var grid = new UniformGrid { Columns = days.Length };
            foreach (var d in days)
            {
                Brush bg = Ui.Bg, fg = Ui.Ink3;
                string mark = "·";
                if (d.status == "done") { bg = Ui.AccSoft; fg = Ui.AccInk; mark = ""; }
                else if (d.status == "done_partial") { bg = Ui.WarnBg; fg = Ui.Warn; mark = "!"; }
                else if (d.status == "failed" || d.status == "login") { bg = Ui.ErrBg; fg = Ui.Err; mark = "✕"; }
                var cell = new Border { Height = 38, CornerRadius = new CornerRadius(8), Background = bg,
                    Child = new TextBlock { Text = mark, Foreground = fg, FontSize = 14, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center } };
                var label = Ui.Text(ShortDay(d.day), 12, Ui.Ink3);
                label.HorizontalAlignment = HorizontalAlignment.Center;
                var col = Ui.Stack(4, cell, label);
                col.Margin = new Thickness(3, 0, 3, 0);
                System.Windows.Automation.AutomationProperties.SetName(col, ShortDay(d.day) + " " + (d.label ?? ""));
                grid.Children.Add(col);
            }
            var stack = Ui.Stack(10, grid);
            var lastWarn = days.LastOrDefault(d => !String.IsNullOrEmpty(d.warning));
            if (lastWarn != null) stack.Children.Add(Ui.Sub(ShortDay(lastWarn.day) + " 作战跳过：" + lastWarn.warning));
            return stack;
        }

        private static string ShortDay(string day)
        {
            DateTime parsed;
            if (DateTime.TryParseExact(day ?? "", "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out parsed))
                return parsed.Month + "/" + parsed.Day.ToString("00", CultureInfo.InvariantCulture);
            return day ?? "";
        }

        private string ScheduleSummary()
        {
            string mode = CurrentScheduleChoice();
            if (mode == "logon") return "开机后自动运行";
            if (mode == "daily") return "每天 " + ScheduleTime() + " 自动运行";
            return File.Exists(ConfigPath) ? "不自动运行" : "";
        }

        private string ScheduleTime()
        {
            return latestStatus != null && !String.IsNullOrEmpty(latestStatus.schedule_time) ? latestStatus.schedule_time : SelectedDailyTime();
        }

        private string CurrentScheduleChoice()
        {
            if (latestStatus == null) return File.Exists(ConfigPath) ? scheduleMode : "off";
            if (!latestStatus.schedule_enabled) return "off";
            return String.Equals(latestStatus.schedule_mode, "logon", StringComparison.OrdinalIgnoreCase) ? "logon" : "daily";
        }

        // ==================== 日常 ====================
        private bool TaskOn(string id)
        {
            switch (id)
            {
                case "infrast": return daily.infrast;
                case "recruit": return daily.recruit;
                case "fight": return daily.fight;
                case "mall": return daily.mall;
                default: return daily.award;
            }
        }

        private void SetTask(string id, bool on)
        {
            switch (id)
            {
                case "infrast": daily.infrast = on; break;
                case "recruit": daily.recruit = on; break;
                case "fight": daily.fight = on; break;
                case "mall": daily.mall = on; break;
                default: daily.award = on; break;
            }
        }

        private string TaskSummary(string id)
        {
            switch (id)
            {
                case "infrast":
                    return "自动换班 · " + (daily.drones == "CombatRecord" ? "无人机加速制造站" : daily.drones == "_NotUse" ? "不用无人机" : "无人机加速贸易站");
                case "recruit": return "每天 " + daily.recruit_times + " 次";
                case "fight": return FightPlanName(fightPlan) + (NormalizeFightPlan(fightPlan) != "custom" && useExpiringMedicine ? " · 吃快过期的药" : "");
                case "mall": return daily.mall_buy ? "优先买招聘许可" : "只收信用不买";
                default: return daily.award_mail ? "任务奖励和邮件" : "任务奖励";
            }
        }

        private string FightPlanName(string plan)
        {
            switch (NormalizeFightPlan(plan))
            {
                case "resource": return "龙门币 / 经验轮换";
                case "1-7": return "固定 1-7";
                case "stage": return "固定 " + (String.IsNullOrEmpty(daily.fight_stage) ? "上次作战" : daily.fight_stage);
                case "custom": return "自定义";
                default: return "上次作战";
            }
        }

        private UIElement DailyPage()
        {
            var page = Ui.Stack(18, Ui.Stack(4, Ui.H1("日常"), Ui.Sub("勾选每天要做的事。没把握的设置保持默认就好。")));

            string mode = CurrentScheduleChoice();
            var schedRow = Ui.Row(
                new Seg("开机后自动运行", null, mode == "logon", () => SetSchedule("logon")) { IsEnabled = !busy },
                new Seg("每天固定时间", null, mode == "daily", () => SetSchedule("daily")) { IsEnabled = !busy },
                new Seg("不自动运行", null, mode == "off", () => SetSchedule("off")) { IsEnabled = !busy });
            var sched = Ui.Stack(12, Ui.H3("什么时候自动运行"), schedRow, Ui.Sub(
                mode == "logon" ? "开机 5 分钟后跑一次；电脑一直开着的话，每天 12:30 补跑。"
                : mode == "daily" ? "到点自动跑。" : "只在你点“立即清日常”时运行。"));
            if (mode == "daily")
            {
                var wake = new UiSwitch(wakeToRun, "睡眠时唤醒电脑", on => { wakeToRun = on; });
                var label = Ui.Sub("每天");
                label.VerticalAlignment = VerticalAlignment.Center;
                var wakeLabel = Ui.Text("电脑睡着时叫醒它", 14, Ui.Ink);
                wakeLabel.VerticalAlignment = VerticalAlignment.Center;
                dailyTimePicker.VerticalAlignment = VerticalAlignment.Center;
                sched.Children.Add(Ui.Row(label, dailyTimePicker, wake, wakeLabel,
                    new UiButton("保存时间", ButtonKind.Normal, true, false, () => SetSchedule("daily")) { IsEnabled = !busy }));
            }
            page.Children.Add(Ui.CardBox(sched));

            var list = Ui.Stack(0);
            for (int i = 0; i < DailyTasks.Length; i++)
            {
                string id = DailyTasks[i][0], name = DailyTasks[i][1];
                bool on = TaskOn(id), open = openTask == id;
                var row = new Grid();
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                var sw = new UiSwitch(on, name, value => { SetTask(id, value); SaveDaily(); });
                var text = Ui.Stack(0, Ui.Text(name, 15, Ui.Ink), Ui.Sub(on ? TaskSummary(id) : "不做"));
                text.Margin = new Thickness(14, 0, 14, 0);
                text.VerticalAlignment = VerticalAlignment.Center;
                var more = new UiButton(open ? "收起" : "设置", ButtonKind.Normal, true, false, () => { openTask = open ? null : id; Render(); });
                more.VerticalAlignment = VerticalAlignment.Center;
                Grid.SetColumn(text, 1);
                Grid.SetColumn(more, 2);
                row.Children.Add(sw);
                row.Children.Add(text);
                row.Children.Add(more);
                var item = Ui.Stack(12, row);
                if (open) item.Children.Add(TaskOptions(id));
                var wrap = new Border { Padding = new Thickness(0, 12, 0, 12), Child = item,
                    BorderBrush = Ui.Line, BorderThickness = new Thickness(0, 0, 0, i == DailyTasks.Length - 1 ? 0 : 1) };
                list.Children.Add(wrap);
            }
            var listCard = Ui.CardBox(list);
            listCard.Padding = new Thickness(20, 4, 20, 4);
            page.Children.Add(listCard);
            if (NormalizeFightPlan(fightPlan) == "custom")
                page.Children.Add(Ui.Sub("刷理智现在用的是自己改过的 daily_tasks.json，选一个刷图目标就会换回内置方案。"));

            // Toggles above save as they change, so this runs with what is on screen.
            var go = new UiButton("立即清日常", ButtonKind.Primary, false, true, RunDailyClick) { IsEnabled = CanStart };
            var hint = Ui.Sub("改过的勾选已经保存，会按现在的设置跑。");
            hint.VerticalAlignment = VerticalAlignment.Center;
            page.Children.Add(Ui.Row(go, hint));
            return page;
        }

        private UIElement TaskOptions(string id)
        {
            var box = Ui.Stack(12);
            if (id == "infrast")
                box.Children.Add(OptionGroup("无人机用在",
                    Choice("贸易站（龙门币）", daily.drones != "CombatRecord" && daily.drones != "_NotUse", () => daily.drones = "Money"),
                    Choice("制造站（作战记录）", daily.drones == "CombatRecord", () => daily.drones = "CombatRecord"),
                    Choice("不用", daily.drones == "_NotUse", () => daily.drones = "_NotUse")));
            else if (id == "recruit")
                box.Children.Add(OptionGroup("招募次数",
                    Choice("每天 4 次", daily.recruit_times != 1, () => daily.recruit_times = 4),
                    Choice("每天 1 次", daily.recruit_times == 1, () => daily.recruit_times = 1)));
            else if (id == "fight")
            {
                string plan = NormalizeFightPlan(fightPlan);
                var choices = new List<UIElement> {
                    Choice("上次作战", plan == "last", () => fightPlan = "last"),
                    Choice("龙门币 / 经验轮换", plan == "resource", () => fightPlan = "resource"),
                    Choice("固定 1-7", plan == "1-7", () => fightPlan = "1-7")
                };
                if (!String.IsNullOrEmpty(daily.fight_stage))
                    choices.Add(Choice("固定 " + daily.fight_stage, plan == "stage", () => fightPlan = "stage"));
                box.Children.Add(OptionGroup("刷图目标", choices.ToArray()));
                box.Children.Add(Ui.Lbl(plan == "resource" ? "周二、四、六、日刷龙门币 CE-6，其他日子刷作战记录 LS-6。"
                    : plan == "1-7" ? "一直刷主线 1-7，攒固源岩。" : "关卡没开放时改刷 1-7。"));
                var sw = new UiSwitch(useExpiringMedicine, "吃快过期的理智药", on => { useExpiringMedicine = on; SaveDaily(); });
                var label = Ui.Text("吃掉 48 小时内快过期的理智药（不动普通理智药和源石）", 14, Ui.Ink);
                label.VerticalAlignment = VerticalAlignment.Center;
                label.Margin = new Thickness(12, 0, 0, 0);
                var line = new StackPanel { Orientation = Orientation.Horizontal };
                line.Children.Add(sw);
                line.Children.Add(label);
                box.Children.Add(line);
                box.Children.Add(new UiButton("去「刷图」选具体关卡", ButtonKind.Normal, true, false, () => Go("fight")));
            }
            else if (id == "mall")
                box.Children.Add(OptionGroup("买什么",
                    Choice("优先买招聘许可", daily.mall_buy, () => daily.mall_buy = true),
                    Choice("只收信用不买", !daily.mall_buy, () => daily.mall_buy = false)));
            else
                box.Children.Add(OptionGroup("领哪些",
                    Choice("任务奖励", !daily.award_mail, () => daily.award_mail = false),
                    Choice("任务奖励和邮件", daily.award_mail, () => daily.award_mail = true)));
            var panel = new Border { Background = Ui.Bg, CornerRadius = new CornerRadius(10), Padding = new Thickness(14),
                Margin = new Thickness(60, 0, 0, 0), Child = box };
            return panel;
        }

        private Seg Choice(string text, bool on, Action pick)
        {
            return new Seg(text, null, on, () => { pick(); SaveDaily(); });
        }

        private static UIElement OptionGroup(string label, params UIElement[] choices)
        {
            return Ui.Stack(6, Ui.Lbl(label), Ui.Row(choices));
        }

        private void SaveDaily()
        {
            try
            {
                SaveConfig();
            }
            catch (Exception ex)
            {
                ShowNotice("没保存上：" + ex.Message, "warn");
            }
            Render();
        }

        private void SetSchedule(string mode)
        {
            if (mode == "off")
                RunQuiet("正在关闭自动运行", Unschedule);
            else
            {
                scheduleMode = mode;
                RunQuiet("正在设置自动运行", Schedule);
            }
        }

        // ==================== 刷图 ====================
        private string SelectedStage()
        {
            string other = (otherStageBox.Text ?? "").Trim().ToUpperInvariant();
            return other.Length > 0 ? other : fightTarget;
        }

        private string FightTitle()
        {
            string stage = SelectedStage();
            return (stage == "LAST" ? "上次作战" : stage) + (fightByTimes ? " ×" + fightTimes : "（用完理智）");
        }

        private void SyncStageChoice()
        {
            bool typed = (otherStageBox.Text ?? "").Trim().Length > 0;
            foreach (var kv in stageSegs) kv.Value.On = !typed && kv.Key == fightTarget;
            if (fightGoBtn != null) fightGoBtn.Text = "现在就刷 " + FightTitle();
            if (stageErrorText != null) stageErrorText.Visibility = Visibility.Collapsed;
        }

        private UIElement FightPage()
        {
            var page = Ui.Stack(18, Ui.Stack(4, Ui.H1("刷图"), Ui.Sub("选关卡、选次数，可以现在就刷，也可以设成日常每天刷。")));

            stageSegs.Clear();
            var grid = new UniformGrid { Columns = 4 };
            bool typed = (otherStageBox.Text ?? "").Trim().Length > 0;
            foreach (var s in FightStages)
            {
                string code = s[0];
                var seg = new Seg(code == "LAST" ? "上次作战" : code, s[1], !typed && fightTarget == code, () => {
                    fightTarget = code;
                    otherStageBox.Text = "";
                    SyncStageChoice();
                }, true);
                seg.Margin = new Thickness(0, 0, 10, 10);
                stageSegs.Add(new KeyValuePair<string, Seg>(code, seg));
                grid.Children.Add(seg);
            }
            stageErrorText = Ui.Text("", 13, Ui.Err);
            stageErrorText.Visibility = Visibility.Collapsed;
            stageErrorText.VerticalAlignment = VerticalAlignment.Center;
            var otherLabel = Ui.Sub("其他关卡");
            otherLabel.VerticalAlignment = VerticalAlignment.Center;
            var hint = Ui.Lbl("例如 12-17、H8-4");
            hint.VerticalAlignment = VerticalAlignment.Center;
            page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("刷哪里"), grid, Ui.Row(otherLabel, otherStageBox, hint, stageErrorText))));

            var counts = Ui.Row(
                new Seg("用完当前理智", null, !fightByTimes, () => { fightByTimes = false; Render(); }),
                new Seg("固定次数", null, fightByTimes, () => { fightByTimes = true; Render(); }));
            if (fightByTimes) counts.Children.Add(Stepper("次数", "次", () => fightTimes, v => fightTimes = Math.Max(1, Math.Min(99, v))));
            var spendTag = Ui.Tag("开始前会再确认一次", Ui.Warn);
            spendTag.VerticalAlignment = VerticalAlignment.Center;
            Action syncSpend = () => spendTag.Visibility = fightMedicine > 0 || fightStone > 0 ? Visibility.Visible : Visibility.Collapsed;
            syncSpend();
            var expiring = new StackPanel { Orientation = Orientation.Horizontal };
            expiring.Children.Add(new UiSwitch(useExpiringMedicine, "吃快过期的理智药", on => { useExpiringMedicine = on; SaveDaily(); }));
            var expLabel = Ui.Text("吃掉 48 小时内快过期的理智药", 14, Ui.Ink);
            expLabel.VerticalAlignment = VerticalAlignment.Center;
            expLabel.Margin = new Thickness(12, 0, 0, 0);
            expiring.Children.Add(expLabel);
            var spend = Ui.Stack(12, expiring,
                LabeledRow("普通理智药", Stepper("理智药", "瓶", () => fightMedicine, v => { fightMedicine = Math.Max(0, Math.Min(99, v)); syncSpend(); })),
                LabeledRow("源石", Stepper("源石", "颗", () => fightStone, v => { fightStone = Math.Max(0, Math.Min(99, v)); syncSpend(); }), spendTag));
            var spendBox = new Border { BorderBrush = Ui.Line, BorderThickness = new Thickness(0, 1, 0, 0), Padding = new Thickness(0, 12, 0, 0), Child = spend };
            page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("刷多少"), counts, spendBox)));

            fightGoBtn = new UiButton("现在就刷 " + FightTitle(), ButtonKind.Primary, false, true, FightNowClick) { IsEnabled = CanStart };
            var hintText = Ui.Sub("设为日常目标后，关卡没开放的日子会改刷 1-7。");
            hintText.VerticalAlignment = VerticalAlignment.Center;
            var setDaily = new UiButton("设为日常的刷图目标", ButtonKind.Normal, false, false, SetDailyTargetClick);
            setDaily.VerticalAlignment = VerticalAlignment.Center;
            page.Children.Add(Ui.Row(fightGoBtn, setDaily, hintText));
            return page;
        }

        private static UIElement LabeledRow(string label, params UIElement[] rest)
        {
            var row = new StackPanel { Orientation = Orientation.Horizontal };
            var l = Ui.Text(label, 14, Ui.Ink);
            l.Width = 110;
            l.VerticalAlignment = VerticalAlignment.Center;
            row.Children.Add(l);
            foreach (var r in rest)
            {
                var fe = r as FrameworkElement;
                if (fe != null) fe.Margin = new Thickness(0, 0, 12, 0);
                row.Children.Add(r);
            }
            return row;
        }

        private static UIElement Stepper(string name, string unit, Func<int> get, Action<int> set)
        {
            var value = Ui.Text(get() + " " + unit, 14, Ui.Ink);
            value.FontFamily = Ui.NumFont;
            value.MinWidth = 56;
            value.TextAlignment = TextAlignment.Center;
            value.VerticalAlignment = VerticalAlignment.Center;
            var minus = new UiButton("−", ButtonKind.Normal, true, false, null) { Width = 44 };
            var plus = new UiButton("+", ButtonKind.Normal, true, false, null) { Width = 44 };
            System.Windows.Automation.AutomationProperties.SetName(minus, name + "减一");
            System.Windows.Automation.AutomationProperties.SetName(plus, name + "加一");
            minus.Clicked = () => { set(get() - 1); value.Text = get() + " " + unit; };
            plus.Clicked = () => { set(get() + 1); value.Text = get() + " " + unit; };
            var row = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            row.Children.Add(minus);
            row.Children.Add(value);
            row.Children.Add(plus);
            return row;
        }

        private bool ValidStage(string stage)
        {
            if (stage == "LAST" || StagePattern.IsMatch(stage)) return true;
            stageErrorText.Text = "认不出这个关卡名，写成 1-7、CE-6、12-17 这样的格式";
            stageErrorText.Visibility = Visibility.Visible;
            return false;
        }

        private void FightNowClick()
        {
            string stage = SelectedStage();
            if (!ValidStage(stage)) return;
            if ((fightMedicine > 0 || fightStone > 0) && !TacticalDialog.Confirm(this, "确认消耗",
                "这次会用掉 " + fightMedicine + " 瓶普通理智药、" + fightStone + " 颗源石，用掉就退不回来。确定吗？", "确定，开始刷", "取消"))
                return;
            var args = new List<string> { "--fight", stage };
            if (fightByTimes) args.AddRange(new[] { "--times", fightTimes.ToString(CultureInfo.InvariantCulture) });
            if (fightMedicine > 0 || fightStone > 0)
                args.AddRange(new[] { "--medicine", fightMedicine.ToString(CultureInfo.InvariantCulture),
                    "--stone", fightStone.ToString(CultureInfo.InvariantCulture), "--confirm-sanity-items" });
            RunTask("刷 " + FightTitle(), () => RunOneOff(args.ToArray()), false, args.Contains("--confirm-sanity-items"));
        }

        private void SetDailyTargetClick()
        {
            string stage = SelectedStage();
            if (!ValidStage(stage)) return;
            if (stage == "LAST") fightPlan = "last";
            else if (stage == "1-7") fightPlan = "1-7";
            else
            {
                fightPlan = "stage";
                daily.fight_stage = stage;
            }
            daily.fight = true;
            try
            {
                SaveConfig();
                ShowNotice("以后日常的理智都刷「" + FightPlanName(fightPlan) + "」。关卡没开放的日子会改刷 1-7。", "ok");
            }
            catch (Exception ex) { ShowNotice("没保存上：" + ex.Message, "warn"); }
            Render();
        }

        // ==================== 记录 ====================
        private UIElement HistoryPage()
        {
            var header = new DockPanel();
            var buttons = Ui.Row(new UiButton("打开日志目录", ButtonKind.Normal, false, false, OpenLogDirectory),
                new UiButton("导出诊断包", ButtonKind.Normal, false, false, () => ExportClick()));
            DockPanel.SetDock(buttons, Dock.Right);
            header.Children.Add(buttons);
            header.Children.Add(Ui.Stack(4, Ui.H1("记录"), Ui.Sub("最近 7 天做了什么。")));
            var page = Ui.Stack(18, header);

            var days = latestStatus != null ? latestStatus.days : null;
            if (days == null || days.All(d => d.status == "empty"))
            {
                var empty = Ui.Stack(12, Ui.H2("还没有记录"), Ui.Sub("第一次运行后，这里会按天列出做了什么、有没有出问题。"),
                    new UiButton("现在清一次日常", ButtonKind.Primary, false, false, RunDailyClick) { IsEnabled = CanStart });
                page.Children.Add(Ui.CardBox(empty, "", 32));
                return page;
            }
            var list = Ui.Stack(0);
            var ordered = days.Reverse().ToArray();
            for (int i = 0; i < ordered.Length; i++)
            {
                var d = ordered[i];
                string word, detail;
                Brush color;
                DayWords(d, i == 0, out word, out detail, out color);
                var row = new Grid();
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(60) });
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(90) });
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                var date = Ui.Text(i == 0 ? "今天" : ShortDay(d.day), 14, Ui.Ink2);
                date.FontFamily = Ui.NumFont;
                var w = Ui.Text(word, 14, color);
                w.FontWeight = FontWeights.Medium;
                var det = Ui.Sub(detail);
                Grid.SetColumn(w, 1);
                Grid.SetColumn(det, 2);
                row.Children.Add(date);
                row.Children.Add(w);
                row.Children.Add(det);
                list.Children.Add(new Border { Padding = new Thickness(0, 12, 0, 12), Child = row, BorderBrush = Ui.Line,
                    BorderThickness = new Thickness(0, 0, 0, i == ordered.Length - 1 ? 0 : 1) });
            }
            var card = Ui.CardBox(list);
            card.Padding = new Thickness(20, 4, 20, 4);
            page.Children.Add(card);

            if (!String.IsNullOrWhiteSpace(historyReport))
            {
                var report = new TextBox { Text = historyReport, IsReadOnly = true, TextWrapping = TextWrapping.Wrap,
                    Background = Brushes.Transparent, Foreground = Ui.Ink2, BorderThickness = new Thickness(0),
                    FontFamily = Theme.UiFont, FontSize = 13 };
                page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("详细记录"), report)));
            }
            return page;
        }

        private static void DayWords(DayEntry d, bool today, out string word, out string detail, out Brush color)
        {
            switch (d.status)
            {
                case "done":
                    word = "已完成"; color = Ui.Acc;
                    detail = String.IsNullOrEmpty(d.finished_at) ? "日常都做完了" : d.finished_at + " 完成";
                    break;
                case "done_partial":
                    word = "作战跳过"; color = Ui.Warn;
                    detail = (String.IsNullOrEmpty(d.finished_at) ? "" : d.finished_at + " 完成 · ") + (d.warning ?? "");
                    break;
                case "login":
                    word = "等登录"; color = Ui.Warn; detail = "在等你登录游戏";
                    break;
                case "running":
                    word = "进行中"; color = Ui.Acc; detail = "正在运行";
                    break;
                case "failed":
                    word = "没清完"; color = Ui.Err; detail = "卡在了一步，可以在首页重试";
                    break;
                default:
                    word = "未运行"; color = Ui.Ink2; detail = today ? "还没运行" : "这天没有运行";
                    break;
            }
        }

        // ==================== 设置 ====================
        private UIElement PrefsPage()
        {
            var page = Ui.Stack(18, Ui.Stack(4, Ui.H1("设置"), Ui.Sub("首次使用时会自动检测，一般不用改。")));
            Device device = devicesBox.SelectedItem as Device;
            int? index = CurrentIndex() ?? chosenInstance;
            string emu = !File.Exists(ConfigPath) ? "还没设置" : EmulatorMissing() ? "找不到 MuMu（之前在 " + mumuBox.Text + "）"
                : (device != null && !String.IsNullOrWhiteSpace(device.name) ? device.name + " · " : "MuMu · ") +
                  (index.HasValue ? "实例 " + index.Value.ToString(CultureInfo.InvariantCulture) : "");
            string version = Assembly.GetExecutingAssembly().GetName().Version.ToString(3);
            var list = Ui.Stack(0,
                PrefRow("模拟器", emu, EmulatorMissing() ? Ui.Err : null, "更换", () => ChangeEmulatorClick(), true),
                PrefRow("游戏", "明日方舟 官服 · 清日常前自动检查更新", null, null, null, true),
                PrefRow("MAA", "清日常前自动更新", null, null, null, true),
                PrefRow("启动器", "v" + version + (updateReady ? " · 新版本已下载，空闲时自动安装" : " · 有新版本时自动安装"), null, null, null, true),
                PrefRow("高级", "目录、模拟器、运行日志、停止自动运行", null, "打开", () => Go("advanced"), false));
            var card = Ui.CardBox(list);
            card.Padding = new Thickness(20, 4, 20, 4);
            page.Children.Add(card);
            return page;
        }

        private UIElement PrefRow(string label, string value, Brush color, string button, Action onClick, bool line)
        {
            var row = new Grid { MinHeight = 36 };
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(72) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var l = Ui.Sub(label);
            l.VerticalAlignment = VerticalAlignment.Center;
            var v = Ui.Text(value, 14, color ?? Ui.Ink);
            v.VerticalAlignment = VerticalAlignment.Center;
            v.Margin = new Thickness(16, 0, 16, 0);
            Grid.SetColumn(v, 1);
            row.Children.Add(l);
            row.Children.Add(v);
            if (button != null)
            {
                var b = new UiButton(button, ButtonKind.Normal, true, false, onClick) { IsEnabled = !busy };
                Grid.SetColumn(b, 2);
                row.Children.Add(b);
            }
            return new Border { Padding = new Thickness(0, 12, 0, 12), Child = row, BorderBrush = Ui.Line,
                BorderThickness = new Thickness(0, 0, 0, line ? 1 : 0) };
        }

        private UIElement AdvancedPage()
        {
            var page = Ui.Stack(18, Ui.Stack(6, new UiButton("‹ 设置", ButtonKind.Normal, true, false, () => Go("prefs")),
                Ui.H1("高级"), Ui.Sub("出问题时排查用。不清楚的项保持默认。")));

            Device device = devicesBox.SelectedItem as Device;
            int? index = CurrentIndex() ?? chosenInstance;
            string emu = index.HasValue ? (device != null && !String.IsNullOrWhiteSpace(device.name) ? device.name + " · " : "") +
                "实例 " + index.Value.ToString(CultureInfo.InvariantCulture) : "还没选";
            var where = Ui.Stack(12, Ui.H3("位置"),
                PathRow("MAA 目录", maaBox, "选择 MAA 目录"),
                PathRow("MuMu 目录", mumuBox, "选择 MuMu 目录（nx_main）"),
                PathRow("模拟器", Ui.Text(emu, 14, Ui.Ink), null),
                Ui.Row(new UiButton("自动检测", ButtonKind.Normal, false, false, () => RedetectClick()) { IsEnabled = !busy },
                       new UiButton("换一个模拟器", ButtonKind.Normal, false, false, () => ChangeEmulatorClick()) { IsEnabled = !busy },
                       new UiButton("保存", ButtonKind.Primary, false, false, SaveFieldsClick) { IsEnabled = !busy },
                       new UiButton("打开日志目录", ButtonKind.Normal, false, false, OpenLogDirectory)));
            page.Children.Add(Ui.CardBox(where));
            page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("运行日志"), outputBox)));

            var stopRow = new DockPanel();
            var stop = new UiButton("停止自动运行", ButtonKind.Danger, false, false, () => SetSchedule("off")) {
                IsEnabled = !busy && CurrentScheduleChoice() != "off" };
            stop.VerticalAlignment = VerticalAlignment.Center;
            DockPanel.SetDock(stop, Dock.Right);
            stopRow.Children.Add(stop);
            stopRow.Children.Add(Ui.Stack(4, Ui.H3("停止自动运行"), Ui.Sub("取消开机或定时运行，保留设置和记录，随时可以在「日常」里重新开启。")));
            page.Children.Add(Ui.CardBox(Ui.Stack(0, stopRow), "err"));
            return page;
        }

        private UIElement PathRow(string label, UIElement field, string pickTitle)
        {
            var row = new Grid();
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(88) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var l = Ui.Sub(label);
            l.VerticalAlignment = VerticalAlignment.Center;
            row.Children.Add(l);
            Grid.SetColumn(field, 1);
            row.Children.Add(field);
            var box = field as TextBox;
            if (box != null && pickTitle != null)
            {
                var browse = new UiButton("浏览…", ButtonKind.Normal, false, false, () => {
                    string picked = FolderPicker.Pick(this, pickTitle, box.Text);
                    if (picked != null) box.Text = picked;
                }) { Margin = new Thickness(10, 0, 0, 0), IsEnabled = !busy };
                Grid.SetColumn(browse, 2);
                row.Children.Add(browse);
            }
            return row;
        }
    }
}
