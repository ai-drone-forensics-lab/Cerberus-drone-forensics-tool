using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using Microsoft.Data.Sqlite;
using Cerberus.Desktop.Services;
using Cerberus.EngineClient;

internal static partial class Program
{
    private static void VerifyPortability()
    {
        var directory = Path.Combine(Path.GetTempPath(), "cerberus-portability-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            var analysis = Path.Combine(directory, "analysis.sqlite3");
            var common = Path.Combine(directory, "common.sqlite3");
            static void Sql(string path, string sql)
            {
                using var db = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = path, Pooling = false }.ToString()); db.Open();
                using var command = db.CreateCommand(); command.CommandText = sql; command.ExecuteNonQuery();
            }
            static string Hash(string path) => Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path)));
            Sql(common, "CREATE TABLE fixture(value TEXT); INSERT INTO fixture VALUES('synthetic portable fixture');");
            Sql(analysis, """
                PRAGMA user_version=5;
                CREATE TABLE analysis_run(analysis_run_id INTEGER PRIMARY KEY,status TEXT,common_db_sha256 TEXT,engine_version TEXT);
                CREATE TABLE norm_record(record_id INTEGER PRIMARY KEY,analysis_run_id INTEGER,utc_s REAL,end_utc_s REAL);
                CREATE TABLE flight_session(session_id INTEGER PRIMARY KEY,analysis_run_id INTEGER,model TEXT);
                CREATE TABLE event(event_id INTEGER PRIMARY KEY,record_id INTEGER,action_id INTEGER);
                CREATE TABLE action(action_id INTEGER PRIMARY KEY,session_id INTEGER);
                CREATE TABLE session_link(link_id INTEGER PRIMARY KEY);
                INSERT INTO norm_record VALUES(1,7,100,101);
                INSERT INTO flight_session VALUES(1,7,'Team test model');
                INSERT INTO event VALUES(1,1,1); INSERT INTO action VALUES(1,1); INSERT INTO action VALUES(2,99);
                """);
            Sql(analysis, $"INSERT INTO analysis_run VALUES(7,'done','{Hash(common)}','test-engine');");
            var original = Hash(analysis); var originalCommon = Hash(common);
            var opened = ExternalAnalysisReader.Open(directory);
            Check(opened.Result.AnalysisRunId == 7 && opened.Manifest.Model == "Team test model" && opened.Result.RecordCount == 1 && opened.Result.ActionCount == 1, "A team-owned folder discovers run/model/counts without HOVER identifiers");
            Check(ExternalAnalysisReader.Open(analysis).Result.CommonSha256 == originalCommon, "Direct DB opening finds and verifies its adjacent Common DB");
            var evidence = Path.Combine(directory,"evidence"); Directory.CreateDirectory(evidence);
            var manifest = opened.Manifest with { CommonDatabase="common.sqlite3", AnalysisDatabase="analysis.sqlite3", SourceFolders=new() {{"android","evidence"}} };
            var json = Path.Combine(directory,"external-analysis.json");
            File.WriteAllText(json,JsonSerializer.Serialize(manifest,DesktopEngineClient.Json));
            Check(ExternalAnalysisReader.Open(json).Manifest.SourceFolders!["android"] == evidence, "Manifest-relative evidence paths resolve on another computer");
            Check(Hash(analysis) == original && Hash(common) == originalCommon, "Read-only import preserves both DB files");
            void Reject(Action action,string message)
            {
                try { action(); } catch (Exception error) when (error is InvalidDataException or FileNotFoundException) { Check(true,message); return; }
                throw new Exception("Expected rejection: " + message);
            }
            File.WriteAllText(json,JsonSerializer.Serialize(manifest with { CommonSha256=new string('0',64) },DesktopEngineClient.Json));
            Reject(()=>ExternalAnalysisReader.Open(json),"Mismatched Common bytes are rejected");
            File.Delete(json);
            Sql(analysis,"UPDATE analysis_run SET status='running'");
            Reject(()=>ExternalAnalysisReader.Open(analysis),"Incomplete analyses cannot open as completed results");
            Sql(analysis,"UPDATE analysis_run SET status='done'; PRAGMA user_version=999;");
            Reject(()=>ExternalAnalysisReader.Open(analysis),"Unsupported Analysis schemas fail with a compatibility error");
            Sql(analysis,"PRAGMA user_version=8");
            Reject(()=>ExternalAnalysisReader.Open(analysis),"A schema-8 header without the observation/assessment tables is rejected");
            Sql(analysis,"PRAGMA user_version=5");
            File.Move(common,common+".unavailable");
            Reject(()=>ExternalAnalysisReader.Open(analysis),"Analysis-only input explains that Common is required");
            Check(Hash(common+".unavailable")==originalCommon,"Opening results preserves Common evidence bytes");
            Console.WriteLine("PASS: Portable folder/DB/manifest import and failure cases verified.");
        }
        finally { Directory.Delete(directory,recursive:true); }
    }
}
