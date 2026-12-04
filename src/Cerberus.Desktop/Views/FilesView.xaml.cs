using System.Collections.ObjectModel;
using System.IO;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media.Imaging;
using System.Text.RegularExpressions;
using System.Data;
using Cerberus.Desktop.Services;

namespace Cerberus.Desktop.Views;

public partial class FilesView : UserControl
{
    private readonly EvidenceWorkspace workspace;
    private readonly ObservableCollection<EvidenceNode> tabs = [];
    private EvidenceNode? folder, selected;
    private string mode = "표 보기";
    private EvidencePreviewCapabilities capabilities = EvidencePreviewCapabilities.None;
    private int page, generation;
    private bool hasNext, updating;
    private string locator = "";
    private string? requestedTable;
    private long? requestedRow, requestedLine, requestedByte;
    private CancellationTokenSource? searchCancellation;
    private sealed record ViewState(string Mode, int Page, string? Table, string Locator);
    private readonly Dictionary<string, ViewState> states = [];
    public FilesView(EvidenceWorkspace workspace)
    {
        this.workspace = workspace; InitializeComponent(); Tree.ItemsSource = workspace.Roots; FileTabs.ItemsSource = tabs;
        Loaded += (_,_) => SearchChanged(Search,new TextChangedEventArgs(TextBox.TextChangedEvent,UndoAction.None));
        Raw.SelectionBrush = new System.Windows.Media.SolidColorBrush(System.Windows.Media.Color.FromRgb(255, 219, 112)); Raw.SelectionOpacity = .75;
        var cells = new Style(typeof(DataGridCell), Rows.CellStyle);
        cells.Setters.Add(new Setter(Control.PaddingProperty,new Thickness(6,2,6,2)));
        var selectedCell = new Trigger { Property = DataGridCell.IsSelectedProperty, Value = true };
        selectedCell.Setters.Add(new Setter(Control.BackgroundProperty, new System.Windows.Media.SolidColorBrush(System.Windows.Media.Color.FromRgb(255, 235, 164))));
        selectedCell.Setters.Add(new Setter(Control.ForegroundProperty, System.Windows.Media.Brushes.Black));
        cells.Triggers.Add(selectedCell); Rows.CellStyle = cells;
        // Keep expansion and selection from scrolling long tree labels sideways.
        Tree.AddHandler(FrameworkElement.RequestBringIntoViewEvent, new RequestBringIntoViewEventHandler((_, e) =>
        {
            if (e.OriginalSource is not FrameworkElement target) return;
            e.Handled = true;
            var scroller = FindTreeScroller(Tree);
            if (scroller is null || !target.IsDescendantOf(scroller)) return;
            var horizontal = scroller.HorizontalOffset;
            var position = target.TransformToAncestor(scroller).Transform(new Point(0, 0));
            var headerHeight = Math.Min(target.ActualHeight, 28);
            if (position.Y < 0) scroller.ScrollToVerticalOffset(scroller.VerticalOffset + position.Y);
            else if (position.Y + headerHeight > scroller.ViewportHeight)
                scroller.ScrollToVerticalOffset(scroller.VerticalOffset + position.Y + headerHeight - scroller.ViewportHeight);
            scroller.ScrollToHorizontalOffset(horizontal);
            Dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Loaded, new Action(() => scroller.ScrollToHorizontalOffset(horizontal)));
        }), true);
        UpdateModes();
        Media.MediaFailed += (_, e) => Notice.Text = UiLanguage.Get("이 미디어 형식을 재생할 수 없습니다.") + " " + e.ErrorException.Message;
    }
    private static ScrollViewer? FindTreeScroller(DependencyObject root)
    {
        for (var i = 0; i < System.Windows.Media.VisualTreeHelper.GetChildrenCount(root); i++)
        {
            var child = System.Windows.Media.VisualTreeHelper.GetChild(root, i);
            if (child is ScrollViewer viewer) return viewer;
            if (FindTreeScroller(child) is { } found) return found;
        }
        return null;
    }
    public void Reset()
    {
        generation++; searchCancellation?.Cancel(); Media.Stop(); Media.Source = null; PreviewPaging.Visibility=Visibility.Collapsed;
        tabs.Clear(); states.Clear(); selected = folder = null; capabilities = EvidencePreviewCapabilities.None; UpdateModes(); Raw.Clear(); Rows.ItemsSource = null; Picture.Source = null; Info.Text = "";
        Search.Clear(); Listing.ItemsSource = workspace.Roots;
        Notice.Text = UiLanguage.Get(workspace.Warning);
        EmptyEvidence.Visibility = !workspace.IsDemo && workspace.Roots.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        if (EmptyEvidence.Visibility == Visibility.Visible) Notice.Text = UiLanguage.Get("원본 증거 폴더가 등록되지 않아 파일 목록·원문·해시를 표시할 수 없습니다.");
        if (workspace.Roots.FirstOrDefault() is { } root) ShowFolder(root);
        if (workspace.IsDemo) _ = OpenPath("aircraft/logs/flight_001.csv");
    }
    public async Task OpenPath(string path, string locator = "")
    {
        try
        {
            var node = workspace.Find(path);
            if (node is null) { Notice.Text = UiLanguage.Get("해당 원본 파일을 찾을 수 없습니다."); return; }
            if (node.IsDirectory) ShowFolder(node); else
            {
                var slash = node.Path.LastIndexOf('/'); if (slash > 0 && workspace.Find(node.Path[..slash]) is { } parent) ShowFolder(parent);
                await OpenFile(node, locator); if(capabilities.Bytes)Notice.Text = locator.Length > 0 ? UiLanguage.Get("원본 위치") + ": " + locator : "";
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Notice.Text = UiLanguage.Get(ex.Message); }
    }
    public void SelectSource(string key)
    {
        var candidates=workspace.Roots.Where(n=>n.Path==key || key=="aircraft"&&n.Path=="aircraft-sd").ToArray();
        if(candidates.Length>1)
        {
            var group=new EvidenceNode{Name="기체",Path="aircraft",IsDirectory=true,Loaded=true};
            foreach(var item in candidates)group.Children.Add(item);ShowFolder(group);
        }
        else if (candidates.FirstOrDefault() is { } node) ShowFolder(node);
        else
        {
            foreach (var toggle in SourceButtons.Children.OfType<RadioButton>()) toggle.IsChecked = Convert.ToString(toggle.Tag) == folder?.Path.Split('/')[0];
            Notice.Text = UiLanguage.Get("이 출처에는 등록된 입력이 없습니다.");
        }
    }
    private void ShowFolder(EvidenceNode node)
    {
        try
        {
            workspace.Load(node); folder = node; Listing.ItemsSource = node.Children;
            foreach (var button in SourceButtons.Children.OfType<RadioButton>())
            {
                var rootKey=node.Path.Split('/')[0];var active = Convert.ToString(button.Tag) == (rootKey=="aircraft-sd"?"aircraft":rootKey);
                button.IsChecked = active;
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Notice.Text = UiLanguage.Get(ex.Message); }
    }
    private async void TreeSelected(object sender, RoutedPropertyChangedEventArgs<object> e)
    { if (e.NewValue is EvidenceNode node) { if (node.IsDirectory) ShowFolder(node); else await OpenFile(node); } }
    private void TreeExpanded(object sender, RoutedEventArgs e)
    { if (e.OriginalSource is TreeViewItem { DataContext: EvidenceNode node }) try { workspace.Load(node); } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Notice.Text = UiLanguage.Get(ex.Message); } }
    private async void ListOpen(object sender, MouseButtonEventArgs e)
    { if (Listing.SelectedItem is EvidenceNode node) { if (node.IsDirectory) ShowFolder(node); else await OpenFile(node); } }
    private void SourceClick(object sender, RoutedEventArgs e) => SelectSource((string)((FrameworkElement)sender).Tag);
    private async Task OpenFile(EvidenceNode node, string location = "")
    {
        if (node.IsDirectory) return;
        var existing = tabs.FirstOrDefault(n => n.Path == node.Path);
        if (existing is null) tabs.Add(node); else node = existing;
        updating = true; FileTabs.SelectedItem = node; updating = false;
        selected = node; page = 0; hasNext = false; Raw.Clear(); Rows.ItemsSource = null; Picture.Source = null; Media.Stop(); Media.Source = null;
        capabilities = EvidencePreviewCapabilities.None; UpdateModes();
        var probe = ++generation;
        try { var supported = await Task.Run(() => EvidencePreviewCapabilities.Inspect(workspace,node)); if (probe != generation) return; capabilities = supported; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { if (probe != generation) return; mode="파일 정보";await RefreshPreview();Notice.Text = UiLanguage.Get(error.Message); return; }
        mode = capabilities.DefaultMode;
        locator = location; requestedRow = requestedLine = requestedByte = null; requestedTable = null;
        if (location.Length == 0 && states.TryGetValue(node.Path, out var saved)) { mode = saved.Mode; page = saved.Page; requestedTable = saved.Table; locator = saved.Locator; }
        var dbLocation = Regex.Match(location, "^(.+) · rowid ([0-9]+)(?: ·|$)");
        if (dbLocation.Success) { mode = "표 보기"; requestedTable = dbLocation.Groups[1].Value; requestedRow = long.Parse(dbLocation.Groups[2].Value); }
        else if (location.StartsWith("line ") && capabilities.Raw)
        {
            mode = "원문 보기"; requestedLine = long.Parse(Regex.Match(location,"^line ([0-9]+)").Groups[1].Value);
            var rawByte=Regex.Match(location,"(?:^| · )byte ([0-9]+)");if(rawByte.Success)requestedByte=long.Parse(rawByte.Groups[1].Value);
        }
        else if (Regex.Match(location, "(?:^| · )byte ([0-9]+)") is { Success:true } offset) { mode="HEX"; requestedByte=long.Parse(offset.Groups[1].Value); page=checked((int)(requestedByte.Value/512)); }
        if (!capabilities.Supports(mode)) { mode = capabilities.DefaultMode; page = 0; }
        UpdateModes();
        updating = true; Tables.ItemsSource = null; updating = false;
        await RefreshPreview();
    }
    private async void TabChanged(object sender, SelectionChangedEventArgs e)
    { if (!updating && ReferenceEquals(e.Source, FileTabs) && FileTabs.SelectedItem is EvidenceNode node) await OpenFile(node); }
    private void CloseTab(object sender, RoutedEventArgs e)
    {
        e.Handled = true; if (((Button)sender).Tag is not EvidenceNode node) return;
        states.Remove(node.Path); tabs.Remove(node); if (tabs.Count == 0) { generation++; selected = null; PreviewPaging.Visibility=Visibility.Collapsed; capabilities = EvidencePreviewCapabilities.None; UpdateModes(); Raw.Clear(); Rows.ItemsSource = null; Info.Text = ""; Picture.Source = null; Media.Stop(); Media.Source = null; }
    }
    private async void ModeClick(object sender, RoutedEventArgs e)
    {
        var requested = (string)((FrameworkElement)sender).Tag;
        if (selected is null || !capabilities.Supports(requested)) { UpdateModes(); return; }
        mode = requested; page = 0; await RefreshPreview();
    }
    private void UpdateModes()
    {
        foreach (var button in ViewModes.Children.OfType<RadioButton>())
        {
            var requested = Convert.ToString(button.Tag)!;
            button.IsEnabled = selected is not null && (requested=="파일 정보" || capabilities.Bytes && capabilities.Supports(requested));
            button.IsChecked = button.IsEnabled && requested == mode;
            button.ToolTip = button.IsEnabled ? null : UiLanguage.Get(selected is null ? "파일을 선택하세요." : "이 파일에서 지원하지 않는 보기입니다.");
        }
    }
    private async void PreviousPage(object sender, RoutedEventArgs e) { if (page > 0) { page--; await RefreshPreview(); } }
    private async void NextPage(object sender, RoutedEventArgs e) { if (hasNext) { page++; await RefreshPreview(); } }
    private async void TableChanged(object sender, SelectionChangedEventArgs e) { if (!updating) { page = 0; await RefreshPreview(); } }
    private void PreviewColumn(object? sender, DataGridAutoGeneratingColumnEventArgs e) { if(e.PropertyName=="__cerberus_rowid")e.Column.Header="rowid"; e.Column.Width = new DataGridLength(90); }
    public void RefreshLanguage()
    {
        UpdateModes();
        PageLabel.Text = UiLanguage.Get($"{page + 1} 페이지");
        if (selected is not { } node) return;
        UpdateFileInfo(node);
        if (mode == "파일 정보") Raw.Text = Info.Text;
        UpdateModes();
    }
    private void UpdateFileInfo(EvidenceNode node)
    {
        Info.Text = $"{node.Name}\n\n{UiLanguage.Get("경로")}\n{node.Path}\n\n{UiLanguage.Get("유형")}  {node.Type}\n{UiLanguage.Get("크기")}  {node.Size}\n\n{UiLanguage.Get("생성 시각 (UTC)")}\n{UiLanguage.Get(node.Created)}\n{UiLanguage.Get("수정 시각 (UTC)")}\n{UiLanguage.Get(node.Modified)}";
        if (node.FullPath is null && node.UnavailableReason is { } reason)
            Info.Text += "\n\n" + UiLanguage.Get("상태") + "\n" + UiLanguage.Get(reason);
    }
    private async Task RefreshPreview()
    {
        if (selected is not { } node) return;
        PreviewPaging.Visibility=Visibility.Collapsed;
        if (!capabilities.Supports(mode)) mode = capabilities.DefaultMode;
        UpdateModes();
        var token = ++generation; var selectedTable = requestedTable ?? Tables.SelectedItem as string; var rowId = requestedRow; requestedRow = null; requestedTable = null;
        Raw.FontFamily = mode == "HEX"
            ? new System.Windows.Media.FontFamily("Consolas, Courier New")
            : (System.Windows.Media.FontFamily)FindResource("BodyFont");
        Raw.Visibility = Visibility.Visible; Rows.Visibility = Picture.Visibility = Media.Visibility = Visibility.Collapsed; Media.Stop();
        UpdateFileInfo(node);
        if (mode == "파일 정보") { Raw.Text = Info.Text; return; }
        try
        {
            if (capabilities.Media && mode == "미리보기" && node.Type is "PNG" or "JPG" or "JPEG" or "BMP" or "GIF" && node.FullPath is not null)
            {
                using var stream = workspace.Open(node); var image = new BitmapImage(); image.BeginInit(); image.CacheOption = BitmapCacheOption.OnLoad; image.StreamSource = stream; image.EndInit(); image.Freeze();
                Picture.Source = image; Picture.Visibility = Visibility.Visible; Raw.Visibility = Visibility.Collapsed; return;
            }
            if (capabilities.Media && mode == "미리보기" && node.Type is "MP4" or "MOV" or "MP3" or "WAV" or "M4A" && node.FullPath is not null)
            { Media.Source = new Uri(node.FullPath); Media.Visibility = Visibility.Visible; Raw.Visibility = Visibility.Collapsed; Notice.Text = UiLanguage.Get("미디어: 더블 클릭으로 재생·일시정지"); Media.MouseLeftButtonDown -= MediaClick; Media.MouseLeftButtonDown += MediaClick; return; }
            var requestedPage = page; var requestedMode = mode;
            var targetLine = requestedLine; var targetByte = requestedByte; requestedLine = requestedByte = null;
            var result = await Task.Run(() => EvidenceReader.Read(workspace, node, requestedMode, requestedPage, selectedTable, rowId, targetLine, targetByte));
            if (token != generation) return;
            if (requestedMode == "표 보기" && (result.Table is null || result.Table.Columns.Count == 0))
            { capabilities = capabilities with { Table = false }; mode = capabilities.DefaultMode; await RefreshPreview(); return; }
            Raw.Text = result.Text; Notice.Text = UiLanguage.Get(result.Table is not null ? result.Text : workspace.IsDemo ? "예시 기록 · 실제 증거 아님" : "읽기 전용");
            if (result.PageIndex >= 0) page = result.PageIndex;
            hasNext = result.HasNext; PageLabel.Text = UiLanguage.Get($"{page + 1} 페이지");
            PreviewPaging.Visibility=page>0||hasNext?Visibility.Visible:Visibility.Collapsed;
            PreviewPrevious.IsEnabled=page>0;PreviewNext.IsEnabled=hasNext;
            updating = true;
            if (result.Tables is { } names) { Tables.ItemsSource = names; Tables.SelectedItem = names.Contains(selectedTable) ? selectedTable : names.FirstOrDefault(); Tables.Visibility = Visibility.Visible; }
            else Tables.Visibility = Visibility.Collapsed;
            updating = false;
            states[node.Path] = new(mode, page, Tables.SelectedItem as string, locator);
            if (result.Table is not null)
            {
                Rows.ItemsSource = result.Table.DefaultView; Rows.Visibility = Visibility.Visible; Raw.Visibility = Visibility.Collapsed;
                if (rowId is long target && result.Table.Columns.Contains("__cerberus_rowid"))
                {
                    var match = result.Table.DefaultView.Cast<DataRowView>().FirstOrDefault(r => Convert.ToString(r["__cerberus_rowid"]) == target.ToString());
                    if (match is not null) { Rows.SelectedItem = match; Rows.ScrollIntoView(match); }
                }
            }
            else if (result.SelectionStart >= 0)
            {
                Raw.Select(result.SelectionStart, result.SelectionLength);
                Raw.ScrollToLine(Raw.GetLineIndexFromCharacterIndex(result.SelectionStart));
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or Microsoft.Data.Sqlite.SqliteException or System.NotSupportedException or System.FormatException or Microsoft.VisualBasic.FileIO.MalformedLineException)
        {
            if (token != generation) return;
            if (mode == "표 보기") { capabilities = capabilities with { Table = false }; mode = capabilities.DefaultMode; await RefreshPreview(); return; }
            Raw.Text = UiLanguage.Get("내용을 표시할 수 없습니다.") + "\n" + ex.Message; Notice.Text = UiLanguage.Get("원본 파일은 변경하지 않았습니다.");
        }
    }
    private bool playing;
    private void MediaClick(object sender, MouseButtonEventArgs e) { if (playing) Media.Pause(); else Media.Play(); playing = !playing; }
    private async void SearchChanged(object sender, TextChangedEventArgs e)
    {
        if (!IsLoaded) return;
        searchCancellation?.Cancel(); var cancellation = searchCancellation = new(); var query = Search.Text.Trim();
        if (query.Length == 0) { if (folder is not null) ShowFolder(folder); else Listing.ItemsSource = workspace.Roots; return; }
        try
        {
            await Task.Delay(250, cancellation.Token);
            var roots = workspace.Roots.ToArray();
            var indexed=workspace.Browser?.Nodes.Values.ToArray();
            var matches = await Task.Run(() =>
            {
                if(indexed is not null)return indexed.Where(n=>n.Path.Contains(query,StringComparison.OrdinalIgnoreCase)).Take(5000).ToList();
                var found = new List<EvidenceNode>();
                void Visit(EvidenceNode node)
                {
                    cancellation.Token.ThrowIfCancellationRequested(); if (found.Count >= 5000) return;
                    if (node.Path.Contains(query, StringComparison.OrdinalIgnoreCase)) found.Add(node);
                    if (node.IsDemo) foreach (var child in node.Children) Visit(child);
                    else if (node.IsDirectory)
                        foreach (var path in Directory.EnumerateFileSystemEntries(node.FullPath!, "*", new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = true, AttributesToSkip = FileAttributes.ReparsePoint }))
                        {
                            cancellation.Token.ThrowIfCancellationRequested(); if (found.Count >= 5000) break;
                            var relative = node.Path + "/" + System.IO.Path.GetRelativePath(node.FullPath!, path).Replace('\\', '/');
                            if (relative.Contains(query, StringComparison.OrdinalIgnoreCase)) found.Add(EvidenceWorkspace.LocalNode(path, relative));
                        }
                }
                foreach (var root in roots) Visit(root); return found;
            }, cancellation.Token);
            if (cancellation.IsCancellationRequested) return;
            Listing.ItemsSource = matches; Notice.Text = UiLanguage.Get(matches.Count >= 5000 ? "검색 결과 5,000개까지 표시합니다." : $"검색 결과 {matches.Count}개");
        }
        catch (OperationCanceledException) { }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Notice.Text = UiLanguage.Get(ex.Message); }
    }
    public void SetSearchQuery(string query) => Search.Text=query;
    private async void HashClick(object sender, RoutedEventArgs e)
    {
        var node = sender is Button { Tag: "opened" } ? selected : Listing.SelectedItem as EvidenceNode ?? selected;
        if (node is null || node.IsDirectory) { Notice.Text = UiLanguage.Get("해시를 확인할 파일을 선택하세요."); return; }
        try
        {
            Notice.Text = UiLanguage.Get("SHA-256 계산 중…");
            var stored = workspace.Presentation is { } data ? await Task.Run(() => ReportEvidence.Find(data, node.Path)) : null;
            string hash;
            try { hash = await Task.Run(() => { using var stream = workspace.Open(node); return Convert.ToHexString(SHA256.HashData(stream)).ToLowerInvariant(); }); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { hash = UiLanguage.Get("재계산 불가") + ": " + error.Message; }
            var registered = stored is { Sha256.Length: 64 } ? stored.Sha256 : "Evidence DB에 등록된 SHA-256 없음";
            var comparison = registered.Length == 64 && hash.Length == 64 ? registered.Equals(hash, StringComparison.OrdinalIgnoreCase) ? "일치" : "불일치 · 파일 바이트가 등록 해시와 다릅니다." : "비교 불가 · 등록 해시와 현재 파일 바이트가 모두 필요합니다.";
            var dialog = new IntegrityDialog(Window.GetWindow(this), node.Path,
                stored?.OriginalUri ?? UiLanguage.Get("Evidence DB 미연결"), stored?.LogicalPath ?? UiLanguage.Get("Evidence DB 미연결"),
                stored is { Sha256.Length: 64 } ? registered : UiLanguage.Get(registered), hash, comparison, node.IsDemo);
            dialog.ShowDialog(); Notice.Text = UiLanguage.Get("SHA-256 계산 완료");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Notice.Text = UiLanguage.Get(ex.Message); }
    }
    public void Deactivate() { Media.Pause(); playing = false; }
    private void InfoToggleClick(object sender, RoutedEventArgs e)
    {
        var visible = InfoToggle.IsChecked == true;
        InfoColumn.Width = new GridLength(visible ? 195 : 0);
        InfoPanel.Visibility = visible ? Visibility.Visible : Visibility.Collapsed;
    }
    private void OpenFolderClick(object sender, RoutedEventArgs e)
    {
        var path = workspace.Selection?.WorkspaceParent;
        if (path is null || !Directory.Exists(path)) { Notice.Text = UiLanguage.Get("실제 작업 폴더를 등록하면 Windows 탐색기에서 열 수 있습니다."); return; }
        var start = new System.Diagnostics.ProcessStartInfo("explorer.exe") { UseShellExecute = true };
        start.ArgumentList.Add(path); System.Diagnostics.Process.Start(start);
    }
}
