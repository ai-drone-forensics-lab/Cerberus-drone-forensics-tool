using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text.Json;
using System.Xml.Linq;
using Cerberus.Desktop.Services;
using Cerberus.EngineClient;
using Microsoft.Data.Sqlite;

internal static partial class Program
{
    private static void VerifyReportExport()
    {
        var folder=Path.Combine(Path.GetTempPath(),"cerberus-report-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
        try
        {
            var analysis=Path.Combine(folder,"analysis.sqlite3");var common=Path.Combine(folder,"common.sqlite3");var evidence=Path.Combine(folder,"evidence.sqlite3");
            static void Sql(string path,string text){using var db=new SqliteConnection(new SqliteConnectionStringBuilder{DataSource=path,Pooling=false}.ToString());db.Open();using var q=db.CreateCommand();q.CommandText=text;q.ExecuteNonQuery();}
            static string Hash(string path)=>Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path))).ToLowerInvariant();
            var input="11111111111111111111111111111111";var file="22222222222222222222222222222222";var stored=new string('a',64);
            Sql(evidence,$$"""
                CREATE TABLE input_source(input_source_id BLOB,original_uri TEXT,acquired_at TEXT,source_sha256 TEXT,source_metadata TEXT);
                CREATE TABLE file_entry(file_entry_id BLOB,input_source_id BLOB,logical_path TEXT,sha256 TEXT,hash_status TEXT,entry_type TEXT,access_state TEXT);
                INSERT INTO input_source VALUES(X'{{input}}','file:///original/acquisition.zip','2026-12-01T12:00:00+09:00','{{stored}}','{}');
                INSERT INTO file_entry VALUES(X'{{file}}',X'{{input}}','original/flight.log','{{stored}}','COMPUTED','file','READY');
                """);
            Sql(common,$"CREATE TABLE source_record(source_record_id TEXT,source_input_ref BLOB,source_file_ref BLOB,record_locator TEXT,common_run_id TEXT);INSERT INTO source_record VALUES('source-1',X'{input}',X'{file}','{{\"line\":7}}','common-test');");
            Sql(analysis,"""
                PRAGMA user_version=5;
                CREATE TABLE analysis_run(analysis_run_id INTEGER PRIMARY KEY,status TEXT,engine_version TEXT,common_db_sha256 TEXT,started_utc_s REAL,finished_utc_s REAL,rule_versions TEXT);
                CREATE TABLE norm_record(record_id INTEGER PRIMARY KEY,analysis_run_id INTEGER,source_record_id TEXT,source_type TEXT,session_id INTEGER,utc_s REAL,end_utc_s REAL,rel_s REAL,rel_clock TEXT);
                CREATE TABLE flight_session(session_id INTEGER PRIMARY KEY,analysis_run_id INTEGER,source_type TEXT,model TEXT,start_utc_s REAL,end_utc_s REAL,rel_clock TEXT,rel_start_s REAL,rel_end_s REAL,duration_s REAL,track_pos_kind TEXT,bounds TEXT);
                CREATE TABLE event(event_id INTEGER PRIMARY KEY,record_id INTEGER,event_type TEXT,function_name TEXT,state_item TEXT,value TEXT,action_id INTEGER);
                CREATE TABLE action(action_id INTEGER PRIMARY KEY,session_id INTEGER,function_name TEXT,execute_verdict TEXT,request_verdict TEXT,confirmed_facts TEXT,missing_links TEXT,reason TEXT);
                CREATE TABLE session_link(link_id INTEGER PRIMARY KEY,aircraft_session_id INTEGER,device_session_id INTEGER,state TEXT,offset_s REAL,time_relation TEXT,matched TEXT,mismatched TEXT);
                INSERT INTO norm_record VALUES(1,7,'source-1','android',1,1796079600,1796079601,NULL,NULL),(2,8,'other-source','ios',2,1796079602,1796079603,NULL,NULL);
                INSERT INTO flight_session VALUES(1,7,'android','Test drone',1796079600,1796079601,NULL,NULL,NULL,1,NULL,'{}'),(2,8,'ios','OTHER RUN',1796079602,1796079603,NULL,NULL,NULL,1,NULL,'{}');
                INSERT INTO event VALUES(1,1,'request','=formula','item','original value',1),(2,2,'request','OTHER RUN','item','excluded',2);
                INSERT INTO action VALUES(1,1,'test','undetermined','user_request','[]','["missing response"]','not enough evidence'),(2,2,'OTHER RUN','undetermined','undetermined','[]','[]','excluded');
                ALTER TABLE event ADD COLUMN reference TEXT;
                ALTER TABLE norm_record ADD COLUMN source_order INTEGER;
                ALTER TABLE norm_record ADD COLUMN segment_no INTEGER;
                ALTER TABLE norm_record ADD COLUMN pos_kind TEXT;
                ALTER TABLE norm_record ADD COLUMN pos_status TEXT;
                ALTER TABLE norm_record ADD COLUMN break_before TEXT;
                ALTER TABLE norm_record ADD COLUMN lon REAL;
                ALTER TABLE norm_record ADD COLUMN lat REAL;
                ALTER TABLE norm_record ADD COLUMN alt_m REAL;
                ALTER TABLE norm_record ADD COLUMN height_ref TEXT;
                ALTER TABLE norm_record ADD COLUMN height_basis_ref TEXT;
                UPDATE flight_session SET track_pos_kind='gnss' WHERE session_id=1;
                UPDATE norm_record SET lon=127.0,lat=37.0,source_order=1,segment_no=1,pos_kind='gnss',pos_status='valid' WHERE record_id=1;
                CREATE TABLE "../../unexpected"(analysis_run_id INTEGER,value TEXT);
                INSERT INTO "../../unexpected" VALUES(7,'not a supported Analysis table');
                """);
            Sql(analysis,$"INSERT INTO analysis_run VALUES(7,'done','test-engine','{Hash(common)}',1796079600,1796079601,'{{}}'),(8,'done','test-engine','{Hash(common)}',1796079602,1796079603,'{{}}');");
            var before=new[]{Hash(analysis),Hash(common),Hash(evidence)};
            var result=new DesktopRunResult("test",folder,common,analysis,7,"test-engine",1,1,1,1,1796079600,1796079601,[],false,before[0],before[1]);
            var data=new CasePresentation(result);data.ConfigureOrigins(new Dictionary<string,string>(),[new(input,evidence,"android","original/")]);data.LoadFlights();
            var found=ReportEvidence.Find(data,"android/flight.log");
            Check(found?.Sha256==stored&&found.OriginalUri=="file:///original/acquisition.zip","Evidence paths and registered SHA-256 resolve without source files");
            var target=Path.Combine(folder,"report.zip");var exported=ForensicReportExporter.Export(data,new("보고서 검증","분석자","실험실"),target);
            using(var zip=ZipFile.OpenRead(target))
            {
                string Read(string name){using var reader=new StreamReader(zip.GetEntry(name)!.Open());return reader.ReadToEnd();}
                var events=Read("data/event.csv");
                Check(zip.Entries.All(e=>!e.FullName.Contains("..")),"Unknown database table names cannot create unsafe archive paths");
                Check(events.Contains("'=formula")&&!events.Contains("OTHER RUN"),"Report CSV preserves selected-run values and neutralizes formulas");
                Check(Read("data/original_records.csv").Contains("original/flight.log")&&Read("data/original_records.csv").Contains(stored),"Original-record appendix uses Evidence paths and hashes through Common references");
                Check(Read("data/evidence_files.csv").Contains("2026-12-01 03:00:00.000 UTC"),"Evidence acquisition timestamps are converted to UTC only");
                using var manifest=JsonDocument.Parse(Read("manifest.json"));
                foreach(var attachment in manifest.RootElement.GetProperty("attachments").EnumerateArray())
                {using var stream=zip.GetEntry(attachment.GetProperty("path").GetString()!)!.Open();Check(Convert.ToHexString(SHA256.HashData(stream)).Equals(attachment.GetProperty("sha256").GetString(),StringComparison.OrdinalIgnoreCase),"Attachment hash matches exported CSV: "+attachment.GetProperty("path").GetString());}
                using var docStream=new MemoryStream();using(var inputStream=zip.GetEntry("분석 보고서.docx")!.Open())inputStream.CopyTo(docStream);docStream.Position=0;using var doc=new ZipArchive(docStream,ZipArchiveMode.Read);
                using var xmlStream=doc.GetEntry("word/document.xml")!.Open();var xml=XDocument.Load(xmlStream);XNamespace w="http://schemas.openxmlformats.org/wordprocessingml/2006/main";
                var text=string.Join(" ",xml.Descendants(w+"t").Select(t=>t.Value));
                Check(text.Contains("보고서 검증")&&text.Contains("분석자")&&!text.Contains("KST")&&!text.Contains("YYYY-MM"),"DOCX fills report metadata and removes template time placeholders");
                var cover=xml.Root!.Element(w+"body")!.Elements(w+"tbl").First();
                var coverLabels=cover.Elements(w+"tr").Select(r=>string.Concat(r.Elements(w+"tc").First().Descendants(w+"t").Select(t=>t.Value))).ToArray();
                Check(coverLabels.SequenceEqual(new[]{"사건명","보고서 번호","생성 일시","작성자","소속"}),"Report cover excludes analysis execution and tool rows while retaining author fields");
                Check(xml.Descendants(w+"tbl").Count()==25,"DOCX retains template sections and removes the unused second evidence input");
                Check(doc.GetEntry("word/styles.xml") is not null&&doc.GetEntry("word/header1.xml") is not null,"DOCX retains template styles and headers");
                Check(doc.GetEntry("word/media/cerberus-track.png") is {Length:>0},"DOCX embeds a rendered GNSS figure without requiring a running WPF application");
            }
            var previous=Hash(target);using(var canceled=new CancellationTokenSource()){canceled.Cancel();try{ForensicReportExporter.Export(data,new("취소","",""),target,canceled.Token);throw new Exception("Expected cancellation");}catch(OperationCanceledException){}}
            Check(Hash(target)==previous&&!Directory.EnumerateFiles(folder,"*.tmp").Any(),"Cancelled export preserves an existing package and removes temporary output");
            var standalone=new CasePresentation(result with{CommonDatabase="",Sources=[]});
            var standalonePath=Path.Combine(folder,"standalone.zip");ForensicReportExporter.Export(standalone,new("DB 단독","",""),standalonePath);
            using(var zip=ZipFile.OpenRead(standalonePath))
            {
                using var reader=new StreamReader(zip.GetEntry("data/original_records.csv")!.Open());var origins=reader.ReadToEnd();
                Check(origins.Contains("Common DB 미연결")&&!origins.Contains("original/flight.log"),"Standalone reports disclose missing provenance instead of guessing adjacent evidence paths");
            }
            Check(new[]{Hash(analysis),Hash(common),Hash(evidence)}.SequenceEqual(before),"Report generation leaves all source DB bytes unchanged");
            Check(ForensicReportExporter.Utc(null)=="UTC 미확정"&&ForensicReportExporter.Utc("2026-12-01T12:00:00").StartsWith("UTC 미확정"),"Missing or unzoned times are never silently interpreted as UTC");
            Console.WriteLine("PASS: Template report export, Evidence provenance, UTC, hashes and cancellation verified.");
        }
        finally{Directory.Delete(folder,true);}
    }
}
