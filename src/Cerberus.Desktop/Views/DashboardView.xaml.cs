using System.IO;
using System.ComponentModel;
using System.Text.Json;
using Cerberus.EngineClient;
using Cerberus.Desktop.Services;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;
using Cerberus.Desktop.ViewModels;

namespace Cerberus.Desktop.Views;

public partial class DashboardView : UserControl
{
    private void ExportReportClick(object sender, RoutedEventArgs e)
    {
        if (DataContext is DashboardViewModel { Presentation: { } data } model)
            new ReportExportDialog(Window.GetWindow(this), data, model.CaseId).ShowDialog();
    }
    private Task? initialization;
    private bool disposed;
    private WebView2? fallback;
    private Rect? previousClip;
    private CoreWebView2? Core => fallback?.CoreWebView2 ?? Gallery.CoreWebView2;
    private readonly TaskCompletionSource<bool> navigationReady = new();
    private const string GalleryUrl = "https://cerberus-assets.example/Maps/gallery.html?ui=glass-engine-20261211-context";
    private int galleryVersion;
    private DashboardViewModel? observed;
    public event Action<string>? SelectedFlightChanged;
    public event Action<string>? EvidenceSearchRequested;
    private void EvidenceSearchChanged(object sender, TextChangedEventArgs e)
    { if(IsLoaded)EvidenceSearchRequested?.Invoke(EvidenceSearch.Text); }
    public DashboardView()
    {
        UiLanguage.Changed += UpdateLanguage;
        DisplayFit.Changed += ApplyDisplayScale;
        InitializeComponent();
        ApplyDisplayScale();
        Gallery.DefaultBackgroundColor = System.Drawing.Color.Transparent;
        DataContextChanged += (_, _) => { if (observed is not null) observed.PropertyChanged -= DashboardChanged; observed = DataContext as DashboardViewModel; if (observed is not null) observed.PropertyChanged += DashboardChanged; };
        IsVisibleChanged += async (_, _) =>
        {
            if (IsVisible && DataContext is DashboardViewModel { HasGallery: true })
                await RefreshGallery();
        };
    }
    private async void DashboardChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(DashboardViewModel.Presentation) or nameof(DashboardViewModel.IsDemo))
            if (IsVisible && observed?.HasGallery == true) await RefreshGallery();
    }
    public async Task RefreshGallery()
    {
        var version = ++galleryVersion; var model = DataContext as DashboardViewModel;
        await EnsureGallery();
        if (!await navigationReady.Task || disposed || Core is null || model is null || version != galleryVersion) return;
        await Core.ExecuteScriptAsync(model.Presentation is { } data
            ? "window.setFlightCards?.(" + JsonSerializer.Serialize(data.Flights, CasePresentation.WebJson) + "," + JsonSerializer.Serialize(model.SelectedFlight?.Id) + ")"
            : "window.restoreDemoCards?.()");
    }
    private void HeroSizeChanged(object sender, SizeChangedEventArgs e)
    {
        HeroClip.Rect = new Rect(new Point(), e.NewSize);
        FlightMetrics.Width = Math.Min(300, e.NewSize.Width * .51);
        HeroImage.Width = e.NewSize.Width * 1.45;
        HeroImage.HorizontalAlignment = HorizontalAlignment.Left;
        HeroImage.Margin = new Thickness(-e.NewSize.Width * .22, 0, 0, -35);
        HeroImage.VerticalAlignment = VerticalAlignment.Bottom;
    }
    public Task EnsureGallery() => initialization ??= InitializeGallery();
    public event Action<string>? FlightSelected;
    public void SetPage(UIElement? content, string page)
    {
        DashboardScroll.Visibility = content is null ? Visibility.Visible : Visibility.Collapsed;
        PageHost.Content = content; PageHost.Visibility = content is null ? Visibility.Collapsed : Visibility.Visible;
        foreach (var (button, route) in new[] { (NavDashboard, "dashboard"), (NavFiles, "files"), (NavTimeline, "timeline"), (NavFlight, "flight"), (NavAnalysis, "analysis") })
        {
            button.Background = route == page ? new System.Windows.Media.SolidColorBrush(System.Windows.Media.Color.FromArgb(173, 229, 232, 235)) : System.Windows.Media.Brushes.Transparent;
            button.FontWeight = route == page ? FontWeights.Bold : FontWeights.Normal;
        }
    }
    public void ScrollToTop() => DashboardScroll.ScrollToTop();
    private async Task InitializeGallery()
    {
        try
        {
            // Only bundled UI assets are mapped. Evidence folders are never exposed.
            var profile = Path.Combine(Path.GetTempPath(), "Cerberus.Desktop", "DashboardWebView2");
            var environment = await CoreWebView2Environment.CreateAsync(null, profile);
            if (disposed) return;
            // Use an HWND browser: composition templates can fail during WPF layout on remote desktops.
            fallback = Gallery;
            fallback.LayoutUpdated += (_, _) => ClipNativeGallery();
            DashboardScroll.ScrollChanged += (_, _) => ClipNativeGallery();
            await Gallery.EnsureCoreWebView2Async(environment);
            if (disposed) return;
            var core = Core!;
            core.SetVirtualHostNameToFolderMapping("cerberus-assets.example",
                Path.Combine(AppContext.BaseDirectory, "Assets"), CoreWebView2HostResourceAccessKind.DenyCors);
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsWebMessageEnabled = true;
            core.WebMessageReceived += (_, e) =>
            {
                if (e.Source != GalleryUrl) return;
                try
                {
                    using var message = System.Text.Json.JsonDocument.Parse(e.WebMessageAsJson);
                    var type = message.RootElement.GetProperty("type").GetString();
                    var id = message.RootElement.GetProperty("id").GetString();
                    var model = DataContext as DashboardViewModel;
                    var valid = model?.Presentation is { } data ? data.Flights.Any(c => c.Id == id) : model?.IsDemo == true && JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Assets", "Maps", "cards.json"))).RootElement.EnumerateArray().Any(c => c.GetProperty("id").GetString() == id);
                    if (valid && type == "flight") FlightSelected?.Invoke(id!);
                    else if (valid && type == "selectFlight") SelectedFlightChanged?.Invoke(id!);
                }
                catch (Exception ex) when (ex is System.Text.Json.JsonException or KeyNotFoundException or InvalidOperationException) { }
            };
            core.NewWindowRequested += (_, e) =>
            {
                e.Handled = true;
                if (!e.IsUserInitiated || !Uri.TryCreate(e.Uri, UriKind.Absolute, out var uri)
                    || uri.Scheme != Uri.UriSchemeHttps
                    || uri.Host is not ("openfreemap.org" or "openmaptiles.org" or "www.openstreetmap.org")) return;
                try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true }); }
                catch (Exception error) when (error is Win32Exception or InvalidOperationException) { }
            };
            core.PermissionRequested += (_, e) => e.State = CoreWebView2PermissionState.Deny;
            core.DownloadStarting += (_, e) => e.Cancel = true;
            core.NavigationStarting += (_, e) => e.Cancel = e.Uri != GalleryUrl;
            core.NavigationCompleted += (_, e) =>
            {
                if (!e.IsSuccess) MapStatus.Text = UiLanguage.Get("지도 미리보기를 불러오지 못했습니다.");
                else MapStatus.Visibility = Visibility.Collapsed;
                navigationReady.TrySetResult(e.IsSuccess);
            };
            var localizationScript = File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Assets", "Flight", "localization.js"))
                .Replace("let language='ko';", "let language=" + JsonSerializer.Serialize(UiLanguage.Current) + ";");
            await core.AddScriptToExecuteOnDocumentCreatedAsync(localizationScript);
            core.NavigationCompleted += (_, _) => UpdateLanguage();
            core.Navigate(GalleryUrl);
        }
        catch (Exception ex) when (ex is WebView2RuntimeNotFoundException or COMException or IOException or UnauthorizedAccessException or InvalidOperationException)
        {
            MapStatus.Text = UiLanguage.Get("지도 미리보기를 불러오지 못했습니다. WebView2 Runtime을 확인하세요.");
            MapStatus.ToolTip = ex.Message;
            Gallery.Visibility = Visibility.Collapsed;
            if (fallback is not null) fallback.Visibility = Visibility.Collapsed;
            navigationReady.TrySetResult(false);
        }
    }
    public async Task OpenEvidenceFlight()
    {
        await EnsureGallery();
        if (await navigationReady.Task && !disposed && Core is not null)
            await Core.ExecuteScriptAsync("window.openEvidenceFlight?.()");
    }
    private async void UpdateLanguage()
    {
        if (disposed) return;
        try
        {
            if (Core is { } core)
                await core.ExecuteScriptAsync("window.daftSetLanguage?.(" + JsonSerializer.Serialize(UiLanguage.Current) + ")");
        }
        catch (Exception error) when (error is InvalidOperationException or System.Runtime.InteropServices.COMException) { }
    }
    // Web content follows the scale applied to the surrounding WPF layout.
    private void ApplyDisplayScale() { Gallery.ZoomFactor = DisplayFit.Scale; previousClip = null; }
    public void Dispose()
    { UiLanguage.Changed -= UpdateLanguage; DisplayFit.Changed -= ApplyDisplayScale;
        disposed = true;
        navigationReady.TrySetResult(false);
        Gallery.Dispose();
        if (!ReferenceEquals(fallback, Gallery)) fallback?.Dispose();
    }
    private void ClipNativeGallery()
    {
        if (fallback is null || fallback.Handle == IntPtr.Zero || !fallback.IsVisible || disposed) return;
        var topLeft = fallback.TranslatePoint(new Point(), DashboardScroll);
        var visible = Rect.Intersect(new Rect(topLeft, fallback.RenderSize),
            new Rect(0, 0, DashboardScroll.ViewportWidth, DashboardScroll.ViewportHeight));
        var clip = visible.IsEmpty ? new Rect() : new Rect(visible.X - topLeft.X, visible.Y - topLeft.Y, visible.Width, visible.Height);
        if (previousClip == clip) return;
        previousClip = clip;
        var matrix = System.Windows.Media.VisualTreeHelper.GetDpi(fallback);
        double scaleX = matrix.DpiScaleX * DisplayFit.Scale, scaleY = matrix.DpiScaleY * DisplayFit.Scale;
        var region = CreateRectRgn((int)Math.Floor(clip.Left * scaleX), (int)Math.Floor(clip.Top * scaleY),
            (int)Math.Ceiling(clip.Right * scaleX), (int)Math.Ceiling(clip.Bottom * scaleY));
        if (SetWindowRgn(fallback.Handle, region, true) == 0) DeleteObject(region);
    }
    [DllImport("gdi32.dll")] private static extern IntPtr CreateRectRgn(int left, int top, int right, int bottom);
    [DllImport("user32.dll")] private static extern int SetWindowRgn(IntPtr hwnd, IntPtr region, [MarshalAs(UnmanagedType.Bool)] bool redraw);
    [DllImport("gdi32.dll")] [return: MarshalAs(UnmanagedType.Bool)] private static extern bool DeleteObject(IntPtr value);
}
