using System.IO;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;
using Microsoft.Data.Sqlite;

internal static partial class Program
{
    private static void VerifyEvidenceModes(string? manifest)
    {
        var temp = Path.Combine(Path.GetTempPath(),"cerberus-modes-"+Guid.NewGuid().ToString("N"));
        var aircraft=Path.Combine(temp,"aircraft"); var android=Path.Combine(temp,"android"); var ios=Path.Combine(temp,"ios");
        Directory.CreateDirectory(Path.Combine(aircraft,"logs"));Directory.CreateDirectory(android);Directory.CreateDirectory(ios);
        static void Database(string path)
        {
            using var db = new SqliteConnection(new SqliteConnectionStringBuilder {DataSource=path,Pooling=false}.ToString()); db.Open();
            using var sql=db.CreateCommand();sql.CommandText="CREATE TABLE media_info(id INTEGER,name TEXT); INSERT INTO media_info VALUES(1,'synthetic fixture');";sql.ExecuteNonQuery();
        }
        Database(Path.Combine(aircraft,"atom_media.db"));Database(Path.Combine(android,"account.db"));
        File.WriteAllText(Path.Combine(aircraft,"logs/controller.log"),"controller record\nsecond line\n");
        File.WriteAllText(Path.Combine(aircraft,"settings.xml"),"<settings />");
        File.WriteAllText(Path.Combine(aircraft,"flight.csv"),"time,altitude\n1,4.2\n");
        File.WriteAllBytes(Path.Combine(aircraft,"firmware.bin"),[0,255,0,1,2]);
        File.WriteAllText(Path.Combine(aircraft,"empty.csv"),"");
        File.WriteAllBytes(Path.Combine(aircraft,"corrupt.db"),System.Text.Encoding.ASCII.GetBytes("SQLite format 3\0invalid database"));
        File.WriteAllText(Path.Combine(aircraft,"text.db"),"plain text despite the extension");
        File.WriteAllText(Path.Combine(android,"account.json"),"{\"name\":\"synthetic\"}");
        var pixel=BitmapSource.Create(1,1,96,96,PixelFormats.Bgra32,null,new byte[] {0,0,0,255},4);
        var png=new PngBitmapEncoder();png.Frames.Add(BitmapFrame.Create(pixel));using(var file=File.Create(Path.Combine(aircraft,"photo.png")))png.Save(file);
        var selection=new EvidenceIntakeSelection("Potensic","ATOM 2",new Dictionary<string,string>{{"aircraft",aircraft},{"android",android},{"ios",ios}},[],temp);
        var counts=EvidenceFileInventory.Count(selection);
        Check(counts.Single(c=>c.Key=="aircraft").Count==9&&counts.Single(c=>c.Key=="android").Count==2&&counts.Single(c=>c.Key=="ios").Count==0&&counts.All(c=>c.Complete),"Connected-folder counts include nested files and exclude folders");
        var missing=EvidenceFileInventory.Count(selection with {SourceFolders=new Dictionary<string,string>{{"aircraft",Path.Combine(temp,"missing")}}});
        Check(!missing[0].Complete,"Missing roots are marked incomplete rather than reported as an exact empty inventory");
        using(var cancellation=new CancellationTokenSource())
        {
            cancellation.Cancel();var cancelled=false;try{EvidenceFileInventory.Count(selection,cancellation.Token);}catch(OperationCanceledException){cancelled=true;}
            Check(cancelled,"Cancelled counting does not publish an empty total");
        }
        var hashes=Directory.GetFiles(temp,"*",SearchOption.AllDirectories).ToDictionary(p=>p,p=>SHA256.HashData(File.ReadAllBytes(p)));
        var app=new Cerberus.Desktop.App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var workspace=new EvidenceWorkspace();workspace.Configure(false,selection);
        var view=new FilesView(workspace);view.Reset();
        var host=new Window {Content=view,Width=1280,Height=900,Title="CERBERUS · 파일 집계 및 보기 검증",Background=new SolidColorBrush(Color.FromRgb(233,234,237))};
        host.Loaded+=async (_,_)=>
        {
            try
            {
                RadioButton Mode(string tag)=>((Panel)view.FindName("ViewModes")).Children.OfType<RadioButton>().Single(b=>(string)b.Tag==tag);
                async Task Expect(string path,bool table,bool raw,string selected)
                {
                    await view.OpenPath(path);host.UpdateLayout();
                    Check(Mode("표 보기").IsEnabled==table&&Mode("원문 보기").IsEnabled==raw&&Mode("HEX").IsEnabled,"Native mode availability: "+path);
                    if(selected!="미리보기")Check(Mode(selected).IsChecked==true,"Unsupported modes cannot remain selected: "+path);
                }
                Check(!Mode("표 보기").IsEnabled&&!Mode("원문 보기").IsEnabled,"No-file viewer starts with disabled modes");
                await Expect("aircraft/atom_media.db",true,false,"표 보기");
                await Expect("aircraft/logs/controller.log",false,true,"원문 보기");
                await Expect("aircraft/firmware.bin",false,false,"HEX");
                await Expect("aircraft/flight.csv",true,true,"표 보기");
                await Expect("aircraft/photo.png",false,false,"미리보기");
                Check(((Image)view.FindName("Picture")).Visibility==Visibility.Visible,"Image preview remains available when raw text is disabled");
                await Expect("aircraft/empty.csv",false,false,"HEX");
                await Expect("aircraft/corrupt.db",false,false,"HEX");
                await Expect("aircraft/text.db",false,true,"원문 보기");
                await Expect("aircraft/atom_media.db",true,false,"표 보기");
                var directory=manifest is null ? Path.Combine(AppContext.BaseDirectory,"../../../../../../.local/preview-modes-20261201") : Path.Combine(Path.GetDirectoryName(Path.GetFullPath(manifest))!,"preview-modes");
                Directory.CreateDirectory(directory);
                void Capture(FrameworkElement content,string name)
                {
                    host.Content=content;host.UpdateLayout();var size=new Size(content.ActualWidth,content.ActualHeight);var visual=new DrawingVisual();
                    using(var dc=visual.RenderOpen()){dc.DrawRectangle(host.Background,null,new Rect(size));dc.DrawRectangle(new VisualBrush(content),null,new Rect(size));}
                    var image=new RenderTargetBitmap((int)size.Width,(int)size.Height,96,96,PixelFormats.Pbgra32);image.Render(visual);
                    var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(image));using var stream=File.Create(Path.Combine(directory,name+".png"));encoder.Save(stream);
                }
                await Expect("aircraft/firmware.bin",false,false,"HEX");
                var hexFont = new Typeface(((TextBox)view.FindName("Raw")).FontFamily, FontStyles.Normal, FontWeights.Normal, FontStretches.Normal);
                Check(hexFont.TryGetGlyphTypeface(out var hexGlyph), "HEX font resolves");
                var widths = "0123456789ABCDEF .".Select(c => hexGlyph!.AdvanceWidths[hexGlyph.CharacterToGlyphMap[c]]).ToArray();
                Check(widths.Max() - widths.Min() < 0.0001, "HEX glyphs have equal widths for aligned byte columns");
                Capture(view,"hex-fixed-columns");
                await Expect("aircraft/atom_media.db",true,false,"표 보기");
                Capture(view,"sqlite-table-raw-disabled");
                await Expect("aircraft/logs/controller.log",false,true,"원문 보기");Capture(view,"log-table-disabled");
                if(manifest is not null)
                {
                    var opened=await Task.Run(()=>ExternalAnalysisReader.Open(manifest));var data=await Task.Run(()=>{var d=new CasePresentation(opened.Result);d.LoadFlights();return d;});
                    var dashboard=new DashboardViewModel();dashboard.ShowResult(selection,opened.Result,data,counts);
                    Check(dashboard.FileCount=="11"&&dashboard.FileUnit=="개 파일"&&dashboard.Sources.Count==3,"Actual Atom2 result with linked folders displays exact file totals instead of missing inventory");
                    var screen=new DashboardView {DataContext=dashboard};Capture(screen,"atom2-linked-folder-counts");screen.Dispose();
                    dashboard.ShowResult(selection with {SourceFolders=new Dictionary<string,string>()},opened.Result,data,[]);
                    Check(dashboard.FileCount=="—","DB-only reopening clears prior connected-folder counts");
                }
                Check(hashes.All(p=>SHA256.HashData(File.ReadAllBytes(p.Key)).SequenceEqual(p.Value)),"Preview probes and reads preserve all fixture bytes");
                view.Reset();Check(!Mode("표 보기").IsEnabled&&!Mode("원문 보기").IsEnabled,"Reset clears stale mode availability");
                Console.WriteLine("PASS: File counts and native preview modes verified.");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally
            {
                view.Deactivate();host.Close();app.Shutdown();
                if(!Path.GetFullPath(temp).StartsWith(Path.GetFullPath(Path.GetTempPath()),StringComparison.OrdinalIgnoreCase))throw new InvalidOperationException("Unsafe fixture cleanup path");
                Directory.Delete(temp,true);
            }
        };
        host.Show();app.Run();
    }
}
