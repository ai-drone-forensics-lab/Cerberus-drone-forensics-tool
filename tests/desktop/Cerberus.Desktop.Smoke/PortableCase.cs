using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.Views;
using Cerberus.EngineClient;

internal static partial class Program
{
    private static void VerifyPortableCase(string actualCase)
    {
        actualCase=Path.GetFullPath(actualCase);
        var template=ExternalAnalysisReader.Open(".local/issue201/fixtures-v2/9/external-analysis.json").Result;
        var root=Path.GetFullPath(".local/portable-case-tests-"+Guid.NewGuid().ToString("N"));
        var folder=Path.Combine(root,"case");Directory.CreateDirectory(Path.Combine(folder,"prepared"));Directory.CreateDirectory(Path.Combine(folder,"evidence"));Directory.CreateDirectory(Path.Combine(root,"_desktop"));
        File.Copy(template.AnalysisDatabase,Path.Combine(folder,"analysis.sqlite3"));File.Copy(template.CommonDatabase,Path.Combine(folder,"common.sqlite3"));
        var oldCase=@"C:\Users\PreviousPC\Desktop\CERBERUS\run\case";var external=@"C:\UnavailableOriginals\aircraft.zip";
        var saved=template with{CaseDirectory=oldCase,AnalysisDatabase=Path.Combine(oldCase,"analysis.sqlite3"),CommonDatabase=Path.Combine(oldCase,"common.sqlite3"),Sources=[new("aircraft",1,Path.Combine(oldCase,"evidence/inventory.sqlite3"),Guid.NewGuid().ToString(),"READY")]};
        var request=new DesktopRunRequest("Synthetic","Portable case",new Dictionary<string,string>{{"aircraft",Path.Combine(oldCase,"prepared")},{"android",external}},[Path.Combine(oldCase,"prepared/flight.bin")],oldCase,AdditionalInputs:[new("aircraft-sd","aircraft",Path.Combine(oldCase,"prepared/sd.dd"))]);
        var manifest=Path.Combine(folder,"desktop-result.json");var requestFile=Path.Combine(root,"_desktop/request.json");
        void Save(DesktopRunResult r,DesktopRunRequest q){File.WriteAllText(manifest,JsonSerializer.Serialize(r,DesktopEngineClient.Json));File.WriteAllText(requestFile,JsonSerializer.Serialize(q,DesktopEngineClient.Json));}
        Save(saved,request);var originalManifest=File.ReadAllBytes(manifest);var originalRequest=File.ReadAllBytes(requestFile);
        var opened=SavedCaseReader.Open(manifest);
        Check(opened.Result.CaseDirectory==folder&&opened.Request.CaseDirectory==folder,"Transferred case and request bind to the selected current directory");
        Check(opened.Result.AnalysisDatabase==Path.Combine(folder,"analysis.sqlite3")&&opened.Result.CommonDatabase==Path.Combine(folder,"common.sqlite3"),"Internal Analysis and Common paths retain their recorded filenames");
        Check(opened.Result.Sources[0].Database==Path.Combine(folder,"evidence","inventory.sqlite3"),"Evidence inventory paths resolve inside the transferred case");
        Check(opened.Request.SourceFolders["aircraft"]==Path.Combine(folder,"prepared")&&opened.Request.SourceFolders["android"]==external,"Internal inputs move with the case; external originals are not guessed");
        Check(opened.Request.FlightRecords[0]==Path.Combine(folder,"prepared","flight.bin")&&opened.Request.AdditionalInputs![0].Path==Path.Combine(folder,"prepared","sd.dd"),"Internal flight bundles and additional inputs are rebased");
        Check(originalManifest.SequenceEqual(File.ReadAllBytes(manifest))&&originalRequest.SequenceEqual(File.ReadAllBytes(requestFile)),"Resolving a case never rewrites its saved metadata");
        AnalysisResultReader.Validate(opened.Result,requireCommon:false);Check(true,"Rebased databases still pass recorded hash and run validation");
        bool Rejected(DesktopRunResult r,DesktopRunRequest q){Save(r,q);try{SavedCaseReader.Open(manifest);return false;}catch(InvalidDataException){return true;}}
        Check(Rejected(saved,request with{CaseDirectory=@"C:\DifferentCase"}),"Mismatched request/result identities are rejected");
        Check(Rejected(saved with{AnalysisDatabase=@"C:\Outside\analysis.sqlite3"},request),"External absolute database paths are not silently rebound by filename");
        Check(Rejected(saved with{AnalysisDatabase=@"..\outside.sqlite3"},request),"Relative database traversal is rejected");
        Save(saved with{CommonDatabase=Path.Combine(oldCase,"missing.sqlite3")},request);
        Check(SavedCaseReader.Open(manifest).Result.CommonDatabase.Length==0,"Missing optional Common preserves Analysis-only viewing");

        var actualManifest=Path.Combine(actualCase,"desktop-result.json");var loaded=SavedCaseReader.Open(actualManifest);
        var protectedPaths=new[]{actualManifest,Path.Combine(Path.GetDirectoryName(actualCase)!,"_desktop/request.json"),loaded.Result.AnalysisDatabase,loaded.Result.CommonDatabase,Path.Combine(actualCase,"desktop-evidence/index.sqlite3")}
            .Concat(loaded.Result.Sources.Select(s=>s.Database)).Where(File.Exists).Distinct().ToDictionary(p=>p,p=>(new FileInfo(p).Length,File.GetLastWriteTimeUtc(p)));
        string Hash(string path){using var stream=File.OpenRead(path);return Convert.ToHexString(SHA256.HashData(stream));}
        var analysisHash=Hash(loaded.Result.AnalysisDatabase);
        AnalysisResultReader.Validate(loaded.Result,requireCommon:false);Check(true,"Transferred MAVIC databases match saved hashes and completed run");
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;var shell=new MainWindow(new WaitingEngine());
        shell.Loaded+=async(_,_)=>
        {
            try
            {
                await shell.OpenResultAsync(actualCase);
                var error=(Border)shell.FindName("ResultError");
                if(error.Visibility==Visibility.Visible)throw new InvalidDataException(Convert.ToString(((TextBlock)shell.FindName("ResultErrorText")).ToolTip));
                var dashboard=(DashboardView)shell.FindName("Dashboard");
                Check(dashboard.Visibility==Visibility.Visible,"Native WPF opens the transferred MAVIC case folder");
                Check(analysisHash==Hash(loaded.Result.AnalysisDatabase)&&protectedPaths.All(p=>new FileInfo(p.Key).Length==p.Value.Length&&File.GetLastWriteTimeUtc(p.Key)==p.Value.Item2),"Opening the transferred case preserves metadata and database bytes/timestamps");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{shell.Close();app.Shutdown();}
        };
        shell.Show();app.Run();
    }
}
