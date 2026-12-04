using Cerberus.Desktop.Services;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace Cerberus.Desktop.Views;

public sealed class IntegrityDialog : Window
{
    public IntegrityDialog(Window owner, string path, string originalUri, string logicalPath,
        string registeredHash, string currentHash, string comparison, bool isDemo)
    {
        Owner = owner;
        Title = UiLanguage.Get("무결성 · SHA-256");
        Width = 720;
        MaxWidth = SystemParameters.WorkArea.Width * .95;
        MaxHeight = SystemParameters.WorkArea.Height * .85;
        SizeToContent = SizeToContent.Height;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        WindowStyle = WindowStyle.None;
        AllowsTransparency = true;
        ResizeMode = ResizeMode.NoResize;
        Background = Brushes.Transparent;
        FontFamily = (FontFamily)Application.Current.FindResource("BodyFont");
        Foreground = new SolidColorBrush(Color.FromRgb(64, 88, 102));
        FontSize = 12;

        var panel = new StackPanel { Margin = new Thickness(26) };
        var surface = new Border
        {
            CornerRadius = new CornerRadius(18),
            BorderThickness = new Thickness(1),
            BorderBrush = Brushes.White,
            Background = new LinearGradientBrush(Color.FromRgb(245, 249, 252), Color.FromRgb(233, 239, 246), 45),
            Child = new ScrollViewer { Content = panel, VerticalScrollBarVisibility = ScrollBarVisibility.Auto }
        };
        Content = surface;
        var header = new DockPanel { Margin = new Thickness(0, 0, 0, 18) };
        var close = new Button
        {
            Content = "×", FontSize = 20, Padding = new Thickness(9, 2, 9, 2),
            Style = (Style)Application.Current.FindResource("GlassAction")
        };
        System.Windows.Automation.AutomationProperties.SetName(close, UiLanguage.Get("닫기"));
        close.Click += (_, _) => Close();
        DockPanel.SetDock(close, Dock.Right);
        header.Children.Add(close);
        header.Children.Add(new TextBlock { Text = Title, FontSize = 22, FontWeight = FontWeights.Bold });
        header.MouseLeftButtonDown += (_, e) => { if (e.OriginalSource is TextBlock) DragMove(); };
        panel.Children.Add(header);
        PreviewKeyDown += (_, e) => { if (e.Key == Key.Escape) Close(); };

        panel.Children.Add(new Border
        {
            CornerRadius = new CornerRadius(10), Padding = new Thickness(14),
            Background = new SolidColorBrush(Color.FromArgb(110, 218, 231, 238)),
            Child = new TextBlock { Text = UiLanguage.Get("비교 결과") + " / " + UiLanguage.Get(comparison), TextWrapping = TextWrapping.Wrap, FontWeight = FontWeights.Bold }
        });
        AddField(panel, UiLanguage.Get("선택한 파일"), path);
        AddField(panel, UiLanguage.Get("Evidence 원본 경로"), originalUri);
        AddField(panel, UiLanguage.Get("Evidence 파일 경로"), logicalPath);
        AddField(panel, UiLanguage.Get("등록 SHA-256 · Evidence DB"), registeredHash, true);
        AddField(panel, UiLanguage.Get("현재 SHA-256 · 재계산"), currentHash, true);
        if (isDemo)
            panel.Children.Add(new TextBlock { Text = UiLanguage.Get("예시 자료 바이트 기준"), Margin = new Thickness(0, 16, 0, 0), Foreground = Brushes.SlateGray });
    }

    private static void AddField(Panel panel, string label, string value, bool hash = false)
    {
        panel.Children.Add(new TextBlock
        {
            Text = label, Margin = new Thickness(0, 17, 0, 6), FontSize = 11,
            Foreground = new SolidColorBrush(Color.FromRgb(119, 141, 157))
        });
        var field = new TextBox
        {
            Text = value, IsReadOnly = true, TextWrapping = TextWrapping.Wrap,
            BorderThickness = new Thickness(0), Background = Brushes.Transparent,
            Foreground = new SolidColorBrush(Color.FromRgb(64, 88, 102)),
            Padding = new Thickness(0, 3, 0, 3), FontSize = 12,
            FontFamily = hash ? new FontFamily("Consolas, Courier New") : (FontFamily)Application.Current.FindResource("BodyFont")
        };
        System.Windows.Automation.AutomationProperties.SetName(field, label);
        panel.Children.Add(field);
    }
}
