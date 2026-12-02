using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.Views;
using Microsoft.Data.Sqlite;

internal static partial class Program
{
    private static void VerifyAssessments201(string fixtureRoot)
    {
        fixtureRoot=Path.GetFullPath(fixtureRoot);
        string Hash(string path)=>Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path)));
        var baseline=Directory.GetFiles(fixtureRoot,"*.sqlite3",SearchOption.AllDirectories).ToDictionary(p=>p,Hash);
        CasePresentation Load(int version)
        {
            var opened=ExternalAnalysisReader.Open(Path.Combine(fixtureRoot,version.ToString(),"external-analysis.json"));
            var data=new CasePresentation(opened.Result);data.ConfigureOrigins(opened.Manifest.SourceFolders!,opened.Manifest.EvidenceLinks!);return data;
        }
        for(var version=5;version<=9;version++)
        {
            var data=Load(version);
            foreach(var category in new[]{"상태 구간","RC 관측","보고 측정값","관측 흐름","사건 평가"})Check(ObservationPresentation.Read(data,category).Total>=0,$"Schema {version}: {category} is readable");
            if(version==8)Check(AssessmentPresentation.Detail(data,1).Evidence.All(e=>e.Bearing is null&&e.Shift is null&&e.LinkId is null),"Schema 8 NULL evidence stays unclassified and unshifted");
        }
        var modern=Load(9);var listing=ObservationPresentation.Read(modern,"사건 평가");
        Check(new[]{"관측","후보","조건 불충족","근거 부족"}.All(label=>listing.Records.Any(r=>r.Title.EndsWith(" · "+label))),"All four stored states have distinct list labels");
        Check(AssessmentPresentation.StatusLabel("future_state").Contains("미지원")&&AssessmentPresentation.BearingLabel(null).Contains("NULL"),"Unknown states and legacy NULL are not silently mapped");
        Check(AssessmentPresentation.Summary(modern).Contains("후보 2개 평가")&&AssessmentPresentation.Summary(modern).Contains("물리 사건 수와 별개"),"Counterpart evaluation rows are counted as evaluations rather than two incidents");
        var detail=AssessmentPresentation.Detail(modern,4);
        Check(detail.Status=="not_met"&&detail.Evidence.Select(e=>AssessmentPresentation.BearingLabel(e.Bearing)).SequenceEqual(new[]{"지지","반대","참고"}),"Detail retains not_met and ordered evidence bearing");
        var first=detail.Evidence[0];
        Check(first.From==10&&first.Shift==2.5&&first.Error==.25&&first.TimeDescription.Contains("12.5 — 13.5")&&!first.TimeDescription.Contains("1011"),"Raw device times receive the stored shift once, not the timeline offset");
        var reverse=AssessmentPresentation.Detail(modern,5).Evidence[0];
        Check(reverse.Shift==-2.5&&reverse.TimeDescription.Contains("10 — 11"),"Device-side assessment preserves the opposite stored shift direction");
        Check(detail.Links.Any(l=>l.ClockRelation.Contains("measured"))&&detail.Links.Any(l=>l.ClockRelation.Contains("not_measured"))&&detail.Links.Any(l=>l.State=="pending"),"Measured, unmeasured and pending relations stay distinct");
        Check(AssessmentPresentation.LinkDescription(detail.Links[0]).Contains("기체 시각 = 단말 시각")&&AssessmentPresentation.LinkDescription(detail.Links[0]).Contains("999")&&AssessmentPresentation.LinkDescription(detail.Links[0]).Contains("time_relation"),"Clock direction, measured relation and legacy placement are independently inspectable");
        Check(AssessmentPresentation.Explain(detail.Detail).Contains("시간 오차로 결합 창 판정이 달라져 보류"),"Time-error combination deferral is explained without promoting evidence");
        Check(AssessmentPresentation.Detail(modern,6).Links.Length==0,"An assessment without a session link remains unlinked");
        Check(first.First.CanOpenOriginal&&File.Exists(Path.Combine(fixtureRoot,first.First.Path.Replace('/',Path.DirectorySeparatorChar))),"Evidence resolves its own linked original rather than borrowing the assessment anchor");
        var negatives=Path.Combine(fixtureRoot,"negative-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(negatives);
        foreach(var (table,column) in new[]{("session_link","clock_relation"),("assessment_evidence","bearing"),("assessment_evidence","link_id"),("assessment_evidence","shift_s"),("assessment_evidence","time_error_s")})
        {
            var file=Path.Combine(negatives,column+".sqlite3");File.Copy(modern.Result.AnalysisDatabase,file);
            using(var db=new SqliteConnection($"Data Source={file};Pooling=False")){db.Open();using var query=db.CreateCommand();query.CommandText=$"ALTER TABLE {table} RENAME COLUMN {column} TO missing_{column}";query.ExecuteNonQuery();}
            var rejected=false;try{AnalysisResultReader.ValidateSchema(file);}catch(InvalidDataException error){rejected=error.Message.Contains(column);}
            Check(rejected,"Schema 9 rejects missing required column: "+column);
        }
        var future=Path.Combine(negatives,"future.sqlite3");File.Copy(modern.Result.AnalysisDatabase,future);
        using(var db=new SqliteConnection($"Data Source={future};Pooling=False")){db.Open();using var query=db.CreateCommand();query.CommandText="PRAGMA user_version=10";query.ExecuteNonQuery();}
        var futureRejected=false;try{AnalysisResultReader.ValidateSchema(future);}catch(InvalidDataException){futureRejected=true;}Check(futureRejected,"Unsupported future versions are rejected");
        var app=new Cerberus.Desktop.App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var workspace=new EvidenceWorkspace();workspace.Configure(false);workspace.Presentation=modern;
        var view=new RecordsView(workspace,false);var host=new Window{Content=view,Width=1100,Height=780,Title="CERBERUS · 평가 호환 검증"};
        var screenshots=Path.Combine(fixtureRoot,"screenshots");Directory.CreateDirectory(screenshots);
        void Capture(Window window,string name)
        {
            window.UpdateLayout();var bitmap=new RenderTargetBitmap((int)window.ActualWidth,(int)window.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(window);
            var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var file=File.Create(Path.Combine(screenshots,name+".png"));encoder.Save(file);
        }
        host.Loaded+=(_,_)=>
        {
            try
            {
                var timer=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(100)};var attempts=0;
                timer.Tick+=(_,_)=>
                {
                    var popup=app.Windows.OfType<Window>().FirstOrDefault(w=>w.Title=="관측·사건 근거");if(popup is null)return;
                    var picker=Descendants<ComboBox>(popup).Single();
                    if(Convert.ToString(picker.SelectedItem)!="사건 평가"){picker.SelectedItem="사건 평가";return;}
                    if(Descendants<ListBox>(popup).Single().Items.Count==0&&attempts++<50)return;
                    timer.Stop();try{Check(Descendants<ListBox>(popup).Single().Items.Count==6,"Native list displays all six evaluations including all four states");Capture(popup,"assessment-states");}catch(Exception ex){Console.Error.WriteLine(ex);Environment.ExitCode=1;}finally{popup.Close();}
                };
                timer.Start();((Button)view.FindName("Observations")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));timer.Stop();
                var navigated=0L;timer=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(100)};
                timer.Tick+=(_,_)=>
                {
                    var popup=app.Windows.OfType<Window>().FirstOrDefault(w=>w.Title=="충격 관련 평가 · 조건 불충족");if(popup is null)return;timer.Stop();
                    try
                    {
                        var text=string.Join("\n",Descendants<TextBlock>(popup).Select(t=>t.Text));
                        Check(text.Contains("조건 불충족")&&text.Contains("지지")&&text.Contains("반대")&&text.Contains("참고")&&text.Contains("원시 시각")&&text.Contains("1회 보정"),"Native assessment detail separates verdict, bearing and clocks");
                        Check(Descendants<Button>(popup).Any(b=>Convert.ToString(b.Content)=="원본 위치 열기"&&b.IsEnabled),"Native detail enables verified original navigation");Capture(popup,"assessment-detail");
                        var related=Descendants<Button>(popup).First(b=>Convert.ToString(b.Content)=="출처 세션으로 이동");related.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                    }
                    catch(Exception ex){Console.Error.WriteLine(ex);Environment.ExitCode=1;popup.Close();}
                };
                timer.Start();typeof(RecordsView).GetMethod("ShowAssessment",BindingFlags.NonPublic|BindingFlags.Instance)!.Invoke(view,[modern,4L,(Action)(()=>{}),(Action<long>)(session=>navigated=session)]);timer.Stop();
                Check(navigated==2,"Relative-clock counterpart session navigation preserves the actual source session");
                Check(baseline.All(p=>Hash(p.Key)==p.Value),"Browsing schema 5–9 fixtures leaves every input DB unchanged");
            }
            catch(Exception ex){Console.Error.WriteLine(ex);Environment.ExitCode=1;}
            finally{host.Close();app.Shutdown();}
        };
        host.Show();app.Run();
    }
}
