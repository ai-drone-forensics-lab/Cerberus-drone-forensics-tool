using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop.Models;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;

internal static partial class Program
{
    private static void VerifyExecutionDisplay(string? manifest)
    {
        var action = new ActionChoice(1, 1, "SOT_INDEX", "user_request", "user_request", "linked", "{}", "", "");
        var record = new CaseRecord("E1", "2026-11-20", "04:31:53", "state", "기체", "", "", "{}", null);
        var states = Enumerable.Range(0, 8).Select(i => new BehaviorObservation("state_change", record with { Id = "E" + i }, true, "fact")).ToArray();
        Check(BehaviorPresentation.ExecutionLabel(action).Contains("요청 귀속"), "State-supported execution retains the stored verdict");
        var detail = BehaviorPresentation.ExecutionDetail(action, states);
        Check(detail.Contains("직접 실행 관측 0건") && detail.Contains("채택된 상태 변화 8건"), "Direct execution and adopted state changes are distinguished");
        var rejected = action with { Execute = "undetermined", Missing = "[{\"step\":\"execute\",\"reason\":\"rejected\"}]" };
        Check(BehaviorPresentation.ExecutionLabel(rejected).Contains("미확정") && BehaviorPresentation.ExecutionDetail(rejected, states).Contains("rejected"), "Rejected requests retain the undetermined verdict and reason despite state observations");
        var direct = new[] { new BehaviorObservation("execute", record, false, "candidate") };
        Check(BehaviorPresentation.ExecutionLabel(rejected).Contains("미확정") && BehaviorPresentation.ExecutionDetail(rejected, direct).Contains("채택 0건"), "Unaccepted direct execution does not promote the verdict");
        Check(BehaviorPresentation.ExecutionDetail(action, [direct[0] with { Accepted = true }]).Contains("직접 실행 관측 1건 · 채택 1건"), "Accepted direct execution remains visible");
        var links = new[] { new LinkedSessionChoice(2, "iOS", "iOS flight", "pending", "{}", "ambiguous"), new LinkedSessionChoice(3, "iOS", "iOS linked flight", "linked") };
        Check(BehaviorPresentation.ConnectionLabel(true, links).Contains("확정"), "Confirmed context takes precedence over pending candidates");
        Check(BehaviorPresentation.ConnectionLabel(false, links.Take(1)).Contains("현재 비행 · 연결 보류") && BehaviorPresentation.ConnectionDetail(links).Contains("ambiguous"), "Pending status includes selected-flight scope and stored reasons");
        if (manifest is null) return;
        var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var data = new CasePresentation(ExternalAnalysisReader.Open(manifest).Result);
        var workspace = new EvidenceWorkspace(); workspace.Configure(false); workspace.Presentation = data;
        var view = new RecordsView(workspace, true);
        var host = new Window { Content = view, Width = 1280, Height = 900, Background = Brushes.White };
        host.Loaded += (_, _) =>
        {
            try
            {
                var chosen = data.Actions(null).FirstOrDefault(a => a.Function == "SOT_INDEX") ?? data.Actions(null).First();
                view.SelectSession(chosen.SessionId);
                var picker = (ComboBox)view.FindName("ActionPicker");
                picker.SelectedItem = picker.Items.OfType<ActionChoice>().Single(a => a.Id == chosen.Id);
                host.UpdateLayout();
                var nodes = ((Canvas)view.FindName("Canvas")).Children.OfType<Button>().ToArray();
                var execution = nodes.Single(b => b.Content is TextBlock t && t.Text.StartsWith("실행 ·"));
                Check(((TextBlock)execution.Content).Text == BehaviorPresentation.ExecutionLabel(chosen), "Native graph displays the stored execution verdict");
                Check(execution.ToolTip.ToString()!.Contains("직접 실행 관측"), "Native graph exposes direct and inferred evidence separately");
                var bitmap = new RenderTargetBitmap((int)host.ActualWidth, (int)host.ActualHeight, 96, 96, PixelFormats.Pbgra32); bitmap.Render(host);
                var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap));
                var output = Path.Combine(Environment.CurrentDirectory, ".local", "issue193"); Directory.CreateDirectory(output);
                using var file = File.Create(Path.Combine(output, "execution-display.png")); encoder.Save(file);
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); Environment.ExitCode = 1; }
            finally { host.Close(); app.Shutdown(); }
        };
        host.Show(); app.Run();
    }
}
