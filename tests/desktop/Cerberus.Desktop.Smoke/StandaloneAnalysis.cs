using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;

internal static partial class Program
{
    private static void VerifyStandaloneAnalysis(string path)
    {
        path=Path.GetFullPath(path);
        string Hash(){using var file=File.OpenRead(path);return Convert.ToHexString(SHA256.HashData(file));}
        var before=Hash();var opened=ExternalAnalysisReader.Open(path);
        Check(opened.Result.CommonDatabase.Length==0,"A selected Analysis DB does not require or discover a Common DB");
        var data=new CasePresentation(opened.Result);data.ConfigureOrigins(new Dictionary<string,string>(),[]);data.LoadFlights();
        Check(data.Flights.Count>0&&data.TimelineFacts.Length>0,"Stored tracks and timeline facts are readable from Analysis alone");
        var sample=data.Flights.SelectMany(f=>f.Samples).SelectMany(s=>s).First(p=>p.Alt.HasValue);
        using(var db=AnalysisResultReader.Open(path))
        using(var query=db.CreateCommand())
        {
            query.CommandText="SELECT alt_m,source_record_id FROM norm_record WHERE analysis_run_id=$run AND record_id=$record";
            query.Parameters.AddWithValue("$run",opened.Result.AnalysisRunId);query.Parameters.AddWithValue("$record",sample.RecordId);using var row=query.ExecuteReader();row.Read();
            Check(sample.Alt==row.GetDouble(0),"Analysis-only track heights preserve the stored normalized values");
            var origin=data.Origin(row.GetString(1));Check(!origin.Available&&origin.Path.Length==0&&origin.Locator.Contains("Common"),"Missing Common disables original tracing without inventing file locations");
        }
        foreach(var category in new[]{"상태 구간","RC 관측","보고 측정값","관측 흐름","사건 평가"})
            Check(ObservationPresentation.Read(data,category).Total>=0,"Analysis-only observation category: "+category);
        var folder=Path.GetFullPath(".local/standalone-analysis-tests-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
        string Save(ExternalAnalysisManifest manifest,string name)
        {var file=Path.Combine(folder,name+".json");File.WriteAllText(file,JsonSerializer.Serialize(manifest,CasePresentation.WebJson));return file;}
        var missing=Save(opened.Manifest with{CommonDatabase=Path.Combine(folder,"absent.sqlite3")},"missing-common");
        Check(ExternalAnalysisReader.Open(missing).Result.CommonDatabase.Length==0,"A stale optional Common path does not block result opening");
        var invalidCommon=Path.Combine(folder,"wrong.sqlite3");File.WriteAllText(invalidCommon,"different database");
        var rejected=false;try{ExternalAnalysisReader.Open(Save(opened.Manifest with{CommonDatabase=invalidCommon},"wrong-common"));}catch(InvalidDataException){rejected=true;}
        Check(rejected,"An explicitly connected Common file still requires its matching hash");
        rejected=false;try{ExternalAnalysisReader.Open(Save(opened.Manifest with{AnalysisSha256=new string('0',64)},"wrong-analysis"));}catch(InvalidDataException){rejected=true;}
        Check(rejected,"Analysis hash verification is retained");
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var shell=new MainWindow(new WaitingEngine());
        shell.Loaded+=async(_,_)=>
        {
            try
            {
                await shell.OpenResultAsync(path);var dashboard=(DashboardView)shell.FindName("Dashboard");var vm=(DashboardViewModel)dashboard.DataContext;
                Check(((Border)shell.FindName("ResultError")).Visibility==Visibility.Collapsed&&vm.HasGallery,"Native WPF dashboard opens the single Analysis file");
                vm.Navigate.Execute("timeline");shell.UpdateLayout();Check(((ContentControl)dashboard.FindName("PageHost")).Content is RecordsView,"Native timeline opens without Common");
                vm.Navigate.Execute("analysis");shell.UpdateLayout();
                var graph=(RecordsView)((ContentControl)dashboard.FindName("PageHost")).Content;
                Check(((Canvas)graph.FindName("Canvas")).Children.Count>0,"Native behavior graph renders without Common");
                Check(before==Hash(),"Standalone browsing preserves the original Analysis bytes");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{shell.Close();app.Shutdown();}
        };
        shell.Show();app.Run();
    }
}
