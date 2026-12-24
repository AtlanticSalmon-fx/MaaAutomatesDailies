using System;
using System.Globalization;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace MaaAutomatesDailies
{
    // 集成战略 and 生息演算: pick a theme and a way to farm, then start a one-off run.
    // MAA picks the squad, roles and core operator; the emulator stays on afterwards.
    internal sealed partial class LauncherWindow
    {
        // Same codes and names as run_daily.ROGUE_THEMES, newest first.
        private static readonly string[][] RogueThemes = {
            new[] { "BlackFlow", "黑流树海" }, new[] { "JieGarden", "岁的界园志异" }, new[] { "Sarkaz", "萨卡兹的无终奇语" },
            new[] { "Sami", "探索者的银凇止境" }, new[] { "Mizuki", "水月与深蓝之树" }, new[] { "Phantom", "傀影与猩红孤钻" }
        };
        private static readonly string[][] RogueModes = {
            new[] { "0", "刷等级", "尽量往深处打，攒经验和蚀刻章" },
            new[] { "1", "刷源石锭", "第一层投资后就退出，存满自动停" },
            new[] { "4", "凹开局", "反复开局，等到想要的开局奖励" }
        };
        private static readonly string[][] ReclaimModes = {
            new[] { "0", "进出关卡", "反复进出关卡拿点数，最稳" },
            new[] { "1", "做道具", "反复制作荧光棒拿点数，更快" }
        };
        private static readonly int[] ReclaimMinutes = { 60, 120, 240 };

        private RogueOptions rogue = new RogueOptions();
        private ReclaimOptions reclaim = new ReclaimOptions();

        private static string RogueThemeName(string code)
        {
            var t = RogueThemes.FirstOrDefault(x => x[0] == code);
            return t != null ? t[1] : code;
        }

        private static string ModeName(string[][] modes, int mode)
        {
            var m = modes.FirstOrDefault(x => x[0] == mode.ToString(CultureInfo.InvariantCulture));
            return m != null ? m[1] : "";
        }

        private string RogueTitle()
        {
            return RogueThemeName(rogue.theme) + " · " + ModeName(RogueModes, rogue.mode) + " · " + rogue.runs + " 局";
        }

        private string ReclaimTitle()
        {
            return "沙洲遗闻 · " + ModeName(ReclaimModes, reclaim.mode) + " · " + (reclaim.minutes / 60) + " 小时";
        }

        // Keep the choices even when the paths are not set up yet; the run itself will say what is missing.
        private void SavePlayChoices()
        {
            try { SaveConfig(); }
            catch (Exception) { }
        }

        private void StartRogue()
        {
            rogue.used = true;
            SavePlayChoices();
            RunTask("集成战略 " + RogueTitle(), () => RunOneOff("--rogue", rogue.theme,
                "--mode", rogue.mode.ToString(CultureInfo.InvariantCulture),
                "--runs", rogue.runs.ToString(CultureInfo.InvariantCulture)));
        }

        private void StartReclaim()
        {
            SavePlayChoices();
            RunTask("生息演算 " + ReclaimTitle(), () => RunOneOff("--reclaim", reclaim.mode.ToString(CultureInfo.InvariantCulture),
                "--minutes", reclaim.minutes.ToString(CultureInfo.InvariantCulture)));
        }

        private static UniformGrid SegGrid(int columns)
        {
            return new UniformGrid { Columns = columns };
        }

        private static Seg GridSeg(Seg seg)
        {
            seg.Margin = new Thickness(0, 0, 10, 10);
            return seg;
        }

        // ==================== 集成战略 ====================
        private UIElement RoguePage()
        {
            var page = Ui.Stack(18, Ui.Stack(4, Ui.H1("集成战略"),
                Ui.Sub("选主题和玩法，按 MAA 默认的分队和阵容自动打。打完模拟器不关。")));

            var themes = SegGrid(3);
            foreach (var t in RogueThemes)
            {
                string code = t[0];
                themes.Children.Add(GridSeg(new Seg(t[1], null, rogue.theme == code, () => { rogue.theme = code; Render(); })));
            }
            page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("打哪个主题"), themes)));

            var modes = SegGrid(3);
            foreach (var m in RogueModes)
            {
                int mode = Int32.Parse(m[0], CultureInfo.InvariantCulture);
                modes.Children.Add(GridSeg(new Seg(m[1], m[2], rogue.mode == mode, () => { rogue.mode = mode; Render(); }, true)));
            }
            var runs = LabeledRow("局数", Stepper("局数", "局", () => rogue.runs, v => rogue.runs = Math.Max(1, Math.Min(99, v))),
                Ui.Lbl("打满这些局就停，最长跑 12 小时；一局大约 20–40 分钟"));
            page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("怎么打"), modes, runs)));

            var go = new UiButton("开始集成战略", ButtonKind.Primary, false, true, StartRogue) { IsEnabled = CanStart };
            var hint = Ui.Sub("首页会记住这次的选择，下次一键开始。");
            hint.VerticalAlignment = VerticalAlignment.Center;
            page.Children.Add(Ui.Row(go, hint));
            return page;
        }

        // ==================== 生息演算 ====================
        private UIElement ReclaimPage()
        {
            var page = Ui.Stack(18, Ui.Stack(4, Ui.H1("生息演算"),
                Ui.Sub("在「沙洲遗闻」刷点数换奖励，到时间自动停。打完模拟器不关。")));

            var modes = SegGrid(2);
            foreach (var m in ReclaimModes)
            {
                int mode = Int32.Parse(m[0], CultureInfo.InvariantCulture);
                modes.Children.Add(GridSeg(new Seg(m[1], m[2], reclaim.mode == mode, () => { reclaim.mode = mode; Render(); }, true)));
            }
            page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("怎么刷"), modes)));

            var lengths = SegGrid(3);
            foreach (int minutes in ReclaimMinutes)
            {
                int m = minutes;
                lengths.Children.Add(GridSeg(new Seg((m / 60) + " 小时", null, reclaim.minutes == m, () => { reclaim.minutes = m; Render(); })));
            }
            page.Children.Add(Ui.CardBox(Ui.Stack(12, Ui.H3("刷多久"), lengths)));

            var go = new UiButton("开始生息演算", ButtonKind.Primary, false, true, StartReclaim) { IsEnabled = CanStart };
            page.Children.Add(Ui.Row(go));
            return page;
        }
    }
}
