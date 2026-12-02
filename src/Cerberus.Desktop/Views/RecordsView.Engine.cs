using System.Globalization;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using Cerberus.Desktop.Models;
using Cerberus.Desktop.Services;
using WCanvas = System.Windows.Controls.Canvas;
using ShapePath = System.Windows.Shapes.Path;

namespace Cerberus.Desktop.Views;

public partial class RecordsView
{
    private int eventPage;
    private readonly Dictionary<string, TimelineFact> timelineFacts = [];
    private long? SelectedSession => (Scope.SelectedItem as ComboBoxItem)?.Tag is SessionChoice session ? session.Id : null;
    private void ResetEngine()
    {
        var data = workspace.Presentation!; Observations.Visibility = AnalysisResultReader.SchemaVersion(data.Result.AnalysisDatabase)>=6 ? Visibility.Visible : Visibility.Collapsed; ready = false; zoom = 1; Source.SelectedIndex = 0; Scope.Items.Clear();
        Scope.Items.Add(new ComboBoxItem { Content = graph ? "식별 · 출처 연결" : "사건 전체 · UTC" });
        if (graph) Scope.Items.Add(new ComboBoxItem { Content = "사건 행동 연결", Tag = "behavior" });
        var choices = graph ? data.Sessions : data.TimelineSessions;
        foreach (var session in choices) Scope.Items.Add(new ComboBoxItem { Content = session.Label, Tag = session });
        Scope.Visibility = Visibility.Visible;
        var preferred = choices.ToList().FindIndex(s => s.Id == data.DefaultSession);
        Scope.SelectedIndex = graph ? 1 : preferred >= 0 ? preferred + 1 : choices.Count > 0 ? 1 : 0;
        ready = true; ResetEngineSelection();
    }
    public void SelectSession(long? session)
    {
        if (workspace.Presentation is null) return;
        var item = Scope.Items.OfType<ComboBoxItem>().FirstOrDefault(i => i.Tag is SessionChoice s && s.Id == session);
        if (item is not null) Scope.SelectedItem = item;
    }
    private void ResetEngineSelection()
    {
        var data = workspace.Presentation!; ready = false; eventPage = 0;
        var session = data.Session(SelectedSession);
        var from = session is null ? data.Result.StartUtc : session.Start; var to = session is null ? data.Result.EndUtc : session.End;
        if (from is { } start && to is { } end)
        {
            var first = CasePresentation.Utc(start); var last = CasePresentation.Utc(end).AddMilliseconds(1);
            StartDate.SelectedDate = first.Date; EndDate.SelectedDate = last.Date;
            StartTime.Text = first.ToString("HH:mm:ss.fff"); EndTime.Text = last.ToString("HH:mm:ss.fff");
        }
        else { StartDate.SelectedDate = EndDate.SelectedDate = null; StartTime.Text = EndTime.Text = ""; }
        ClockDomain.Items.Clear(); ClockDomain.Items.Add(new ComboBoxItem { Content = "UTC" });
        ClockDomain.SelectedIndex = 0;
        ClockDomain.Visibility = Visibility.Collapsed;
        var actions = graph && Scope.SelectedIndex != 0 ? data.Actions(SelectedSession) : Array.Empty<ActionChoice>();
        ActionPicker.ItemsSource = actions;
        var preferredAction = actions.FirstOrDefault(a => a.Execute == "user_request" && a.LinkState == "linked" && a.Facts.Contains("\"execute\"")) ?? actions.FirstOrDefault();
        ActionPicker.SelectedItem = preferredAction;
        ActionPicker.Visibility = graph && Scope.SelectedIndex != 0 ? Visibility.Visible : Visibility.Collapsed;
        PageControls.Visibility = graph ? Visibility.Collapsed : Visibility.Visible;
        ready = true;
        if (graph) DrawEngineGraph(); else DrawEngineTimeline();
    }
    private void ClockChanged(object sender, SelectionChangedEventArgs e) { if (ready && workspace.Presentation is not null) { eventPage = 0; DrawEngineTimeline(); } }
    private void ActionChanged(object sender, SelectionChangedEventArgs e) { if (ready && workspace.Presentation is not null) DrawEngineGraph(); }
    private void PreviousEventsClick(object sender, RoutedEventArgs e) { eventPage = Math.Max(0, eventPage - 1); DrawTimeline(); }
    private void NextEventsClick(object sender, RoutedEventArgs e) { eventPage++; DrawTimeline(); }
    private void DrawEngineTimeline()
    {
        Canvas.Children.Clear(); Canvas.Width = 1200; Canvas.Height = 570; Canvas.LayoutTransform = Transform.Identity;
        var data = workspace.Presentation!; var clock = (ClockDomain.SelectedItem as ComboBoxItem)?.Tag as string;
        double? from = null, to = null;
        if (clock is null && StartDate.SelectedDate is { } date && EndDate.SelectedDate is { } endDate)
        {
            if (!TimeSpan.TryParse(StartTime.Text, CultureInfo.InvariantCulture, out var first) || !TimeSpan.TryParse(EndTime.Text, CultureInfo.InvariantCulture, out var last) || first.TotalDays is < 0 or >= 1 || last.TotalDays is < 0 or >= 1)
            { Count.Text = "시각을 HH:mm:ss 형식으로 입력하세요."; return; }
            from = new DateTimeOffset(date.Date + first, TimeSpan.Zero).ToUnixTimeMilliseconds() / 1000.0;
            to = new DateTimeOffset(endDate.Date + last, TimeSpan.Zero).ToUnixTimeMilliseconds() / 1000.0;
            if (to < from) { Count.Text = "종료 시각은 시작보다 빠를 수 없습니다."; return; }
        }
        Filters.IsEnabled = clock is null;
        var source = (Source.SelectedItem as ComboBoxItem)?.Content?.ToString() switch { "기체" => "aircraft", "Android" => "android", "iOS" => "ios", _ => null };
        var stories = TimelineNarrative.Stories(data, SelectedSession, from, to, source);
        eventPage = Math.Clamp(eventPage, 0, Math.Max(0, (stories.Length - 1) / 6));
        var pages = (stories.Length + 5) / 6;
        Count.Text = $"{stories.Sum(s => s.Facts.Length):N0}개 사건 기록" + (pages > 1 ? $" · 묶음 {eventPage + 1}/{pages}" : "");
        PageControls.Visibility = pages > 1 ? Visibility.Visible : Visibility.Collapsed;
        Count.ToolTip = pages > 1 ? "한 화면에 사건 묶음 6개씩 표시합니다. 화살표로 나머지 묶음을 확인하세요." : null;
        PreviousEvents.IsEnabled = eventPage > 0; NextEvents.IsEnabled = (eventPage + 1) * 6 < stories.Length;
        Caption.Visibility = Visibility.Collapsed;
        timelineFacts.Clear();
        Empty.Visibility = stories.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        Empty.Text = SelectedSession is not null && !data.TimelineFacts.Any(f => f.Session == SelectedSession)
            ? "이 분석 결과에는 표시할 사건 타임라인이 없습니다."
            : "이 범위에 표시할 사건 기록이 없습니다.";
        if (stories.Length == 0) return;
        var rows = new List<CaseRecord>(); var groups = new List<TimelineGroup>();
        foreach (var story in stories.Skip(eventPage * 6).Take(6))
        {
            var records = story.Facts.Select(f => { var record = TimelineNarrative.Record(data, f); timelineFacts[record.Id] = f; return record; }).ToArray();
            rows.AddRange(records); groups.Add(new TimelineGroup(story.Category, records.Select(r => r.Id).ToArray(), records[0].Id));
        }
        RenderTimelineRows(rows.OrderBy(r => r.SortSeconds).ToArray(), groups);
    }
    private void DrawEngineGraph()
    {
        Canvas.Children.Clear(); related.Clear(); Canvas.Width = 1080; Canvas.Height = 660; ApplyZoom();
        DrawActualMindmap();
    }
}
