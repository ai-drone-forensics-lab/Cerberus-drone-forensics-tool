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
            var input="11111111111111111111111111111111";var file="22222222222222222222222222222222";var stored=new string('a',64);var inputHash=new string('b',64);
            Sql(evidence,$$"""
                CREATE TABLE input_source(input_source_id BLOB,original_uri TEXT,acquired_at TEXT,source_sha256 TEXT,source_metadata TEXT);
                CREATE TABLE file_entry(file_entry_id BLOB,input_source_id BLOB,logical_path TEXT,sha256 TEXT,hash_status TEXT,entry_type TEXT,access_state TEXT);
                INSERT INTO input_source VALUES(X'{{input}}','file:///original/acquisition.zip','2026-12-01T12:00:00+09:00','{{inputHash}}','{"display_name":"Android acquisition","input_format":"zip","aircraft_model":"Test drone"}');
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
            var extraInputs = new List<ExternalEvidenceLink>();
            for (var i = 3; i <= 7; i++)
            {
                var id = i.ToString("x32");
                Sql(evidence, $$"""
                    INSERT INTO input_source VALUES(X'{{id}}','file:///original/input-{{i}}',NULL,NULL,'{"display_name":"Input {{i}}","input_format":"fs","aircraft_model":"Test drone"}');
                    """);
                extraInputs.Add(new(id, evidence, i % 2 == 0 ? "ios" : "aircraft"));
            }
            for (var id = 3; id <= 16; id++)
                Sql(analysis, $"INSERT INTO flight_session VALUES({id},7,'{(id is 4 or 5 ? "ios" : "aircraft")}','Test drone',1796079600,1796079601,NULL,NULL,NULL,1,'gnss','{{}}');");
            // The confirmed link deliberately follows more than ten unresolved candidates.
            for (var id = 1; id <= 11; id++)
                Sql(analysis, $"INSERT INTO session_link VALUES({id},3,5,'pending',NULL,NULL,'{{}}','{{}}');");
            Sql(analysis, """
                INSERT INTO session_link VALUES(12,3,4,'linked',NULL,NULL,'{"serial":"same aircraft"}','{}');
                INSERT INTO session_link VALUES(13,16,1,'linked',NULL,NULL,'{"serial":"linked after preview limit"}','{}');
                INSERT INTO norm_record(record_id,analysis_run_id,source_record_id,source_type,session_id,utc_s,source_order,segment_no,pos_kind,pos_status,lon,lat)
                    VALUES(3,7,'source-3','aircraft',3,1796079600,1,1,'gnss','valid',127.001,37.001),
                          (4,7,'source-4','ios',4,1796079600,1,1,'gnss','valid',127.002,37.002);
                INSERT INTO event(event_id,record_id,event_type,state_item,value) VALUES(3,3,'state','tracking_state','1');
                CREATE TABLE time_basis(basis_id INTEGER,analysis_run_id INTEGER,basis_kind TEXT,method TEXT,source_type TEXT,ref_raw TEXT,ref_utc_s REAL,offset_s REAL,basis_records TEXT);
                """);
            for (var id = 1; id <= 12; id++)
                Sql(analysis, $"INSERT INTO time_basis VALUES({id},7,'clock_align','basis-{id}','aircraft','123',1796079600,2,'[3]');");
            var before=new[]{Hash(analysis),Hash(common),Hash(evidence)};
            var result=new DesktopRunResult("test",folder,common,analysis,7,"test-engine",3,15,2,1,1796079600,1796079601,[],false,before[0],before[1]);
            var data=new CasePresentation(result);data.ConfigureOrigins(new Dictionary<string,string>(),[new(input,evidence,"android","original/"), ..extraInputs]);data.LoadFlights();
            var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = System.Windows.ShutdownMode.OnExplicitShutdown;
            var owner = new System.Windows.Window { Width = 100, Height = 100, ShowInTaskbar = false }; owner.Show();
            var dialog = new Cerberus.Desktop.Views.ReportExportDialog(owner, data, "사건 이름");
            dialog.ContentRendered += (_, _) =>
            {
                var panel = (System.Windows.Controls.StackPanel)dialog.Content;
                var field = panel.Children.OfType<System.Windows.Controls.Grid>().Single();
                var name = field.Children.OfType<System.Windows.Controls.TextBox>().Single();
                var hint = field.Children.OfType<System.Windows.Controls.TextBlock>().Single();
                Check(name.Text.Length == 0 && hint.Visibility == System.Windows.Visibility.Visible, "Case-name example is a watermark, not submitted text");
                name.Focus();
                Check(hint.Visibility == System.Windows.Visibility.Collapsed, "Case-name watermark disappears on focus before typing");
                name.Text = "사건 입력"; panel.Focus();
                Check(hint.Visibility == System.Windows.Visibility.Collapsed, "Entered case name never overlaps the watermark");
                name.Text = "";
                Check(hint.Visibility == System.Windows.Visibility.Visible, "Watermark returns for an empty unfocused field");
                dialog.DialogResult = false;
            };
            dialog.ShowDialog(); owner.Close();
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
                var inventory = xml.Descendants(w+"tbl").Single(t => string.Concat(t.Elements(w+"tr").First().Descendants(w+"t").Select(t => t.Value)) == "입력명자료 형식대상 기기명원본 경로SHA-256");
                Check(inventory.Elements(w+"tr").Count() == 7 && text.Contains("Input 7"), "DOCX includes all six inputs, including inputs without file entries");
                Check(!string.Concat(inventory.Descendants(w+"t").Select(t => t.Value)).Contains("MD5") && string.Concat(inventory.Descendants(w+"t").Select(t => t.Value)).Contains(inputHash), "Evidence inventory uses registered input SHA-256 and omits acquisition and user-choice fields");
                var sessionTable = xml.Descendants(w+"tbl").Single(t => string.Concat(t.Elements(w+"tr").First().Descendants(w+"t").Select(t => t.Value)) == "세션기기일치 근거 / 상태시작 (UTC)종료 (UTC)");
                var sessionRows = sessionTable.Elements(w+"tr").Skip(1).Select(r => r.Elements(w+"tc").Select(c => string.Concat(c.Descendants(w+"t").Select(t => t.Value))).ToArray()).ToArray();
                Check(sessionRows.Length == 15 && sessionRows.Count(r => r[0] == "") == 2 && sessionRows[0][0] == "1" && sessionRows.Last()[0] == "15", "Sessions are sorted, fully listed, and grouped only by confirmed links beyond the preview limit");
                Check(sessionRows.Single(r => r[1].Contains("(#5)"))[0] == "5", "Equal UTC times and pending links never merge independent sessions");
                Check(text.Contains("basis-12") && text.Contains("power_on") && text.Contains("clock_align"), "Time-basis table includes every reference and explains its purpose and units");
                var summary = xml.Descendants(w+"tbl").Single(t => string.Concat(t.Elements(w+"tr").First().Elements(w+"tc").First().Descendants(w+"t").Select(t => t.Value)) == "비행 세션");
                Check(!string.Concat(summary.Descendants(w+"t").Select(t => t.Value)).Contains("사용자 요청") && text.Contains("tracking_state=1"), "Summary removes user-request row and reports tracking observations without inventing AI execution");
                Check(zip.GetEntry("readme.txt") is not null && zip.GetEntry("읽어주세요.txt") is null, "Report package uses readme.txt");
                Check(xml.Descendants(w+"r").Where(r => r.Ancestors(w+"tc").Any()).All(r => (string?)r.Element(w+"rPr")?.Element(w+"sz")?.Attribute(w+"val") == "18"), "Every table run uses 9pt, including inherited template text");
                Check(doc.GetEntry("word/styles.xml") is not null&&doc.GetEntry("word/header1.xml") is not null,"DOCX retains template styles and headers");
                Check(doc.Entries.Count(e => e.FullName.StartsWith("word/media/cerberus-track-")) == 3, "DOCX embeds every available GNSS session, including mobile tracks");
                var retain = Environment.GetEnvironmentVariable("CERBERUS_REPORT_REVIEW_DIR");
                if (!string.IsNullOrWhiteSpace(retain)) { Directory.CreateDirectory(retain); File.Copy(target, Path.Combine(retain, "report-review.zip"), true); }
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
