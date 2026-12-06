using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using Cerberus.Desktop.Services;

namespace Cerberus.Desktop.Views;

public sealed class ResultOpenDialog : Window
{
    public string? SelectedPath { get; private set; }
    public ResultOpenDialog(Window owner)
    {
        string L(string ko, string en) => UiLanguage.Current == "en" ? en : ko;
        Owner = owner; Title = L("분석 결과 열기", "Open analysis results");
        Width = 640; Height = 480; MinWidth = 480; MinHeight = 360;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        FontFamily = (FontFamily)Application.Current.FindResource("BodyFont");
        FontSize = 13; Background = new SolidColorBrush(Color.FromRgb(242,247,250));
        Foreground = new SolidColorBrush(Color.FromRgb(64,88,102));
        WindowStyle = WindowStyle.None; AllowsTransparency = true; ResizeMode = ResizeMode.NoResize;
        Background = Brushes.Transparent;
        var panel = new DockPanel { Margin = new Thickness(26) };
        Content = new Border { CornerRadius = new CornerRadius(18), BorderBrush = Brushes.White, BorderThickness = new Thickness(1), Background = new LinearGradientBrush(Color.FromRgb(245,249,252), Color.FromRgb(233,239,246), 45), Child = panel };
        var header = new DockPanel { Margin = new Thickness(0,0,0,20) };
        DockPanel.SetDock(header, Dock.Top); panel.Children.Add(header);
        var close = new Button { Content = "×", FontSize = 20, Style = (Style)Application.Current.FindResource("GlassAction"), Padding = new Thickness(9,2,9,2) };
        System.Windows.Automation.AutomationProperties.SetName(close, L("닫기", "Close"));
        close.Click += (_, _) => Close(); DockPanel.SetDock(close, Dock.Right); header.Children.Add(close);
        PreviewKeyDown += (_, e) => { if (e.Key == System.Windows.Input.Key.Escape) Close(); };
        header.MouseLeftButtonDown += (_, e) => { if (e.OriginalSource is TextBlock) DragMove(); };
        var heading = new TextBlock { Text = Title, FontSize = 22, FontWeight = FontWeights.Bold, FontFamily = (FontFamily)Application.Current.FindResource("HeadingFont"), VerticalAlignment = VerticalAlignment.Center };
        header.Children.Add(heading);
        var tabs = new TabControl { Background = Brushes.Transparent, BorderThickness = new Thickness(0) }; panel.Children.Add(tabs);
        tabs.Foreground = Foreground;
        tabs.ItemContainerStyle = (Style)System.Windows.Markup.XamlReader.Parse("""
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" TargetType="TabItem">
          <Setter Property="Foreground" Value="#778D9D"/><Setter Property="Cursor" Value="Hand"/>
          <Setter Property="Template"><Setter.Value><ControlTemplate TargetType="TabItem">
            <Border x:Name="Surface" Background="Transparent" BorderBrush="Transparent" BorderThickness="0,0,0,2" Padding="16,10"><ContentPresenter ContentSource="Header" HorizontalAlignment="Center"/></Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsSelected" Value="True"><Setter Property="Foreground" Value="#2D4253"/><Setter Property="FontWeight" Value="SemiBold"/><Setter TargetName="Surface" Property="BorderBrush" Value="#526F86"/></Trigger>
              <Trigger Property="IsMouseOver" Value="True"><Setter TargetName="Surface" Property="Background" Value="#60FFFFFF"/></Trigger>
              <Trigger Property="IsKeyboardFocused" Value="True"><Setter TargetName="Surface" Property="Background" Value="#90FFFFFF"/></Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate></Setter.Value></Setter>
        </Style>
        """);
        StackPanel Page(string title)
        {
            var body = new StackPanel { Margin = new Thickness(0,22,0,0) };
            tabs.Items.Add(new TabItem { Header = title, Padding = new Thickness(14,8,14,8), Content = new ScrollViewer { Foreground = Foreground, Content = body, VerticalScrollBarVisibility = ScrollBarVisibility.Auto } });
            return body;
        }
        void Text(Panel body, string text) => body.Children.Add(new TextBlock { Foreground = Foreground, FontFamily = FontFamily, Text = text, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0,0,0,18), LineHeight = 22 });
        var open = Page(L("결과 선택", "Select results"));
        Text(open, L("분석이 완료된 결과를 선택하세요. 원본 증거 폴더가 아니라, 분석 후 생성된 결과 폴더 또는 Analysis DB 파일을 엽니다.", "Select completed analysis results: the generated result folder or Analysis DB file, rather than the original evidence folder."));
        var folder = new Button { Content = L("분석 결과 폴더 선택", "Choose result folder"), Style = (Style)Application.Current.FindResource("IntegrityAction"), Margin = new Thickness(0,0,0,12) };
        open.Children.Add(folder);
        folder.Click += (_, _) => { var picker = new Microsoft.Win32.OpenFolderDialog { Title = L("완료된 분석 결과 폴더 선택", "Select completed result folder") }; if (picker.ShowDialog(this) == true) { SelectedPath = picker.FolderName; DialogResult = true; } };
        var file = new Button { Content = L("Analysis DB / 결과 JSON 선택", "Choose Analysis DB / result JSON"), Style = (Style)Application.Current.FindResource("IntegrityAction") }; open.Children.Add(file);
        file.Click += (_, _) => { var picker = new Microsoft.Win32.OpenFileDialog { Title = Title, CheckFileExists = true, Filter = L("분석 결과", "Analysis results") + " (*.sqlite3;*.db;*.json)|*.sqlite3;*.db;*.json" }; if (picker.ShowDialog(this) == true) { SelectedPath = picker.FileName; DialogResult = true; } };
        var help = Page(L("폴더 및 형식 안내", "Folder and format guide"));
        Text(help, L("폴더 선택\n완료된 사건 폴더를 선택하세요. desktop-result.json이 폴더 바로 아래 또는 case 하위 폴더에 있으면 자동으로 찾습니다. 결과 파일은 생성된 폴더 구조 그대로 보관하세요.", "Folder selection\nSelect a completed case folder. DAFT finds desktop-result.json directly inside it or in its case subfolder. Keep generated result files in their original folder structure."));
        Text(help, "case/\n    desktop-result.json\n    analysis.sqlite3");
        Text(help, L("파일 선택\n.sqlite3 / .db: DAFT가 지원하는 Analysis DB\n.json: 분석 완료 후 생성된 결과 JSON\n\n확장자만 같은 일반 DB나 JSON, 원본 DAT / CSV 로그는 분석 결과로 열 수 없습니다. 원본 자료는 증거 등록에서 추가하세요.", "File selection\n.sqlite3 / .db: an Analysis DB supported by DAFT\n.json: a result JSON generated after analysis\n\nAn arbitrary DB or JSON with the same extension, or raw DAT / CSV logs, is not an analysis result. Add original files through evidence intake."));
    }
}
