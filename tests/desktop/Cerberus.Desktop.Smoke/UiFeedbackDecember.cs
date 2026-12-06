using System.IO;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;

internal static partial class Program
{
    private static void VerifyDemoUiReview(bool keepOpen=false)
    {
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var shell=new MainWindow(new WaitingEngine());
        if(keepOpen)shell.Closed+=(_,_)=>app.Shutdown();
        var output=Path.GetFullPath(".local/ui-review-20261203/screenshots");Directory.CreateDirectory(output);
        void Capture(string name)
        {
            shell.UpdateLayout();var bitmap=new RenderTargetBitmap((int)shell.ActualWidth,(int)shell.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(shell);
            var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var file=File.Create(Path.Combine(output,name+".png"));encoder.Save(file);
        }
        shell.Loaded+=async(_,_)=>
        {
            try
            {
                ((EvidenceIntakeViewModel)shell.DataContext).Demo.Execute(null);
                var dashboard=(DashboardView)shell.FindName("Dashboard");var vm=(DashboardViewModel)dashboard.DataContext;
                Check(vm.IsDemo&&vm.Sources.Sum(s=>s.Count)==8,"Demo dashboard exposes the eight sample evidence files");
                var workspace=(EvidenceWorkspace)typeof(MainWindow).GetField("workspace",System.Reflection.BindingFlags.NonPublic|System.Reflection.BindingFlags.Instance)!.GetValue(shell)!;
                workspace.Roots.Add(new EvidenceNode{Name="SD · 빈 예시",Path="aircraft-sd",IsDirectory=true,IsDemo=true,Loaded=true});
                vm.Sources.Add(new("aircraft-sd","기체 SD · 스크롤 예시",0,0));
                Check(!Descendants<TextBlock>(dashboard).Any(t=>t.Text.Contains("통계 기준")),"Redundant metric scope line is removed");Capture("01-demo-dashboard");
                var sourcesScroll=(ScrollViewer)dashboard.FindName("EvidenceSourcesScroll");
                Check(sourcesScroll.ScrollableHeight>0,"Four source rows scroll inside the fixed evidence card");
                sourcesScroll.ScrollToEnd();shell.UpdateLayout();
                Check(sourcesScroll.VerticalOffset>0,"Fourth SD example is reachable by scrolling");Capture("04-demo-evidence-scroll");
                vm.Navigate.Execute("files");var files=(FilesView)((ContentControl)dashboard.FindName("PageHost")).Content;
                await files.OpenPath("aircraft/logs/flight_001.csv");
                var rows=(DataGrid)files.FindName("Rows");
                var search=(TextBox)files.FindName("Search");search.Focus();shell.UpdateLayout();
                var caret=search.GetRectFromCharacterIndex(0);
                Check(!caret.IsEmpty&&Math.Abs(caret.Left-10)<=2,"Search caret starts at the same left inset as its hint");
                Check(rows.Items.Count>0&&rows.FontSize==10&&rows.RowHeight==22,"Demo CSV uses compact table rows and text");
                Check(Grid.GetRow((FrameworkElement)files.FindName("PreviewPaging"))==0&&((FrameworkElement)files.FindName("PreviewPaging")).Parent==files.FindName("ViewModes"),"Data navigation is compact in the view toolbar; no bottom page bar");Capture("02-demo-files");
                vm.Navigate.Execute("timeline");shell.UpdateLayout();var timeline=(RecordsView)((ContentControl)dashboard.FindName("PageHost")).Content;
                var cards=((Canvas)timeline.FindName("Canvas")).Children.OfType<Border>().Where(b=>b.Child is StackPanel).ToArray();
                Check(cards.Length>0&&cards.All(b=>((SolidColorBrush)b.Background).Color.A is >0 and <255),"Demo timeline uses translucent cards");
                Check(cards.All(b=>((StackPanel)b.Child).Children.OfType<Border>().Any()),"Timeline headings have subtle dividers");
                Check(cards.SelectMany(b=>((StackPanel)b.Child).Children.OfType<Button>()).All(b=>{b.ApplyTemplate();return ((Border)b.Template.FindName("Surface",b)).Background is SolidColorBrush brush&&brush.Color.A==69;}),"Every timeline evidence row has the same faint background");Capture("03-demo-timeline");
                if(keepOpen)
                {
                    vm.Navigate.Execute("dashboard");sourcesScroll.ScrollToEnd();
                    foreach(var extra in app.Windows.OfType<MainWindow>().Where(w=>w!=shell).ToArray())extra.Close();
                    shell.Title="CERBERUS · 예시 UI · 증거 4개 스크롤";shell.Activate();Console.WriteLine("Demo preview ready");
                }
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{if(!keepOpen||Environment.ExitCode!=0){shell.Close();app.Shutdown();}}
        };
        shell.Show();app.Run();
    }
    private static void VerifyUiFeedbackDecember(string manifest)
    {
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var shell=new MainWindow(new WaitingEngine());
        var output=Path.GetFullPath(".local/ui-feedback-20261203/screenshots");Directory.CreateDirectory(output);
        string Hash(string path){using var stream=File.OpenRead(path);return Convert.ToHexString(SHA256.HashData(stream));}
        void Capture(Window window,string name)
        {
            window.UpdateLayout();var bitmap=new RenderTargetBitmap((int)window.ActualWidth,(int)window.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(window);
            var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var file=File.Create(Path.Combine(output,name+".png"));encoder.Save(file);
        }
        shell.Loaded+=async(_,_)=>
        {
            Window? preview=null;
            try
            {
                await shell.OpenResultAsync(manifest);
                var dashboard=(DashboardView)shell.FindName("Dashboard");var vm=(DashboardViewModel)dashboard.DataContext;
                Check(vm.Presentation is not null&&vm.SelectedFlight is not null,"HOVER Analysis result opens with its actual selected track");
                var hashes=new[]{vm.Result!.AnalysisDatabase,vm.Result.CommonDatabase}.Where(p=>!string.IsNullOrEmpty(p)).ToDictionary(p=>p,Hash);
                Check(!Descendants<TextBlock>(dashboard).Any(t=>t.Text.Contains("통계 기준")),"Dashboard omits the redundant metric scope line");
                var selected=vm.SelectedFlight??throw new InvalidOperationException("No selected trajectory");var other=vm.Presentation!.Flights.FirstOrDefault(f=>f.Id!=selected.Id);
                if(other is not null){vm.SelectFlight(other.Id);Check(vm.FlightRange.Contains(other.StartTime)&&vm.Duration==other.Duration,"Changing selected track updates the existing footer and values together");vm.SelectFlight(selected.Id);}
                var events=vm.Presentation.Flights.ToDictionary(f=>f.Id,f=>vm.Presentation.Events(f.SessionId,size:500).Records.Select(r=>new{r.Id,r.Title,r.Source,r.Time,r.Path,r.Locator,r.RecordId,Sec=r.UtcSeconds-f.BaseTime}));
                File.WriteAllText(Path.Combine(output,"map-payload.json"),System.Text.Json.JsonSerializer.Serialize(new{cards=vm.Presentation.Flights,selected=selected.Id,events},CasePresentation.WebJson));
                var saved=vm.Sources.ToArray();vm.Sources.Clear();
                foreach(var key in new[]{"aircraft","android","ios","aircraft-sd"})vm.Sources.Add(new(key,key,1,.25));
                shell.UpdateLayout();var scroll=(ScrollViewer)dashboard.FindName("EvidenceSourcesScroll");
                Check(scroll.ScrollableHeight>0,"Four evidence inputs have a scrollable list inside the fixed card");scroll.ScrollToEnd();shell.UpdateLayout();
                Check(scroll.VerticalOffset>0,"The fourth evidence input can be reached without clipping");Capture(shell,"01-hover-dashboard-four-inputs");
                vm.Sources.Clear();foreach(var source in saved)vm.Sources.Add(source);
                ((TextBox)dashboard.FindName("EvidenceSearch")).Text="no-such-evidence-20261203";await Task.Delay(400);
                var files=(FilesView)((ContentControl)dashboard.FindName("PageHost")).Content;
                Check(((TextBox)files.FindName("Search")).Text=="no-such-evidence-20261203","Sidebar text search navigates and forwards the typed query");Capture(shell,"02-sidebar-search");
                vm.Navigate.Execute("timeline");shell.UpdateLayout();var timeline=(RecordsView)((ContentControl)dashboard.FindName("PageHost")).Content;
                var canvas=(Canvas)timeline.FindName("Canvas");
                Check(!canvas.Children.OfType<Border>().Any(b=>Convert.ToString(b.ToolTip)=="표시 기록 경계 · UTC"),"Timeline omits detached boundary badges");
                var cards=canvas.Children.OfType<Border>().Where(b=>b.Child is StackPanel).ToArray();
                Check(cards.Length>0&&cards.All(b=>((SolidColorBrush)b.Background).Color.A is >0 and <255),"Timeline cards use soft translucent surfaces");
                Check(cards.SelectMany(b=>((StackPanel)b.Child).Children.OfType<Button>()).All(b=>{b.ApplyTemplate();return ((Border)b.Template.FindName("Surface",b)).Background is SolidColorBrush brush&&brush.Color.A<128;}),"Evidence rows avoid opaque white rectangles");Capture(shell,"03-hover-timeline");
                vm.Navigate.Execute("analysis");shell.UpdateLayout();var graph=(RecordsView)((ContentControl)dashboard.FindName("PageHost")).Content;
                var caption=((TextBlock)graph.FindName("Caption")).Text;
                Check(caption.Split('\n').Length==3&&caption.Contains("표시 범위")&&caption.Contains("연결선")&&caption.Contains("요청·제어"),"Graph explanation separates scope, links and execution attribution");Capture(shell,"04-hover-graph");
                var folder=Path.Combine(output,"preview-fixture");Directory.CreateDirectory(folder);File.WriteAllText(Path.Combine(folder,"small.txt"),"short evidence text");File.WriteAllBytes(Path.Combine(folder,"large.bin"),Enumerable.Repeat((byte)0x41,2048).ToArray());
                var workspace=new EvidenceWorkspace();workspace.Configure(false,new EvidenceIntakeSelection("HOVERAir","X1 Pro",new Dictionary<string,string>{{"aircraft",folder}},[],""));
                var fixture=new FilesView(workspace);preview=new Window{Content=fixture,Width=1100,Height=740};preview.Show();fixture.Reset();
                await fixture.OpenPath("aircraft/small.txt");
                Check(((FrameworkElement)fixture.FindName("PreviewPaging")).Visibility==Visibility.Collapsed,"Single-page text hides redundant previous/next controls");
                Check(((TextBox)fixture.FindName("Raw")).Padding.Left>=10,"Evidence text has reading space inside its white surface");Capture(preview,"05-file-reading-surface");
                await fixture.OpenPath("aircraft/large.bin");
                Check(((FrameworkElement)fixture.FindName("PreviewPaging")).Visibility==Visibility.Visible&&((Button)fixture.FindName("PreviewNext")).IsEnabled,"Multi-page HEX retains its next-page control");
                ((Button)fixture.FindName("PreviewNext")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));await Task.Delay(150);
                Check(((TextBlock)fixture.FindName("PageLabel")).Text.StartsWith("2"),"HEX navigation still reaches subsequent bytes");
                Check(hashes.All(p=>Hash(p.Key)==p.Value),"UI feedback verification does not modify HOVER Analysis or Common databases");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{preview?.Close();shell.Close();app.Shutdown();}
        };
        shell.Show();app.Run();
    }
}
