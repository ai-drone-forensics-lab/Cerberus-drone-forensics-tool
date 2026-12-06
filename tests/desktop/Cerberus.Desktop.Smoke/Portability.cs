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
                CREATE TABLE norm_record(record_id INTEGER PRIMARY KEY,analysis_run_id INTEGER,source_record_id TEXT,source_type TEXT,session_id INTEGER,utc_s REAL,end_utc_s REAL,rel_s REAL,rel_clock TEXT);
                CREATE TABLE flight_session(session_id INTEGER PRIMARY KEY,analysis_run_id INTEGER,source_type TEXT,model TEXT,start_utc_s REAL,end_utc_s REAL,rel_clock TEXT,rel_start_s REAL,rel_end_s REAL);
                CREATE TABLE event(event_id INTEGER PRIMARY KEY,record_id INTEGER,event_type TEXT,function_name TEXT,state_item TEXT,value TEXT,action_id INTEGER);
                CREATE TABLE action(action_id INTEGER PRIMARY KEY,session_id INTEGER,execute_verdict TEXT,request_verdict TEXT,confirmed_facts TEXT,missing_links TEXT);
                CREATE TABLE session_link(link_id INTEGER PRIMARY KEY,aircraft_session_id INTEGER,device_session_id INTEGER,state TEXT,offset_s REAL,time_relation TEXT,matched TEXT,mismatched TEXT);
                INSERT INTO norm_record(record_id,analysis_run_id,utc_s,end_utc_s) VALUES(1,7,100,101);
                INSERT INTO flight_session(session_id,analysis_run_id,model) VALUES(1,7,'Team test model');
                INSERT INTO event(event_id,record_id,action_id) VALUES(1,1,1);
                INSERT INTO action(action_id,session_id) VALUES(1,1),(2,99);
                """);
            Sql(analysis, $"INSERT INTO analysis_run VALUES(7,'done','{Hash(common)}','test-engine');");
            var original = Hash(analysis); var originalCommon = Hash(common);
            var opened = ExternalAnalysisReader.Open(directory);
            Check(opened.Result.AnalysisRunId == 7 && opened.Manifest.Model == "Team test model" && opened.Result.RecordCount == 1 && opened.Result.ActionCount == 1, "A team-owned folder discovers run/model/counts without HOVER identifiers");
            var standalone = ExternalAnalysisReader.Open(analysis);
            Check(standalone.Result.CommonDatabase.Length == 0 && standalone.Result.CommonSha256 == originalCommon, "Direct DB opening preserves Common provenance without implicitly attaching adjacent files");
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
            Sql(analysis,"ALTER TABLE norm_record RENAME COLUMN source_record_id TO missing_source_record_id");
            Reject(()=>ExternalAnalysisReader.Open(analysis),"A schema-5 header without a required provenance column is rejected");
            Sql(analysis,"ALTER TABLE norm_record RENAME COLUMN missing_source_record_id TO source_record_id");
            File.Move(common,common+".unavailable");
            var withoutCommon = ExternalAnalysisReader.Open(analysis);
            Check(withoutCommon.Result.CommonDatabase.Length == 0 && withoutCommon.Result.RecordCount == 1, "Analysis-only input remains readable when Common is unavailable");
            Check(Hash(common+".unavailable")==originalCommon,"Opening results preserves Common evidence bytes");
            Console.WriteLine("PASS: Portable folder/DB/manifest import and failure cases verified.");
        }
        finally { Directory.Delete(directory,recursive:true); }
    }
}
