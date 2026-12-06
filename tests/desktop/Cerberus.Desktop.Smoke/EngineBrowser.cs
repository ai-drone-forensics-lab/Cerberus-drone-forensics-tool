using System.IO;
using System.Text.Json;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;
using Cerberus.EngineClient;

internal static partial class Program
{
    private static void VerifyEngineBrowser(string manifest)
    {
        var result=JsonSerializer.Deserialize<DesktopRunResult>(File.ReadAllText(manifest),DesktopEngineClient.Json)!;
        var browser=EvidenceBrowserIndex.Load(result)??throw new Exception("Engine browser index missing");
        var request=JsonSerializer.Deserialize<DesktopRunRequest>(File.ReadAllText(Path.Combine(Path.GetDirectoryName(result.CaseDirectory)!,"_desktop/request.json")),DesktopEngineClient.Json)!;
        var selection=new EvidenceIntakeSelection(request.Manufacturer,request.Model,request.SourceFolders,[],"",AtomSdPath:request.AdditionalInputs?.FirstOrDefault()?.Path);
        var workspace=new EvidenceWorkspace();workspace.Configure(false,selection,browser);
        Check(workspace.Roots.Select(n=>n.Path).ToHashSet().SetEquals(selection.SourcePaths.Keys),"Every input keeps its own explorer root after engine exit");
        var data=new CasePresentation(result){Browser=browser};data.ConfigureOrigins(selection.SourcePaths,[]);
        using(var common=AnalysisResultReader.Open(result.CommonDatabase))
        using(var query=common.CreateCommand())
        {
            query.CommandText="SELECT source_record_id FROM source_record";using var rows=query.ExecuteReader();var count=0;
            while(rows.Read()) { var origin=data.Origin(rows.GetString(0));Check(origin.Available&&workspace.Find(origin.Path) is {IsDirectory:false},"Common file/input UUID resolves to its own retained member");count++; }
            Check(count>0,"Actual engine Common records were checked");
        }
        var countFiles=EvidenceFileInventory.Count(selection,browser:browser).Sum(c=>c.Count);
        Check(countFiles>2,"Evidence card counts registered internal files, not only containers");
        var hashes=new[]{result.CommonDatabase,result.AnalysisDatabase}.Concat(result.Sources.Select(s=>s.Database)).Distinct().ToDictionary(p=>p,p=>SHA256.HashData(File.ReadAllBytes(p)));
        var app=new Cerberus.Desktop.App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var view=new FilesView(workspace);view.Reset();var host=new Window{Content=view,Width=1280,Height=800,Title="CERBERUS · 내부 증거 파일 검증",Background=new SolidColorBrush(Color.FromRgb(235,240,245))};
        host.Loaded+=async(_,_)=>
        {
            try
            {
                var db=browser.Nodes.Values.Single(n=>n.Name=="preview.sqlite3");
                await view.OpenPath(db.Path);
                Check(((DataGrid)view.FindName("Rows")).Items.Count==1,"Double-click path opens the internal SQLite table");
                var srt=browser.Nodes.Values.Single(n=>n.Name.EndsWith(".SRT"));
                await view.OpenPath(srt.Path,"line 3");
                Check(((TextBox)view.FindName("Raw")).Text.Contains("GPS:"),"Internal original text opens from engine-prepared bytes");
                Check(((TextBox)view.FindName("Raw")).SelectedText.Contains("GPS:"),"Original-record navigation selects the requested internal line");
                var media=browser.Nodes.Values.First(n=>n.Path.StartsWith("aircraft-sd/")&&n.Name.EndsWith(".MP4"));
                Check(EvidenceReader.Read(workspace,media,"HEX",0).Text.Contains("66 74 79 70"),"Image filesystem member bytes remain readable after cleanup");
                foreach(var key in new[]{"android","ios","aircraft-sd"}.Where(selection.SourcePaths.ContainsKey))
                {
                    var member=browser.Nodes.Values.First(n=>!n.IsDirectory&&n.Path.StartsWith(key+"/")&&(key=="aircraft-sd"?n.Type=="MP4":n.Type=="BIN"));
                    await view.OpenPath(member.Path,"byte 0");
                    Check(((TextBox)view.FindName("Raw")).Text.Contains("Offset (h)"),"Native internal member HEX opens independently: "+key);
                }
                workspace.Roots.First(n=>n.Path=="aircraft").Children.Add(new EvidenceNode{Name="missing.txt",Path="aircraft/missing.txt",Bytes=12,UnavailableReason="Synthetic missing working copy"});
                await view.OpenPath("aircraft/missing.txt");
                Check(((TextBlock)view.FindName("Info")).Text.Contains("missing.txt")&&((TextBlock)view.FindName("Notice")).Text.Contains("Synthetic missing working copy"),"Unavailable members show their own metadata and failure reason rather than a blank or stale viewer");
                await view.OpenPath(db.Path);host.UpdateLayout();
                var visual=new DrawingVisual();using(var drawing=visual.RenderOpen()){drawing.DrawRectangle(host.Background,null,new Rect(0,0,view.ActualWidth,view.ActualHeight));drawing.DrawRectangle(new VisualBrush(view),null,new Rect(0,0,view.ActualWidth,view.ActualHeight));}
                var bitmap=new RenderTargetBitmap((int)view.ActualWidth,(int)view.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(visual);
                var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));Directory.CreateDirectory(".local/browser-verification");using(var file=File.Create(".local/browser-verification/internal-db.png"))encoder.Save(file);
                Check(hashes.All(p=>p.Value.SequenceEqual(SHA256.HashData(File.ReadAllBytes(p.Key)))),"Browsing does not mutate Evidence, Common or Analysis");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{host.Close();app.Shutdown();}
        };
        host.Show();app.Run();
    }
}
