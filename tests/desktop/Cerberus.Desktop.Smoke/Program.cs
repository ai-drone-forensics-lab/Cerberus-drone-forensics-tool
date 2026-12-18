using System.IO;
using System.Windows;
using System.Windows.Media;
using System.Threading;
using System.Windows.Threading;
using Cerberus.EngineClient;
using System.Text.Json;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using Cerberus.Desktop.Views;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Models;
using System.Security.Cryptography;

internal static partial class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        if (args.Contains("--verify-localization")) { VerifyLocalization(); return; }
        VerifyNativePickerCallbacks();
        if (args.Contains("--verify-report-export")) { VerifyReportExport(); return; }
        if (args.Length == 3 && args[0] == "--export-report-sample")
        {
            var result = args[1].EndsWith("desktop-result.json",StringComparison.OrdinalIgnoreCase) ? SavedCaseReader.Open(args[1]).Result : ExternalAnalysisReader.Open(args[1]).Result;
            var data = new CasePresentation(result); data.LoadFlights();
            Console.WriteLine(ForensicReportExporter.Export(data,new("사건 결과 검토용","",""),args[2])); return;
        }
        if (args.Contains("--verify-picker-callbacks")) return;
        if(args.Length==2&&args[0]=="--verify-timeline-pickers"){VerifyTimelinePickers(args[1]);return;}
        if(args.Length==2&&args[0]=="--verify-portable-case"){VerifyPortableCase(args[1]);return;}
        if(args.Length==2&&args[0]=="--verify-standalone-analysis"){VerifyStandaloneAnalysis(args[1]);return;}
        if(args.Contains("--verify-demo-ui-review")){VerifyDemoUiReview();return;}
        if(args.Contains("--preview-demo-ui")){VerifyDemoUiReview(true);return;}
        if(args.Length==2&&args[0]=="--verify-ui-feedback-december"){VerifyUiFeedbackDecember(args[1]);return;}
        if (args.Length==2&&args[0]=="--verify-behavior-graph-layout") { VerifyBehaviorGraphLayout(args[1]); return; }
        if (args.Contains("--verify-browser-paths200")) { VerifyBrowserPaths200(); return; }
        if (args.Length == 2 && args[0] == "--verify-assessments201") { VerifyAssessments201(args[1]); return; }
        if (args.Length == 2 && args[0] == "--verify-second-feedback") { VerifySecondFeedback(args[1]); return; }
        if (args.Contains("--verify-key-template")) { VerifyKeyTemplate(); return; }
        if (args.Contains("--verify-native-picker")) { VerifyNativePicker(); return; }
        if (args.Length == 2 && args[0] == "--verify-design-feedback") { VerifyDesignFeedback(args[1]); return; }
        if (args.Length >= 1 && args[0] == "--verify-execution-display") { VerifyExecutionDisplay(args.Length > 1 ? args[1] : null); return; }
        if (args.Length == 2 && args[0] == "--verify-result-navigation") { VerifyResultNavigation(args[1]); return; }
        if(args.Length==2&&args[0]=="--verify-engine-browser"){VerifyEngineBrowser(args[1]);return;}
        if (args.Contains("--verify-input-intake")) { VerifyInputIntake(); return; }
        if (args.Length>1 && args[0]=="--verify-point-origins") { VerifyPointOrigins(args[1]); return; }
        if (args.Length>1 && args[0]=="--verify-process-cancel") { VerifyProcessCancellation(args[1]); return; }
        if (args.Length>1 && args[0]=="--verify-result-schema") { VerifyResultSchema(args[1]); return; }
        if (args.Contains("--verify-origin-navigation")) { VerifyOriginNavigation(); return; }
        if (args.Length > 0 && args[0] == "--verify-workflow-ui") { VerifyWorkflowUi(args.Length > 1 ? args[1] : null); return; }
        if (args.Length > 0 && args[0] == "--verify-evidence-modes") { VerifyEvidenceModes(args.Length > 1 ? args[1] : null); return; }
        if (args.Length == 2 && args[0] == "--verify-atom164") { VerifyAtom164(args[1]); return; }
        if (args.Contains("--verify-cross-model")) { VerifyCrossModel(); return; }
        if (args.Contains("--verify-portability")) { VerifyPortability(); return; }
        if (args.Length == 2 && args[0] == "--verify-narrative") { VerifyNarrative(args[1]); return; }
        if (args.Length == 2 && args[0] == "--verify-connections") { VerifyConnections(args[1]); return; }
        if (args.Length == 2 && args[0] == "--verify-track-ui") { VerifyTrackHost(args[1]); return; }
        if (args.Length == 2 && args[0] == "--verify-track-gestures") { VerifyTrackHost(args[1], true); return; }
        if (args.Length == 2 && args[0] == "--verify-tracks") { VerifyTracks(args[1]); return; }
        if (args.Length == 2 && args[0] == "--verify-live-ui") { VerifyAcceptedTime(args[1], true); return; }
        if (args.Length == 2 && args[0] == "--verify-accepted-time") { VerifyAcceptedTime(args[1]); return; }
        if (args.Contains("--engine-integration")) { EngineIntegration(); return; }
        var folder = Path.Combine(Path.GetTempPath(), "cerberus-intake-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(folder);
        try
        {
            var source = Directory.CreateDirectory(Path.Combine(folder, "source")).FullName;
            var target = Directory.CreateDirectory(Path.Combine(folder, "target")).FullName;
            var dialogs = new FakeDialogs();
            var vm = new EvidenceIntakeViewModel(dialogs);
            var demoRequests = 0;
            EvidenceIntakeSelection? routedSelection = null;
            vm.DemoRequested += () => demoRequests++;
            vm.SelectionPrepared += selection => routedSelection = selection;
            vm.Demo.Execute(null);
            Check(demoRequests == 1 && vm.Step == 0, "Demo command requests dashboard without changing intake");
            vm.Next.Execute(null);
            Check(vm.Step == 0 && vm.Notice.Length > 0, "Required plugin validation");
            vm.SelectManufacturer.Execute(vm.Manufacturers[1]);
            Check(vm.IsDji && vm.Models.Contains("Neo 2"), "DJI model list");
            vm.SelectedModel = "Neo 2";
            Check(vm.SupportsNewAnalysis && vm.Models.Contains("DJI Fly"), "DJI aircraft and Fly are available at model selection");
            vm.SelectManufacturer.Execute(vm.Manufacturers[0]); vm.SelectedModel = "X1 Pro";
            vm.Next.Execute(null);
            vm.Next.Execute(null);
            Check(vm.Step == 1 && vm.Notice.Length > 0, "Required evidence validation");
            dialogs.Folder = source;
            vm.PickSource.Execute(vm.Sources[0]);
            dialogs.Folder = null;
            vm.PickSource.Execute(vm.Sources[0]);
            Check(vm.Sources[0].Path == source, "Picker cancel preserves selection");
            vm.Next.Execute(null);
            Check(vm.Step == 2, "Evidence advances to workspace");
            vm.WorkspacePath = source;
            vm.Next.Execute(null);
            Check(vm.PreparedSelection is null && vm.Notice.Contains("겹치지"), "Reject overlapping workspace");
            vm.WorkspacePath = target;
            vm.Next.Execute(null);
            Check(vm.PreparedSelection?.Model == "X1 Pro" && routedSelection == vm.PreparedSelection && dialogs.Messages == 0, "Prepared evidence routes to dashboard without engine execution");
            Check(!Directory.EnumerateFileSystemEntries(target).Any(), "UI does not copy evidence");
            vm.Sources[0].Path = null;
            Check(vm.PreparedSelection is null, "Changing evidence invalidates prepared selection");
            vm.SelectManufacturer.Execute(vm.Manufacturers[1]);
            dialogs.FlightRecords = [Path.Combine(folder, "FlightRecord.txt")];
            File.WriteAllText(dialogs.FlightRecords[0], "fixture");
            vm.PickFlightRecords.Execute(null);
            vm.SelectManufacturer.Execute(vm.Manufacturers[0]);
            Check(!vm.IsDji && vm.SelectedModel == "기종 선택" && vm.PreparedSelection is null, "Changing manufacturer clears model");
            vm.SelectManufacturer.Execute(vm.Manufacturers[1]);
            Check(!vm.FlightRecordCaption.Contains("FlightRecord.txt"), "Hidden DJI files are not reused");
            var dashboard = new DashboardViewModel();
            dashboard.ShowDemo();
            Check(dashboard.IsDemo && dashboard.Files.Count == 8 && dashboard.Sources.Sum(s => s.Count) == 8, "Demo evidence totals match source files");
            Check(dashboard.Files.Any(f => f.Path == "ios/Documents/transfer.json"), "Demo paths match web fixtures");
            dashboard.ShowLocal(routedSelection!);
            Check(!dashboard.IsDemo && dashboard.Duration == "—" && dashboard.FileCount == "—" && dashboard.Files.Count == 1 && dashboard.Files[0].Path == source,
                "Real intake excludes demo files and metrics");
            dashboard.ShowDemo();
            Check(dashboard.Files.Count == 8 && !dashboard.Files.Any(f => f.Path == source), "Demo does not retain real source paths");
            var returned = false;
            dashboard.ReturnRequested += () => returned = true;
            dashboard.ReturnToIntake.Execute(null);
            Check(returned, "Dashboard requests return to preserved intake");
            var fixture = CaseFixture.Current;
            Check(fixture.Records.Count == 16 && fixture.Records.Select(r => r.Id).Distinct().Count() == 16, "Timeline fixture has 16 distinct original records");
            Check(fixture.Groups.SelectMany(g => g.Ids).Order().SequenceEqual(fixture.Records.Select(r => r.Id).Order()), "Timeline groups preserve every source record");
            Check(fixture.Graph.GetProperty("connections").EnumerateObject().All(c => c.Value.GetProperty("ids").EnumerateArray().All(id => fixture.Records.Any(r => r.Id == id.GetString()))), "Mind map links only existing evidence records");
            var workspace = new EvidenceWorkspace(); workspace.Configure(true);
            var csv = workspace.Find("aircraft/logs/flight_001.csv")!;
            var csvPreview = EvidenceReader.Read(workspace, csv, "표 보기", 0);
            Check(csvPreview.Table?.Columns.Contains("relative_alt_m") == true && Convert.ToString(csvPreview.Table.Rows[0]["state"]) == "airborne", "CSV preview preserves fields and original values");
            var db = workspace.Find("android/databases/account.db")!;
            var sqlite = EvidenceReader.Read(workspace, db, "표 보기", 0, "session", 31);
            Check(sqlite.Tables?.Contains("session") == true && sqlite.Table!.Rows.Cast<System.Data.DataRow>().Any(r => Convert.ToString(r["__cerberus_rowid"]) == "31"), "SQLite locator retains source rowid");
            var hex = EvidenceReader.Read(workspace, csv, "HEX", 0);
            Check(hex.Text.StartsWith("Offset (h)") && hex.Text.Contains("00000000") && hex.HasNext, "HEX preview uses original bytes and paging");
            File.WriteAllText(Path.Combine(source, "quoted.csv"), "name,value\r\n\"a,b\",\"quoted \"\"x\"\"\"\r\n");
            var physicalDb = Path.Combine(source, "account.db"); File.Copy(db.FullPath!, physicalDb);
            var originalHash = SHA256.HashData(File.ReadAllBytes(physicalDb));
            workspace.Configure(false, routedSelection);
            var localCsv = workspace.Find("aircraft/quoted.csv")!;
            var quoted = EvidenceReader.Read(workspace, localCsv, "표 보기", 0);
            Check(Convert.ToString(quoted.Table!.Rows[0]["name"]) == "a,b" && Convert.ToString(quoted.Table.Rows[0]["value"]) == "quoted \"x\"", "Native CSV reader supports quoted fields");
            var localDb = workspace.Find("aircraft/account.db")!;
            EvidenceReader.Read(workspace, localDb, "표 보기", 0);
            Check(SHA256.HashData(File.ReadAllBytes(physicalDb)).SequenceEqual(originalHash) && !File.Exists(physicalDb + "-wal") && !File.Exists(physicalDb + "-shm"), "SQLite viewing preserves evidence bytes and creates no source sidecars");
            Check(!workspace.IsDemo && workspace.Roots.Count == 1 && workspace.Find("android/databases/account.db") is null, "Local explorer does not expose demo files");
            Check(workspace.Find("../account.db") is null, "Explorer rejects paths outside registered roots");
            var pages = new List<string>(); dashboard.PageRequested += pages.Add;
            foreach (var routeTarget in new[] { "files", "timeline", "flight", "analysis" }) dashboard.Navigate.Execute(routeTarget);
            dashboard.Navigate.Execute("invalid");
            Check(pages.SequenceEqual(new[] { "files", "timeline", "flight", "analysis" }), "Sidebar routes all four pages and rejects unknown routes");
            var app = new Application();
            app.Resources["UiText"] = new UiTextConverter();
            UiLanguage.Initialize();
            UiLanguage.Set("ko", persist: false);
            var resources = new ResourceDictionary { Source = new Uri("/Cerberus.Desktop;component/Themes/Intake.xaml", UriKind.Relative) };
            app.Resources.MergedDictionaries.Add(resources);
            foreach (var f in Fonts.GetFontFamilies(new Uri("pack://application:,,,/Cerberus.Desktop;component/Assets/Fonts/")))
                Console.WriteLine("Embedded family: " + f.Source);
            foreach (var key in new[] { "BodyFont", "HeadingFont" })
            {
                var family = (FontFamily)resources[key];
                var typeface = new Typeface(family, FontStyles.Normal, key == "HeadingFont" ? FontWeights.Bold : FontWeights.Normal, FontStretches.Normal);
                Check(typeface.TryGetGlyphTypeface(out var glyph), key + " resolves");
                var expectedFamily = key == "HeadingFont" ? "IBM Plex Sans KR" : "Pretendard";
                Check(glyph!.FamilyNames.Values.Any(n=>n.Contains(expectedFamily,StringComparison.OrdinalIgnoreCase)),key+" uses actual " + expectedFamily + " glyphs rather than a system fallback");
                Console.WriteLine(key + ": " + string.Join(", ", glyph!.FamilyNames.Values));
            }
            foreach (var theme in new[] { "Icons", "Workspace", "Controls", "Calendar" })
                app.Resources.MergedDictionaries.Add(new ResourceDictionary { Source = new Uri($"/Cerberus.Desktop;component/Themes/{theme}.xaml", UriKind.Relative) });
            var picker = new DatePicker { Style = (Style)app.FindResource("GlassDate"), SelectedDate = new DateTime(2026, 11, 18) };
            picker.ApplyTemplate();
            var popup = (Popup)picker.Template.FindName("PART_Popup", picker);
            Check(popup.Child is Calendar, "Date template retains the working WPF calendar");
            var calendar = (Calendar)popup.Child;
            calendar.ApplyTemplate();
            var calendarItem = (CalendarItem)calendar.Template.FindName("PART_CalendarItem", calendar);
            calendarItem.ApplyTemplate();
            Check(calendarItem.Template.FindName("PART_MonthView", calendarItem) is Grid && calendarItem.Template.FindName("PART_NextButton", calendarItem) is Button,
                "Calendar exposes date and month navigation parts");
            workspace.Configure(true);
            var filesView = new FilesView(workspace); filesView.Reset();
            filesView.Measure(new Size(1080, 720)); filesView.Arrange(new Rect(0, 0, 1080, 720)); filesView.UpdateLayout();
            var fileTabs = (TabControl)filesView.FindName("FileTabs");
            Check(fileTabs.Items.Count == 1 && fileTabs.SelectedItem is EvidenceNode, "Styled file tabs keep their opened evidence selection");
            var toggles = ((StackPanel)filesView.FindName("SourceButtons")).Children.OfType<RadioButton>().ToArray();
            filesView.SelectSource("android");
            Check(toggles.Single(t => t.IsChecked == true).Tag as string == "android", "Styled source switches preserve exclusive navigation state");
            var timelineView = new RecordsView(workspace, false);
            timelineView.Measure(new Size(1080, 720)); timelineView.Arrange(new Rect(0, 0, 1080, 720)); timelineView.UpdateLayout();
            Check(((DatePicker)timelineView.FindName("StartDate")).SelectedDate == new DateTime(2026, 11, 18), "Timeline filters load with the complete glass templates");
            foreach (var size in new[] { new Size(1080, 720), new Size(800, 540) })
            {
                timelineView.Measure(size); timelineView.Arrange(new Rect(size)); timelineView.UpdateLayout();
                var scroller = (ScrollViewer)timelineView.FindName("Scroller");
                var plot = (Canvas)timelineView.FindName("Canvas");
                var bounds = plot.TransformToAncestor(scroller).TransformBounds(new Rect(plot.RenderSize));
                Check(bounds.Left >= 0 && bounds.Top >= 0 && bounds.Right <= scroller.ActualWidth + 1 && bounds.Bottom <= scroller.ActualHeight + 1,
                    $"Timeline fits all records without scrolling at {size}");
            }
            timelineView.Measure(new Size(1080, 720)); timelineView.Arrange(new Rect(0, 0, 1080, 720)); timelineView.UpdateLayout();
            Check(((TextBox)filesView.FindName("Raw")).FontFamily.Source == ((FontFamily)app.FindResource("BodyFont")).Source,
                "Evidence text uses the shared body font");
            var progress = new AnalysisProgressViewModel();
            progress.Prepare(routedSelection!);
            Check(!progress.Running && progress.CanReturn && progress.Steps.All(s => s.State == "대기"), "Progress waits for engine reports without simulated execution");
            progress.Report(AnalysisStage.Detection, "탐지 중");
            Check(progress.Indeterminate && !progress.CanReturn, "Unknown engine totals use indeterminate progress");
            progress.Report(AnalysisStage.Detection, "탐지 중", 4, 10);
            Check(!progress.Indeterminate && progress.Percentage == 40, "Stage percentage uses reported counts");
            progress.Report(AnalysisStage.Parsing, "파싱 중");
            progress.Report(AnalysisStage.Detection, "stale", 10, 10);
            Check(progress.Steps[0].State == "완료" && progress.Steps[1].State == "진행 중" && progress.Indeterminate, "Stage transition clears totals and ignores stale earlier reports");
            progress.Complete();
            Check(progress.Running, "Progress cannot complete before the final database stage");
            progress.Fail("파싱 실패", "Fixture diagnostic"); progress.Report(AnalysisStage.Analysis, "late");
            Check(progress.HasError && !progress.Running && progress.CanReturn && progress.Steps[1].State == "실패", "Failure preserves stage and diagnostic against late reports");
            progress.Prepare(routedSelection!);
            foreach (var stage in Enum.GetValues<AnalysisStage>()) progress.Report(stage, "처리 중");
            progress.Complete();
            Check(progress.Steps.All(s => s.State == "완료") && !progress.Running && !progress.HasError, "Explicit final completion marks the reported workflow complete");
            progress.Prepare(routedSelection!); progress.Report(AnalysisStage.Detection, "화면 미리보기 · 엔진 실행 없음");
            var progressView = new AnalysisProgressView { DataContext = progress };
            var progressSurface = new Border { Background = new SolidColorBrush(Color.FromRgb(219, 228, 234)), Child = progressView };
            progressSurface.Measure(new Size(1080, 720)); progressSurface.Arrange(new Rect(0, 0, 1080, 720)); progressSurface.UpdateLayout();
            var shell = new Cerberus.Desktop.MainWindow(new FailingEngine());
            var shellIntake = (EvidenceIntakeViewModel)shell.DataContext;
            shellIntake.SelectManufacturer.Execute(shellIntake.Manufacturers[0]); shellIntake.SelectedModel = "X1 Pro";
            shellIntake.Sources[0].Path = source; shellIntake.WorkspacePath = routedSelection!.WorkspaceParent; shellIntake.Step = 2;
            shellIntake.Next.Execute(null);
            Check(((FrameworkElement)shell.FindName("ProgressHost")).Visibility == Visibility.Visible && ((FrameworkElement)shell.FindName("Dashboard")).Visibility == Visibility.Collapsed,
                "Case start opens progress instead of an unprocessed dashboard");
            ((AnalysisProgressViewModel)((FrameworkElement)shell.FindName("ProgressScreen")).DataContext).Return.Execute(null);
            Check(((FrameworkElement)shell.FindName("ProgressHost")).Visibility == Visibility.Collapsed && shellIntake.Sources[0].Path == source,
                "Return from pending analysis preserves intake selections");
            shell.Close();
            var output = Path.Combine(AppContext.BaseDirectory, "ui-checks"); Directory.CreateDirectory(output);
            foreach (var item in new[] { ("files", (FrameworkElement)filesView), ("timeline", (FrameworkElement)timelineView), ("progress", (FrameworkElement)progressSurface) })
            {
                var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap(1080, 720, 96, 96, PixelFormats.Pbgra32);
                bitmap.Render(item.Item2);
                var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder(); encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
                using var stream = File.Create(Path.Combine(output, item.Item1 + ".png")); encoder.Save(stream);
            }
            Console.WriteLine("Desktop smoke checks passed.");
        }
        finally { Directory.Delete(folder, true); }
    }
    private static void Check(bool success, string label)
    {
        if (!success) throw new InvalidOperationException(label);
        Console.WriteLine("PASS " + label);
    }
    private static void VerifyNarrative(string manifest)
    {
        var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var opened = ExternalAnalysisReader.Open(manifest); var data = new CasePresentation(opened.Result);
        Check(data.TimelineFacts.Length > 0, "Actual database yields semantic case events");
        Check(TimelineNarrative.Describe("request", "battery_status_request", "", "") is null, "Routine telemetry requests are excluded");
        Check(TimelineNarrative.Describe("response", "media_request", "", "{\"format_version\":1}") is null, "Serialized protocol responses are excluded");
        Check(data.TimelineFacts.All(f => !f.Title.Contains("format_version") && !f.Title.Contains("{\"")), "Timeline labels contain no raw API names or JSON");
        Check(data.TimelineSessions.SequenceEqual(data.Sessions.Where(s => s.Start.HasValue && s.End.HasValue)), "Timeline scopes retain every UTC result independently of case events");
        var workspace = new EvidenceWorkspace(); workspace.Configure(false); workspace.Presentation = data;
        var view = new RecordsView(workspace, false);
        var host = new Window { Content = view, Width = 1280, Height = 900, Background = new SolidColorBrush(Color.FromRgb(233,234,237)), Title = "CERBERUS · 사건 타임라인 검증" };
        host.Loaded += (_, _) =>
        {
            try
            {
                var choices = ((ComboBox)view.FindName("Scope")).Items.OfType<ComboBoxItem>().Select(i => i.Tag).OfType<SessionChoice>().ToArray();
                Check(choices.SequenceEqual(data.TimelineSessions) && choices.All(s => s.Start.HasValue && s.End.HasValue), "UTC-unconfirmed sessions are absent from the timeline selector");
                var empty = choices.First(s => TimelineNarrative.Stories(data, s.Id, s.Start, s.End, null).Length == 0);
                view.SelectSession(empty.Id);
                Check(((TextBlock)view.FindName("Empty")).Visibility == Visibility.Visible, "UTC result without case events stays selectable and displays an empty timeline");
                view.SelectSession(6); host.UpdateLayout();
                Check(((ComboBox)view.FindName("ClockDomain")).Visibility == Visibility.Collapsed && ((TextBlock)view.FindName("Caption")).Visibility == Visibility.Collapsed, "UTC selector and footer are removed");
                var stories = TimelineNarrative.Stories(data, 6, data.Session(6)!.Start, data.Session(6)!.End, null);
                Check(stories.Length > 0 && stories.All(s => s.Facts.Length <= 3 && s.Facts.All(f => f.Category == s.Category)), "Case narratives retain compact event cards");
                foreach (var fact in stories.SelectMany(s => s.Facts).Take(18)) Check(TimelineNarrative.Record(data, fact).Raw.Length > 0, "Narrative event retains original evidence");
                var visual = new DrawingVisual(); var size = new Size(view.ActualWidth, view.ActualHeight);
                using (var drawing = visual.RenderOpen()) { drawing.DrawRectangle(host.Background, null, new Rect(size)); drawing.DrawRectangle(new VisualBrush(view), null, new Rect(size)); }
                var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap((int)size.Width, (int)size.Height, 96,96,PixelFormats.Pbgra32); bitmap.Render(visual);
                var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder(); encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
                using var stream = File.Create(Path.Combine(Path.GetDirectoryName(manifest)!, "timeline-narrative.png")); encoder.Save(stream);
                Console.WriteLine($"PASS: {data.TimelineFacts.Length} semantic facts, {data.TimelineSessions.Count} eligible sessions; native timeline rendered.");
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); Environment.ExitCode = 1; }
            finally { host.Close(); app.Shutdown(); }
        };
        host.Show(); app.Run();
    }

    private static void VerifyConnections(string manifest)
    {
        var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var opened = ExternalAnalysisReader.Open(manifest); var data = new CasePresentation(opened.Result);
        var workspace = new EvidenceWorkspace(); workspace.Configure(false); workspace.Presentation = data;
        Check(data.Actions(24).Any(a => a.Id == 502), "Android selector retains the explicitly linked aircraft/phone action");
        var view = new RecordsView(workspace, true);
        var host = new Window { Content = view, Width = 1280, Height = 900, Background = new SolidColorBrush(Color.FromRgb(233,234,237)), Title = "CERBERUS · 사건 행동 연결 검증" };
        host.Loaded += (_, _) =>
        {
            try
            {
                void Capture(string name)
                {
                    host.UpdateLayout();
                    var visual = new DrawingVisual(); var size = new Size(view.ActualWidth, view.ActualHeight);
                    using (var drawing = visual.RenderOpen()) { drawing.DrawRectangle(host.Background, null, new Rect(size)); drawing.DrawRectangle(new VisualBrush(view), null, new Rect(size)); }
                    var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap((int)size.Width, (int)size.Height, 96,96,PixelFormats.Pbgra32); bitmap.Render(visual);
                    var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder(); encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
                    using var stream = File.Create(Path.Combine(Path.GetDirectoryName(manifest)!, name + ".png")); encoder.Save(stream);
                }
                string[] Labels() => ((Canvas)view.FindName("Canvas")).Children.OfType<Button>().Select(b => b.Content is TextBlock t ? t.Text : b.Content?.ToString() ?? "").ToArray();
                Check(new[] { "기록", "선택 비행", "식별", "행위", "요청·제어", "촬영물", "기체", "Android", "iOS" }.All(label => Labels().Contains(label)), "Original mindmap structure and all source branches are retained");
                Capture("behavior-mindmap");
                view.SelectSession(24); Check(view.FindName("ActionPicker") is null, "Session graph omits action selection");
                var cross = data.BehaviorEvidence(data.Actions(null).Single(a => a.Id == 502));
                Check(cross.Any(o => o.Phase == "request" && o.Record.Source == "Android") && cross.Any(o => o.Phase == "receive" && o.Record.Source == "기체") && !cross.Any(o => o.Phase == "execute"), "Request/reply uses actual Android/aircraft evidence without inventing execution");
                Check(Labels().Any(label => label.StartsWith("요청 · Android")), "Cross-source request is visibly labelled Android"); Capture("behavior-cross-source");
                view.SelectSession(49);
                Check(data.Actions(49).SelectMany(data.BehaviorEvidence).Any(o => o.Record.Source == "iOS"), "iOS session displays its own actual action evidence"); Capture("behavior-ios");
                view.SelectSession(8);
                Check(data.BehaviorEvidence(data.Actions(null).Single(a => a.Id == 911)).Where(o => o.Phase == "execute").All(o => !o.Accepted), "A911 execution candidates remain unaccepted"); Capture("behavior-pending");
                Console.WriteLine("PASS: Native original-layout behavior mindmaps verified.");
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); Environment.ExitCode = 1; }
            finally { host.Close(); app.Shutdown(); }
        };
        host.Show(); app.Run();
    }

    private static void VerifyTrackHost(string manifest, bool gesturesOnly = false)
    {
        var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var opened = ExternalAnalysisReader.Open(manifest); var data = new CasePresentation(opened.Result); data.LoadFlights();
        var directory = Path.GetDirectoryName(manifest)!;
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        var vm = new DashboardViewModel();
        vm.ShowResult(new("HOVERAir", "X1 Pro", new Dictionary<string,string>(), [], directory), opened.Result, data); vm.SelectFlight("S53");
        var gallery = new DashboardView { DataContext = vm };
        var host = new Window { Content = gallery, Width = 1280, Height = 900, Title = "CERBERUS · 궤적 연결 검증" };
        host.Loaded += async (_, _) =>
        {
            try
            {
                async Task WaitFor(Microsoft.Web.WebView2.Wpf.WebView2 browser, string expression)
                {
                    for (var i = 0; i < 100; i++) { if (await browser.CoreWebView2.ExecuteScriptAsync(expression) == "true") return; await Task.Delay(150); }
                    throw new InvalidDataException("WPF map did not render: " + expression);
                }
                async Task Capture(Microsoft.Web.WebView2.Wpf.WebView2 browser, string name)
                {
                    using var stream = File.Create(Path.Combine(directory, name + ".png"));
                    await browser.CoreWebView2.CapturePreviewAsync(Microsoft.Web.WebView2.Core.CoreWebView2CapturePreviewImageFormat.Png, stream);
                }
                await gallery.RefreshGallery();
                var cardBrowser = (Microsoft.Web.WebView2.Wpf.WebView2)gallery.FindName("Gallery");
                await WaitFor(cardBrowser, "!!document.querySelector('.flight-record-card[data-active=true] canvas.engine-card-route')");
                Check(await cardBrowser.CoreWebView2.ExecuteScriptAsync("(()=>{const p=document.querySelector('.flight-record-card[data-active=true] canvas.engine-card-route');return p.dataset.sessionId==='S53'&&p.dataset.pointCount==='411'&&p.dataset.segmentCount==='12'})()") == "true", "Live WPF gallery displays S53 with all 411 points in 12 segments");
                await Capture(cardBrowser, "wpf-gallery");
                var flight = new FlightView(); host.Content = flight;
                var browser = flight.Children.OfType<Microsoft.Web.WebView2.Wpf.WebView2>().Single();
                foreach (var (id, points, segments, gaps) in new[] { (53, 411, 12, 11), (49, 261, 9, 8), (50, 135, 6, 5) })
                {
                    await flight.Open("S" + id, false, data);
                    await WaitFor(browser, "!!document.querySelector('.fm-nav-overlay[data-point-count]')");
                    Check(await browser.CoreWebView2.ExecuteScriptAsync($"(()=>{{const p=document.querySelector('.fm-nav-overlay');return p.dataset.pointCount==='{points}'&&p.dataset.segmentCount==='{segments}'&&p.dataset.gapCount==='{gaps}'}})()") == "true", $"Live WPF S{id}: exact point/segment/gap counts preserved");
                    await browser.CoreWebView2.ExecuteScriptAsync("document.querySelector('[data-view=top]').click();document.querySelector('[data-adjust=fit]').click()");
                    await Task.Delay(750); await Capture(browser, "wpf-S" + id + "-top");
                    await browser.CoreWebView2.ExecuteScriptAsync("document.querySelector('[data-view=\"3d\"]').click()");
                    Check(await browser.CoreWebView2.ExecuteScriptAsync("document.querySelector('[data-view=\"3d\"]').getAttribute('aria-pressed')==='true'") == "true", $"Live WPF S{id}: 3D control is active");
                    await Task.Delay(1200); await Capture(browser, "wpf-S" + id + "-3d");
                    Check(await browser.CoreWebView2.ExecuteScriptAsync("""
                        (()=>{const canvas=document.querySelector('.maplibregl-canvas'),original=canvas.setPointerCapture,pan=maplibregl.Map.prototype.panBy;let moved=false;
                        canvas.setPointerCapture=()=>{};maplibregl.Map.prototype.panBy=function(offset,options){const before=this.getCenter(),bearing=this.getBearing();const result=pan.call(this,offset,options);moved=this.getCenter().distanceTo(before)>0&&this.getBearing()===bearing;return result;};
                        try{for(const [type,x,y] of [['pointerdown',300,300],['pointermove',360,340],['pointerup',360,340]])canvas.dispatchEvent(new PointerEvent(type,{button:0,pointerId:901,clientX:x,clientY:y,bubbles:true}));return moved;}
                        finally{canvas.setPointerCapture=original;maplibregl.Map.prototype.panBy=pan;}})()
                        """) == "true", $"Live WPF S{id}: left drag moves the map without rotating it");
                    Check(await browser.CoreWebView2.ExecuteScriptAsync("""
                        (()=>{const canvas=document.querySelector('.maplibregl-canvas'),capture=canvas.setPointerCapture,jump=maplibregl.Map.prototype.jumpTo,overlay=document.querySelector('.fm-nav-overlay');
                        const counts=[overlay.dataset.pointCount,overlay.dataset.heightCount,overlay.dataset.segmentCount,overlay.dataset.gapCount].join('/');let rotated=false;
                        canvas.setPointerCapture=()=>{};maplibregl.Map.prototype.jumpTo=function(options){const b=this.getBearing(),p=this.getPitch(),c=this.getCenter();const value=jump.call(this,options);rotated=this.getBearing()!==b&&this.getPitch()!==p&&this.getCenter().distanceTo(c)<.01;return value;};
                        try{for(const [type,x,y] of [['pointerdown',300,300],['pointermove',370,250],['pointerup',370,250]])canvas.dispatchEvent(new PointerEvent(type,{button:0,shiftKey:true,pointerId:902,clientX:x,clientY:y,bubbles:true,cancelable:true}));
                        const shiftRotated=rotated;rotated=false;for(const [type,x,y] of [['pointerdown',300,300],['pointermove',370,250],['pointerup',370,250]])canvas.dispatchEvent(new PointerEvent(type,{button:2,pointerId:903,clientX:x,clientY:y,bubbles:true,cancelable:true}));canvas.focus();const hint=document.querySelector('.fm-camera-hint').getBoundingClientRect(),compass=document.querySelector('.fm-compass').getBoundingClientRect();const separated=hint.left>=compass.right||hint.right<=compass.left||hint.top>=compass.bottom||hint.bottom<=compass.top;return shiftRotated&&!rotated&&separated&&getComputedStyle(canvas).outlineStyle==='none'&&counts===[overlay.dataset.pointCount,overlay.dataset.heightCount,overlay.dataset.segmentCount,overlay.dataset.gapCount].join('/')&&!document.querySelector('.fm-camera-hint').textContent.includes('오른쪽');}
                        finally{canvas.setPointerCapture=capture;maplibregl.Map.prototype.jumpTo=jump;}})()
                        """) == "true", $"Live WPF S{id}: only Shift-left drag rotates; right drag is ignored, mouse focus has no outline, and hint clears the compass");
                    await browser.CoreWebView2.ExecuteScriptAsync("window.playbackCheckStart=Number(document.querySelector('input[type=range]').value);document.querySelector('[data-play]').click()");
                    await Task.Delay(350);
                    Check(await browser.CoreWebView2.ExecuteScriptAsync("(()=>{document.querySelector('[data-play]').click();return Number(document.querySelector('input[type=range]').value)>window.playbackCheckStart})()") == "true", $"Live WPF S{id}: playback advances between one-second ticks");
                }
                if(gesturesOnly){Console.WriteLine("PASS: Actual HOVER WebView camera gestures verified.");return;}
                Check(await browser.CoreWebView2.ExecuteScriptAsync("!document.body.innerText.includes('NaN')&&!document.body.innerText.includes('undefined')") == "true", "Live WPF detail clocks and height fields are valid");
                var workspace = new EvidenceWorkspace(); workspace.Configure(false); workspace.Presentation = data;
                var timeline = new RecordsView(workspace, false); timeline.SelectSession(8);
                Check(((ComboBox)timeline.FindName("ClockDomain")).Items.Count == 1 && ((Cerberus.Desktop.Controls.TimelineTimePicker)timeline.FindName("StartTime")).SelectedTime?.Hours==5, "Timeline filters use UTC without KST or relative-clock options");
                var timelineChoices = ((ComboBox)timeline.FindName("Scope")).Items.OfType<ComboBoxItem>().Select(i => i.Tag).OfType<SessionChoice>().ToArray();
                Check(timelineChoices.SequenceEqual(data.TimelineSessions) && timelineChoices.All(s => s.Start.HasValue && s.End.HasValue), "Timeline selector includes every UTC analysis result");
                var emptySession = timelineChoices.First(s => TimelineNarrative.Stories(data, s.Id, s.Start, s.End, null).Length == 0);
                timeline.SelectSession(emptySession.Id);
                Check(((TextBlock)timeline.FindName("Empty")).Visibility == Visibility.Visible, "UTC result without events shows an explicit empty timeline");
                timeline.SelectSession(8);
                var canvas = (Canvas)timeline.FindName("Canvas");
                var panels = canvas.Children.OfType<Border>().ToArray();
                Check(panels.Length is > 0 and <= 6 && panels.All(p => Canvas.GetLeft(p) >= 0 && Canvas.GetLeft(p) + p.Width <= canvas.Width), "Semantic timeline cards stay inside the one-page canvas");
                Check(data.Sessions.All(s => !System.Text.RegularExpressions.Regex.IsMatch(s.Label, @"\bS\d+\b")) && data.Actions(8).All(a => !System.Text.RegularExpressions.Regex.IsMatch(a.Label, @"\bA\d+\b")), "User-facing selectors hide internal session and action IDs");
                var identityGroups = data.Identities();
                var aircraftIdentity = identityGroups.Single(i => i.Kind == "aircraft");
                Check(aircraftIdentity.Sources.Order().SequenceEqual(new[] { "aircraft", "android", "ios" }) && aircraftIdentity.Count == 137, "Shared aircraft identity includes all three real sources and 137 observations");
                Check(data.IdentityEvidence(aircraftIdentity).Select(r => r.Source).Distinct().Count() == 3, "Identity evidence opens actual observations from all three sources");
                Check(data.ActionEvidence(data.Actions(null).Single(a => a.Id == 825)).Any(r => r.Id == "E1661"), "Action graph retains a confirmed-fact event without a direct action_id");
                var identityView = new RecordsView(workspace, true);
                ((ComboBox)identityView.FindName("Scope")).SelectedIndex = 0;
                Check(identityView.FindName("ActionPicker") is null, "Record connections open the identity/source overview before a single action");
                var identityLabels = ((Canvas)identityView.FindName("Canvas")).Children.OfType<Button>().Select(b => b.Content is TextBlock t ? t.Text : b.Content?.ToString() ?? "").ToArray();
                Check(new[] { "기체", "Android", "iOS" }.All(source => identityLabels.Any(label => label.StartsWith(source + " · "))), "Identity graph visibly contains aircraft, Android and iOS nodes");
                Check(data.Actions(24).Any(a => a.Id == 502), "Phone session selector includes actions explicitly linked through its session_link");
                var crossSource = data.BehaviorEvidence(data.Actions(null).Single(a => a.Id == 502));
                Check(crossSource.Any(o => o.Phase == "request" && o.Record.Source == "Android") && crossSource.Any(o => o.Phase == "receive" && o.Record.Source == "기체") && !crossSource.Any(o => o.Phase == "execute"), "Cross-source request/reply chain uses actual events without inventing execution");
                var pendingEvidence = data.BehaviorEvidence(data.Actions(null).Single(a => a.Id == 911));
                Check(pendingEvidence.Where(o => o.Phase == "execute").All(o => !o.Accepted), "Rejected execution candidates remain pending in behavior graph");
                Check(data.LinkedSessions(8).Any(s => s.Source == "Android" && s.State == "linked") && !data.LinkedSessions(8).Any(s => s.Source == "iOS"), "Related-flight context preserves actual source links instead of forcing iOS into Android flight");
                var behaviorView = new RecordsView(workspace, true);
                var behaviorLabels = ((Canvas)behaviorView.FindName("Canvas")).Children.OfType<Button>().Select(b => b.Content is TextBlock t ? t.Text : b.Content?.ToString() ?? "").ToArray();
                Check(new[] { "식별", "행위", "요청·제어", "촬영물", "기체", "Android", "iOS" }.All(label => behaviorLabels.Contains(label)), "Actual behavior view preserves original four-branch mindmap and three source branches");
                foreach (var (name, control) in new[] { ("timeline-utc", (FrameworkElement)timeline), ("relations-clean", (FrameworkElement)identityView), ("behavior-mindmap", (FrameworkElement)behaviorView), ("files-empty", (FrameworkElement)new FilesView(workspace)) })
                {
                    if (control is FilesView files) files.Reset();
                    host.Content = control; host.UpdateLayout(); await Task.Delay(150);
                    var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap((int)control.ActualWidth, (int)control.ActualHeight, 96, 96, PixelFormats.Pbgra32); bitmap.Render(control);
                    var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder(); encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
                    using var stream = File.Create(Path.Combine(directory, name + ".png")); encoder.Save(stream);
                }
                Check(vm.CaseId == "외부 분석 결과" && !vm.FlightCount.Contains("S53") && vm.Period.EndsWith("UTC"), "Dashboard hides hash/session identifiers and labels real times UTC");
                flight.Dispose(); gallery.Dispose(); Console.WriteLine("PASS: Native WPF maps, UTC timeline, selectors and empty evidence state verified.");
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); Environment.ExitCode = 1; }
            finally { host.Close(); app.Shutdown(); }
        };
        host.Show(); app.Run();
    }

    private static void VerifyTracks(string manifest)
    {
        var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var opened = ExternalAnalysisReader.Open(manifest);
        var data = new CasePresentation(opened.Result); data.LoadFlights();
        foreach (var (id, count, segments, distance) in new[] { (53L, 411, 12, "67.9"), (49L, 261, 9, "60.5"), (50L, 135, 6, "11.9") })
        {
            var card = data.Flights.Single(f => f.SessionId == id);
            Check(card.Utc && card.Samples.Sum(g => g.Length) == count && card.Samples.Length == segments, $"S{id}: exact UTC sample and segment counts reach UI");
            Check(card.Distance.StartsWith(distance) && card.Samples.SelectMany(g => g).All(p => p.Sec >= 0 && p.Sec <= card.DurationSeconds + .001), $"S{id}: engine distance and selected clock span preserved");
            using var db = AnalysisResultReader.Open(opened.Result.AnalysisDatabase);
            using var query = db.CreateCommand();
            query.CommandText = "SELECT record_id,lat,lon,segment_no FROM norm_record WHERE analysis_run_id=$run AND session_id=$session AND segment_no IS NOT NULL ORDER BY utc_s,source_order,record_id";
            query.Parameters.AddWithValue("$run", opened.Result.AnalysisRunId); query.Parameters.AddWithValue("$session", id);
            using var rows = query.ExecuteReader();
            foreach (var point in card.Samples.SelectMany(g => g))
                Check(rows.Read() && rows.GetInt64(0) == point.RecordId && rows.GetDouble(1) == point.Latitude && rows.GetDouble(2) == point.Longitude && rows.GetInt64(3) == point.Segment, "Track sample identity, coordinates and boundaries preserved");
        }
        var scenario = data.Flights.Single(f => f.SessionId == 53);
        Check(scenario.Samples.SelectMany(g => g).Count(p => p.Alt is null) == 31, "S53: all 31 heights from another origin remain unknown on selected axis");
        using (var db = AnalysisResultReader.Open(opened.Result.AnalysisDatabase))
        using (var query = db.CreateCommand())
        {
            query.CommandText = "SELECT count(*) FROM action WHERE execute_verdict='user_request'";
            Check(Convert.ToInt32(query.ExecuteScalar()) == 7, "Seven accepted-time verdicts preserved");
            query.CommandText = "SELECT link_state FROM action WHERE action_id=911";
            Check(Convert.ToString(query.ExecuteScalar()) == "pending", "A911 remains pending");
        }
        var badPath = Path.Combine(Path.GetDirectoryName(manifest)!, "invalid-common-check.json");
        File.WriteAllText(badPath, JsonSerializer.Serialize(opened.Manifest with { CommonSha256 = new string('0', 64) }, DesktopEngineClient.Json));
        var rejected = false;
        try { ExternalAnalysisReader.Open(badPath); } catch (InvalidDataException) { rejected = true; }
        Check(rejected, "External loader rejects a mismatched Common hash");
        var events = data.Flights.ToDictionary(f => f.Id, f => data.Events(f.SessionId, size: 500).Records.Select(r => new { r.Id, r.Title, r.Source, r.Time, r.Path, r.Locator, r.RecordId, Sec = r.UtcSeconds - f.BaseTime }));
        File.WriteAllText(Path.Combine(Path.GetDirectoryName(manifest)!, "map-payload.json"), JsonSerializer.Serialize(new { cards = data.Flights, selected = "S53", events }, DesktopEngineClient.Json));
        Console.WriteLine($"PASS: {data.Flights.Count} actual flight cards; S53/S49/S50 verified against source rows.");
        app.Shutdown();
    }

    private static void VerifyAcceptedTime(string manifest, bool live = false)
    {
        var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var result = JsonSerializer.Deserialize<DesktopRunResult>(File.ReadAllText(manifest), DesktopEngineClient.Json)!;
        AnalysisResultReader.Validate(result);
        Check(result.EngineVersion == "0.7.0+local.accepted-time" && result.RecordCount == 635381, "Updated report version and complete record count verified");
        var ids = new List<long>();
        for (var offset = 0; ; offset += 100)
        {
            var rows = AnalysisResultReader.Read(result, "analysis", offset);
            foreach (System.Data.DataRow row in rows.Rows)
                if (Convert.ToString(row["실행판정"]) == "user_request") ids.Add(Convert.ToInt64(row["행동"]));
            if (rows.Rows.Count < 100) break;
        }
        Check(ids.SequenceEqual(new long[] { 417, 825, 909, 910, 911 }), "WPF action queries preserve all five updated execution verdicts");
        var vm = new DashboardViewModel();
        vm.ShowResult(new("HOVERAir", "X1 Pro", new Dictionary<string,string>(), [], result.CaseDirectory), result);
        Check(vm.VerdictSummary.Contains("5건") && vm.FileCount == "—", "Dashboard shows actual verdict counts without inventing missing evidence totals");
        var presentation = vm.Presentation!;
        Check(presentation.Flights.Count > 0 && presentation.Flights.All(f => f.Samples.SelectMany(g => g).All(p => double.IsFinite(p.Latitude) && double.IsFinite(p.Longitude))), "Real map cards contain only actual valid GNSS samples");
        var selected = vm.SelectedFlight!;
        var point = selected.Samples.SelectMany(g => g).First();
        using (var db = AnalysisResultReader.Open(result.AnalysisDatabase))
        using (var query = db.CreateCommand())
        {
            query.CommandText = "SELECT lat,lon,segment_no FROM norm_record WHERE record_id=$id"; query.Parameters.AddWithValue("$id", point.RecordId);
            using var reader = query.ExecuteReader(); reader.Read();
            Check(reader.GetDouble(0) == point.Latitude && reader.GetDouble(1) == point.Longitude && reader.GetInt64(2) == point.Segment, "Map coordinates and segment identity exactly match the engine DB");
        }
        var workspace = new EvidenceWorkspace(); workspace.Configure(false); workspace.Presentation = presentation;
        var timeline = new RecordsView(workspace, false); var graph = new RecordsView(workspace, true);
        graph.SelectSession(presentation.DefaultSession);
        var action = presentation.Actions(presentation.DefaultSession).Single(a => a.Id == 911);
        Check(action.Id == 911 && action.Execute == "user_request" && action.LinkState == "pending", "Original graph preserves A911 execution attribution and pending linkage together");
        var scope = (ComboBox)timeline.FindName("Scope");
        Check(!scope.Items.OfType<ComboBoxItem>().Any(i => i.Tag is SessionChoice { Start: null }), "Relative-only session is not offered by UTC timeline");
        var directory = Path.GetDirectoryName(manifest)!;
        foreach (var (name, control) in new[] { ("real-timeline", (FrameworkElement)timeline), ("real-graph", (FrameworkElement)graph) })
        {
            var surface = new Border { Background = new SolidColorBrush(Color.FromRgb(233,234,237)), Child = control }; surface.Measure(new Size(1080, 720)); surface.Arrange(new Rect(0, 0, 1080, 720)); surface.UpdateLayout();
            var shot = new System.Windows.Media.Imaging.RenderTargetBitmap(1080, 720, 96, 96, PixelFormats.Pbgra32); shot.Render(surface);
            var png = new System.Windows.Media.Imaging.PngBitmapEncoder(); png.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(shot));
            using var stream = File.Create(Path.Combine(directory, name + ".png")); png.Save(stream);
        }
        var events = presentation.Events(selected.SessionId, selected.Utc ? null : presentation.Session(selected.SessionId)?.Clock, size: 500).Records.Select(r => new { r.Id, r.Title, r.Source, r.Time, r.Path, r.Locator, r.RecordId, Sec = (selected.Utc ? r.UtcSeconds : r.RelativeSeconds) - selected.BaseTime });
        File.WriteAllText(Path.Combine(directory,"map-payload.json"), JsonSerializer.Serialize(new { cards = presentation.Flights, selected = selected.Id, events = new Dictionary<string,object>{{selected.Id,events}} }, DesktopEngineClient.Json));
        var view = new DashboardView { DataContext = vm };
        view.Measure(new Size(1280, 800)); view.Arrange(new Rect(0, 0, 1280, 800)); view.UpdateLayout();
        var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap(1280, 800, 96, 96, PixelFormats.Pbgra32); bitmap.Render(view);
        var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder(); encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
        using (var stream = File.Create(Path.Combine(Path.GetDirectoryName(manifest)!, "verified-dashboard.png"))) encoder.Save(stream);
        if (live)
        {
            SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
            var host = new Window { Content = view, Width = 1280, Height = 900, Title = "CERBERUS · UI 호스트 검증", WindowStartupLocation = WindowStartupLocation.CenterScreen };
            host.Show();
            async Task VerifyHost()
            {
                await view.RefreshGallery();
                var browser = (Microsoft.Web.WebView2.Wpf.WebView2)view.FindName("Gallery");
                Check(browser.CoreWebView2 is not null, "Live WPF window initializes the HWND renderer without D3D composition failure");
                var count = await browser.CoreWebView2!.ExecuteScriptAsync("document.querySelectorAll('.flight-record-card').length");
                Check(Convert.ToInt32(count) == presentation.Flights.Count, "Live WebView2 host receives the actual session payload rather than cached fixtures");
                var scroll = (ScrollViewer)view.FindName("DashboardScroll"); scroll.ScrollToVerticalOffset(400);
                await Task.Delay(8000);
                var ready = await browser.CoreWebView2.ExecuteScriptAsync("!!document.querySelector('.flight-record-card[data-active=true] canvas.engine-card-route')");
                Check(ready == "true", "Live WPF gallery paints actual trajectory even when background tiles are unavailable");
                using var stream = File.Create(Path.Combine(directory, "live-gallery.png"));
                await browser.CoreWebView2.CapturePreviewAsync(Microsoft.Web.WebView2.Core.CoreWebView2CapturePreviewImageFormat.Png, stream);
            }
            var task = VerifyHost(); var frame = new DispatcherFrame();
            task.ContinueWith(_ => Dispatcher.CurrentDispatcher.BeginInvoke(new Action(() => frame.Continue = false)), TaskScheduler.FromCurrentSynchronizationContext());
            if (!task.IsCompleted) Dispatcher.PushFrame(frame);
            task.GetAwaiter().GetResult(); host.Close();
        }
        view.Dispose(); app.Shutdown();
    }
    private sealed class FailingEngine : IDesktopEngine
    {
        public Task<DesktopRunResult> RunAsync(DesktopRunRequest request, IProgress<EngineProgress> progress, CancellationToken cancellation)
            => Task.FromException<DesktopRunResult>(new IOException("Fixture engine failure"));
    }
    private static void EngineIntegration()
    {
        var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        var configPath = Environment.GetEnvironmentVariable("CERBERUS_ENGINE_CONFIG") ?? throw new Exception("Set CERBERUS_ENGINE_CONFIG");
        using var config = JsonDocument.Parse(File.ReadAllText(configPath));
        var directory = new DirectoryInfo(AppContext.BaseDirectory);
        while (directory is not null && !File.Exists(Path.Combine(directory.FullName, "eng", "desktop_bridge.py"))) directory = directory.Parent;
        var repo = directory?.FullName ?? throw new DirectoryNotFoundException("UI bridge checkout not found");
        var source = Environment.GetEnvironmentVariable("CERBERUS_TEST_SOURCE") ?? Path.Combine(repo, ".local", "desktop-integration", "ios");
        var output = Path.Combine(repo, ".local", "desktop-integration", "wpf-runs"); Directory.CreateDirectory(output);
        var hashes = Directory.GetFiles(source, "*", SearchOption.AllDirectories).ToDictionary(p => p, p => Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(p))));
        var shell = new Cerberus.Desktop.MainWindow(new DesktopEngineClient(repo, configPath));
        var vm = (EvidenceIntakeViewModel)shell.DataContext;
        var djiModel = Environment.GetEnvironmentVariable("CERBERUS_TEST_DJI_MODEL");
        var manufacturer=Environment.GetEnvironmentVariable("CERBERUS_TEST_MANUFACTURER") ?? (djiModel is null?"HOVERAir":"DJI");
        var model=Environment.GetEnvironmentVariable("CERBERUS_TEST_MODEL") ?? djiModel ?? "X1 Pro";
        vm.SelectManufacturer.Execute(vm.Manufacturers.Single(m=>m.Name==manufacturer)); vm.SelectedModel = model;
        if(Environment.GetEnvironmentVariable("CERBERUS_TEST_INPUTS") is {} inputs)
            foreach(var (role,path) in JsonSerializer.Deserialize<Dictionary<string,string>>(inputs)!)vm.Sources.Single(s=>s.Key==role).Path=path;
        else vm.Sources.Single(s => s.Key == (manufacturer=="HOVERAir" ? "ios" : "aircraft")).Path = source;
        if(Environment.GetEnvironmentVariable("CERBERUS_TEST_ATOM_SD") is {} sd) vm.AtomSd.Path = sd;
        vm.WorkspacePath = output; vm.Step = 2;
        vm.Next.Execute(null);
        var task = shell.CurrentAnalysisTask ?? throw new Exception("Case start did not invoke the engine");
        var frame = new DispatcherFrame();
        task.ContinueWith(_ => Dispatcher.CurrentDispatcher.BeginInvoke(new Action(() => frame.Continue = false)), TaskScheduler.FromCurrentSynchronizationContext());
        if (!task.IsCompleted) Dispatcher.PushFrame(frame);
        task.GetAwaiter().GetResult();
        var dashboardView = (FrameworkElement)shell.FindName("Dashboard");
        var dashboard = (DashboardViewModel)dashboardView.DataContext;
        if (!dashboard.HasResults) throw new Exception(((AnalysisProgressViewModel)((FrameworkElement)shell.FindName("ProgressScreen")).DataContext).Error);
        Check(!dashboard.IsDemo && dashboard.Result!.RecordCount > 0, "Actual WPF case-start command completes the real Python engine and loads actual records");
        Check(dashboardView.Visibility == Visibility.Visible && ((FrameworkElement)shell.FindName("ProgressHost")).Visibility == Visibility.Collapsed, "Validated engine completion transitions from loading to dashboard");
        dashboard.Navigate.Execute("timeline");
        var pageHost = (ContentControl)dashboardView.FindName("PageHost");
        Check(pageHost.Content is RecordsView, "Real timeline uses the original glass timeline control rather than a result table");
        dashboard.Navigate.Execute("analysis");
        Check(pageHost.Content is RecordsView, "Real action links use the original graph control rather than a result table");
        dashboard.Navigate.Execute("dashboard");
        AnalysisResultReader.Validate(dashboard.Result!);
        var rejectedMismatch = false;
        try { AnalysisResultReader.Validate(dashboard.Result! with { RecordCount = dashboard.Result!.RecordCount + 1 }); }
        catch (InvalidDataException) { rejectedMismatch = true; }
        Check(rejectedMismatch, "Dashboard validation rejects counts that disagree with the actual database");
        Check(AnalysisResultReader.Read(dashboard.Result!, "timeline").Columns.Contains("이벤트")
            && AnalysisResultReader.Read(dashboard.Result!, "analysis").Columns.Contains("실행판정")
            && AnalysisResultReader.Read(dashboard.Result!, "flight").Rows.Count == Math.Min(100, dashboard.Result!.SessionCount),
            "Real event, action and session queries use the generated Analysis schema");
        Check(hashes.All(p => p.Value == Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(p.Key)))) && hashes.Count == Directory.GetFiles(source, "*", SearchOption.AllDirectories).Length, "End-to-end execution leaves every input byte unchanged and creates no source files");
        Console.WriteLine("ACTUAL_RESULT " + JsonSerializer.Serialize(dashboard.Result, DesktopEngineClient.Json));
        shell.Measure(new Size(1280, 800)); shell.Arrange(new Rect(0, 0, 1280, 800)); shell.UpdateLayout();
        var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap(1280, 800, 96, 96, PixelFormats.Pbgra32); dashboardView.Measure(new Size(1280, 800)); dashboardView.Arrange(new Rect(0, 0, 1280, 800)); dashboardView.UpdateLayout(); bitmap.Render(dashboardView);
        var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder(); encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
        using (var stream = File.Create(Path.Combine(output, "actual-dashboard.png"))) encoder.Save(stream);
        shell.Close(); app.Shutdown();
        Console.WriteLine("Real engine integration passed.");
    }
    private sealed class FakeDialogs : IIntakeDialogs
    {
        public string? EvidenceFile { get; set; }
        public string? PickEvidenceFile(string title) => EvidenceFile;
        public string? PickEvidence(string title) => EvidenceFile ?? Folder;
        public string? TemplateDestination { get; set; }
        public string? PickKeyTemplateDestination() => TemplateDestination;
        public string? Folder { get; set; }
        public int Messages { get; private set; }
        public string[] FlightRecords { get; set; } = [];
        public string? Memo { get; set; }
        public string? PickKeyMemo(string platform) => Memo;
        public string? PickFolder(string title) => Folder;
        public string[] PickFlightRecords() => FlightRecords;
        public void ShowInformation(string message) => Messages++;
    }
}
