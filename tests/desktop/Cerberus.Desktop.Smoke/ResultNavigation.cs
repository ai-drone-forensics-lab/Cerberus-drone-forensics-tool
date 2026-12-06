using System.IO;
using System.Windows;
using System.Windows.Controls;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;
using Microsoft.Web.WebView2.Wpf;

internal static partial class Program
{
    private static void VerifyResultNavigation(string manifest)
    {
        var app = new App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        var shell = new MainWindow(new WaitingEngine());
        shell.Loaded += async (_, _) =>
        {
            try
            {
                await shell.OpenResultAsync(manifest);
                var dashboard = (DashboardView)shell.FindName("Dashboard");
                var vm = (DashboardViewModel)dashboard.DataContext;
                Check(vm.HasGallery && vm.SelectedFlight is not null, "Real DB dashboard has a selected trajectory");
                async Task<WebView2> WaitForFlight()
                {
                    for (var i = 0; i < 160; i++)
                    {
                        if (((ContentControl)dashboard.FindName("PageHost")).Content is FlightView view)
                        {
                            var browser = view.Children.OfType<WebView2>().Single();
                            if (browser.Visibility == Visibility.Visible && browser.CoreWebView2 is not null && await browser.CoreWebView2.ExecuteScriptAsync("!!document.querySelector('.fm-nav-overlay[data-point-count]')") == "true") return browser;
                        }
                        await Task.Delay(150);
                    }
                    throw new InvalidDataException("Dashboard navigation did not display the DB trajectory.");
                }
                vm.OpenFlight.Execute(null);
                var flightBrowser = await WaitForFlight();
                Check(await flightBrowser.CoreWebView2.ExecuteScriptAsync("App.state.mode==='engine'&&!document.body.innerText.includes('증거 폴더 확인')") == "true", "Dashboard flight button opens DB results without requiring an input folder");
                vm.Navigate.Execute("dashboard");
                vm.Navigate.Execute("flight");
                flightBrowser = await WaitForFlight();
                Check(await flightBrowser.CoreWebView2.ExecuteScriptAsync("App.state.mode==='engine'") == "true", "Sidebar flight navigation retains actual engine results");
                vm.Navigate.Execute("timeline");
                for (var i = 0; i < 160 && ((ContentControl)dashboard.FindName("PageHost")).Content is not RecordsView; i++) await Task.Delay(150);
                var timeline = (RecordsView)((ContentControl)dashboard.FindName("PageHost")).Content;
                var choices = ((ComboBox)timeline.FindName("Scope")).Items.OfType<ComboBoxItem>().Select(i => i.Tag).OfType<SessionChoice>().ToArray();
                Check(choices.SequenceEqual(vm.Presentation!.TimelineSessions) && choices.All(s => s.Start.HasValue && s.End.HasValue), "Every UTC analysis result remains selectable in the timeline");
                var empty = choices.First(s => TimelineNarrative.Stories(vm.Presentation, s.Id, s.Start, s.End, null).Length == 0);
                timeline.SelectSession(empty.Id);
                Check(((TextBlock)timeline.FindName("Empty")).Visibility == Visibility.Visible, "UTC result without case events displays an empty state");
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); Environment.ExitCode = 1; }
            finally { shell.Close(); app.Shutdown(); }
        };
        shell.Show(); app.Run();
    }
}
