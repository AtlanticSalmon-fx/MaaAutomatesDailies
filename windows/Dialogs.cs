using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Shell;

namespace MaaAutomatesDailies
{
    // Modern Explorer folder picker via COM IFileOpenDialog + FOS_PICKFOLDERS (zero WinForms)
    internal static class FolderPicker
    {
        private const uint FOS_PICKFOLDERS = 0x00000020;
        private const uint FOS_FORCEFILESYSTEM = 0x00000040;
        private const uint FOS_PATHMUSTEXIST = 0x00000800;
        private const uint SIGDN_FILESYSPATH = 0x80058000;

        [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
        private class FileOpenDialogRCW { }

        [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IFileOpenDialog
        {
            [PreserveSig] int Show(IntPtr parent);
            void SetFileTypes(uint cFileTypes, IntPtr rgFilterSpec);
            void SetFileTypeIndex(uint iFileType);
            void GetFileTypeIndex(out uint piFileType);
            void Advise(IntPtr pfde, out uint pdwCookie);
            void Unadvise(uint dwCookie);
            void SetOptions(uint fos);
            void GetOptions(out uint pfos);
            void SetDefaultFolder(IShellItem psi);
            void SetFolder(IShellItem psi);
            void GetFolder(out IShellItem ppsi);
            void GetCurrentSelection(out IShellItem ppsi);
            void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string pszName);
            void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string pszName);
            void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string pszTitle);
            void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string pszText);
            void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string pszLabel);
            void GetResult(out IShellItem ppsi);
        }

        [ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IShellItem
        {
            void BindToHandler(IntPtr pbc, [MarshalAs(UnmanagedType.LPStruct)] Guid bhid, [MarshalAs(UnmanagedType.LPStruct)] Guid riid, out IntPtr ppv);
            void GetParent(out IShellItem ppsi);
            void GetDisplayName(uint sigdnName, [MarshalAs(UnmanagedType.LPWStr)] out string ppszName);
            void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
            void Compare(IShellItem psi, uint hint, out int piOrder);
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = true)]
        private static extern int SHCreateItemFromParsingName(
            [MarshalAs(UnmanagedType.LPWStr)] string pszPath,
            IntPtr pbc,
            [MarshalAs(UnmanagedType.LPStruct)] Guid riid,
            out IShellItem ppv);

        internal static string Pick(Window owner, string title, string initialPath)
        {
            var dialog = (IFileOpenDialog)new FileOpenDialogRCW();
            try
            {
                uint opts;
                dialog.GetOptions(out opts);
                dialog.SetOptions(opts | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST);
                if (!String.IsNullOrEmpty(title)) dialog.SetTitle(title);
                if (!String.IsNullOrEmpty(initialPath) && Directory.Exists(initialPath))
                {
                    IShellItem folder;
                    Guid iid = typeof(IShellItem).GUID;
                    if (SHCreateItemFromParsingName(initialPath, IntPtr.Zero, iid, out folder) == 0 && folder != null)
                    {
                        dialog.SetFolder(folder);
                        Marshal.ReleaseComObject(folder);
                    }
                }
                IntPtr hwnd = owner != null ? new WindowInteropHelper(owner).Handle : IntPtr.Zero;
                int hr = dialog.Show(hwnd);
                if (hr != 0) return null;
                IShellItem result;
                dialog.GetResult(out result);
                if (result == null) return null;
                try
                {
                    string path;
                    result.GetDisplayName(SIGDN_FILESYSPATH, out path);
                    return path;
                }
                finally { Marshal.ReleaseComObject(result); }
            }
            finally
            {
                Marshal.ReleaseComObject(dialog);
            }
        }
    }

    // Shared borderless dark WindowChrome frame (Composition D: no bottom titlebar divider, no grid, no watermark)
    internal static class CleanChrome
    {
        internal static Grid BuildFrame(Window win, bool isMainWindow, string dialogTitle, bool canMinimize, bool canResize)
        {
            win.WindowStyle = WindowStyle.None;
            win.Background = isMainWindow ? (Brush)Ui.Bg : Theme.DialogDarkBg;
            win.Foreground = Theme.TextPrimary;
            win.FontFamily = Theme.UiFont;
            win.Icon = Theme.AppWindowIcon;
            win.UseLayoutRounding = true;
            win.SnapsToDevicePixels = true;
            TextOptions.SetTextFormattingMode(win, TextFormattingMode.Ideal);

            double barHeight = isMainWindow ? 40.0 : 34.0;
            var chrome = new WindowChrome {
                CaptionHeight = barHeight,
                CornerRadius = new CornerRadius(0),
                GlassFrameThickness = new Thickness(0),
                ResizeBorderThickness = canResize ? new Thickness(6) : new Thickness(0),
                UseAeroCaptionButtons = false
            };
            WindowChrome.SetWindowChrome(win, chrome);

            // Outer 1px #2D323A boundary to distinguish from dark desktop wallpaper
            var outerBorder = new Border {
                BorderBrush = Theme.WindowOuterBorder,
                BorderThickness = new Thickness(1),
                Background = isMainWindow ? (Brush)Ui.Bg : Theme.DialogDarkBg,
                ClipToBounds = true
            };

            var canvasLayer = new Grid { ClipToBounds = true };

            var rootGrid = new Grid();
            rootGrid.RowDefinitions.Add(new RowDefinition { Height = new GridLength(barHeight) });
            rootGrid.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });

            // Lightweight borderless top bar (blends directly into window background)
            var barGrid = new Grid();
            barGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            barGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            var left = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(14, 0, 0, 0) };
            if (isMainWindow)
            {
                barGrid.Background = Ui.Side;
                left.Children.Add(new TextBlock {
                    Text = "MAD", Foreground = Ui.Ink, FontFamily = Ui.NumFont, FontSize = 13,
                    FontWeight = FontWeights.Bold, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 0)
                });
                left.Children.Add(new TextBlock {
                    Text = "方舟日常托管", Foreground = Ui.Ink2, FontFamily = Theme.UiFont, FontSize = 13,
                    VerticalAlignment = VerticalAlignment.Center
                });
            }
            else
            {
                left.Margin = new Thickness(18, 0, 0, 0);
                left.Children.Add(new TextBlock {
                    Text = dialogTitle ?? Program.ProductDisplayName,
                    Foreground = Theme.TextPrimary,
                    FontFamily = Theme.UiFont,
                    FontSize = 12.5,
                    FontWeight = FontWeights.Bold,
                    VerticalAlignment = VerticalAlignment.Center
                });
            }
            Grid.SetColumn(left, 0);
            barGrid.Children.Add(left);

            var right = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Stretch };
            if (canMinimize)
            {
                right.Children.Add(MakeChromeButton("─", Theme.CharcoalHover, Theme.TextPrimary, delegate { win.WindowState = WindowState.Minimized; }));
            }
            right.Children.Add(MakeChromeButton("✕", Theme.CloseHoverRed, Brushes.White, delegate { win.Close(); }));
            Grid.SetColumn(right, 1);
            barGrid.Children.Add(right);

            Grid.SetRow(barGrid, 0);
            rootGrid.Children.Add(barGrid);
            if (isMainWindow)
            {
                var barLine = new Border { Height = 1, Background = Ui.Line, VerticalAlignment = VerticalAlignment.Bottom, IsHitTestVisible = false };
                Grid.SetRow(barLine, 0);
                rootGrid.Children.Add(barLine);
            }

            var contentGrid = new Grid();
            Grid.SetRow(contentGrid, 1);
            rootGrid.Children.Add(contentGrid);

            canvasLayer.Children.Add(rootGrid);
            outerBorder.Child = canvasLayer;
            win.Content = outerBorder;
            return contentGrid;
        }

        private static Border MakeChromeButton(string glyph, Brush hoverBg, Brush hoverFg, Action onClick)
        {
            var tb = new TextBlock {
                Text = glyph,
                Foreground = Theme.TextSecondary,
                FontFamily = Theme.UiFont,
                FontSize = 11.5,
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center
            };
            var b = new Border {
                Width = 42,
                Background = Brushes.Transparent,
                Cursor = Cursors.Hand,
                Child = tb
            };
            WindowChrome.SetIsHitTestVisibleInChrome(b, true);
            b.MouseEnter += delegate { b.Background = hoverBg; tb.Foreground = hoverFg; };
            b.MouseLeave += delegate { b.Background = Brushes.Transparent; tb.Foreground = Theme.TextSecondary; };
            b.MouseLeftButtonUp += delegate(object s, MouseButtonEventArgs e) { onClick(); e.Handled = true; };
            return b;
        }
    }

    // Unified borderless solid-block modal dialog (replaces all Windows MessageBoxes)
    internal sealed class TacticalDialog : Window
    {
        public bool Accepted { get; private set; }

        public TacticalDialog(string title, string message, bool isAlert, string primaryText, string secondaryText)
        {
            Title = title;
            Width = 440;
            SizeToContent = SizeToContent.Height;
            ResizeMode = ResizeMode.NoResize;
            ShowInTaskbar = false;
            WindowStartupLocation = WindowStartupLocation.CenterOwner;

            var content = CleanChrome.BuildFrame(this, false, title, false, false);
            content.Margin = new Thickness(18, 6, 18, 18);
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

            var msgBlock = new Border {
                Background = isAlert ? Theme.AlertPanelBg : Theme.CharcoalMain,
                Margin = new Thickness(0, 0, 0, 14)
            };
            var msgGrid = new Grid();
            msgGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(4) });
            msgGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            var bar = new Border { Background = isAlert ? Theme.AlertRed : Theme.RhodesBlue };
            Grid.SetColumn(bar, 0);
            msgGrid.Children.Add(bar);
            var txt = new TextBlock {
                Text = message ?? "",
                Foreground = Theme.TextPrimary,
                FontFamily = Theme.UiFont,
                FontSize = 13,
                LineHeight = 20,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(14, 14, 14, 14)
            };
            Grid.SetColumn(txt, 1);
            msgGrid.Children.Add(txt);
            msgBlock.Child = msgGrid;
            Grid.SetRow(msgBlock, 0);
            content.Children.Add(msgBlock);

            var btnRow = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
            if (!String.IsNullOrEmpty(secondaryText))
            {
                var cancelBtn = new SolidTileButton(secondaryText, TileTone.CharcoalAux) {
                    Margin = new Thickness(0, 0, 8, 0),
                    MinWidth = 86,
                    VerticalAlignment = VerticalAlignment.Stretch
                };
                cancelBtn.Click += delegate { Accepted = false; DialogResult = false; Close(); };
                btnRow.Children.Add(cancelBtn);
            }
            var okBtn = new HeroSlabTile(primaryText ?? "确定", null, null, isAlert ? Theme.AlertRed : Theme.RhodesBlue, 13.5) {
                MinWidth = 120
            };
            okBtn.Click += delegate { Accepted = true; DialogResult = true; Close(); };
            btnRow.Children.Add(okBtn);

            Grid.SetRow(btnRow, 1);
            content.Children.Add(btnRow);

            KeyDown += delegate(object s, KeyEventArgs e) {
                if (e.Key == Key.Escape) { Accepted = false; DialogResult = false; Close(); }
            };
        }

        internal static bool Confirm(Window owner, string title, string message, string okText, string cancelText, bool isAlert = false)
        {
            var dlg = new TacticalDialog(title, message, isAlert, okText, cancelText);
            if (owner != null && owner.IsVisible) dlg.Owner = owner;
            else dlg.WindowStartupLocation = WindowStartupLocation.CenterScreen;
            return dlg.ShowDialog() == true && dlg.Accepted;
        }
    }

    // Borderless solid-block emulator picker dialog
    internal sealed class EmulatorPickerDialog : Window
    {
        public Device SelectedDevice { get; private set; }

        private readonly StackPanel listPanel = new StackPanel();
        private readonly TextBlock previewNote;
        private readonly SolidTileButton previewBtn;
        private readonly HeroSlabTile confirmBtn;
        private readonly Func<Device, Task<Device[]>> onPreview;
        private List<Device> devices;
        private int selectedIndex = -1;

        public EmulatorPickerDialog(Window owner, Device[] items, bool hadPrevious, Func<Device, Task<Device[]>> previewHandler)
        {
            devices = new List<Device>(items ?? new Device[0]);
            onPreview = previewHandler;

            Title = "选择模拟器";
            Width = 520;
            SizeToContent = SizeToContent.Height;
            MaxHeight = 560;
            ResizeMode = ResizeMode.NoResize;
            ShowInTaskbar = false;
            WindowStartupLocation = owner != null && owner.IsVisible ? WindowStartupLocation.CenterOwner : WindowStartupLocation.CenterScreen;
            if (owner != null && owner.IsVisible) Owner = owner;

            var content = CleanChrome.BuildFrame(this, false, "选择模拟器", false, false);
            content.Margin = new Thickness(18, 6, 18, 18);
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            content.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

            string prompt = hadPrevious
                ? "上次选的模拟器没找到，或者你想换一个。你的游戏在哪个模拟器里？以后会自动使用这个选择。"
                : "你的游戏在哪个模拟器里？以后会自动使用这个选择。";
            var promptBlock = new TextBlock {
                Text = prompt,
                Foreground = Theme.TextSecondary,
                FontFamily = Theme.UiFont,
                FontSize = 12.5,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 0, 0, 12)
            };
            Grid.SetRow(promptBlock, 0);
            content.Children.Add(promptBlock);

            var scroll = new ScrollViewer {
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                MaxHeight = 240,
                Content = listPanel,
                Margin = new Thickness(0, 0, 0, 8)
            };
            Grid.SetRow(scroll, 1);
            content.Children.Add(scroll);

            previewNote = new TextBlock {
                Text = "",
                Foreground = Theme.TextSecondary,
                FontFamily = Theme.UiFont,
                FontSize = 11.5,
                Margin = new Thickness(0, 0, 0, 10),
                MinHeight = 16
            };
            Grid.SetRow(previewNote, 2);
            content.Children.Add(previewNote);

            var footer = new Grid();
            footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            footer.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            footer.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            previewBtn = new SolidTileButton("打开看看", TileTone.CharcoalAux) { IsEnabled = false, VerticalAlignment = VerticalAlignment.Stretch };
            previewBtn.Click += async delegate { await PreviewSelected(); };
            Grid.SetColumn(previewBtn, 0);
            footer.Children.Add(previewBtn);

            var rightBtns = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            var cancelBtn = new SolidTileButton("取消", TileTone.CharcoalAux) { Margin = new Thickness(0, 0, 8, 0), VerticalAlignment = VerticalAlignment.Stretch };
            cancelBtn.Click += delegate { DialogResult = false; Close(); };
            confirmBtn = new HeroSlabTile("继续托管", null, null, Theme.RhodesBlue, 13.5) { IsEnabled = false, MinWidth = 136 };
            confirmBtn.Click += delegate {
                if (selectedIndex >= 0 && selectedIndex < devices.Count)
                {
                    SelectedDevice = devices[selectedIndex];
                    DialogResult = true;
                    Close();
                }
            };
            rightBtns.Children.Add(cancelBtn);
            rightBtns.Children.Add(confirmBtn);
            Grid.SetColumn(rightBtns, 2);
            footer.Children.Add(rightBtns);

            Grid.SetRow(footer, 3);
            content.Children.Add(footer);

            for (int i = 0; i < devices.Count; i++)
            {
                if (devices[i].has_arknights == true) { selectedIndex = i; break; }
            }
            RenderItems();
        }

        private void RenderItems()
        {
            listPanel.Children.Clear();
            for (int i = 0; i < devices.Count; i++)
            {
                int idx = i;
                var d = devices[i];
                bool sel = (idx == selectedIndex);
                var tile = new Border {
                    Background = sel ? Theme.RhodesBlue : Theme.CharcoalMain,
                    Margin = new Thickness(0, 0, 0, 6),
                    Padding = new Thickness(14, 11, 14, 11),
                    Cursor = Cursors.Hand
                };
                var row = new Grid();
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

                var nameBlock = new TextBlock {
                    Text = d.name ?? ("MuMu " + d.index),
                    Foreground = sel ? Brushes.White : Theme.TextPrimary,
                    FontFamily = Theme.UiFont,
                    FontSize = 13,
                    FontWeight = sel ? FontWeights.Bold : FontWeights.Normal,
                    VerticalAlignment = VerticalAlignment.Center
                };
                Grid.SetColumn(nameBlock, 0);
                row.Children.Add(nameBlock);

                string gameLabel = d.has_arknights == true
                    ? "已装明日方舟"
                    : (d.has_arknights == false ? "未装明日方舟" : "未启动，暂未检测");
                var gameBlock = new TextBlock {
                    Text = gameLabel,
                    Foreground = sel ? Theme.RhodesSubText : (d.has_arknights == true ? Theme.RhodesBlue : Theme.TextSecondary),
                    FontFamily = Theme.UiFont,
                    FontSize = 11.5,
                    FontWeight = (d.has_arknights == true) ? FontWeights.SemiBold : FontWeights.Normal,
                    VerticalAlignment = VerticalAlignment.Center,
                    Margin = new Thickness(10, 0, 12, 0)
                };
                Grid.SetColumn(gameBlock, 1);
                row.Children.Add(gameBlock);

                var stateBlock = new TextBlock {
                    Text = d.running ? "运行中" : "未运行",
                    Foreground = sel ? Brushes.White : (d.running ? Theme.TextPrimary : Theme.TextMuted),
                    FontFamily = Theme.UiFont,
                    FontSize = 11.5,
                    VerticalAlignment = VerticalAlignment.Center,
                    MinWidth = 46,
                    TextAlignment = TextAlignment.Right
                };
                Grid.SetColumn(stateBlock, 2);
                row.Children.Add(stateBlock);

                tile.Child = row;
                tile.MouseLeftButtonUp += delegate {
                    selectedIndex = idx;
                    RenderItems();
                };
                listPanel.Children.Add(tile);
            }
            bool hasSel = (selectedIndex >= 0 && selectedIndex < devices.Count);
            previewBtn.IsEnabled = hasSel;
            confirmBtn.IsEnabled = hasSel;
        }

        private async Task PreviewSelected()
        {
            if (selectedIndex < 0 || selectedIndex >= devices.Count || onPreview == null) return;
            var target = devices[selectedIndex];
            previewBtn.IsEnabled = false;
            previewNote.Foreground = Theme.TextSecondary;
            previewNote.Text = "正在打开「" + target.name + "」并刷新状态…";
            try
            {
                var updated = await onPreview(target);
                if (updated != null && updated.Length > 0)
                {
                    int keepIndex = target.index;
                    devices = new List<Device>(updated);
                    selectedIndex = devices.FindIndex(d => d.index == keepIndex);
                    RenderItems();
                }
                previewNote.Foreground = Theme.RhodesBlue;
                previewNote.Text = "已打开「" + target.name + "」并刷新状态，确认后点继续托管。";
            }
            catch (Exception)
            {
                previewNote.Foreground = Theme.AlertRed;
                previewNote.Text = "未能自动打开该模拟器，请手动查看。";
            }
            finally
            {
                previewBtn.IsEnabled = (selectedIndex >= 0 && selectedIndex < devices.Count);
            }
        }
    }
}
