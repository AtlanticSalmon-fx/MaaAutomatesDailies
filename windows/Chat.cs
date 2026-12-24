using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;

namespace MaaAutomatesDailies
{
    // The assistant under every page. agent/cli.py runs as one long-lived process:
    // a JSON line in per message, JSON lines out. Runs it asks for go through the same
    // one-off runs as the page buttons, so progress, stopping and history work as usual.
    internal sealed partial class LauncherWindow
    {
        private sealed class ChatMessage
        {
            internal string Kind = "msg";   // msg, task (a run card) or ask (a 确定 / 取消 card).
            internal bool Me;
            internal string Text;
            internal DateTime Time = DateTime.Now;
            internal string ConfirmId;      // ask: set while the player still has to answer.
            internal string Answer;         // ask: yes, no or expired once answered.
            internal string State;          // task: run, ok, fail or stop.
            internal string Detail;         // task: the result line once done.
            internal int Step;              // task: StepKeys index reached.
            internal int Percent;           // task: overall progress, kept when it ends.
            internal DateTime Ended;
            internal UiButton StopButton;   // task: kept across rebuilds so a press is not lost.
            internal UIElement View;        // Its element in the open log, if any.
        }

        private const string ChatGreeting = "想做什么直接说，或者点下面的按钮。比如“刷1-7用完理智”“打5局萨卡兹”。";
        private const string ChatNote = "常用说法在本机处理，没听懂的会发到 mad.kalts.it 交给模型理解";
        private static readonly Regex ChatYes = new Regex(@"^(?:好|好的|好啊|行|可以|确定|确认|嗯|对|是|没问题|ok|yes|y)[!！。.~啊吧的呀]*$", RegexOptions.IgnoreCase);
        private static readonly Regex ChatNo = new Regex(@"^(?:算了|不用了?|不要了?|取消|不了|别了|no|n)[!！。.~啊吧的呀]*$", RegexOptions.IgnoreCase);
        private static readonly SolidColorBrush ChatOkInk = ChatBrush(0x5B, 0xC9, 0x8A);
        private static readonly SolidColorBrush ChatOkBg = ChatBrush(0x17, 0x3B, 0x27);

        private readonly List<ChatMessage> chatMessages = new List<ChatMessage>();
        private readonly TextBox chatBox = new TextBox();
        private readonly TextBlock chatHint = Ui.Text("想做什么直接说，比如“刷1-7用完理智”“今天日常做完了吗”", 14, Ui.Ink3);
        private readonly Grid chatField = new Grid();
        private readonly List<string> chatSent = new List<string>();  // For ↑ / ↓ in the input box.
        private int chatRecall = -1;
        private Process chatProcess;
        private bool chatOpen;
        private int chatUnread;         // Assistant messages that came while the chat was collapsed.
        private bool chatThinking;      // The model is being asked; shows the three dots.
        private bool chatRunPending;    // The run being started now was asked for in the chat.
        private bool lastRunStopped;    // Set by Execute: the last run ended because it was stopped.
        private bool lastRunNotDone;
        private ChatMessage chatTask;   // The run card that follows the progress right now.
        private const double ChatSheetMaxHeight = 420;
        private ContentControl chatSheetHost;  // Over the bottom of the page, just above the input bar.
        private FrameworkElement chatDock;     // The input bar; Shell sets it. Clicks elsewhere close the log.
        private StackPanel chatList;    // The open chat's items, built by RenderChat.
        private int chatListCount;      // Messages chatList shows.
        private string chatStamp;       // The last time line shown in chatList.
        private int chatPrevMe = -1;    // Who wrote the last bubble in chatList (1 me, 0 assistant), -1 after a card.
        private ScrollViewer chatLog;
        private Border chatPeek;        // Collapsed: one line with the assistant's latest message.
        private TextBlock chatPeekText;
        private System.Windows.Shapes.Ellipse chatPeekDot;
        private UiButton chatStopChip;
        private UiButton chatSend;
        private Border chatSlash;       // The “/” key hint in the empty box.
        private Border chatCard;        // The input box frame; cyan while it has focus.
        private Border chatThinkingBubble;
        private static bool smokeTest;  // Off-screen smoke test: never start Python.

        private static SolidColorBrush ChatBrush(byte r, byte g, byte b)
        {
            var brush = new SolidColorBrush(Color.FromRgb(r, g, b));
            brush.Freeze();
            return brush;
        }

        private void InitChat()
        {
            chatMessages.Add(new ChatMessage { Text = ChatGreeting });
            Ui.StyleField(chatBox);
            chatBox.BorderThickness = new Thickness(0);
            chatBox.Background = Brushes.Transparent;
            chatBox.VerticalContentAlignment = VerticalAlignment.Center;
            System.Windows.Automation.AutomationProperties.SetName(chatBox, "想做什么直接说");
            chatHint.IsHitTestVisible = false;
            chatHint.VerticalAlignment = VerticalAlignment.Center;
            chatHint.TextWrapping = TextWrapping.NoWrap;
            chatHint.TextTrimming = TextTrimming.CharacterEllipsis;
            chatHint.Margin = new Thickness(10, 0, 34, 0);
            chatSlash = new Border {
                BorderBrush = Ui.Line2, BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(5),
                Padding = new Thickness(6, 0, 6, 1), Margin = new Thickness(0, 0, 6, 0), IsHitTestVisible = false,
                HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center,
                Child = Ui.Text("/", 12, Ui.Ink3)
            };
            chatField.Children.Add(chatBox);
            chatField.Children.Add(chatHint);
            chatField.Children.Add(chatSlash);
            chatBox.TextChanged += delegate { UpdateChatField(); };
            chatBox.GotKeyboardFocus += delegate { OpenChat(); UpdateChatField(); };
            chatBox.LostKeyboardFocus += delegate { UpdateChatField(); };
            chatBox.PreviewKeyDown += ChatBoxKey;
            // A click while the box already has focus (after Esc or a click outside) gives no focus event.
            chatField.PreviewMouseLeftButtonDown += delegate { OpenChat(); };
            PreviewKeyDown += ChatWindowKey;
            PreviewMouseLeftButtonDown += ChatWindowClick;
        }

        private void UpdateChatField()
        {
            bool empty = chatBox.Text.Length == 0;
            chatHint.Visibility = empty ? Visibility.Visible : Visibility.Collapsed;
            chatSlash.Visibility = empty && !chatBox.IsKeyboardFocused ? Visibility.Visible : Visibility.Collapsed;
            if (chatSend != null) chatSend.IsEnabled = chatBox.Text.Trim().Length > 0;
            if (chatCard != null) chatCard.BorderBrush = chatBox.IsKeyboardFocused ? Ui.Acc : Ui.Line;
        }

        private void ChatBoxKey(object sender, KeyEventArgs e)
        {
            if (e.Key == Key.Enter) { e.Handled = true; if (!e.IsRepeat) SendChat(); }  // Holding it down must not answer 确定.
            else if (e.Key == Key.Up && chatSent.Count > 0 && (chatBox.Text.Length == 0 || chatRecall >= 0))
            {
                e.Handled = true;
                chatRecall = chatRecall < 0 ? chatSent.Count - 1 : Math.Max(0, chatRecall - 1);
                SetChatText(chatSent[chatRecall]);
            }
            else if (e.Key == Key.Down && chatRecall >= 0)
            {
                e.Handled = true;
                chatRecall++;
                if (chatRecall >= chatSent.Count) { chatRecall = -1; SetChatText(""); }
                else SetChatText(chatSent[chatRecall]);
            }
        }

        private void SetChatText(string text)
        {
            chatBox.Text = text;
            chatBox.CaretIndex = text.Length;
        }

        // Esc closes the log from anywhere; “/” jumps to the input box when no other box is typed in.
        private void ChatWindowKey(object sender, KeyEventArgs e)
        {
            if (setupChatActive || closing || chatSheetHost == null) return;
            if (e.Key == Key.Escape && chatOpen)
            {
                e.Handled = true;
                CloseChat();
                if (chatBox.IsKeyboardFocused) Keyboard.ClearFocus();
            }
            else if ((e.Key == Key.OemQuestion || e.Key == Key.Divide) && Keyboard.Modifiers == ModifierKeys.None &&
                     !(Keyboard.FocusedElement is TextBoxBase) && !(Keyboard.FocusedElement is PasswordBox))
            {
                e.Handled = true;
                OpenChat();
                FocusChat();
            }
        }

        // A click anywhere outside the log and the input bar closes the log; the click still goes through.
        private void ChatWindowClick(object sender, MouseButtonEventArgs e)
        {
            if (!chatOpen || setupChatActive || chatSheetHost == null) return;
            var source = e.OriginalSource as DependencyObject;
            if (Inside(source, chatDock) || Inside(source, chatSheetHost)) return;
            CloseChat();
        }

        private static bool Inside(DependencyObject d, DependencyObject root)
        {
            if (root == null) return false;
            while (d != null)
            {
                if (d == root) return true;
                d = d is Visual ? VisualTreeHelper.GetParent(d) : LogicalTreeHelper.GetParent(d);
            }
            return false;
        }

        private void OpenChat()
        {
            PrestartChat();
            if (chatOpen) return;
            chatOpen = true;
            chatUnread = 0;
            RenderChat();
            FocusChat();
        }

        // Python takes a few seconds to start, so the assistant starts when the box is opened,
        // not when the first sentence is sent. Errors show up when a sentence is sent.
        private void PrestartChat()
        {
            if (smokeTest || closing || (chatProcess != null && !chatProcess.HasExited)) return;
            Dispatcher.BeginInvoke((Action)(() => {
                if (closing || (chatProcess != null && !chatProcess.HasExited)) return;
                try { StartChat(); } catch (Exception) { }
            }), System.Windows.Threading.DispatcherPriority.Background);
        }

        private void FocusChat()
        {
            Dispatcher.BeginInvoke((Action)(() => { if (!closing) chatBox.Focus(); }),
                System.Windows.Threading.DispatcherPriority.Loaded);
        }

        // The input bar fixed under every page (Shell puts it in the window's bottom row). Built once.
        private UIElement BuildChatDock()
        {
            chatPeekText = Ui.Text("", 13, Ui.Ink2);
            chatPeekText.TextWrapping = TextWrapping.NoWrap;
            chatPeekText.TextTrimming = TextTrimming.CharacterEllipsis;
            chatPeekText.VerticalAlignment = VerticalAlignment.Center;
            chatPeekDot = new System.Windows.Shapes.Ellipse {
                Width = 8, Height = 8, Fill = Ui.Acc, Margin = new Thickness(0, 0, 8, 0), VerticalAlignment = VerticalAlignment.Center
            };
            var peekRow = new DockPanel();
            DockPanel.SetDock(chatPeekDot, Dock.Left);
            peekRow.Children.Add(chatPeekDot);
            peekRow.Children.Add(chatPeekText);
            chatPeek = new Border {
                Background = Brushes.Transparent, Cursor = Cursors.Hand, Padding = new Thickness(2, 0, 0, 0),
                Margin = new Thickness(0, 0, 0, 8), Tag = "keep-margin", Child = peekRow
            };
            System.Windows.Automation.AutomationProperties.SetName(chatPeek, "展开对话");
            chatPeek.MouseEnter += delegate { chatPeekText.Foreground = Ui.Ink; };
            chatPeek.MouseLeave += delegate { chatPeekText.Foreground = Ui.Ink2; };
            chatPeek.MouseLeftButtonUp += delegate { OpenChat(); };

            var chips = new WrapPanel { Margin = new Thickness(0, 0, 0, 8), Tag = "keep-margin" };
            chips.Children.Add(Chip("清日常", "帮我清日常", ButtonKind.Normal));
            chips.Children.Add(Chip("刷图", "刷1-7用完理智", ButtonKind.Normal));
            chips.Children.Add(Chip("查状态", "今天日常做完了吗", ButtonKind.Normal));
            chatStopChip = Chip("停止", "停", ButtonKind.Danger);
            chips.Children.Add(chatStopChip);

            chatSend = new UiButton("发送", ButtonKind.Primary, false, false, SendChat);
            DockPanel.SetDock(chatSend, Dock.Right);
            chatSend.Margin = new Thickness(8, 0, 0, 0);
            var row = new DockPanel();
            row.Children.Add(chatSend);
            row.Children.Add(chatField);
            chatCard = Ui.CardBox(Ui.Stack(0, row), "", 8);
            UpdateChatField();
            return Ui.Stack(0, chatPeek, chips, chatCard);
        }

        // A common request one click away: it is sent as if it was typed.
        private UiButton Chip(string label, string say, ButtonKind kind)
        {
            var chip = new UiButton(label, kind, true, false, () => { SendChatText(say); FocusChat(); });
            chip.MinHeight = 30;
            chip.Padding = new Thickness(12, 3, 12, 3);
            chip.CornerRadius = new CornerRadius(15);
            chip.Margin = new Thickness(0, 0, 6, 0);
            return chip;
        }

        // Shows the chat as it should be: the log opened upward over the page, or just the input bar.
        // Cheap when nothing changed, so Render() calls it too.
        private void RenderChat()
        {
            if (chatSheetHost == null || closing) return;
            UpdatePeek();
            UpdateChatChips();
            mainScroll.Opacity = chatOpen ? 0.55 : 1.0;
            if (!chatOpen)
            {
                chatSheetHost.Content = null;
                chatList = null;
                chatLog = null;
                chatThinkingBubble = null;
                foreach (var m in chatMessages) m.View = null;
                return;
            }
            if (chatList != null && chatListCount == chatMessages.Count) return;

            chatList = Ui.Stack(6);
            chatStamp = null;
            chatPrevMe = -1;
            chatThinkingBubble = null;
            var note = Ui.Text(ChatNote, 12, Ui.Ink3);
            note.HorizontalAlignment = HorizontalAlignment.Center;
            note.TextAlignment = TextAlignment.Center;
            chatList.Children.Add(note);
            foreach (var m in chatMessages) AppendItem(m);
            chatListCount = chatMessages.Count;
            if (chatThinking) ShowThinkingBubble();
            var log = new ScrollViewer { VerticalScrollBarVisibility = ScrollBarVisibility.Visible,
                HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Content = chatList, Focusable = false };
            log.Loaded += delegate { log.ScrollToBottom(); };
            chatLog = log;

            // The handle on top closes the log, like Esc or a click on the page.
            var handle = new Border { Width = 36, Height = 4, CornerRadius = new CornerRadius(2), Background = Ui.Line2,
                HorizontalAlignment = HorizontalAlignment.Center };
            var grab = new Border { Background = Brushes.Transparent, Cursor = Cursors.Hand, Padding = new Thickness(0, 4, 0, 8),
                Child = handle, ToolTip = "收起（Esc）" };
            System.Windows.Automation.AutomationProperties.SetName(grab, "收起对话");
            grab.MouseLeftButtonUp += delegate { CloseChat(); };
            var body = new DockPanel();
            DockPanel.SetDock(grab, Dock.Top);
            body.Children.Add(grab);
            body.Children.Add(log);
            chatSheetHost.Content = new Border {
                Background = Ui.Card, BorderBrush = Ui.Line, BorderThickness = new Thickness(1, 1, 1, 0),
                CornerRadius = new CornerRadius(12, 12, 0, 0), Padding = new Thickness(16, 4, 16, 12),
                MaxHeight = ChatSheetMaxHeight, Child = body
            };
        }

        private void CloseChat()
        {
            chatOpen = false;
            RenderChat();
        }

        // Collapsed: the assistant's latest message, with a dot while there is something unread.
        private void UpdatePeek()
        {
            if (chatPeek == null) return;
            ChatMessage last = null;
            for (int i = chatMessages.Count - 1; i >= 0 && last == null; i--)
                if (!chatMessages[i].Me) last = chatMessages[i];
            chatPeekText.Text = last == null ? "" : "助手：" + PeekText(last).Replace("\n", " ");
            chatPeekDot.Visibility = chatUnread > 0 ? Visibility.Visible : Visibility.Collapsed;
            chatPeek.Visibility = !chatOpen && last != null ? Visibility.Visible : Visibility.Collapsed;
        }

        private string PeekText(ChatMessage m)
        {
            if (m.Kind == "ask") return m.ConfirmId != null ? "等你确定：" + m.Text : m.Text;
            if (m.Kind != "task") return m.Text;
            if (m.State == "run")
                return m.Text + " · " + (String.IsNullOrEmpty(currentProgressText) ? "正在" + StepNames[m.Step] : currentProgressText);
            return m.Text + " · " + (m.State == "ok" ? "完成" : m.State == "stop" ? "已停止" : m.State == "skip" ? "没开始" : "没做完");
        }

        private void UpdateChatChips()
        {
            if (chatStopChip != null) chatStopChip.Visibility = busy ? Visibility.Visible : Visibility.Collapsed;
        }

        private static Border Bubble(string text, bool me, bool cont)
        {
            var radius = me ? new CornerRadius(14, cont ? 4 : 14, 4, 14) : new CornerRadius(cont ? 4 : 14, 14, 14, 4);
            return new Border {
                Background = me ? Ui.Acc : Ui.Card2, BorderBrush = me ? Ui.Acc : Ui.Line2, BorderThickness = new Thickness(1),
                CornerRadius = radius, Padding = new Thickness(12, 8, 12, 8), MaxWidth = 560,
                Child = Ui.Text(text, 14, me ? Ui.OnAcc : Ui.Ink),
                HorizontalAlignment = me ? HorizontalAlignment.Right : HorizontalAlignment.Left
            };
        }

        private static Border Badge(string text, Brush ink, Brush bg)
        {
            return new Border { Background = bg, CornerRadius = new CornerRadius(9), Padding = new Thickness(8, 1, 8, 2),
                VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0), Child = Ui.Text(text, 12, ink) };
        }

        private static Border ItemCard(UIElement body, Brush line)
        {
            return new Border { Background = Ui.Bg, BorderBrush = line, BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(12), Padding = new Thickness(14, 12, 14, 12), MaxWidth = 520,
                HorizontalAlignment = HorizontalAlignment.Left, Child = body };
        }

        private static string Minutes(TimeSpan span)
        {
            return span.TotalMinutes < 1 ? "不到 1 分钟" : ((int)Math.Ceiling(span.TotalMinutes)).ToString(CultureInfo.InvariantCulture) + " 分钟";
        }

        // A run asked for here: its steps and progress while it runs, its result in the same place after.
        private UIElement TaskCard(ChatMessage m)
        {
            bool run = m.State == "run";
            Border badge = run ? Badge("进行中", Ui.AccInk, Ui.AccSoft)
                : m.State == "ok" ? Badge("完成", ChatOkInk, ChatOkBg)
                : m.State == "stop" ? Badge("已停止", Ui.WarnInk, Ui.WarnBg)
                : m.State == "skip" ? Badge("没开始", Ui.WarnInk, Ui.WarnBg)
                : Badge("没做完", Ui.Err, Ui.ErrBg);
            var head = new DockPanel();
            DockPanel.SetDock(badge, Dock.Right);
            head.Children.Add(badge);
            head.Children.Add(Ui.Text(m.Text, 14, Ui.Ink, true));

            var bar = new ThinBar();
            bar.Set(m.State == "ok" ? 100 : m.Percent);

            var steps = new WrapPanel();
            int reached = m.State == "ok" ? StepNames.Length : m.Step;
            for (int i = 0; i < StepNames.Length; i++)
            {
                bool done = i < reached, now = run && i == reached;
                steps.Children.Add(new Border {
                    Background = now ? Ui.AccSoft : Ui.Card2, CornerRadius = new CornerRadius(9),
                    Padding = new Thickness(8, 1, 8, 2), Margin = new Thickness(0, 0, 6, 4),
                    Child = Ui.Text((done ? "✓ " : "") + StepNames[i], 12, done ? ChatOkInk : now ? Ui.AccInk : Ui.Ink3)
                });
            }

            UIElement foot;
            if (run)
            {
                string label = String.IsNullOrEmpty(currentProgressText) ? StepNames[m.Step] + "…" : currentProgressText;
                if (!String.IsNullOrEmpty(currentSubReadout)) label += " · " + currentSubReadout;
                label += " · 已用 " + Minutes(DateTime.Now - m.Time);
                if (m.StopButton == null)
                {
                    m.StopButton = new UiButton("停止", ButtonKind.Danger, true, false, StopRun);
                    m.StopButton.MinHeight = 30;
                    m.StopButton.Padding = new Thickness(12, 3, 12, 3);
                }
                var old = m.StopButton.Parent as Panel;
                if (old != null) old.Children.Remove(m.StopButton);
                m.StopButton.IsEnabled = !stopping;
                m.StopButton.Margin = new Thickness(8, 0, 0, 0);
                var row = new DockPanel();
                DockPanel.SetDock(m.StopButton, Dock.Right);
                row.Children.Add(m.StopButton);
                var text = Ui.Lbl(label);
                text.VerticalAlignment = VerticalAlignment.Center;
                row.Children.Add(text);
                foot = row;
            }
            else if (m.State == "ok")
                foot = Ui.Lbl("用时 " + Minutes(m.Ended - m.Time) + (String.IsNullOrEmpty(m.Detail) ? "" : " · " + m.Detail));
            else if (m.State == "stop")
                foot = Ui.Lbl("停在“" + StepNames[Math.Min(m.Step, StepNames.Length - 1)] + "”，前面做完的都保留了。");
            else if (m.State == "skip")
                foot = Ui.Lbl(m.Detail);
            else
                foot = Ui.Lbl("没做完，详情看首页的状态。");
            return ItemCard(Ui.Stack(8, head, bar, steps, foot), Ui.Line2);
        }

        // A run that uses 理智药 or 源石 asks first. Enter in the empty box is 确定.
        private UIElement AskCard(ChatMessage m)
        {
            var head = new DockPanel();
            if (m.ConfirmId == null)
            {
                Border badge = m.Answer == "yes" ? Badge("已确定", ChatOkInk, ChatOkBg)
                    : m.Answer == "no" ? Badge("已取消", Ui.WarnInk, Ui.WarnBg) : Badge("已作废", Ui.Ink3, Ui.Card2);
                DockPanel.SetDock(badge, Dock.Right);
                head.Children.Add(badge);
                head.Children.Add(Ui.Text(m.Text, 14, Ui.Ink2));
                return ItemCard(head, Ui.Line2);
            }
            string id = m.ConfirmId;
            var yes = new UiButton("确定 ↵", ButtonKind.Primary, true, false, () => AnswerConfirm(id, true));
            var no = new UiButton("取消", ButtonKind.Normal, true, false, () => AnswerConfirm(id, false));
            yes.MinHeight = no.MinHeight = 30;
            yes.Padding = no.Padding = new Thickness(12, 3, 12, 3);
            yes.Margin = new Thickness(10, 0, 6, 0);
            var buttons = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            buttons.Children.Add(yes);
            buttons.Children.Add(no);
            DockPanel.SetDock(buttons, Dock.Right);
            head.Children.Add(buttons);
            var text = Ui.Text(m.Text, 14, Ui.Ink, true);
            text.VerticalAlignment = VerticalAlignment.Center;
            head.Children.Add(text);
            return ItemCard(Ui.Stack(6, head, Ui.Lbl("直接按回车也是确定。")), Ui.Warn);
        }

        private void AppendItem(ChatMessage m)
        {
            bool thinking = chatThinkingBubble != null;
            if (thinking) chatList.Children.Remove(chatThinkingBubble);
            string stamp = m.Time.ToString("H:mm", CultureInfo.InvariantCulture);
            if (stamp != chatStamp)
            {
                var time = Ui.Text(stamp, 12, Ui.Ink3);
                time.HorizontalAlignment = HorizontalAlignment.Center;
                chatList.Children.Add(time);
                chatStamp = stamp;
                chatPrevMe = -1;
            }
            UIElement view;
            if (m.Kind == "msg")
            {
                int who = m.Me ? 1 : 0;
                view = Bubble(m.Text, m.Me, chatPrevMe == who);
                chatPrevMe = who;
            }
            else
            {
                view = m.Kind == "task" ? TaskCard(m) : AskCard(m);
                chatPrevMe = -1;
            }
            m.View = view;
            chatList.Children.Add(view);
            if (thinking) chatList.Children.Add(chatThinkingBubble);
        }

        // Rebuilds one card in place, e.g. as its run moves on or once it is answered.
        private void RefreshItem(ChatMessage m)
        {
            if (ChatShown && m.View != null)
            {
                int i = chatList.Children.IndexOf(m.View);
                if (i >= 0)
                {
                    var view = m.Kind == "task" ? TaskCard(m) : m.Kind == "ask" ? AskCard(m) : m.View;
                    chatList.Children[i] = view;
                    m.View = view;
                }
            }
            UpdatePeek();
        }

        // The chat on screen right now, if there is one to add to.
        private bool ChatShown
        {
            get { return chatOpen && chatList != null && !setupChatActive; }
        }

        // Three bouncing dots while the model is asked.
        private void ShowThinkingBubble()
        {
            if (chatThinkingBubble != null) return;
            var dots = new StackPanel { Orientation = Orientation.Horizontal };
            for (int i = 0; i < 3; i++)
            {
                var dot = new System.Windows.Shapes.Ellipse { Width = 6, Height = 6, Fill = Ui.Ink3, Margin = new Thickness(i == 0 ? 0 : 4, 0, 0, 0) };
                var move = new TranslateTransform();
                dot.RenderTransform = move;
                var bounce = new DoubleAnimationUsingKeyFrames { RepeatBehavior = RepeatBehavior.Forever,
                    Duration = TimeSpan.FromSeconds(1), BeginTime = TimeSpan.FromMilliseconds(150 * i) };
                bounce.KeyFrames.Add(new LinearDoubleKeyFrame(0, KeyTime.FromTimeSpan(TimeSpan.Zero)));
                bounce.KeyFrames.Add(new LinearDoubleKeyFrame(-4, KeyTime.FromTimeSpan(TimeSpan.FromMilliseconds(300))));
                bounce.KeyFrames.Add(new LinearDoubleKeyFrame(0, KeyTime.FromTimeSpan(TimeSpan.FromMilliseconds(600))));
                bounce.KeyFrames.Add(new LinearDoubleKeyFrame(0, KeyTime.FromTimeSpan(TimeSpan.FromSeconds(1))));
                move.BeginAnimation(TranslateTransform.YProperty, bounce);
                dots.Children.Add(dot);
            }
            chatThinkingBubble = new Border { Background = Ui.Card2, BorderBrush = Ui.Line2, BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(14, 14, 14, 4), Padding = new Thickness(14, 12, 14, 10),
                HorizontalAlignment = HorizontalAlignment.Left, Child = dots };
            System.Windows.Automation.AutomationProperties.SetName(chatThinkingBubble, "正在想");
            chatList.Children.Add(chatThinkingBubble);
        }

        private void SetThinking(bool on)
        {
            chatThinking = on;
            if (!ChatShown) return;
            if (on)
            {
                ShowThinkingBubble();
                chatLog.ScrollToBottom();
            }
            else if (chatThinkingBubble != null)
            {
                chatList.Children.Remove(chatThinkingBubble);
                chatThinkingBubble = null;
            }
        }

        private void AddChat(bool me, string text, string confirmId = null)
        {
            if (String.IsNullOrEmpty(text)) return;
            AddChatItem(new ChatMessage { Kind = confirmId != null ? "ask" : "msg", Me = me, Text = text, ConfirmId = confirmId });
        }

        // Adds one item in place; only the chat changes, not the whole page.
        private void AddChatItem(ChatMessage message)
        {
            if (closing) return;
            if (!message.Me) SetThinking(false);
            chatMessages.Add(message);
            bool trimmed = chatMessages.Count > 60;
            if (trimmed) chatMessages.RemoveRange(1, chatMessages.Count - 60);
            if (!chatOpen && !message.Me) chatUnread++;
            if (ChatShown && !trimmed)
            {
                AppendItem(message);
                chatListCount = chatMessages.Count;
                chatLog.ScrollToBottom();
                UpdatePeek();
                return;
            }
            if (trimmed) chatList = null;
            RenderChat();
        }

        // RunTask: a run card when the run was asked for here or the chat is open.
        private ChatMessage StartChatTask(string title)
        {
            var m = new ChatMessage { Kind = "task", Text = title, State = "run" };
            chatTask = m;
            AddChatItem(m);
            UpdateChatChips();
            return m;
        }

        private void FinishChatTask(ChatMessage m, bool ok)
        {
            if (chatTask == m) chatTask = null;
            m.State = ok ? "ok" : lastRunStopped ? "stop" : lastRunNotDone ? "skip" : "fail";
            m.Ended = DateTime.Now;
            if (ok || lastRunNotDone)
            {
                string line = (lastResult ?? "").Split('\n')[0].Trim();
                m.Detail = line.Length > 60 ? line.Substring(0, 60) + "…" : line;
            }
            if (!chatOpen) chatUnread++;
            RefreshItem(m);
            UpdateChatChips();
        }

        // UpdateRunCard calls this on every progress line.
        private void UpdateChatTask()
        {
            UpdateChatChips();
            var m = chatTask;
            if (m == null || m.State != "run") return;
            m.Step = Math.Max(0, Array.IndexOf(StepKeys, currentStep));
            int within = currentProgressPercent >= 0 ? currentProgressPercent : 45;
            m.Percent = (m.Step * 100 + within) / StepKeys.Length;
            RefreshItem(m);
        }

        private ChatMessage PendingAsk()
        {
            for (int i = chatMessages.Count - 1; i >= 0; i--)
                if (chatMessages[i].Kind == "ask" && chatMessages[i].ConfirmId != null) return chatMessages[i];
            return null;
        }

        private void SendChat()
        {
            string text = (chatBox.Text ?? "").Trim();
            if (text.Length == 0)
            {
                var ask = PendingAsk();
                if (ask != null) AnswerConfirm(ask.ConfirmId, true);
                return;
            }
            chatBox.Text = "";
            SendChatText(text);
            FocusChat();
        }

        private void SendChatText(string text)
        {
            chatSent.Add(text);
            if (chatSent.Count > 50) chatSent.RemoveAt(0);
            chatRecall = -1;
            // Typing instead of clicking answers an open 确定 / 取消 too: the agent reads 好 / 算了,
            // and anything else drops the question.
            var ask = PendingAsk();
            if (ask != null)
            {
                ask.Answer = ChatYes.IsMatch(text) ? "yes" : ChatNo.IsMatch(text) ? "no" : "expired";
                ask.ConfirmId = null;
                RefreshItem(ask);
            }
            if (!chatOpen)
            {
                chatOpen = true;
                chatUnread = 0;
                RenderChat();
            }
            AddChat(true, text);
            WriteChat(new Dictionary<string, object> { { "type", "user" }, { "text", text } });
        }

        private void AnswerConfirm(string id, bool accept)
        {
            foreach (var m in chatMessages)
            {
                if (m.ConfirmId != id) continue;
                m.ConfirmId = null;
                m.Answer = accept ? "yes" : "no";
                RefreshItem(m);
            }
            FocusChat();
            WriteChat(new Dictionary<string, object> { { "type", "confirm" }, { "id", id }, { "accept", accept } });
        }

        private void WriteChat(Dictionary<string, object> message)
        {
            try
            {
                if (chatProcess == null || chatProcess.HasExited) StartChat();
                byte[] line = new UTF8Encoding(false).GetBytes(json.Serialize(message) + "\n");
                chatProcess.StandardInput.BaseStream.Write(line, 0, line.Length);
                chatProcess.StandardInput.BaseStream.Flush();
            }
            catch (Exception ex)
            {
                StopChat();
                AddChat(false, "助手没能启动：" + ex.Message);
            }
        }

        private void StartChat()
        {
            StopChat();
            string script = System.IO.Path.Combine(AppFolder, "agent", "cli.py");
            if (!File.Exists(Python) || !File.Exists(script)) throw new FileNotFoundException("缺少助手程序，请重新安装。");
            var info = new ProcessStartInfo(Python, String.Join(" ", new[] { "-B", "-u", "-X", "utf8", script }.Select(Quote))) {
                WorkingDirectory = AppFolder, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            var process = Process.Start(info);
            chatProcess = process;
            process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) {
                if (!String.IsNullOrEmpty(e.Data)) Dispatcher.BeginInvoke((Action)(() => Append("助手：" + e.Data)));
            };
            process.BeginErrorReadLine();
            Task.Run(() => {
                string line;
                try
                {
                    while ((line = process.StandardOutput.ReadLine()) != null)
                    {
                        string received = line;
                        Dispatcher.BeginInvoke((Action)(() => OnChatLine(received)));
                    }
                }
                catch (Exception) { }
                Dispatcher.BeginInvoke((Action)(() => {
                    if (chatProcess != process) return;
                    chatProcess = null;
                    if (!closing) AddChat(false, "助手意外退出了，再说一次试试。");
                }));
            });
        }

        private void StopChat()
        {
            var process = chatProcess;
            chatProcess = null;
            if (process == null) return;
            try
            {
                process.StandardInput.BaseStream.Close();
                if (!process.WaitForExit(1000)) process.Kill();
            }
            catch (Exception) { }
            finally { process.Dispose(); }
        }

        private void OnChatLine(string line)
        {
            Dictionary<string, object> message;
            try { message = json.Deserialize<Dictionary<string, object>>(line); }
            catch (Exception) { return; }
            if (message == null || closing) return;
            object type;
            message.TryGetValue("type", out type);
            switch (type as string)
            {
                case "thinking":
                    SetThinking(true);
                    break;
                case "reply":
                    AddChat(false, ChatString(message, "text"));
                    break;
                case "confirm_request":
                    AddChat(false, ChatString(message, "text"), ChatString(message, "id"));
                    break;
                case "stop":
                    SetThinking(false);
                    if (busy && activeJob != null)
                    {
                        AddChat(false, "好的，正在停止当前任务。");
                        StopRunNow();
                    }
                    else AddChat(false, BackgroundRunning ? "现在是定时自动运行，我停不了它，得等它做完。" : "现在没有在跑的任务。");
                    break;
                case "run":
                    SetThinking(false);
                    object raw;
                    message.TryGetValue("args", out raw);
                    var list = raw as IEnumerable;
                    string[] args = list == null ? new string[0] : list.Cast<object>().Select(o => Convert.ToString(o)).ToArray();
                    StartChatRun(args, ChatString(message, "summary"));
                    break;
            }
        }

        // How a run asked for in the chat ended: ok, fail, stop or skip (it never started).
        private void ReportChatRun(string state, string detail)
        {
            if (chatProcess == null || chatProcess.HasExited) return;
            WriteChat(new Dictionary<string, object> { { "type", "result" }, { "state", state }, { "detail", detail ?? "" } });
        }

        private static string ChatString(Dictionary<string, object> message, string key)
        {
            object value;
            return message.TryGetValue(key, out value) && value != null ? Convert.ToString(value) : null;
        }

        private void StartChatRun(string[] args, string summary)
        {
            if (args.Length == 0 || args[0] != "run_daily.py") return;
            if (!CanStart)
            {
                string why = File.Exists(ConfigPath) ? "现在有别的事在做，等它结束再说一次。" : "还没设置好，先按引导选好模拟器。";
                AddChat(false, why);
                ReportChatRun("skip", why);
                return;
            }
            string[] rest = args.Skip(1).ToArray();
            chatRunPending = true;
            try
            {
                if (rest.Length == 0) { RunDailyClick(); return; }
                RememberChatChoice(rest);
                RunTask(String.IsNullOrEmpty(summary) ? "单次运行" : summary, () => RunOneOff(rest), false, rest.Contains("--confirm-sanity-items"));
            }
            finally { chatRunPending = false; }
        }

        // A 集成战略 / 生息演算 run from the chat becomes the home card's "last choice" too.
        private void RememberChatChoice(string[] args)
        {
            int i = Array.IndexOf(args, "--rogue");
            int j = Array.IndexOf(args, "--reclaim");
            if (i < 0 && j < 0) return;
            int value;
            if (i >= 0 && i + 1 < args.Length)
            {
                rogue.theme = args[i + 1];
                if (Int32.TryParse(ChatArg(args, "--mode"), out value)) rogue.mode = value;
                if (Int32.TryParse(ChatArg(args, "--runs"), out value)) rogue.runs = value;
                rogue.used = true;
            }
            if (j >= 0 && j + 1 < args.Length)
            {
                if (Int32.TryParse(args[j + 1], out value)) reclaim.mode = value;
                if (Int32.TryParse(ChatArg(args, "--minutes"), out value)) reclaim.minutes = value;
            }
            SavePlayChoices();
        }

        private static string ChatArg(string[] args, string name)
        {
            int i = Array.IndexOf(args, name);
            return i >= 0 && i + 1 < args.Length ? args[i + 1] : null;
        }
    }
}
