using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;
using Microsoft.Web.WebView2.Wpf;

internal static partial class Program
{
    private static void VerifySecondFeedback(string manifest)
    {
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var shell=new MainWindow(new WaitingEngine());
        var output=Path.GetFullPath(".local/feedback-second-20261202/screenshots");Directory.CreateDirectory(output);
        void Capture(FrameworkElement element,string name)
        {
            element.UpdateLayout();var bitmap=new RenderTargetBitmap((int)element.ActualWidth,(int)element.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(element);
            var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var file=File.Create(Path.Combine(output,name+".png"));encoder.Save(file);
        }
        shell.Loaded+=async (_,_)=>
        {
            try
            {
                var bad=Path.Combine(output,"invalid-result.txt");File.WriteAllText(bad,"not a database");
                var bounds=shell.RestoreBounds;var state=shell.WindowState;
                await shell.OpenResultAsync(bad);
                Check(((Border)shell.FindName("ResultError")).Visibility==Visibility.Visible&&((Grid)shell.FindName("ProgressHost")).Visibility==Visibility.Collapsed,"Invalid results show a compact error instead of the analysis workflow");
                Check(shell.WindowState==state&&shell.RestoreBounds==bounds,"Invalid results preserve window size and state");Capture(shell,"01-invalid-result");
                await shell.OpenResultAsync(manifest);
                Check(((Border)shell.FindName("ResultError")).Visibility==Visibility.Collapsed,"Successful result opening clears the stale error");
                var dashboard=(DashboardView)shell.FindName("Dashboard");var vm=(DashboardViewModel)dashboard.DataContext;var data=vm.Presentation!;
                vm.Navigate.Execute("timeline");
                var timeline=(RecordsView)((ContentControl)dashboard.FindName("PageHost")).Content;
                Check(!Descendants<Button>(timeline).Any(b=>Convert.ToString(b.Content)=="전체 기록"),"Redundant all-records filter is removed");
                var apply=(Button)timeline.FindName("ApplyRange");apply.ApplyTemplate();
                Check(((Border)apply.Template.FindName("Surface",apply)).Background==apply.Background,"Range apply control renders its filled button surface");
                var cards=((Canvas)timeline.FindName("Canvas")).Children.OfType<Border>().Where(b=>b.Child is StackPanel).ToArray();
                Check(cards.Length>0&&cards.All(b=>((SolidColorBrush)b.Background).Color==Color.FromArgb(230,221,231,238)),"Actual result cards use the stronger timeline surface");
                Check(cards.All(b=>((StackPanel)b.Child).Children[0] is TextBlock),"Timeline headings are labels; only evidence rows are buttons");
                Check(!((TextBlock)timeline.FindName("Count")).Text.Contains("페이지"),"Unexplained single-page label is absent");Capture(shell,"02-timeline");
                var record=data.TimelineFacts.SelectMany(f=>f.Evidence.Where(e=>!e.Position)).Select(e=>data.Event(e.Id)).OfType<Cerberus.Desktop.Models.CaseRecord>().First(r=>r.UtcSeconds.HasValue);
                var timer=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(150)};
                timer.Tick+=(_,_)=>
                {
                    var popup=app.Windows.OfType<Window>().FirstOrDefault(w=>w.Owner==shell&&w.WindowStyle==WindowStyle.None);if(popup is null)return;timer.Stop();
                    try
                    {
                        var excerpt=Descendants<RichTextBox>(popup).First();
                        var runs=excerpt.Document.Blocks.OfType<Paragraph>().SelectMany(p=>p.Inlines.OfType<Run>()).ToArray();
                        Check(runs.Any(r=>r.Background is SolidColorBrush brush&&brush.Color==Color.FromRgb(255,235,164)),"Actual DB observation fields are highlighted in yellow");Capture(popup,"03-highlighted-evidence");
                    }
                    catch(Exception ex){Console.Error.WriteLine(ex);Environment.ExitCode=1;}
                    finally{popup.Close();}
                };
                timer.Start();timeline.ShowRecord(record);timer.Stop();
                var flight=data.Flights.First(f=>data.TimelineFacts.Any(t=>t.Session==f.SessionId&&t.Evidence.Any(e=>!e.Position)));vm.SelectFlight(flight.Id);vm.Navigate.Execute("flight");
                WebView2? browser=null;
                for(var i=0;i<180;i++)
                {
                    if(((ContentControl)dashboard.FindName("PageHost")).Content is FlightView view)
                    {
                        browser=view.Children.OfType<WebView2>().Single();
                        if(browser.CoreWebView2 is not null&&browser.Visibility==Visibility.Visible&&await browser.CoreWebView2.ExecuteScriptAsync("!!document.querySelector('.fm-nav-overlay[data-point-count]')")=="true")break;
                    }
                    await Task.Delay(150);
                }
                if(browser?.CoreWebView2 is null)throw new InvalidDataException("Actual flight view did not initialize.");
                Check(await browser.CoreWebView2.ExecuteScriptAsync("getComputedStyle(document.querySelector('.flight-inspector')).maxHeight==='none'&&document.querySelector('.fm-nav-overlay').dataset.cursorIcon==='drone'")=="true","Actual flight view uses the full-height inspector and drone marker");
                await Task.Delay(750);using(var file=File.Create(Path.Combine(output,"04-flight.png")))await browser.CoreWebView2.CapturePreviewAsync(Microsoft.Web.WebView2.Core.CoreWebView2CapturePreviewImageFormat.Png,file);
                await browser.CoreWebView2.ExecuteScriptAsync("document.querySelector('[data-record-view=events]').click();document.querySelector('[data-event]')?.click()");
                Check(await browser.CoreWebView2.ExecuteScriptAsync("!!document.querySelector('[data-timeline]')")=="true","Selected real flight event offers timeline navigation");
                Check(await browser.CoreWebView2.ExecuteScriptAsync("(()=>{const b=document.querySelector('[data-original]');return !b||!b.disabled||b.title.includes('연결되지')})()") == "true","Unavailable originals explain their disabled state instead of pretending to open a source");
                var before=app.Windows.Count;
                await browser.CoreWebView2.ExecuteScriptAsync("document.querySelector('[data-timeline]').click()");
                for(var i=0;i<100&&((ContentControl)dashboard.FindName("PageHost")).Content is not RecordsView;i++)await Task.Delay(100);
                Check(((ContentControl)dashboard.FindName("PageHost")).Content is RecordsView&&!app.Windows.OfType<Window>().Any(w=>w.Owner==shell&&w.WindowStyle==WindowStyle.None),"Flight timeline action navigates without opening an evidence popup");
                Capture(shell,"05-flight-to-timeline");
            }
            catch(Exception ex){Console.Error.WriteLine(ex);Environment.ExitCode=1;}
            finally{shell.Close();app.Shutdown();}
        };
        shell.Show();app.Run();
    }
}
