using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.EngineClient;

internal static partial class Program
{
    private sealed class WaitingEngine : IDesktopEngine
    {
        public bool Stopped { get; private set; }
        public DesktopRunRequest? LastRequest { get; private set; }
        public async Task<DesktopRunResult> RunAsync(DesktopRunRequest request, IProgress<EngineProgress> progress, CancellationToken cancellation)
        {
            LastRequest = request;
            try { await Task.Delay(Timeout.Infinite, cancellation); }
            catch (OperationCanceledException) { Stopped = true; throw; }
            throw new InvalidOperationException();
        }
    }
    private static void VerifyWorkflowUi(string? manifest)
    {
        var app = new App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var engine = new WaitingEngine(); var shell = new MainWindow(engine);
        shell.Loaded += async (_, _) =>
        {
            try
            {
                var shots = Path.GetFullPath(Path.Combine(Environment.CurrentDirectory,".local/workflow-ui-20261201")); Directory.CreateDirectory(shots);
                void Capture(FrameworkElement view,string name)
                {
                    shell.UpdateLayout();
                    var image=new RenderTargetBitmap((int)view.ActualWidth,(int)view.ActualHeight,96,96,PixelFormats.Pbgra32); image.Render(view);
                    var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(image));using var file=File.Create(Path.Combine(shots,name+".png"));encoder.Save(file);
                }
                var dialogs=new FakeDialogs { Memo="android-key-iv.txt" };var intake=new EvidenceIntakeViewModel(dialogs);
                intake.SelectManufacturer.Execute(intake.Manufacturers.Single(m=>m.Name=="DJI"));
                intake.PickKeyMemo.Execute("android");dialogs.Memo="ios-key-iv.txt";intake.PickKeyMemo.Execute("ios");
                Check(intake.AndroidKeyCaption.Contains("android-key-iv.txt")&&intake.IosKeyCaption.Contains("ios-key-iv.txt"),"Android and iOS key/IV memos can be selected independently");
                dialogs.Memo=null;intake.PickKeyMemo.Execute("android");
                Check(intake.AndroidKeyCaption.Contains("android-key-iv.txt"),"Cancelled key/IV selection preserves the current file");
                shell.DataContext=intake;intake.Step=1;Capture(shell,"dji-independent-key-memos");
                intake.SelectManufacturer.Execute(intake.Manufacturers.First());
                Check(intake.AndroidKeyCaption=="Android 키/IV 메모 선택"&&intake.IosKeyCaption=="iOS 키/IV 메모 선택","Changing away from DJI clears hidden key memos");
                var selection=new EvidenceIntakeSelection("HOVERAir","X1 Pro",new Dictionary<string,string>(),[],Path.GetTempPath(),WorkspaceName:"HOVER 검토-"+Guid.NewGuid().ToString("N"));
                var pending=shell.StartAnalysis(selection);
                Check(engine.LastRequest?.CaseDirectory==Path.Combine(selection.WorkspaceParent,selection.WorkspaceName,"case"), "Custom workspace name reaches the engine without an automatic-name replacement");
                var progress=(AnalysisProgressViewModel)((FrameworkElement)shell.FindName("ProgressScreen")).DataContext;
                Check(progress.CanStop&&!progress.CanReturn,"Active analysis offers stop and prevents premature return");
                await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ApplicationIdle);
                var stop=(Button)((FrameworkElement)shell.FindName("ProgressScreen")).FindName("StopButton");
                Check(stop.IsEnabled&&stop.Visibility==Visibility.Visible,"Native stop button is visible and enabled during engine execution");
                Capture(shell,"analysis-stop-button");stop.Command.Execute(stop.CommandParameter);
                Check(!progress.CanStop&&!progress.CanReturn,"Stop is single-shot while engine termination is pending");
                await pending;
                Check(engine.Stopped&&progress.Title=="분석 중지"&&progress.CanReturn&&!progress.HasError,"Stop cancels the engine task and returns without a failure diagnostic");
                Check(((FrameworkElement)shell.FindName("Dashboard")).Visibility==Visibility.Collapsed,"Cancelled analysis never opens a dashboard");
                progress.Return.Execute(null);
                Check(((FrameworkElement)shell.FindName("ProgressHost")).Visibility==Visibility.Collapsed,"Stopped analysis can return to evidence registration");
                if(manifest is not null)
                {
                    await shell.OpenResultAsync(manifest);
                    var dashboard=(FrameworkElement)shell.FindName("Dashboard");
                    Check(dashboard.Visibility==Visibility.Visible&&((DashboardViewModel)dashboard.DataContext).HasResults,"Result opening loads the real completed analysis into the dashboard");
                    Capture(shell,"opened-real-analysis");
                    var resultData=((DashboardViewModel)dashboard.DataContext).Presentation!;
                    if(AnalysisResultReader.SchemaVersion(resultData.Result.AnalysisDatabase)>=6)
                    {
                        foreach(var category in new[]{"상태 구간","RC 관측","보고 측정값","관측 흐름","사건 평가"})
                        {
                            var slice=ObservationPresentation.Read(resultData,category);
                            Check(slice.Total>=slice.Records.Length&&slice.Records.All(r=>r.Raw.Length>0),"Stored observation/assessment query: "+category);
                        }
                        var timeline=new Cerberus.Desktop.Views.RecordsView(new EvidenceWorkspace {Presentation=resultData},false);
                        Check(((Button)timeline.FindName("Observations")).Visibility==Visibility.Visible,"Schema 6+ exposes stored observations without redesigning the timeline");
                        ((ComboBox)timeline.FindName("Scope")).SelectedIndex=0;
                        var timer=new System.Windows.Threading.DispatcherTimer {Interval=TimeSpan.FromMilliseconds(500)};
                        timer.Tick+=(_,_)=>
                        {
                            var popup=app.Windows.OfType<Window>().FirstOrDefault(w=>w.Title=="관측·사건 근거");
                            if(popup is null)return;
                            Capture(popup,"stored-observations");timer.Stop();popup.Close();
                        };
                        timer.Start();((Button)timeline.FindName("Observations")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));timer.Stop();
                    }
                    await shell.OpenResultAsync(Path.GetDirectoryName(Path.GetFullPath(manifest))!);
                    Check(dashboard.Visibility==Visibility.Visible&&!progress.HasError,"Result folders use the existing manifest discovery");
                    var saved=Path.Combine(shots,"saved-result-fixture");var casePath=Path.Combine(saved,"case");Directory.CreateDirectory(casePath);
                    var control=Directory.CreateDirectory(Path.Combine(saved,"_desktop")).FullName;
                    var result=((DashboardViewModel)dashboard.DataContext).Result! with {CaseDirectory=casePath};
                    await File.WriteAllTextAsync(Path.Combine(casePath,"desktop-result.json"),JsonSerializer.Serialize(result,DesktopEngineClient.Json));
                    await File.WriteAllTextAsync(Path.Combine(control,"request.json"),JsonSerializer.Serialize(new DesktopRunRequest("Potensic","ATOM 2",new Dictionary<string,string>(),[],casePath),DesktopEngineClient.Json));
                    await shell.OpenResultAsync(saved);
                    Check(dashboard.Visibility==Visibility.Visible&&!progress.HasError&&((DashboardViewModel)dashboard.DataContext).Result!.CaseDirectory==casePath,"Desktop result JSON and its saved request reopen through the folder picker route");
                }
                Console.WriteLine("PASS: Workflow UI verified.");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally { shell.Close();app.Shutdown(); }
        };
        shell.Show();app.Run();
    }
}
