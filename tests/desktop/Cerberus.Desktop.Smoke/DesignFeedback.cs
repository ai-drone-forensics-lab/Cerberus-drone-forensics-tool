using System.IO;
using System.Reflection;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;

internal static partial class Program
{
    private static IEnumerable<T> Descendants<T>(DependencyObject root) where T : DependencyObject
    {
        for (var i=0; i<VisualTreeHelper.GetChildrenCount(root); i++)
        {
            var child=VisualTreeHelper.GetChild(root,i);
            if(child is T item) yield return item;
            foreach(var nested in Descendants<T>(child)) yield return nested;
        }
    }
    private static void VerifyDesignFeedback(string manifest)
    {
        foreach(var name in new[]{"", "HOVER 검토", "case-20261202"}) Check(EvidenceIntakeViewModel.ValidWorkspaceName(name), "Valid workspace name: "+name);
        foreach(var name in new[]{"..", "../escape", "CON", "LPT1.txt", "trailing.", " whitespace", "bad%name"}) Check(!EvidenceIntakeViewModel.ValidWorkspaceName(name), "Invalid workspace name rejected: "+name);
        var opened=ExternalAnalysisReader.Open(manifest);
        Check(opened.Manifest.Manufacturer=="HOVERAir", "Review uses the actual HOVER analysis result");
        var data=new CasePresentation(opened.Result);
        var evidence=new EvidenceWorkspace(); evidence.Configure(false,new("HOVERAir","X1 Pro",new Dictionary<string,string>{{"aircraft",opened.Result.AnalysisDatabase}},[],Path.GetTempPath()));
        var bytes=evidence.Find("aircraft/"+Path.GetFileName(opened.Result.AnalysisDatabase)) ?? throw new InvalidDataException("HOVER DB preview was not registered.");
        var hex=EvidenceReader.Read(evidence,bytes,"HEX",0).Text.Split('\n');
        Check(hex[0].IndexOf("00 01",StringComparison.Ordinal)==hex[1].IndexOf("53 51",StringComparison.Ordinal), "HEX byte columns align with the header on actual SQLite bytes");
        Check(hex[0].IndexOf("Decoded text",StringComparison.Ordinal)==hex[1].IndexOf("SQLite format",StringComparison.Ordinal), "HEX decoded text aligns independently of offset width");
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var shell=new MainWindow();
        var output=Path.GetFullPath(".local/design-review-20261202/screenshots");Directory.CreateDirectory(output);
        void Capture(FrameworkElement element,string name)
        {
            element.UpdateLayout();var bitmap=new RenderTargetBitmap((int)element.ActualWidth,(int)element.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(element);
            var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var stream=File.Create(Path.Combine(output,name+".png"));encoder.Save(stream);
        }
        shell.Loaded+=async (_,_)=>
        {
            try
            {
                var intake=(EvidenceIntakeViewModel)shell.DataContext;
                Check(intake.Manufacturers.Last().Name=="Xiaomi"&&intake.Manufacturers.Last().Models.Single()=="FIMI X8 SE V2", "FIMI display uses the requested manufacturer and model");
                intake.SelectManufacturer.Execute(intake.Manufacturers.Single(m=>m.Name=="DJI"));
                await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);Capture(shell,"01-plugin");
                var caption=Descendants<TextBlock>(shell).Single(t=>t.Text==intake.Manufacturers.Single(m=>m.Name=="DJI").Caption);
                Check(caption.TextWrapping==TextWrapping.Wrap&&caption.ActualHeight>12, "DJI model caption wraps instead of clipping DJI Fly");
                intake.SelectedModel="Neo 2";intake.Step=1;await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);Capture(shell,"02-evidence");
                Check(Descendants<Button>(shell).Count(b=>ReferenceEquals(b.Command,intake.PickEvidence))==3, "Each source has one evidence selection control");
                intake.Step=2;intake.WorkspaceName="HOVER 검토";await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);Capture(shell,"03-workspace");
                await shell.OpenResultAsync(manifest);await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);Capture(shell,"04-hover-dashboard");
                var workspace=new EvidenceWorkspace();workspace.Configure(false);workspace.Presentation=data;
                var view=new RecordsView(workspace,true);var host=new Window{Content=view,Width=1280,Height=900,Owner=shell};host.Show();
                var action=data.Actions(null).OrderByDescending(a=>a.Facts.Length).First();view.SelectSession(action.SessionId);
                var picker=(ComboBox)view.FindName("ActionPicker");picker.SelectedItem=picker.Items.OfType<ActionChoice>().First(a=>a.Id==action.Id);
                host.UpdateLayout();Capture(host,"05-hover-relations");
                var rows=data.Events(null,size:80).Records;
                var timer=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(150)};
                timer.Tick+=(_,_)=>
                {
                    var dialog=app.Windows.OfType<Window>().FirstOrDefault(w=>w.Title=="상세 창 고정 검증");if(dialog is null)return;
                    timer.Stop();
                    try
                    {
                        dialog.UpdateLayout();var close=Descendants<Button>(dialog).Single(b=>Convert.ToString(b.Content)=="×");
                        var scroll=Descendants<ScrollViewer>(dialog).First();
                        Check(scroll.ScrollableHeight>0, "Actual HOVER detail contains scrollable evidence");
                        var before=close.TranslatePoint(new Point(),dialog);scroll.ScrollToEnd();dialog.UpdateLayout();var after=close.TranslatePoint(new Point(),dialog);
                        Check(before==after&&close.IsVisible&&after.Y<dialog.ActualHeight, "Detail close control stays fixed after scrolling actual HOVER evidence to the end");Capture(dialog,"06-hover-detail-scrolled");
                    }
                    catch(Exception ex){Console.Error.WriteLine(ex);Environment.ExitCode=1;}
                    finally{dialog.Close();}
                };
                timer.Start();typeof(RecordsView).GetMethod("ShowDetail",BindingFlags.Instance|BindingFlags.NonPublic)!.Invoke(view,["상세 창 고정 검증",action.Function,"실제 HOVER 분석 근거",rows,""]);timer.Stop();host.Close();
            }
            catch(Exception ex){Console.Error.WriteLine(ex);Environment.ExitCode=1;}
            finally{shell.Close();app.Shutdown();}
        };
        shell.Show();app.Run();
    }
}
