using System.Globalization;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using Cerberus.Desktop.Models;
using Cerberus.Desktop.Services;
using Path = System.Windows.Shapes.Path;
using WCanvas = System.Windows.Controls.Canvas;

namespace Cerberus.Desktop.Views;

public partial class RecordsView : UserControl
{
    private readonly EvidenceWorkspace workspace;
    private readonly bool graph;
    private double zoom = 1;
    private bool ready;
    public event Action<string, string>? OriginalRequested;
    public event Action<CaseRecord>? TimelineRequested;
    private readonly Dictionary<string, List<Button>> related = [];
    public RecordsView(EvidenceWorkspace workspace, bool graph)
    {
        this.workspace = workspace; this.graph = graph; InitializeComponent();
        PlotFit.Stretch = graph ? Stretch.None : Stretch.Uniform;
        Scroller.HorizontalScrollBarVisibility = Scroller.VerticalScrollBarVisibility = graph ? ScrollBarVisibility.Auto : ScrollBarVisibility.Disabled;
        Heading.Text = graph ? UiLanguage.Get("기록 연결도") : UiLanguage.Get("사건 타임라인");
        GraphDescription.Visibility = graph ? Visibility.Visible : Visibility.Collapsed;
        Scope.Visibility = ZoomButtons.Visibility = graph ? Visibility.Visible : Visibility.Collapsed;
        Filters.Visibility = graph ? Visibility.Collapsed : Visibility.Visible;
        Scope.Items.Add(UiLanguage.Get("사건 전체"));
        foreach (var card in JsonDocument.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(AppContext.BaseDirectory, "Assets", "Maps", "cards.json"))).RootElement.EnumerateArray())
            Scope.Items.Add(new ComboBoxItem { Content = card.GetProperty("date").GetString() + " " + card.GetProperty("startTime").GetString() + " – " + card.GetProperty("endTime").GetString(), Tag = card.GetProperty("id").GetString() });
        Scope.SelectedIndex = 3; ready = true; Reset();
    }
    private static Brush Brush(string color) => (Brush)new BrushConverter().ConvertFromString(color)!;
    private static TextBlock Text(string value, double size = 11, string color = "#405866") => new() { Text = UiLanguage.Get(value), FontSize = size, Foreground = Brush(color), TextWrapping = TextWrapping.Wrap };
    private static Button Button(string text, RoutedEventHandler click) { var button = new Button { Style = (Style)Application.Current.FindResource("GlassAction"), Content = UiLanguage.Get(text), Padding = new Thickness(5), HorizontalContentAlignment = HorizontalAlignment.Left }; button.Click += click; return button; }
    private void RefreshScopeLabels()
    {
        foreach (var item in Scope.Items.OfType<ComboBoxItem>())
        {
            if (item.GetBindingExpression(ContentControl.ContentProperty) is null && item.Content is string label)
                item.SetBinding(ContentControl.ContentProperty, new System.Windows.Data.Binding
                {
                    Source = label, Converter = new UiTextConverter()
                });
            item.GetBindingExpression(ContentControl.ContentProperty)?.UpdateTarget();
        }
    }
    public void RefreshLanguage()
    {
        RefreshScopeLabels();
        Heading.Text = graph ? UiLanguage.Get("기록 연결도") : UiLanguage.Get("사건 타임라인");
        if (Scope.Items.Count > 0 && Scope.Items[0] is string)
        {
            var selectedIndex = Scope.SelectedIndex;
            var wasReady = ready;
            ready = false;
            Scope.Items[0] = UiLanguage.Get("사건 전체");
            Scope.SelectedIndex = selectedIndex;
            ready = wasReady;
        }
        if (graph) DrawGraph(); else DrawTimeline();
    }
    public void Reset()
    {
        Heading.Text = graph ? UiLanguage.Get("기록 연결도") : UiLanguage.Get("사건 타임라인");
        if (workspace.Presentation is not null) { ResetEngine(); return; }
        Observations.Visibility = ClockDomain.Visibility = PageControls.Visibility = Visibility.Collapsed; Filters.IsEnabled = true;
        Scope.Visibility = graph ? Visibility.Visible : Visibility.Collapsed;
        if (Scope.Items.Count > 0 && Scope.Items[0] is ComboBoxItem)
        {
            ready = false; Scope.Items.Clear(); Scope.Items.Add(UiLanguage.Get("사건 전체"));
            using var cards = JsonDocument.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(AppContext.BaseDirectory, "Assets", "Maps", "cards.json")));
            foreach (var card in cards.RootElement.EnumerateArray()) Scope.Items.Add(new ComboBoxItem { Content = card.GetProperty("date").GetString() + " " + card.GetProperty("startTime").GetString(), Tag = card.GetProperty("id").GetString() });
            Scope.SelectedIndex = 3; ready = true;
        }
        StartDate.SelectedDate = EndDate.SelectedDate = workspace.IsDemo ? new DateTime(2026, 11, 18) : null;
        StartTime.ClosePopup(); EndTime.ClosePopup(); StartDate.IsDropDownOpen = EndDate.IsDropDownOpen = false;
        StartTime.SelectedTime = new TimeSpan(5, 1, 8); EndTime.SelectedTime = new TimeSpan(5, 24, 6); Source.SelectedIndex = 0;
        RefreshScopeLabels();
        if (graph) DrawGraph(); else DrawTimeline();
    }
    private void ApplyFilter(object sender, RoutedEventArgs e) { eventPage = 0; DrawTimeline(); }
    private void ResetFilter(object sender, RoutedEventArgs e) => Reset();
    private void ScopeChanged(object sender, SelectionChangedEventArgs e) { if (!ready) return; if (workspace.Presentation is not null) { ResetEngineSelection(); return; } if (graph) DrawGraph(); }
    private void ZoomClick(object sender, RoutedEventArgs e)
    { var direction = Convert.ToInt32(((Button)sender).Tag); zoom = direction == 0 ? 1 : Math.Clamp(zoom + direction * .25, 1, 2); ApplyZoom(); }
    private void ApplyZoom() { PlotFit.Stretch = zoom <= 1 ? Stretch.Uniform : Stretch.None; Scroller.HorizontalScrollBarVisibility = Scroller.VerticalScrollBarVisibility = zoom <= 1 ? ScrollBarVisibility.Disabled : ScrollBarVisibility.Auto; Canvas.LayoutTransform = new ScaleTransform(960.0 / 1080 * zoom, 574.0 / 660 * zoom); ZoomLabel.Content = $"{zoom:P0}"; }
    private void DrawTimeline()
    {
        if (workspace.Presentation is not null) { DrawEngineTimeline(); return; }
        Canvas.Children.Clear(); Canvas.Width = 1200; Canvas.Height = 570; Canvas.LayoutTransform = Transform.Identity;
        Caption.Text = UiLanguage.Get("기록 시각 기준 · UTC"); Empty.Visibility = Visibility.Collapsed;
        if (!workspace.IsDemo) { Count.Text = UiLanguage.Get("0개 기록"); Empty.Text = UiLanguage.Get("분석 기록이 연결되면 타임라인이 표시됩니다."); Empty.Visibility = Visibility.Visible; return; }
        if (StartTime.SelectedTime is not { } from || EndTime.SelectedTime is not { } to)
        { Count.Text = UiLanguage.Get("시작 시간과 종료 시간을 선택하세요."); return; }
        var start = new DateTimeOffset((StartDate.SelectedDate ?? new DateTime(2026, 11, 18)).Date + from, TimeSpan.Zero);
        var end = new DateTimeOffset((EndDate.SelectedDate ?? new DateTime(2026, 11, 18)).Date + to, TimeSpan.Zero).AddSeconds(1).AddTicks(-1);
        if (end < start) { Count.Text = UiLanguage.Get("종료 시각은 시작 시각보다 빠를 수 없습니다."); return; }
        var source = (Source.SelectedItem as ComboBoxItem)?.Content?.ToString();
        var rows = CaseFixture.Current.Records.Where(r => r.Timestamp >= start && r.Timestamp <= end && (source == "전체" || r.Source == source)).OrderBy(r => r.Timestamp).ToArray();
        Count.Text = UiLanguage.Get("");
        if (rows.Length == 0) { Empty.Text = UiLanguage.Get("이 범위에 기록이 없습니다."); Empty.Visibility = Visibility.Visible; return; }
        RenderTimelineRows(rows, CaseFixture.Current.Groups);
    }
    private void RenderTimelineRows(CaseRecord[] rows, IEnumerable<TimelineGroup> timelineGroups)
    {
        bool multipleDates = workspace.Presentation is not null || rows.Select(r => r.Date).Distinct().Skip(1).Any();
        string TimeLabel(CaseRecord row, bool compact = false) => (multipleDates ? (compact ? row.Date[5..] : row.Date)+" " : "") + (compact ? row.Time.Split('.')[0] : row.Time);
        var lo = rows[0].SortSeconds; var span = Math.Max(1, rows[^1].SortSeconds - lo);
        double X(CaseRecord r) => 28 + (workspace.Presentation is not null ? Array.IndexOf(rows, r) / (double)Math.Max(1, rows.Length - 1) : (r.SortSeconds - lo) / span) * 1144;
        Canvas.Children.Add(new Line { X1 = 28, X2 = 1172, Y1 = 282, Y2 = 282, Stroke = Brush("#9BADB9"), StrokeThickness = 1 });
        foreach (var row in rows) { var dot = new Ellipse { Width = 4, Height = 4, Fill = Brush("#91A4B1") }; WCanvas.SetLeft(dot, X(row) - 2); WCanvas.SetTop(dot, 280); Canvas.Children.Add(dot); }
        var groups = timelineGroups.Select(g => new { Group = g, Rows = rows.Where(r => g.Ids.Contains(r.Id)).ToArray() }).Where(g => g.Rows.Length > 0)
            .Select(g => new TimelineCard(g.Group.Title, g.Rows, g.Rows.FirstOrDefault(r => r.Id == g.Group.Main) ?? g.Rows[0])).OrderBy(g => g.Main.SortSeconds).ToArray();
        for (var i = 0; i < groups.Length; i++) { groups[i].Upper = i % 2 == 0; groups[i].Left = workspace.Presentation is not null ? 28 + (i / 2) * 390 : Math.Clamp(X(groups[i].Main) - 138, 0, 924); }
        foreach (var upper in new[] { true, false })
        {
            var lane = groups.Where(g => g.Upper == upper).ToArray();
            for (var i = 1; i < lane.Length; i++) lane[i].Left = Math.Max(lane[i].Left, lane[i - 1].Left + 292);
            for (var i = lane.Length - 1; i >= 0; i--) lane[i].Left = Math.Min(lane[i].Left, i == lane.Length - 1 ? 924 : lane[i + 1].Left - 292);
        }
        foreach (var card in groups)
        {
            var content = new StackPanel(); var header = Text(card.Title, 14); header.FontWeight = FontWeights.Bold; header.Margin = new Thickness(5, 5, 5, 12); content.Children.Add(header);
            content.Children.Add(new Border{Height=1,Background=Brush("#306C889A"),Margin=new Thickness(5,0,5,10)});
            foreach (var row in card.Rows)
            {
                var button = Button("", (_, _) => ShowRecord(row)); button.Style=(Style)FindResource("RangeApplyAction"); button.Tag = row.Id; button.BorderThickness = new Thickness(0); button.BorderBrush=Brushes.Transparent; button.Background = Brush("#45FFFFFF"); button.Padding = new Thickness(6, 5, 6, 5); button.Margin=new Thickness(0,0,0,4); button.HorizontalContentAlignment = HorizontalAlignment.Stretch;
                var line = new Grid { Width = 234 }; line.ColumnDefinitions.Add(new() { Width = new GridLength(multipleDates ? 100 : 64) }); line.ColumnDefinitions.Add(new());
                var time = Text(TimeLabel(row, workspace.Presentation is not null && row.UtcSeconds is not null), 11); time.ToolTip = row.Time; line.Children.Add(time); var detail = new StackPanel(); detail.Children.Add(new TextBlock { Text = UiLanguage.Get(row.Title), FontSize = 11, TextTrimming = TextTrimming.CharacterEllipsis, ToolTip = row.Title, MaxWidth = multipleDates ? 140 : 172 }); detail.Children.Add(Text(row.Source, 9, "#8397A4")); Grid.SetColumn(detail, 1); line.Children.Add(detail); button.Content = line; content.Children.Add(button);
            }
            var panel = new Border { Width = 276, Padding = new Thickness(14), CornerRadius = new CornerRadius(18), Background = Brush("#B8EEF4F7"), BorderBrush = Brush("#E6FFFFFF"), BorderThickness = new Thickness(1), Child = content,
                Effect=new System.Windows.Media.Effects.DropShadowEffect{Color=Color.FromRgb(120,144,156),Opacity=.10,BlurRadius=14,ShadowDepth=5} };
            panel.Measure(new Size(276, double.PositiveInfinity)); var height = Math.Max(130, panel.DesiredSize.Height); panel.Height = height;
            WCanvas.SetLeft(panel, card.Left); WCanvas.SetTop(panel, card.Upper ? 254 - height : 322); Canvas.Children.Add(panel);
            var x = X(card.Main); var center = card.Left + 138; var turn = card.Upper ? 270 : 306; var target = card.Upper ? 254 : 322;
            Canvas.Children.Add(new Path { Data = Geometry.Parse(FormattableString.Invariant($"M{x} 282V{turn}H{center}V{target}")), Stroke = Brush("#B4C3CD"), StrokeThickness = 1 });
            var marker = Button("", (_, _) => ShowRecord(card.Main)); marker.Style = (Style)FindResource("GraphNode"); marker.Background = Brush("#F2F7FA"); marker.BorderBrush = Brush("#91A7B7"); marker.Width = marker.Height = 11; marker.Padding = new Thickness(0); marker.ToolTip = card.Main.Time + " " + card.Title; WCanvas.SetLeft(marker, x - 5.5); WCanvas.SetTop(marker, 276.5); Canvas.Children.Add(marker);
        }
    }
    private sealed class TimelineCard(string title, CaseRecord[] rows, CaseRecord main)
    { public string Title = title; public CaseRecord[] Rows = rows; public CaseRecord Main = main; public bool Upper; public double Left; }
    private void DrawGraph()
    {
        if (workspace.Presentation is not null) { DrawEngineGraph(); return; }
        Canvas.Children.Clear(); related.Clear(); Canvas.Width = 1080; Canvas.Height = 660; ApplyZoom(); Count.Text = UiLanguage.Get("공통 항목 연결");
        Caption.Text = UiLanguage.Get("기체 A · 사진 1은 예시 기록의 표시 이름입니다. 기록을 누르면 연결 근거와 원문을 확인할 수 있습니다.");
        var id = (Scope.SelectedItem as ComboBoxItem)?.Tag?.ToString();
        if (!workspace.IsDemo || (Scope.SelectedIndex != 0 && id != "flight-evidence-01"))
        { Empty.Text = UiLanguage.Get(workspace.IsDemo ? "선택한 비행에는 궤적 예시만 있습니다. 출처별 기록이 연결되면 표시됩니다." : "분석 기록이 연결되면 기록 연결도가 표시됩니다."); Empty.Visibility = Visibility.Visible; return; }
        Empty.Visibility = Visibility.Collapsed;
        var graphData = CaseFixture.Current.Graph;
        foreach (var edge in graphData.GetProperty("edges").EnumerateArray())
        {
            var type = edge.GetProperty("type").GetString();
            var path = new Path { Data = Geometry.Parse(edge.GetProperty("d").GetString()!), Stroke = Brush(type == "weak" ? "#AD9979" : type == "match" ? "#6D8E9E" : "#9BADB9"), StrokeThickness = type == "branch" ? 1.05 : 1.25, Opacity = type == "branch" ? .77 : 1 };
            if (type == "weak") path.StrokeDashArray = new DoubleCollection([3, 4.5]); Canvas.Children.Add(path);
        }
        foreach (var label in graphData.GetProperty("labels").EnumerateArray())
        {
            var text = UiLanguage.Get(label.GetProperty("text").GetString()!);
            var labelText = Text(text, 10, label.GetProperty("weak").GetBoolean() ? "#A08D70" : "#7B969F");
            labelText.TextWrapping = TextWrapping.NoWrap;
            labelText.VerticalAlignment = VerticalAlignment.Center;
            labelText.Measure(new Size(double.PositiveInfinity, double.PositiveInfinity));
            var width = labelText.DesiredSize.Width + 16;
            var panel = new Border { Width = width, Height = 18, Background = Brush("#D9EFF4F5"), BorderBrush = Brush("#99FFFFFF"), BorderThickness = new Thickness(.6), CornerRadius = new CornerRadius(9), Child = labelText };
            ((TextBlock)panel.Child).TextAlignment = TextAlignment.Center; WCanvas.SetLeft(panel, label.GetProperty("x").GetDouble() - width / 2); WCanvas.SetTop(panel, label.GetProperty("y").GetDouble() - 9); Canvas.Children.Add(panel);
        }
        foreach (var node in graphData.GetProperty("nodes").EnumerateArray())
        {
            var key = node.GetProperty("key").GetString()!; var type = node.GetProperty("type").GetString(); var text = node.GetProperty("text").GetString()!;
            if (node.GetProperty("id").GetString() == "root" && Scope.SelectedIndex == 0) text = "사건 기록";
            var button = Button(text, (_, _) => { if (key.Length > 0) ShowConnection(key); });
            button.Style = (Style)FindResource("GraphNode");
            button.Width = node.GetProperty("w").GetDouble(); button.Height = 28; button.FontSize = 13; button.Padding = new Thickness(5, 0, 5, 0); button.HorizontalContentAlignment = HorizontalAlignment.Center;
            button.Background = Brush(type switch { "root" => "#2B9EB7C5", "category" => "#3DB2CBD8", "shared" => "#58D6E6EF", "candidate" => "#44EDE7DC", _ => "#65FFFFFF" });
            button.BorderBrush = Brush(type is "shared" ? "#7091AEBE" : "#B0FFFFFF");
            if (key.Length == 0) { button.Focusable = false; button.IsHitTestVisible = false; }
            else
            {
                if (!related.ContainsKey(key)) related[key] = []; related[key].Add(button);
                button.MouseEnter += (_, _) => related[key].ForEach(b => b.BorderBrush = Brush("#7698AD"));
                button.MouseLeave += (_, _) => related[key].ForEach(b => b.BorderBrush = Brush("#B0FFFFFF"));
            }
            WCanvas.SetLeft(button, node.GetProperty("x").GetDouble()); WCanvas.SetTop(button, node.GetProperty("y").GetDouble() - 14); Canvas.Children.Add(button);
        }
    }
    public void ShowRecord(CaseRecord record)
    {
        var evidence = !graph && workspace.Presentation is { } data && timelineFacts.TryGetValue(record.Id, out var fact)
            ? fact.Evidence.Select(reference => TimelineNarrative.Record(data, fact with { Evidence = [reference] })).ToArray()
            : [record];
        ShowDetail(record.Title, record.Source, "", evidence, "");
    }
    private void ShowConnection(string key)
    {
        if (!CaseFixture.Current.Graph.GetProperty("connections").TryGetProperty(key, out var connection)) return;
        var records = connection.GetProperty("ids").EnumerateArray().Select(v => CaseFixture.Current.Records.FirstOrDefault(r => r.Id == v.GetString())).OfType<CaseRecord>().ToArray();
        ShowDetail(connection.GetProperty("value").GetString()!, connection.GetProperty("category").GetString()!, connection.GetProperty("verdict").GetString()!, records, connection.GetProperty("limit").GetString()!);
    }
    public void FocusRecord(CaseRecord record)
    {
        if (workspace.Presentation is not { } data) return;
        SelectSession(record.SessionId); ResetEngineSelection(); Source.SelectedIndex = 0;
        var facts = data.TimelineFacts.Where(f => f.Evidence.Any(e => !e.Position && e.Id.ToString() == record.Id.TrimStart('E'))).ToArray();
        if (facts.Length == 0) { Count.Text = UiLanguage.Get("이 기록은 사건 요약 대상이 아닙니다. 기록 목록에서 확인하세요."); return; }
        var session = data.Session(SelectedSession);
        var stories = TimelineNarrative.Stories(data, SelectedSession, session?.Start, session?.End is { } end ? end + .001 : null, null);
        var index = Array.FindIndex(stories, s => s.Facts.Any(f => facts.Contains(f)));
        eventPage = Math.Max(0, index / 6); DrawEngineTimeline();
        foreach (var panel in Canvas.Children.OfType<Border>())
            if (panel.Child is StackPanel stack && stack.Children.OfType<Button>().Any(b => b.Tag is string id && timelineFacts.TryGetValue(id, out var shown) && facts.Contains(shown)))
                panel.BorderBrush = Brush("#8A7042");
    }
    private void ShowDetail(string title, string category, string verdict, CaseRecord[] records, string limit, string rawAnalysis = "")
    {
        var dialog = new Window { Owner = Window.GetWindow(this), Title = UiLanguage.Get(title), Width = 660, MaxHeight = SystemParameters.WorkArea.Height * .82, SizeToContent = SizeToContent.Height, WindowStartupLocation = WindowStartupLocation.CenterOwner, WindowStyle = WindowStyle.None, AllowsTransparency = true, ResizeMode = ResizeMode.NoResize, Background = Brushes.Transparent, FontFamily = (FontFamily)FindResource("BodyFont"), Foreground = Brush("#405866") };
        var content = new StackPanel { Margin = new Thickness(26) };
        var header = new DockPanel { Margin = new Thickness(0, 0, 0, 12) };
        var close = Button("×", (_, _) => dialog.Close()); close.FontSize = 22; close.Padding = new Thickness(5, 0, 5, 0); DockPanel.SetDock(close, Dock.Right); header.Children.Add(close);
        var heading = Text(title, 21); heading.FontWeight = FontWeights.SemiBold; header.Children.Add(heading); content.Children.Add(Text(category, 11, "#8095A3"));
        header.MouseLeftButtonDown += (_, _) => dialog.DragMove();
        dialog.PreviewKeyDown += (_, e) => { if (e.Key == System.Windows.Input.Key.Escape) dialog.Close(); };
        if (verdict.Length > 0)
        {
            var summary = new TextBlock { Text = UiLanguage.Get(verdict), TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 12, 0, 10), FontSize = 12 };
            if (verdict.StartsWith("기록 종류", StringComparison.Ordinal))
                content.Children.Add(new Expander { Header = UiLanguage.Get("분석 판정 상세"), Content = summary, Margin = new Thickness(0, 8, 0, 8) });
            else content.Children.Add(summary);
        }
        if (rawAnalysis.Length > 0)
        {
            var pairs = new System.Data.DataTable();
            pairs.Columns.Add("비교 기록 ID A"); pairs.Columns.Add("비교 기록 ID B");
            foreach (var link in System.Text.Json.JsonSerializer.Deserialize<LinkedSessionChoice[]>(rawAnalysis) ?? [])
            {
                try
                {
                    using var json = System.Text.Json.JsonDocument.Parse(link.Matched.Length > 0 ? link.Matched : "{}");
                    if (json.RootElement.TryGetProperty("position", out var position) && position.ValueKind == System.Text.Json.JsonValueKind.Object
                        && position.TryGetProperty("records", out var entries) && entries.ValueKind == System.Text.Json.JsonValueKind.Array)
                        foreach (var pair in entries.EnumerateArray())
                            if (pair.ValueKind == System.Text.Json.JsonValueKind.Array && pair.GetArrayLength() == 2) pairs.Rows.Add(pair[0].ToString(), pair[1].ToString());
                }
                catch (System.Text.Json.JsonException) { }
            }
            if (pairs.Rows.Count > 0)
                content.Children.Add(new Expander { Header = $"위치 비교에 사용한 기록 · {pairs.Rows.Count}쌍", Margin = new Thickness(0, 10, 0, 6), Content = new DataGrid { ItemsSource = pairs.DefaultView, IsReadOnly = true, AutoGenerateColumns = true, CanUserAddRows = false, MaxHeight = 240, FontSize = 11, EnableRowVirtualization = true } });
            var raw = new TextBox { Text = rawAnalysis, IsReadOnly = true, TextWrapping = TextWrapping.Wrap, FontFamily = new FontFamily("Consolas"), FontSize = 11, MaxHeight = 240, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Padding = new Thickness(10) };
            content.Children.Add(new Expander { Header = UiLanguage.Get("원본 분석 데이터 · JSON"), Content = raw, Margin = new Thickness(0, 12, 0, 8) });
        }
        if (graph && records.Length > 0) content.Children.Add(Text($"근거 기록 · {records.Length}건", 14));
        foreach (var record in records)
        {
            content.Children.Add(new TextBlock { Text = UiLanguage.Get(record.Source) + " / " + UiLanguage.Get(BehaviorPresentation.RecordTitle(record.Title)) + "   " + UiLanguage.Get(record.Time), TextWrapping = TextWrapping.Wrap, FontWeight = FontWeights.Bold, FontSize = 12, Margin = new Thickness(0, 18, 0, 8) });
            content.Children.Add(new TextBlock { Text = record.Path + "\n" + UiLanguage.Get(record.Locator), TextWrapping = TextWrapping.Wrap, FontSize = 11, Foreground = Brush("#79909F") });
            var excerpt = EvidenceExcerpt.Create(record.Raw, (FontFamily)FindResource("BodyFont"));
            if (graph) content.Children.Add(new Expander { Header = UiLanguage.Get("기록 발췌 펼치기"), Content = excerpt, Margin = new Thickness(0, 8, 0, 8) }); else content.Children.Add(excerpt);
            var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
            var original = Button("원문 보기", (_, _) => { dialog.Close(); OriginalRequested?.Invoke(record.Path, record.Locator); }); original.IsEnabled = record.Path.Length > 0 && record.CanOpenOriginal; original.ToolTip = !original.IsEnabled ? "이 기록의 Evidence DB와 실제 파일 경로 연결이 필요합니다. external-analysis.json의 evidenceLinks/sourceFolders를 확인하세요." : record.Path; actions.Children.Add(original);
            if (graph) actions.Children.Add(Button("타임라인에서 확인", (_, _) => { dialog.Close(); TimelineRequested?.Invoke(record); }));
            content.Children.Add(actions);
        }
        if (limit.Length > 0) content.Children.Add(new Expander { Header = UiLanguage.Get("판단 범위"), Content = Text(limit, 11), Margin = new Thickness(0, 15, 0, 0) });
        var layout = new DockPanel(); header.Margin = new Thickness(26, 20, 26, 0); DockPanel.SetDock(header, Dock.Top); layout.Children.Add(header);
        layout.Children.Add(new ScrollViewer { Content = content, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled });
        dialog.Content = new Border { CornerRadius = new CornerRadius(18), BorderBrush = Brushes.White, BorderThickness = new Thickness(1), Background = Brush("#EDF2F7F9"), Child = layout };
        var ownerContent = dialog.Owner?.Content as UIElement; var previousEffect = ownerContent?.Effect;
        if (ownerContent is not null) ownerContent.Effect = new System.Windows.Media.Effects.BlurEffect { Radius = 4 };
        try { dialog.ShowDialog(); } finally { if (ownerContent is not null) ownerContent.Effect = previousEffect; }
    }
}
