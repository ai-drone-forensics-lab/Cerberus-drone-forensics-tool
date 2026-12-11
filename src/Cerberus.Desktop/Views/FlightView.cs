using System.IO;
using Cerberus.Desktop.Services;
using Cerberus.EngineClient;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

namespace Cerberus.Desktop.Views;

public sealed class FlightView : Grid, IDisposable
{
    private readonly WebView2 browser = new() { DefaultBackgroundColor = System.Drawing.Color.FromArgb(255, 233, 234, 237) };
    private readonly TextBlock status = new() { Text = UiLanguage.Get("지도 불러오는 중"), HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
    private Task? initialization;
    private bool disposed;
    private int requestVersion;
    private const string Url = "https://cerberus-flight.example/Flight/flight.html?ui=glass-engine-20261211-satellite";
    // The satellite view is optional: without a key the page makes no request to Google.
    private static string GoogleMapsKey => (Environment.GetEnvironmentVariable("DAFT_GOOGLE_MAPS_API_KEY") ?? Environment.GetEnvironmentVariable("DRONE_FORENSICS_GOOGLE_MAPS_API_KEY") ?? "").Trim();
    private readonly TaskCompletionSource<bool> loaded = new();
    private readonly HashSet<string> ids;
    private CasePresentation? presentation;
    private HashSet<string> originalPaths = [];
    public event Action<string, string>? OriginalRequested;
    public event Action<string>? RecordRequested;
    public event Action<string>? SessionSelected;
    public FlightView()
    {
        UiLanguage.Changed += UpdateLanguage;
        DisplayFit.Changed += ApplyDisplayScale;
        Children.Add(status); Children.Add(browser);
        ApplyDisplayScale();
        using var data = JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Assets", "Maps", "cards.json")));
        ids = data.RootElement.EnumerateArray().Select(c => c.GetProperty("id").GetString()!).ToHashSet();
    }
    private async Task Initialize()
    {
        try
        {
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Path.GetTempPath(), "Cerberus.Desktop", "FlightWebView2"));
            if (disposed) { loaded.TrySetResult(false); return; }
            await browser.EnsureCoreWebView2Async(env); if (disposed) return;
            var core = browser.CoreWebView2;
            core.SetVirtualHostNameToFolderMapping("cerberus-flight.example", Path.Combine(AppContext.BaseDirectory, "Assets"), CoreWebView2HostResourceAccessKind.DenyCors);
            core.Settings.AreDefaultContextMenusEnabled = false; core.Settings.AreDevToolsEnabled = false; core.Settings.IsStatusBarEnabled = false;
            core.NewWindowRequested += (_, e) => e.Handled = true;
            core.PermissionRequested += (_, e) => e.State = CoreWebView2PermissionState.Deny;
            core.DownloadStarting += (_, e) => e.Cancel = true;
            core.NavigationStarting += (_, e) => { if (!Uri.TryCreate(e.Uri, UriKind.Absolute, out var uri) || uri.GetLeftPart(UriPartial.Path) != new Uri(Url).GetLeftPart(UriPartial.Path)) e.Cancel = true; };
            core.NavigationCompleted += (_, e) => { loaded.TrySetResult(e.IsSuccess); };
            core.WebMessageReceived += (_, e) =>
            {
                if (!e.Source.StartsWith(Url, StringComparison.Ordinal)) return;
                try
                {
                    using var json = JsonDocument.Parse(e.WebMessageAsJson); var message = json.RootElement;
                    switch (message.GetProperty("type").GetString())
                    {
                        case "session": var sessionId = message.GetProperty("id").GetString()!; if (presentation?.Flights.Any(f => f.Id == sessionId) == true) { SessionSelected?.Invoke(sessionId); _ = Open(sessionId, false, presentation); } break;
                        case "original":
                            var path = message.GetProperty("path").GetString()!;
                            if (presentation is not null ? originalPaths.Contains(path) : Models.CaseFixture.Current.Records.Any(r => r.Path == path)) OriginalRequested?.Invoke(path, message.GetProperty("locator").GetString() ?? "");
                            break;
                        case "record": var id = message.GetProperty("id").GetString()!; if (presentation is not null ? long.TryParse(id.TrimStart('E'), out var eventId) && presentation.Event(eventId) is not null : Models.CaseFixture.Current.Records.Any(r => r.Id == id)) RecordRequested?.Invoke(id); break;
                    }
                }
                catch (Exception ex) when (ex is JsonException or KeyNotFoundException or InvalidOperationException) { }
            };
            var localizationScript = File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Assets", "Flight", "localization.js"))
                .Replace("let language='ko';", "let language=" + JsonSerializer.Serialize(UiLanguage.Current) + ";");
            await core.AddScriptToExecuteOnDocumentCreatedAsync(localizationScript);
            // Only the bundled flight page receives the key; frames created by map providers do not.
            await core.AddScriptToExecuteOnDocumentCreatedAsync("if(window.top===window&&location.origin===" + JsonSerializer.Serialize(new Uri(Url).GetLeftPart(UriPartial.Authority)) + ")window.daftGoogleMapsKey=" + JsonSerializer.Serialize(GoogleMapsKey) + ";");
            core.NavigationCompleted += (_, _) => UpdateLanguage();
            core.Navigate(Url);
        }
        catch (Exception ex) when (ex is WebView2RuntimeNotFoundException or System.Runtime.InteropServices.COMException or IOException or UnauthorizedAccessException or InvalidOperationException)
        { status.Text = UiLanguage.Get("지도 미리보기를 불러오지 못했습니다. WebView2 Runtime을 확인하세요."); browser.Visibility = Visibility.Collapsed; loaded.TrySetResult(false); }
    }
    public async Task Open(string id, bool demo, CasePresentation? data = null)
    {
        var version = ++requestVersion; presentation = data;
        status.Text = UiLanguage.Get(data is null ? "지도 불러오는 중" : "분석 결과의 비행 궤적을 불러오는 중");
        status.Visibility = Visibility.Visible; browser.Visibility = Visibility.Hidden;
        if (data is null && !ids.Contains(id)) id = "flight-evidence-01";
        await (initialization ??= Initialize());
        if (!await loaded.Task || disposed || version != requestVersion) return;
        try
        {
            if (data is null) { await browser.CoreWebView2.ExecuteScriptAsync("window.openFlight(" + JsonSerializer.Serialize(id) + "," + (demo ? "true" : "false") + ")"); ShowResult(); return; }
            var selected = data.Flights.FirstOrDefault(f => f.Id == id) ?? data.Flights.FirstOrDefault();
            if (selected is null) { await browser.CoreWebView2.ExecuteScriptAsync("window.openEngineFlight([], '', {})"); ShowResult(); return; }
            var rows = await Task.Run(() => data.Events(selected.SessionId, selected.Utc ? null : data.Session(selected.SessionId)?.Clock, size: 500).Records);
            if (disposed || version != requestVersion) return;
            var pointOrigins = await Task.Run(() => selected.Samples.SelectMany(g => g).Where(p => p.SourceRecordId is not null).DistinctBy(p=>p.RecordId).ToDictionary(p => p.RecordId.ToString(), p => { var o = data.Origin(p.SourceRecordId!); return new { Path = o.Available ? o.Path : "", o.Locator }; }));
            if (disposed || version != requestVersion) return;
            originalPaths = rows.Where(r => r.Path.Length > 0 && r.CanOpenOriginal).Select(r => r.Path).Concat(pointOrigins.Values.Where(o=>o.Path.Length>0).Select(o=>o.Path)).ToHashSet();
            var events = rows.Select(r => new { r.Id, r.Title, r.Source, Path = r.CanOpenOriginal ? r.Path : "", r.Locator, r.RecordId, r.Time, Sec = (selected.Utc ? r.UtcSeconds : r.RelativeSeconds) - selected.BaseTime });
            var bySession = new Dictionary<string, object> { [selected.Id] = events };
            await browser.CoreWebView2.ExecuteScriptAsync("window.openEngineFlight(" + JsonSerializer.Serialize(data.Flights, CasePresentation.WebJson) + "," + JsonSerializer.Serialize(selected.Id) + "," + JsonSerializer.Serialize(bySession, CasePresentation.WebJson) + "," + JsonSerializer.Serialize(data.Result.AnalysisSha256) + "," + JsonSerializer.Serialize(pointOrigins, CasePresentation.WebJson) + ")");
            ShowResult();
        }
        catch (Exception ex) when (ex is IOException or InvalidOperationException or Microsoft.Data.Sqlite.SqliteException or System.Runtime.InteropServices.COMException)
        { status.Text = UiLanguage.Get("궤적 기록을 불러오지 못했습니다: " + ex.Message); browser.Visibility = Visibility.Collapsed; }
        void ShowResult()
        {
            if (disposed || version != requestVersion) return;
            status.Visibility = Visibility.Collapsed; browser.Visibility = Visibility.Visible;
        }
    }
    public async Task Deactivate()
    { requestVersion++; if (!disposed && browser.CoreWebView2 is not null) await browser.CoreWebView2.ExecuteScriptAsync("window.pauseFlight?.()"); }
    private async void UpdateLanguage()
    {
        if (disposed) return;
        try
        {
            if (browser.CoreWebView2 is { } core)
                await core.ExecuteScriptAsync("window.daftSetLanguage?.(" + JsonSerializer.Serialize(UiLanguage.Current) + ")");
        }
        catch (Exception error) when (error is InvalidOperationException or System.Runtime.InteropServices.COMException) { }
    }
    private void ApplyDisplayScale() => browser.ZoomFactor = DisplayFit.Scale;
    public void Dispose() { UiLanguage.Changed -= UpdateLanguage; DisplayFit.Changed -= ApplyDisplayScale; disposed = true; loaded.TrySetResult(false); browser.Dispose(); }
}
