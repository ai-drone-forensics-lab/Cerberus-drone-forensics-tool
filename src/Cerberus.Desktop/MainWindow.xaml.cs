using System.Windows;
using System.IO;
using System.Text.Json;
using Cerberus.EngineClient;
using System.Windows.Controls;
using System.Windows.Data;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;
using Cerberus.Desktop.Models;

namespace Cerberus.Desktop;

public partial class MainWindow : Window
{
    private readonly DashboardViewModel dashboard = new();
    private readonly AnalysisProgressViewModel progress = new();
    private readonly EvidenceWorkspace workspace = new();
    private readonly FilesView files;
    private readonly RecordsView timeline, relations;
    private readonly FlightView flight;
    private string currentPage = "dashboard";
    private int navigationVersion;
    private readonly IDesktopEngine engine;
    private CancellationTokenSource? analysisCancellation;
    public Task? CurrentAnalysisTask { get; private set; }
    public MainWindow() : this(new DesktopEngineClient()) { }
    public MainWindow(IDesktopEngine engine)
    {
        this.engine = engine;
        InitializeComponent();
        files = new FilesView(workspace); timeline = new RecordsView(workspace, false); relations = new RecordsView(workspace, true); flight = new FlightView();
        var intake = new EvidenceIntakeViewModel(new IntakeDialogs());
        DataContext = intake;
        Dashboard.DataContext = dashboard;
        intake.DemoRequested += () => { workspace.Configure(true); dashboard.ShowDemo(); ResetViews(); ShowDashboard(); };
        ProgressScreen.DataContext = progress;
        progress.StopRequested += () => analysisCancellation?.Cancel();
        progress.ReturnRequested += () => { ProgressHost.Visibility = Visibility.Collapsed; DemoArrow.Visibility = Visibility.Visible; Title = "CERBERUS · 증거 등록"; };
        intake.SelectionPrepared += selection => CurrentAnalysisTask = StartAnalysis(selection);
        if (Environment.GetCommandLineArgs().Contains("--preview-progress"))
        {
            progress.Prepare(new EvidenceIntakeSelection("HOVERAir", "X1 Pro", new Dictionary<string, string>(), [], ""));
            progress.Report(AnalysisStage.Detection, "화면 미리보기 · 엔진 실행 없음");
            ProgressHost.Visibility = Visibility.Visible; DemoArrow.Visibility = Visibility.Collapsed;
            Title = "CERBERUS · 분석 진행 미리보기";
        }
        dashboard.ReturnRequested += () =>
        {
            Dashboard.Visibility = Visibility.Collapsed;
            files.Deactivate(); _ = flight.Deactivate();
            Stage.Visibility = DemoArrow.Visibility = Visibility.Visible;
            Title = "CERBERUS · 증거 등록";
            Dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Loaded, new Action(AlignBackdrop));
        };
        dashboard.PageRequested += page => _ = Navigate(page);
        dashboard.EvidenceRequested += key => { _ = Navigate("files"); if (key.Length > 0) files.SelectSource(key); };
        Dashboard.EvidenceSearchRequested += async query => { await Navigate("files"); files.SetSearchQuery(query); };
        dashboard.FlightRequested += () => _ = Navigate("flight");
        Dashboard.FlightSelected += id => { dashboard.SelectFlight(id); _ = Navigate("flight", id); };
        Dashboard.SelectedFlightChanged += id => dashboard.SelectFlight(id);
        flight.SessionSelected += id => { dashboard.SelectFlight(id); _ = Dashboard.RefreshGallery(); };
        timeline.OriginalRequested += OpenOriginal; relations.OriginalRequested += OpenOriginal; flight.OriginalRequested += OpenOriginal;
        relations.TimelineRequested += async record => { await Navigate("timeline"); timeline.FocusRecord(record); };
        flight.RecordRequested += async id =>
        {
            var record = workspace.Presentation is { } data ? long.TryParse(id.TrimStart('E'), out var eventId) ? data.Event(eventId) : null : workspace.IsDemo ? CaseFixture.Current.Records.FirstOrDefault(r => r.Id == id) : null;
            if (record is not null) { await Navigate("timeline"); timeline.FocusRecord(record); }
        };
        Closed += (_, _) => { analysisCancellation?.Cancel(); files.Deactivate(); Dashboard.Dispose(); flight.Dispose(); };
        Loaded += (_, _) =>
        {
            AlignBackdrop();
            var arguments = Environment.GetCommandLineArgs();
            var index = Array.IndexOf(arguments, "--open-result");
            if (index >= 0 && index + 1 < arguments.Length) CurrentAnalysisTask = OpenResultAsync(arguments[index + 1]);
            var external = Array.IndexOf(arguments, "--open-analysis");
            if (external >= 0 && external + 1 < arguments.Length) CurrentAnalysisTask = OpenResultAsync(arguments[external + 1]);
        };
    }
    private void OpenAnalysisClick(object sender, RoutedEventArgs e)
    {
        var dialog = new Microsoft.Win32.OpenFileDialog
        {
            Title = "분석 결과 열기 · Analysis DB 또는 결과 JSON", CheckFileExists = true,
            Filter = "분석 결과 (*.sqlite3;*.db;*.json)|*.sqlite3;*.db;*.json|모든 파일 (*.*)|*.*"
        };
        if (dialog.ShowDialog(this) == true) CurrentAnalysisTask = OpenResultAsync(dialog.FileName);
    }
    private void OpenResultFolderClick(object sender, RoutedEventArgs e)
    {
        if (analysisCancellation is not null) return;
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = "완료된 분석 결과 폴더 선택" };
        if (dialog.ShowDialog(this) == true) CurrentAnalysisTask = OpenResultAsync(dialog.FolderName);
    }
    public async Task OpenResultAsync(string path)
    {
        if (analysisCancellation is not null) return;
        ResultError.Visibility = Visibility.Collapsed;
        if (Directory.Exists(path))
        {
            var desktop = Path.Combine(path, "desktop-result.json");
            if (!File.Exists(desktop)) desktop = Path.Combine(path, "case", "desktop-result.json");
            if (File.Exists(desktop)) path = desktop;
        }
        if (Path.GetExtension(path).Equals(".json", StringComparison.OrdinalIgnoreCase))
        {
            try
            {
                using var json = JsonDocument.Parse(await File.ReadAllTextAsync(path));
                if (json.RootElement.TryGetProperty("caseDirectory", out _)) { await OpenCompletedResult(path); return; }
            }
            catch (Exception ex) when (ex is IOException or JsonException) { }
        }
        await OpenExternalAnalysis(path);
    }
    private async Task OpenExternalAnalysis(string path)
    {
        ProgressHost.Visibility = Visibility.Visible; DemoArrow.Visibility = Visibility.Collapsed;
        progress.Prepare(new EvidenceIntakeSelection("", "", new Dictionary<string, string>(), [], Path.GetDirectoryName(Path.GetFullPath(path))!));
        progress.Report(AnalysisStage.AnalysisDatabase, "외부 분석 결과 · Common/Analysis SHA-256 확인 중");
        try
        {
            var opened = await Task.Run(() => ExternalAnalysisReader.Open(path));
            var manifest = opened.Manifest; var result = opened.Result;
            var selection = new EvidenceIntakeSelection(manifest.Manufacturer, manifest.Model, manifest.SourceFolders ?? new Dictionary<string, string>(), [], result.CaseDirectory);
            progress.Prepare(selection); progress.Report(AnalysisStage.AnalysisDatabase, "외부 분석 결과 · DB 쌍과 해시 검증 완료");
            var data = await Task.Run(() => { var presentation = new CasePresentation(result) { Browser=EvidenceBrowserIndex.Load(result) }; presentation.ConfigureOrigins(manifest.SourceFolders ?? new Dictionary<string,string>(), manifest.EvidenceLinks ?? []); presentation.LoadFlights(); return presentation; });
            if (manifest.SelectedSessionId is { } id && !data.Flights.Any(f => f.SessionId == id))
                throw new InvalidDataException("선택한 세션에 표시 가능한 궤적이 없습니다.");
            var fileCounts = await Task.Run(() => EvidenceFileInventory.Count(selection, browser: data.Browser));
            workspace.Configure(false, selection, data.Browser); workspace.Presentation = data;
            dashboard.ShowResult(selection, result, data, fileCounts);
            if (manifest.SelectedSessionId is { } selected) dashboard.SelectFlight("S" + selected);
            ResetViews(); progress.Complete(); ProgressHost.Visibility = Visibility.Collapsed; ShowDashboard();
            Title = "CERBERUS · 외부 분석 결과 · 읽기 전용";
            var arguments = Environment.GetCommandLineArgs(); var pageIndex = Array.IndexOf(arguments, "--page");
            if (pageIndex >= 0 && pageIndex + 1 < arguments.Length && arguments[pageIndex + 1] is "analysis" or "timeline" or "flight" or "files")
                await Navigate(arguments[pageIndex + 1]);
            WindowState = WindowState.Normal; Show(); Activate();
        }
        catch (Exception ex) { ShowResultError(ex); }
    }
    private async Task OpenCompletedResult(string manifest)
    {
        ProgressHost.Visibility = Visibility.Visible; DemoArrow.Visibility = Visibility.Collapsed;
        try
        {
            var result = JsonSerializer.Deserialize<DesktopRunResult>(await File.ReadAllTextAsync(manifest), DesktopEngineClient.Json) ?? throw new InvalidDataException("분석 결과 파일이 비어 있습니다.");
            var requestFile = Path.Combine(Path.GetDirectoryName(result.CaseDirectory)!, "_desktop", "request.json");
            var request = JsonSerializer.Deserialize<DesktopRunRequest>(await File.ReadAllTextAsync(requestFile), DesktopEngineClient.Json) ?? throw new InvalidDataException("사건 입력 정보를 찾을 수 없습니다.");
            if (!string.Equals(Path.GetFullPath(request.CaseDirectory), Path.GetFullPath(result.CaseDirectory), StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("사건 경로가 다릅니다.");
            var selection = new EvidenceIntakeSelection(request.Manufacturer, request.Model, request.SourceFolders, request.FlightRecords, Path.GetDirectoryName(result.CaseDirectory)!, request.DjiKeys, request.FlightRecordPlatform, request.AdditionalInputs?.FirstOrDefault(i=>i.Key=="aircraft-sd")?.Path);
            progress.Prepare(selection); progress.Report(AnalysisStage.AnalysisDatabase, "저장된 실제 분석 결과 검증");
            await Task.Run(()=>AnalysisResultReader.Validate(result));
            string? preparationWarning=null;
            if(selection.SourcePaths.Values.Any(p=>File.Exists(p)||Directory.Exists(p)) && engine is DesktopEngineClient client && await Task.Run(()=>EvidenceBrowserIndex.NeedsPreparation(result)))
            {
                progress.Report(AnalysisStage.AnalysisDatabase,"엔진의 등록된 내부 파일 작업 사본 준비 · 분석 재실행 없음");
                try{await client.PrepareEvidenceBrowserAsync(result.CaseDirectory);}
                catch(Exception error)when(error is IOException or UnauthorizedAccessException){preparationWarning=error.Message;}
            }
            var sessions = await Task.Run(() => { var data = new CasePresentation(result) { Browser=EvidenceBrowserIndex.Load(result) }; data.ConfigureOrigins(selection.SourcePaths, []); data.LoadFlights(); return data; });
            var fileCounts = await Task.Run(() => EvidenceFileInventory.Count(selection, browser: sessions.Browser));
            workspace.Configure(false, selection, sessions.Browser); workspace.Presentation = sessions;if(preparationWarning is not null)workspace.ReportWarning(preparationWarning);dashboard.ShowResult(selection, result, sessions, fileCounts); ResetViews();
            progress.Complete(); ProgressHost.Visibility = Visibility.Collapsed; ShowDashboard();
        }
        catch (Exception ex) { ShowResultError(ex); }
    }
    private void ShowResultError(Exception error)
    {
        ProgressHost.Visibility = Visibility.Collapsed;
        DemoArrow.Visibility = Dashboard.Visibility == Visibility.Visible ? Visibility.Collapsed : Visibility.Visible;
        ResultErrorText.Text = "선택한 파일을 분석 결과로 열 수 없습니다. 완료된 Analysis DB 또는 결과 폴더를 선택하세요.";
        ResultErrorText.ToolTip = error.Message;
        ResultError.Visibility = Visibility.Visible;
    }
    private void CloseResultError(object sender, RoutedEventArgs e) => ResultError.Visibility = Visibility.Collapsed;
    public async Task StartAnalysis(EvidenceIntakeSelection selection)
    {
        if (analysisCancellation is not null) return;
        using var cancellation = new CancellationTokenSource(); analysisCancellation = cancellation;
        progress.Prepare(selection); progress.AllowStop(); DemoArrow.Visibility = Visibility.Collapsed;
        ProgressHost.Visibility = Visibility.Visible; Title = "CERBERUS · 사건 분석";
        var reports = new Progress<EngineProgress>(update =>
        {
            if (cancellation.IsCancellationRequested || analysisCancellation != cancellation) return;
            if (update.Type == "source") progress.BeginSource(update.Detail);
            else if (Enum.TryParse<AnalysisStage>(update.Stage, out var stage)) progress.Report(stage, update.Detail, update.Processed, update.Total);
        });
        try
        {
            progress.Report(AnalysisStage.Detection, "엔진 시작 · 입력 검증");
            if (!EvidenceIntakeViewModel.ValidWorkspaceName(selection.WorkspaceName)) throw new InvalidDataException("작업 폴더 이름을 확인하세요.");
            var name = selection.WorkspaceName.Length > 0 ? selection.WorkspaceName : "CERBERUS_" + DateTime.Now.ToString("yyyyMMdd_HHmmss") + "_" + Guid.NewGuid().ToString("N")[..8];
            var root = Path.Combine(selection.WorkspaceParent, name);
            if (Directory.Exists(root) || File.Exists(root)) throw new IOException("같은 이름의 작업 폴더가 이미 있습니다.");
            var directory = Path.Combine(root, "case");
            var result = await engine.RunAsync(new(selection.Manufacturer, selection.Model, selection.SourceFolders, selection.FlightRecords, directory, selection.DjiKeys, selection.FlightRecordPlatform, selection.AdditionalInputs), reports, cancellation.Token);
            var sessions = await Task.Run(() => { AnalysisResultReader.Validate(result); var data = new CasePresentation(result) { Browser=EvidenceBrowserIndex.Load(result) }; data.ConfigureOrigins(selection.SourcePaths, []); data.LoadFlights(); return data; }, cancellation.Token);
            cancellation.Token.ThrowIfCancellationRequested();
            var fileCounts = await Task.Run(() => EvidenceFileInventory.Count(selection, cancellation.Token, sessions.Browser), cancellation.Token);
            cancellation.Token.ThrowIfCancellationRequested();
            workspace.Configure(false, selection, sessions.Browser); workspace.Presentation = sessions; dashboard.ShowResult(selection, result, sessions, fileCounts); ResetViews();
            progress.Complete(); ProgressHost.Visibility = Visibility.Collapsed; ShowDashboard();
        }
        catch (OperationCanceledException) { progress.Cancelled(); }
        catch (Exception ex) { progress.Fail(ex.Message.Split('\n')[0], ex.ToString()); }
        finally { analysisCancellation = null; }
    }
    private void ShowDashboard()
    {
        Stage.Visibility = DemoArrow.Visibility = Visibility.Collapsed;
        Dashboard.Visibility = Visibility.Visible;
        Dashboard.ScrollToTop();
        Title = "CERBERUS · 사건 대시보드";
        _ = Navigate("dashboard");
    }
    private void ResetViews() { files.Reset(); timeline.Reset(); relations.Reset(); }
    private async void OpenOriginal(string path, string locator)
    { await Navigate("files"); await files.OpenPath(path, locator); }
    private async Task Navigate(string page, string flightId = "flight-evidence-01")
    {
        var version = ++navigationVersion;
        var previousPage = currentPage;
        currentPage = page;
        if (previousPage == "flight" && page != "flight") await flight.Deactivate();
        if (version != navigationVersion) return;
        if (previousPage == "files" && page != "files") files.Deactivate();
        UIElement? content = page switch { "files" => files, "timeline" => timeline, "analysis" => relations, "flight" => flight, _ => null };
        Dashboard.SetPage(content, page);
        Title = "CERBERUS · " + (page switch { "files" => "파일 탐색기", "timeline" => "사건 타임라인", "analysis" => "기록 연결도", "flight" => "비행 궤적", _ => "사건 대시보드" });
        if (page == "flight")
        {
            var data = dashboard.Presentation ?? workspace.Presentation;
            var id = data is not null && flightId == "flight-evidence-01" ? dashboard.SelectedFlight?.Id ?? "" : flightId;
            await flight.Open(id, dashboard.IsDemo, data);
        }
    }
    private void LayoutChanged(object sender, SizeChangedEventArgs e) =>
        Dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Loaded, new Action(AlignBackdrop));
    private void AlignBackdrop()
    {
        if (Scene is null || Panel is null || SceneImage is null || Scene.ActualWidth <= 0) return;
        var inset = Math.Clamp(Root.ActualWidth * .044, 20, 64);
        Stage.Margin = new Thickness(inset);
        var padding = Math.Clamp(Root.ActualWidth * .064, 28, 100);
        Panel.Margin = new Thickness(0, 40, padding, 0);
        Brand.Margin = new Thickness(padding, 25, 0, 0);
        SceneClip.Rect = new Rect(0, 0, Scene.ActualWidth, Scene.ActualHeight);
        var origin = Panel.TranslatePoint(new Point(), SceneImage);
        Backdrop.Viewbox = new Rect(origin, new Size(Panel.ActualWidth, Panel.ActualHeight));
    }
}
