using System.IO;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;

internal static partial class Program
{
    private static void VerifyAtom164(string manifest)
    {
        var opened=ExternalAnalysisReader.Open(manifest); var data=new CasePresentation(opened.Result);
        data.ConfigureOrigins(opened.Manifest.SourceFolders ?? new Dictionary<string,string>(), opened.Manifest.EvidenceLinks ?? []);
        data.LoadFlights();
        Check(data.Result.RecordCount==60570&&data.Result.EventCount==644&&data.Result.ActionCount==47,"Actual Atom2 report counts match issue 164");
        var references=data.TimelineFacts.SelectMany(f=>f.Evidence).Where(e=>!e.Position).Select(e=>e.Id).Distinct().ToArray();
        Check(references.Length==621,"All 621 UTC event IDs survive narrative projection and deduplication");
        Check(data.Flights.Count==23&&data.Flights.SelectMany(f=>f.Samples).SelectMany(s=>s).Count(p=>p.BreakBefore=="missing")==5,"Actual Atom2 tracks retain 23 flights and five missing boundaries");
        Check(data.TimelineFacts.Count(f=>f.Domain=="gap-end")==5,"All five missing boundaries appear as timeline observations");
        var sample=data.Event(references.First())!;
        Check(sample.Path.Length>0&&!sample.Locator.Contains("handoff")&&!sample.CanOpenOriginal,"Inventory resolves real path/locator without claiming absent original bytes");
        var app=new Cerberus.Desktop.App();app.InitializeComponent();app.ShutdownMode=System.Windows.ShutdownMode.OnExplicitShutdown;
        var workspace=new EvidenceWorkspace();workspace.Configure(false);workspace.Presentation=data;
        var view=new Cerberus.Desktop.Views.RecordsView(workspace,false);
        var host=new System.Windows.Window {Content=view,Width=1280,Height=900,Background=new System.Windows.Media.SolidColorBrush(System.Windows.Media.Color.FromRgb(233,234,237)),Title="CERBERUS · Atom2 #164 검증"};
        host.Loaded+=async (_,_)=>
        {
            try
            {
                ((System.Windows.Controls.ComboBox)view.FindName("Scope")).SelectedIndex=0;host.UpdateLayout();
                var visual=new System.Windows.Media.DrawingVisual(); var size=new System.Windows.Size(view.ActualWidth,view.ActualHeight);
                using(var drawing=visual.RenderOpen()) {drawing.DrawRectangle(host.Background,null,new System.Windows.Rect(size));drawing.DrawRectangle(new System.Windows.Media.VisualBrush(view),null,new System.Windows.Rect(size));}
                var bitmap=new System.Windows.Media.Imaging.RenderTargetBitmap((int)size.Width,(int)size.Height,96,96,System.Windows.Media.PixelFormats.Pbgra32);bitmap.Render(visual);
                var encoder=new System.Windows.Media.Imaging.PngBitmapEncoder();encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
                using (var stream=File.Create(Path.Combine(Path.GetDirectoryName(manifest)!,"atom2-timeline.png"))) encoder.Save(stream);
                Check(((System.Windows.Controls.Canvas)view.FindName("Canvas")).Children.OfType<System.Windows.Controls.TextBlock>().Any(t=>t.Text.Contains("2026-")),"Native timeline axis includes UTC calendar dates");
                var flight=new Cerberus.Desktop.Views.FlightView();host.Content=flight;
                try
                {
                    var chosen=data.Flights.First(f=>f.Samples.SelectMany(s=>s).Any(p=>p.BreakBefore=="missing"));
                    await flight.Open(chosen.Id,false,data);
                    var browser=(Microsoft.Web.WebView2.Wpf.WebView2)typeof(Cerberus.Desktop.Views.FlightView).GetField("browser",System.Reflection.BindingFlags.NonPublic|System.Reflection.BindingFlags.Instance)!.GetValue(flight)!;
                    var expected=chosen.Samples.SelectMany(s=>s).Count(p=>p.BreakBefore is "gap" or "missing" or "reset" or "time_reverse");
                    var count="null";
                    for(var attempt=0;attempt<30;attempt++) { count=await browser.CoreWebView2.ExecuteScriptAsync("Number(document.querySelector('[data-gap-count]')?.dataset.gapCount ?? -1)");if(count==expected.ToString())break;await System.Threading.Tasks.Task.Delay(100); }
                    Check(count==expected.ToString(),"Native Atom2 map counts missing boundaries as discontinuities");
                }
                finally{flight.Dispose();}
                Console.WriteLine($"PASS: Actual Atom2 UI rendered; {data.TimelineFacts.Length} narrative observations, no UTC event loss.");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{host.Close();app.Shutdown();}
        };
        host.Show();app.Run();
    }
    private static void VerifyCrossModel()
    {
        foreach(var sample in new[] {
            ("request","飞行控制","",""), ("response","录像","","{\"result\":1}"),
            ("state_change","","flight_state","0"), ("state_change","","flight_state","飞行中"),
            ("warning","","","ERROR_IMU_PREPARE"), ("start","","","TAKEOFF"),
            ("approve","","","1"), ("control_input","","","{\"x\":1}") })
        {
            var label = TimelineNarrative.Describe(sample.Item1,sample.Item2,sample.Item3,sample.Item4) ?? TimelineNarrative.Fallback(sample.Item1,sample.Item3,sample.Item4);
            Check(label.Title.Length > 0 && !label.Title.Contains('{'), "Non-HOVER event is represented without JSON protocol noise: "+sample.Item1);
        }
        Check(TimelineNarrative.Fallback("state_change","flight_state","0").Title.EndsWith("0"), "Unknown numeric state is preserved rather than decoded");
        var locator = SourceLocator.Display("""{"handoff":{"record_seq":49695},"locator":{"file_byte_start":1546523,"file_byte_end":1546579,"line_start":14271,"line_end":14271},"locator_space":"source"}""");
        Check(locator == "line 14271 · byte 1546523–1546579", "Nested Atom2 locator produces a readable line/byte location");
        Check(SourceLocator.RelativePath("./Documents/AppLogs/a.log","") == "Documents/AppLogs/a.log", "iOS dot-prefix is normalized");
        Check(SourceLocator.RelativePath("volume-0001/ATOM_001/DCIM/a.jpg","volume-0001/ATOM_001") == "DCIM/a.jpg", "Explicit image path prefix is mapped");
        Check(SourceLocator.RelativePath("../a","") is null && SourceLocator.RelativePath("wrong/a","right") is null, "Traversal and guessed prefixes are rejected");
        Check(new[] {"gap","missing","reset","time_reverse"}.Select(TimelineNarrative.BoundaryLabel).Distinct().Count()==4,"Four engine boundary reasons stay distinct");
        var vm = new EvidenceIntakeViewModel(new FakeDialogs()); vm.SelectManufacturer.Execute(vm.Manufacturers[2]); vm.SelectedModel="ATOM 2";
        Check(vm.SupportsNewAnalysis && vm.Notice.Length==0, "Atom2 intake enables its public workflow at selection");
        vm.SelectManufacturer.Execute(vm.Manufacturers[3]);vm.SelectedModel="FIMI X8 SE V2";
        Check(vm.SupportsNewAnalysis&&vm.Notice.Length==0,"FIMI intake enables its public workflow at selection");
        var temp=Path.Combine(Path.GetTempPath(),"cerberus-locator-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(temp);
        try
        {
            var path=Path.Combine(temp,"long.log");File.WriteAllLines(path,Enumerable.Range(1,15000).Select(n=>"row"+n));
            var workspace=new EvidenceWorkspace();workspace.Configure(false,new("HOVERAir","X1 Pro",new Dictionary<string,string>{{"aircraft",temp}},[],temp+"-out"));
            var preview=EvidenceReader.Read(workspace,EvidenceWorkspace.LocalNode(path,"aircraft/long.log"),"원문 보기",0,lineNumber:14271);
            Check(preview.SelectionStart>=0 && preview.Text.Substring(preview.SelectionStart,preview.SelectionLength).TrimEnd()=="row14271" && preview.PageIndex>0,"Long-log origin opens the requested line rather than highlighting the first page");
        }
        finally{Directory.Delete(temp,true);}
        Console.WriteLine("PASS: Cross-model display regressions verified.");
    }
}
