using System.Security.Cryptography;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;

internal static partial class Program
{
    private static void VerifyLocalization()
    {
        var app = new Application();
        foreach (var theme in new[] { "Intake", "Icons", "Workspace", "Controls", "Calendar" })
            app.Resources.MergedDictionaries.Add(new ResourceDictionary { Source = new Uri("/Cerberus.Desktop;component/Themes/" + theme + ".xaml", UriKind.Relative) });
        app.Resources["UiText"] = new UiTextConverter();
        app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        Exception? failure = null;
        app.Startup += (_, _) => app.Dispatcher.BeginInvoke(new Action(async () =>
        {
            try { await VerifyLocalizationCore(app); }
            catch (Exception error) { failure = error; }
            finally { app.Shutdown(); }
        }));
        app.Run();
        if (failure is not null) throw failure;
    }

    private static async Task VerifyLocalizationCore(Application app)
    {
        UiLanguage.Initialize();
        var original = UiLanguage.Current;
        try
        {
            UiLanguage.Set("ko", persist: false);
            var key = "Ui." + Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes("증거 등록"))).ToLowerInvariant();
            var label = new TextBlock();
            label.SetResourceReference(TextBlock.TextProperty, key);
            var host = new Window { Content = label, Width = 400, Height = 200, Left = -10000, Top = -10000, ShowActivated = false };
            host.Show();
            if (label.Text != "증거 등록") throw new Exception("Korean resource missing.");
            if (UiLanguage.Get("기체 · UTC").Contains('·')) throw new Exception("Korean UI still contains a middle dot.");
            var source = new EvidenceSource("aircraft", "기체") { Path = @"C:\evidence\기체\original.dat" };
            UiLanguage.Set("en", persist: false);
            System.Windows.Threading.Dispatcher.CurrentDispatcher.Invoke(() => { }, System.Windows.Threading.DispatcherPriority.ApplicationIdle);
            if (label.Text != "Evidence intake") throw new Exception("Live English resource update failed: " + label.Text + " / " + UiLanguage.Get("증거 등록"));
            if (UiLanguage.Get("기록 연결도") != "Record relationships") throw new Exception("English relationship title missing.");
            if (source.Key != "aircraft" || source.Path != @"C:\evidence\기체\original.dat") throw new Exception("Evidence state changed.");
            if (UiLanguage.Get("비행 시간") != "Flight duration" || UiLanguage.Get("이동 거리") != "Distance")
                throw new Exception("Flight card translations are missing.");
            if (UiLanguage.Get("기체 · UTC").Contains('·')) throw new Exception("English UI still contains a middle dot.");
            using (var fixture = System.Text.Json.JsonDocument.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(Environment.GetEnvironmentVariable("CERBERUS_REPOSITORY")!, "src/Cerberus.Desktop/Assets/Fixtures/case.json"))))
            {
                void CheckFixture(System.Text.Json.JsonElement node, string key = "")
                {
                    if (key is "raw" or "path" or "content") return;
                    if (node.ValueKind == System.Text.Json.JsonValueKind.Object)
                        foreach (var property in node.EnumerateObject()) CheckFixture(property.Value, property.Name);
                    else if (node.ValueKind == System.Text.Json.JsonValueKind.Array)
                        foreach (var item in node.EnumerateArray()) CheckFixture(item, key);
                    else if (node.ValueKind == System.Text.Json.JsonValueKind.String && key is "title" or "category" or "value" or "subtitle" or "verdict" or "limit" or "label" or "locator")
                    {
                        var translated = UiLanguage.Get(node.GetString()!);
                        if (System.Text.RegularExpressions.Regex.IsMatch(translated, "[가-힣]")) throw new Exception("Untranslated fixture UI: " + translated);
                    }
                }
                CheckFixture(fixture.RootElement);
            }
            var window = new Cerberus.Desktop.MainWindow();
            var languagePicker = (ComboBox)window.FindName("LanguagePicker");
            if (languagePicker.Width > 90 || languagePicker.Height > 28) throw new Exception("Language control is too large.");
            if (window.Title != "DAFT") throw new Exception("Window title must be DAFT.");
            var files = new FilesView(new EvidenceWorkspace());
            host.Content = files;
            var modePanel = (Panel)files.FindName("ViewModes");
            var table = modePanel.Children.OfType<RadioButton>().First(b => Equals(b.Tag, "표 보기"));
            if (!Equals(table.Content, "Table view")) throw new Exception("Localized mode label missing.");
            UiLanguage.Set("ko", persist: false);
            if (!Equals(table.Content, "표 보기") || !Equals(table.Tag, "표 보기")) throw new Exception("Mode identity or reverse translation failed.");
            host.Content = label;
            if (label.Text != "증거 등록") throw new Exception("Korean resource restoration failed.");
            var root = (FrameworkElement)window.FindName("Root");
            root.Measure(new Size(1100, 704));
            root.Arrange(new Rect(0, 0, 1100, 704));
            root.UpdateLayout();
            System.Windows.Threading.Dispatcher.CurrentDispatcher.Invoke(() => { }, System.Windows.Threading.DispatcherPriority.Loaded);
            var stage = (Border)window.FindName("Stage");
            if (stage.Margin != new Thickness(0)) throw new Exception("Intake background must fill the window.");
            var brand = (FrameworkElement)window.FindName("Brand");
            if (brand.Margin.Left > 32) throw new Exception("DAFT logo is too far from the left edge.");
            var panel = (FrameworkElement)window.FindName("Panel");
            if (panel.Width < 420) throw new Exception("Intake panel is too narrow for English labels.");
            if (UiLanguage.Get("기록 연결도") != "기록 연결도") throw new Exception("Korean display must be restored.");
            window.Left = window.Top = -10000;
            window.ShowActivated = false;
            window.Show();
            var intake = (EvidenceIntakeViewModel)window.DataContext;
            intake.SelectManufacturer.Execute(intake.Manufacturers.Single(m => m.Name == "DJI"));
            intake.SelectedModel = "Mavic Air 2";
            var output = System.IO.Path.GetFullPath("ui-preview/bilingual-layout");
            System.IO.Directory.CreateDirectory(output);
            var clipped = new List<string>();
            void Capture(string name)
            {
                window.UpdateLayout();
                System.Windows.Threading.Dispatcher.CurrentDispatcher.Invoke(() => { }, System.Windows.Threading.DispatcherPriority.ApplicationIdle);
                window.UpdateLayout();
                var image = new System.Windows.Media.Imaging.RenderTargetBitmap((int)root.ActualWidth, (int)root.ActualHeight, 96, 96, System.Windows.Media.PixelFormats.Pbgra32);
                image.Render(root);
                var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder();
                encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(image));
                using var file = System.IO.File.Create(System.IO.Path.Combine(output, name + ".png"));
                encoder.Save(file);
                void Inspect(DependencyObject element)
                {
                    if (element is TextBlock text && text.IsVisible && text.ActualWidth > 0 && text.Text.Length > 0
                        && text.TextWrapping == TextWrapping.NoWrap && text.TextTrimming == TextTrimming.None)
                    {
                        var formatted = new System.Windows.Media.FormattedText(text.Text, System.Globalization.CultureInfo.InvariantCulture,
                            text.FlowDirection, new System.Windows.Media.Typeface(text.FontFamily, text.FontStyle, text.FontWeight, text.FontStretch),
                            text.FontSize, text.Foreground, System.Windows.Media.VisualTreeHelper.GetDpi(text).PixelsPerDip);
                        if (text.Text.Contains('·')) clipped.Add(name + ": middle dot remains: " + text.Text);
                        if (formatted.Width > text.ActualWidth + 3)
                            clipped.Add(name + ": " + text.Text + " (" + formatted.Width.ToString("F0") + "/" + text.ActualWidth.ToString("F0") + ")");
                    }
                    for (var i = 0; i < System.Windows.Media.VisualTreeHelper.GetChildrenCount(element); i++)
                        Inspect(System.Windows.Media.VisualTreeHelper.GetChild(element, i));
                }
                Inspect(root);
            }
            foreach (var language in new[] { "ko", "en" })
            foreach (var width in new[] { 1100, 1280 })
            {
                UiLanguage.Set(language, persist: false);
                ((ComboBox)window.FindName("LanguagePicker")).SelectedIndex = language == "en" ? 1 : 0;
                window.Width = width; window.Height = 800;
                for (var step = 0; step < 3; step++)
                {
                    intake.SelectStep.Execute(step);
                    UiTextConverter.Refresh(window);
                    Capture(language + "-" + width + "-intake-" + step);
                }
            }
            intake.Demo.Execute(null);
            var dashboard = (DashboardView)window.FindName("Dashboard");
            await dashboard.RefreshGallery();
            var gallery = (Microsoft.Web.WebView2.Core.CoreWebView2)typeof(DashboardView).GetProperty("Core", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.GetValue(dashboard)!;
            var galleryView = (Microsoft.Web.WebView2.Wpf.WebView2)dashboard.FindName("Gallery");
            if (galleryView.DefaultBackgroundColor.A != 0) throw new Exception("Gallery background must be transparent.");
            var bodyBackground = await gallery.ExecuteScriptAsync("getComputedStyle(document.body).backgroundColor");
            if (!bodyBackground.Contains("rgba(0, 0, 0, 0)")) throw new Exception("Gallery body must be transparent.");
            if (await gallery.ExecuteScriptAsync("!!document.querySelector('.gallery-attribution summary')") != "true")
                throw new Exception("Map credit disclosure is missing.");
            var cardLabels = await gallery.ExecuteScriptAsync("Array.from(document.querySelectorAll('.record-card-metrics dt,.record-card-open,.record-map-status')).map(e=>e.textContent)");
            using (var labels = System.Text.Json.JsonDocument.Parse(cardLabels))
                foreach (var labelText in labels.RootElement.EnumerateArray())
                    if (System.Text.RegularExpressions.Regex.IsMatch(labelText.GetString() ?? "", "[가-힣·]"))
                        throw new Exception("Untranslated flight card label: " + labelText.GetString());
            await gallery.ExecuteScriptAsync("window.daftSetLanguage('ko');window.daftSetLanguage('en')");
            var navigate = typeof(Cerberus.Desktop.MainWindow).GetMethod("Navigate", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!;
            foreach (var width in new[] { 1100, 1280 })
            foreach (var route in new[] { "dashboard", "files", "timeline", "analysis", "flight" })
            {
                window.Width = width;
                var task = (Task)navigate.Invoke(window, new object[] { route, "flight-evidence-01" })!;
                await task;
                if (route == "files")
                {
                    var mainFiles = (FilesView)typeof(Cerberus.Desktop.MainWindow).GetField("files", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.GetValue(window)!;
                    await mainFiles.OpenPath("aircraft/logs/flight_001.csv", "");
                    var mode = ((Panel)mainFiles.FindName("ViewModes")).Children.OfType<RadioButton>().Single(b => Equals(b.Tag, "파일 정보"));
                    mode.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Primitives.ButtonBase.ClickEvent));
                    var metadata = ((TextBlock)mainFiles.FindName("Info")).Text;
                    if (!metadata.Contains("Path") || !metadata.Contains("Created (UTC)") || metadata.Contains("경로"))
                        throw new Exception("File metadata labels are not localized.");
                    if (width == 1100)
                        await VerifyIntegrityLocalization(mainFiles, output);
                }
                Capture("en-" + width + "-" + route);
                if (route == "flight")
                {
                    var flightView = (FlightView)typeof(Cerberus.Desktop.MainWindow).GetField("flight", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.GetValue(window)!;
                    var browser = (Microsoft.Web.WebView2.Wpf.WebView2)typeof(FlightView).GetField("browser", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.GetValue(flightView)!;
                    var language = await browser.CoreWebView2.ExecuteScriptAsync("document.documentElement.lang");
                    if (language != "\"en\"") throw new Exception("Flight map language did not synchronize.");
                    await browser.CoreWebView2.ExecuteScriptAsync("document.querySelector('[data-record-view=events]').click()");
                    var eventTitles = await browser.CoreWebView2.ExecuteScriptAsync("Array.from(document.querySelectorAll('.flight-event-list button>span')).map(e=>e.textContent)");
                    using (var titles = System.Text.Json.JsonDocument.Parse(eventTitles))
                        foreach (var title in titles.RootElement.EnumerateArray())
                            if (System.Text.RegularExpressions.Regex.IsMatch(title.GetString() ?? "", "[가-힣]"))
                                throw new Exception("Untranslated flight event: " + title.GetString());
                    var padding = await browser.CoreWebView2.ExecuteScriptAsync("parseFloat(getComputedStyle(document.querySelector('.flight-event-list button')).paddingLeft)");
                    if (double.Parse(padding, System.Globalization.CultureInfo.InvariantCulture) < 12)
                        throw new Exception("Selected event text is too close to its left border.");
                    using var capture = System.IO.File.Create(System.IO.Path.Combine(output, "en-" + width + "-flight-web.png"));
                    await browser.CoreWebView2.CapturePreviewAsync(Microsoft.Web.WebView2.Core.CoreWebView2CapturePreviewImageFormat.Png, capture);
                }
            }
            var relations = (RecordsView)typeof(Cerberus.Desktop.MainWindow).GetField("relations", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.GetValue(window)!;
            Exception? detailFailure = null;
            var detailTimer = new System.Windows.Threading.DispatcherTimer { Interval = TimeSpan.FromMilliseconds(100) };
            detailTimer.Tick += (_, _) =>
            {
                var popup = Application.Current.Windows.OfType<Window>().FirstOrDefault(w => w.Title == "Aircraft identification");
                if (popup is null) return;
                detailTimer.Stop();
                try
                {
                    popup.UpdateLayout();
                    void InspectDetail(DependencyObject element)
                    {
                        if (element is TextBlock block && block.IsVisible && System.Text.RegularExpressions.Regex.IsMatch(block.Text, "[가-힣]"))
                            throw new Exception("Untranslated rendered detail: " + block.Text);
                        for (var i = 0; i < System.Windows.Media.VisualTreeHelper.GetChildrenCount(element); i++) InspectDetail(System.Windows.Media.VisualTreeHelper.GetChild(element, i));
                    }
                    InspectDetail(popup);
                    var bitmap = new System.Windows.Media.Imaging.RenderTargetBitmap((int)popup.ActualWidth, (int)popup.ActualHeight, 96, 96, System.Windows.Media.PixelFormats.Pbgra32);
                    bitmap.Render(popup);
                    var png = new System.Windows.Media.Imaging.PngBitmapEncoder(); png.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
                    using var file = System.IO.File.Create(System.IO.Path.Combine(output, "en-identity-detail.png")); png.Save(file);
                }
                catch (Exception error) { detailFailure = error; }
                finally { popup.Close(); }
            };
            detailTimer.Start();
            typeof(RecordsView).GetMethod("ShowDetail", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.Invoke(relations, new object[] {
                "기체 식별", "식별 · 기체 식별값", "원문의 aircraft 값이 일치합니다. Android 연결 행에는 계정 demo-07과 단말 AND-01도 함께 기록돼 있습니다.",
                Cerberus.Desktop.Models.CaseFixture.Current.Records.Where(r => r.Id is "e02" or "e05").ToArray(), "기체 식별값의 일치가 실제 조작자·소유자의 동일성을 뜻하지는 않습니다. iOS의 대응 기체 식별값은 이 예시 발췌에서 확인되지 않습니다.", "" });
            detailTimer.Stop();
            if (detailFailure is not null) throw detailFailure;
            ((ComboBox)relations.FindName("Scope")).SelectedIndex = 1;
            var empty = ((TextBlock)relations.FindName("Empty")).Text;
            if (System.Text.RegularExpressions.Regex.IsMatch(empty, "[가-힣]")) throw new Exception("Untranslated empty relationship state.");
            var report = (Button)dashboard.FindName("ExportReport");
            if (report.IsEnabled || !ToolTipService.GetShowOnDisabled(report) || report.ToolTip is not string explanation || !explanation.Contains("completed analysis"))
                throw new Exception("Demo report button must explain why it is disabled.");
            Console.WriteLine("Gallery status: " + ((TextBlock)dashboard.FindName("MapStatus")).ToolTip);
            await Task.Delay(5200);
            if (await gallery.ExecuteScriptAsync("document.querySelector('.gallery-attribution').open") != "false")
                throw new Exception("Map credits did not collapse after their initial display.");
            await gallery.ExecuteScriptAsync("document.querySelector('.gallery-attribution summary').click()");
            if (await gallery.ExecuteScriptAsync("document.querySelector('.gallery-attribution').open") != "true")
                throw new Exception("Map credits cannot be reopened.");
            System.IO.File.WriteAllLines(System.IO.Path.Combine(output, "text-overflow.txt"), clipped);
            Console.WriteLine("Rendered 22 bilingual layout snapshots; text overflow candidates: " + clipped.Count);
            host.Close();
            window.Close();
            Console.WriteLine("PASS: live Korean/English resources, stable mode tags, evidence paths and DAFT title.");
        }
        finally { UiLanguage.Set(original, persist: false); }
    }

    private static async Task VerifyIntegrityLocalization(FilesView files, string output)
    {
        var button = (Button)files.FindName("VerifyIntegrity");
        button.ApplyTemplate();
        var surface = (Border)button.Template.FindName("Surface", button);
        if (surface.Background is not System.Windows.Media.SolidColorBrush { Color.A: > 0 } || surface.BorderThickness.Left < 1)
            throw new Exception("Integrity action must have a visible background and border.");
        foreach (var language in new[] { "ko", "en" })
        {
            UiLanguage.Set(language, persist: false);
            var completion = new TaskCompletionSource();
            var deadline = DateTime.UtcNow.AddSeconds(15);
            var timer = new System.Windows.Threading.DispatcherTimer { Interval = TimeSpan.FromMilliseconds(50) };
            timer.Tick += (_, _) =>
            {
                var dialog = Application.Current.Windows.OfType<IntegrityDialog>().FirstOrDefault();
                if (dialog is null)
                {
                    if (DateTime.UtcNow < deadline) return;
                    timer.Stop();
                    completion.TrySetException(new Exception("Integrity dialog did not open from the file action."));
                    return;
                }
                timer.Stop();
                try
                {
                    dialog.UpdateLayout();
                    var text = new List<string>();
                    void Read(DependencyObject element)
                    {
                        if (element is TextBlock block) text.Add(block.Text);
                        if (element is TextBox input) text.Add(input.Text);
                        for (var i = 0; i < System.Windows.Media.VisualTreeHelper.GetChildrenCount(element); i++)
                            Read(System.Windows.Media.VisualTreeHelper.GetChild(element, i));
                    }
                    Read(dialog);
                    var rendered = string.Join("\n", text);
                    if (rendered.Contains('·')) throw new Exception("Integrity dialog still contains a middle dot.");
                    if (language == "en" && (System.Text.RegularExpressions.Regex.IsMatch(rendered, "[가-힣]")
                        || !rendered.Contains("Evidence DB not linked") || !rendered.Contains("No SHA-256 registered")))
                        throw new Exception("Integrity dialog contains untranslated fallback text: " + rendered);
                    if (language == "ko" && (!rendered.Contains("Evidence DB 미연결") || !rendered.Contains("Evidence DB에 등록된 SHA-256 없음")))
                        throw new Exception("Integrity dialog did not restore Korean fallback text.");
                    if (!rendered.Contains("aircraft/logs/flight_001.csv")
                        || !System.Text.RegularExpressions.Regex.IsMatch(rendered, "[a-f0-9]{64}"))
                        throw new Exception("Integrity dialog must preserve the evidence path and computed hash.");
                    var image = new System.Windows.Media.Imaging.RenderTargetBitmap((int)dialog.ActualWidth, (int)dialog.ActualHeight, 96, 96, System.Windows.Media.PixelFormats.Pbgra32);
                    image.Render(dialog);
                    var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder();
                    encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(image));
                    using var file = System.IO.File.Create(System.IO.Path.Combine(output, language + "-integrity.png"));
                    encoder.Save(file);
                    completion.TrySetResult();
                }
                catch (Exception error) { completion.TrySetException(error); }
                finally { dialog.Close(); }
            };
            timer.Start();
            button.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Primitives.ButtonBase.ClickEvent));
            await completion.Task;
        }
        Console.WriteLine("PASS: real integrity action, Korean/English fallback text, unchanged evidence path and computed SHA-256.");
    }
}
