using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using Cerberus.Desktop.Services;

namespace Cerberus.Desktop.Views;

public sealed class ReportExportDialog : Window
{
    public ReportExportDialog(Window owner, CasePresentation data, string caseName)
    {
        Owner = owner; Title = UiLanguage.Get("사건 분석 보고서 저장"); Width = 510; SizeToContent = SizeToContent.Height;
        ResizeMode = ResizeMode.NoResize; WindowStartupLocation = WindowStartupLocation.CenterOwner;
        FontFamily = (FontFamily)Application.Current.FindResource("BodyFont"); FontSize = 13;
        Background = new SolidColorBrush(Color.FromRgb(242, 247, 250)); Foreground = new SolidColorBrush(Color.FromRgb(64, 88, 102));
        var panel = new StackPanel { Margin = new Thickness(26), Focusable = true }; Content = panel;
        Loaded += (_, _) => panel.Focus();
        panel.Children.Add(new TextBlock { Text = UiLanguage.Get("사건 분석 보고서"), FontSize = 22, FontWeight = FontWeights.Bold });
        panel.Children.Add(new TextBlock { Text = UiLanguage.Get("분석 결과를 첨부 양식의 DOCX 보고서와 전체 상세 CSV로 저장합니다. 모든 시각은 UTC입니다."), TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 12, 0, 12) });
        TextBox Field(string label, string text = "")
        {
            panel.Children.Add(new TextBlock { Text = label, Margin = new Thickness(0, 10, 0, 5) });
            var input = new TextBox { Text = text, Padding = new Thickness(9), MaxLength = 160, Style = (Style)Application.Current.FindResource("GlassInput") };
            System.Windows.Automation.AutomationProperties.SetName(input, label); panel.Children.Add(input); return input;
        }
        var name = Field(UiLanguage.Get("사건명"));
        name.Name = "CaseNameInput";
        var nameIndex = panel.Children.IndexOf(name);
        panel.Children.Remove(name);
        var nameField = new Grid();
        nameField.Children.Add(name);
        var placeholder = new TextBlock { Name = "CaseNamePlaceholder", Text = UiLanguage.Get("사건 이름"), Foreground = Brushes.Gray, Margin = new Thickness(10), IsHitTestVisible = false, VerticalAlignment = VerticalAlignment.Center };
        nameField.Children.Add(placeholder);
        panel.Children.Insert(nameIndex, nameField);
        void UpdatePlaceholder() => placeholder.Visibility = string.IsNullOrEmpty(name.Text) && !name.IsKeyboardFocusWithin ? Visibility.Visible : Visibility.Collapsed;
        name.GotKeyboardFocus += (_, _) => UpdatePlaceholder();
        name.LostKeyboardFocus += (_, _) => UpdatePlaceholder();
        name.TextChanged += (_, _) => UpdatePlaceholder();
        UpdatePlaceholder(); var author = Field(UiLanguage.Get("작성자")); var organization = Field(UiLanguage.Get("소속"));
        panel.Children.Add(new TextBlock { Text = UiLanguage.Get("입력 증거와 세션 목록, GNSS 궤적은 모두 포함합니다. 상세 기록 표는 최대 10행을 표시하고 전체 결과는 CSV에 저장합니다. 원본 경로·SHA-256은 Evidence DB에서 가져옵니다."), FontSize = 11, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 16, 0, 8) });
        var status = new TextBlock { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 8, 0, 12) }; panel.Children.Add(status);
        var save = new Button { Content = UiLanguage.Get("보고서 패키지 저장"), Padding = new Thickness(15, 10, 15, 10), HorizontalAlignment = HorizontalAlignment.Right };
        panel.Children.Add(save); var busy = false;
        Closing += (_, e) => { if (busy) e.Cancel = true; };
        save.Click += async (_, _) =>
        {
            if (string.IsNullOrWhiteSpace(name.Text)) { status.Text = UiLanguage.Get("사건명을 입력하세요."); name.Focus(); return; }
            var filename = string.Concat(name.Text.Select(c => Path.GetInvalidFileNameChars().Contains(c) ? '_' : c));
            var dialog = new Microsoft.Win32.SaveFileDialog { Title = UiLanguage.Get("사건 분석 보고서 저장"), Filter = "보고서 패키지 (DOCX·CSV) (*.zip)|*.zip", DefaultExt = ".zip", FileName = filename + "_분석보고서.zip", AddExtension = true, OverwritePrompt = true };
            if (dialog.ShowDialog(this) != true) return;
            var details = new ReportDetails(name.Text.Trim(), author.Text.Trim(), organization.Text.Trim());
            busy = true; save.IsEnabled = false; name.IsEnabled = author.IsEnabled = organization.IsEnabled = false;
            status.Text = UiLanguage.Get("보고서를 저장하고 있습니다. 기록 수에 따라 시간이 걸릴 수 있습니다.");
            try
            {
                var result = await Task.Run(() => ForensicReportExporter.Export(data, details, dialog.FileName));
                busy = false;
                DialogResult = true;
            }
            catch (Exception error) { status.Text = UiLanguage.Get("보고서 저장 실패: " + error.Message); }
            finally { busy = false; save.IsEnabled = true; name.IsEnabled = author.IsEnabled = organization.IsEnabled = true; }
        };
    }
}
