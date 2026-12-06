using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Xml.Linq;
using Microsoft.Data.Sqlite;

namespace Cerberus.Desktop.Services;

public sealed record ReportDetails(string CaseName, string Author, string Organization);
public sealed record ReportExportResult(string Path, int Attachments);

// Export the selected completed run. Never infer missing clocks, original paths, or verdicts.
public static class ForensicReportExporter
{
    private const int PreviewRows = 10;
    private static readonly HashSet<string> SupportedTables = new(StringComparer.Ordinal)
    {
        "analysis_run","norm_record","flight_session","session_link","event","action","identity","time_basis",
        "warning_interval","event_overlap","warning_condition","state_interval","session_flow","control_input_axis",
        "control_axis_definition","control_input_part","control_input_part_axis","measurement_series","measurement_value",
        "observation_diagnostic","assessment","assessment_evidence"
    };
    private static readonly XNamespace W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
    private sealed record Sheet(string File, string[] Columns, List<string[]> Preview, long Count, string Hash, List<string[]>? Full = null);
    private static string Value(object? value) => value is null or DBNull ? "미확인" : value is byte[] bytes ? Convert.ToHexString(bytes).ToLowerInvariant() : Convert.ToString(value, CultureInfo.InvariantCulture) ?? "미확인";
    public static string Utc(object? value)
    {
        if (value is null or DBNull || string.IsNullOrWhiteSpace(Convert.ToString(value))) return "UTC 미확정";
        if (double.TryParse(Convert.ToString(value, CultureInfo.InvariantCulture), NumberStyles.Float, CultureInfo.InvariantCulture, out var seconds))
        {
            try { return DateTimeOffset.FromUnixTimeMilliseconds(checked((long)(seconds * 1000))).UtcDateTime.ToString("yyyy-MM-dd HH:mm:ss.fff 'UTC'", CultureInfo.InvariantCulture); }
            catch (Exception error) when (error is ArgumentOutOfRangeException or OverflowException) { return "UTC 변환 범위 밖"; }
        }
        var text = Convert.ToString(value)!;
        if (System.Text.RegularExpressions.Regex.IsMatch(text, "(?:Z|[+-][0-9]{2}:[0-9]{2})$") && DateTimeOffset.TryParse(text, CultureInfo.InvariantCulture, DateTimeStyles.None, out var stamp))
            return stamp.UtcDateTime.ToString("yyyy-MM-dd HH:mm:ss.fff 'UTC'", CultureInfo.InvariantCulture);
        return "UTC 미확정 · 원본 " + text;
    }
    private static string Hash(string path) { using var file = File.OpenRead(path); return Convert.ToHexString(SHA256.HashData(file)).ToLowerInvariant(); }
    private static string Quote(string text) => "\"" + text.Replace("\"", "\"\"") + "\"";
    private static string Id(string name) => "\"" + name.Replace("\"", "\"\"") + "\"";

    public static ReportExportResult Export(CasePresentation data, ReportDetails details, string destination, CancellationToken cancellation = default)
    {
        if (string.IsNullOrWhiteSpace(details.CaseName)) throw new InvalidDataException("사건명을 입력하세요.");
        destination = Path.GetFullPath(destination);
        if (!destination.EndsWith(".zip", StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("보고서 패키지는 .zip으로 저장하세요.");
        var result = data.Result;
        AnalysisResultReader.Validate(result, requireCommon: false);
        var evidence = ReportEvidence.Read(data).ToArray();
        var inputs = ReportEvidence.ReadInputs(data);
        var protectedPaths = ReportEvidence.Links(data).Select(l => l.EvidenceDatabase)
            .Concat(new[] { result.AnalysisDatabase, result.CommonDatabase }).Concat(evidence.Select(f => f.OriginalUri)).Concat(inputs.Select(i => i.OriginalUri));
        foreach (var path in protectedPaths.Where(p => !string.IsNullOrEmpty(p)))
        {
            if(Uri.TryCreate(path,UriKind.Absolute,out var remote)&&!remote.IsFile)continue;
            var local = Uri.TryCreate(path, UriKind.Absolute, out var uri) && uri.IsFile ? uri.LocalPath : path;
            if (string.Equals(Path.GetFullPath(local), destination, StringComparison.OrdinalIgnoreCase)) throw new IOException("원본 증거 또는 DB를 보고서로 덮어쓸 수 없습니다.");
            if(Directory.Exists(local)&&destination.StartsWith(Path.TrimEndingDirectorySeparator(Path.GetFullPath(local))+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))throw new IOException("원본 증거 폴더 밖에 보고서를 저장하세요.");
        }
        var temporary = destination + "." + Guid.NewGuid().ToString("N") + ".tmp";
        var stamp = DateTimeOffset.UtcNow;
        var sheets = new Dictionary<string, Sheet>();
        try
        {
            using (var file = new FileStream(temporary, FileMode.CreateNew, FileAccess.ReadWrite))
            using (var package = new ZipArchive(file, ZipArchiveMode.Create))
            using (var db = AnalysisResultReader.Open(result.AnalysisDatabase))
            {
                using var transaction = db.BeginTransaction();
                var run = result.AnalysisRunId;
                var records = $"SELECT record_id FROM norm_record WHERE analysis_run_id={run}";
                var sessions = $"SELECT session_id FROM flight_session WHERE analysis_run_id={run}";
                var events = $"SELECT event_id FROM event WHERE record_id IN ({records})";
                var actions = $"SELECT action_id FROM action WHERE session_id IN ({sessions}) OR action_id IN (SELECT action_id FROM event WHERE record_id IN ({records}))";
                var tables = new Dictionary<string, HashSet<string>>();
                using (var query = db.CreateCommand())
                {
                    query.CommandText = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'";
                    using var names = query.ExecuteReader(); var list = new List<string>(); while (names.Read()) list.Add(names.GetString(0)); names.Close();
                    foreach (var table in list)
                    {
                        if(!SupportedTables.Contains(table))continue;
                        query.CommandText = "PRAGMA table_info(" + Id(table) + ")"; using var columns = query.ExecuteReader();
                        var set = new HashSet<string>(); while (columns.Read()) set.Add(columns.GetString(1)); tables[table] = set;
                    }
                }
                Sheet Write(string key, IEnumerable<string[]> rows, string[] columns)
                {
                    var entry = package.CreateEntry("data/" + key + ".csv", CompressionLevel.Optimal);
                    var preview = new List<string[]>();
                    var full = key is "flight_session" or "session_link" or "time_basis" or "tracking_observations" ? new List<string[]>() : null;
                    long count = 0;
                    using var memoryHash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
                    using (var output = entry.Open())
                    {
                        void Line(string[] cells)
                        {
                            // Prefix spreadsheet formulas; the manifest documents the reversible escape.
                            var bytes = Encoding.UTF8.GetBytes(string.Join(",", cells.Select(v => Quote(v.Length > 0 && "=+-@\t\r".Contains(v[0]) ? "'" + v : v))) + "\r\n");
                            output.Write(bytes); memoryHash.AppendData(bytes);
                        }
                        var bom = Encoding.UTF8.GetPreamble(); output.Write(bom); memoryHash.AppendData(bom); Line(columns);
                        foreach (var row in rows) { cancellation.ThrowIfCancellationRequested(); Line(row); full?.Add(row); if (preview.Count < PreviewRows) preview.Add(row); count++; }
                    }
                    var sheet = new Sheet(entry.FullName, columns, preview, count, Convert.ToHexString(memoryHash.GetHashAndReset()).ToLowerInvariant(), full); sheets[key] = sheet; return sheet;
                }
                IEnumerable<string[]> Query(string sql)
                {
                    using var query = db.CreateCommand(); query.CommandText = sql; using var rows = query.ExecuteReader();
                    while (rows.Read()) yield return Enumerable.Range(0, rows.FieldCount).Select(i => Value(rows.GetValue(i))).ToArray();
                }
                foreach (var (table, columns) in tables)
                {
                    string? condition = table switch
                    {
                        "action" => $"action_id IN ({actions})",
                        "session_link" => $"aircraft_session_id IN ({sessions}) AND device_session_id IN ({sessions})",
                        "session_flow" => $"session_id IN ({sessions})",
                        "assessment_evidence" when tables.ContainsKey("assessment") => $"assessment_id IN (SELECT assessment_id FROM assessment WHERE analysis_run_id={run})",
                        "control_input_part_axis" when tables.ContainsKey("control_input_part") => $"part_id IN (SELECT part_id FROM control_input_part WHERE record_id IN ({records}))",
                        "warning_condition" when tables.ContainsKey("warning_interval") => $"interval_id IN (SELECT interval_id FROM warning_interval WHERE record_id IN ({records}))",
                        _ when columns.Contains("analysis_run_id") => $"analysis_run_id={run}",
                        _ when columns.Contains("record_id") => $"record_id IN ({records})",
                        _ when columns.Contains("event_id") => $"event_id IN ({events})",
                        _ when table == "warning_condition" && tables.ContainsKey("warning_interval") => $"interval_id IN (SELECT interval_id FROM warning_interval WHERE record_id IN ({records}))",
                        _ when columns.Contains("assessment_id") && tables.ContainsKey("assessment") => $"assessment_id IN (SELECT assessment_id FROM assessment WHERE analysis_run_id={run})",
                        _ when columns.Contains("series_id") && tables.ContainsKey("measurement_series") => $"series_id IN (SELECT series_id FROM measurement_series WHERE analysis_run_id={run})",
                        _ => null
                    };
                    if (condition is null) continue;
                    Write(table, Query("SELECT " + string.Join(",", columns.Select(Id)) + " FROM " + Id(table) + " WHERE " + condition + " ORDER BY " + Id(columns.First())), columns.ToArray());
                }
                Write("evidence_files", evidence.Select(f => new[] { f.InputId, f.FileId, f.Source, f.OriginalUri, f.LogicalPath, f.Sha256.Length == 64 ? f.Sha256 : "미확인 · " + f.HashStatus, f.HashStatus, f.Kind, f.Access, Utc(f.AcquiredUtc), f.InputSha256, f.Metadata }),
                    ["input_source_id", "file_entry_id", "source", "original_uri", "logical_path", "sha256", "hash_status", "entry_type", "access_state", "acquired_utc", "input_sha256", "metadata"]);
                Write("evidence_inputs", inputs.Select(i => new[] { i.Id, i.Name, i.Format, i.Model, i.Source, i.OriginalUri,
                    i.Sha256.Length == 64 ? i.Sha256 : "입력 단위 SHA-256 미등록; 파일별 값은 evidence_files.csv" }),
                    ["input_source_id", "입력명", "자료 형식", "대상 기기명", "원천", "원본 경로", "SHA-256"]);
                if (tables["event"].Contains("state_item"))
                    Write("tracking_observations", Query($"SELECT n.source_type,e.state_item,e.value,count(*),'R-'||min(n.record_id) FROM event e JOIN norm_record n USING(record_id) WHERE n.analysis_run_id={run} AND e.state_item IN ('tracking_state','target_detection_state') GROUP BY n.source_type,e.state_item,e.value ORDER BY n.source_type,e.state_item,e.value"),
                        ["원천", "항목", "원본 상태값", "관측 수", "대표 근거"]);
                Write("events_utc", Query($"SELECT n.utc_s,n.source_type,e.event_type,e.function_name,e.value,e.action_id,n.record_id,n.source_record_id,n.session_id,n.rel_s,n.rel_clock FROM event e JOIN norm_record n USING(record_id) WHERE n.analysis_run_id={run} ORDER BY n.utc_s IS NULL,n.utc_s,n.rel_clock,n.rel_s,e.event_id")
                    .Select(r => new[] { r[0] == "미확인" ? "UTC 미확정 · " + r[9] + " / " + r[10] : Utc(r[0]), r[1], r[2], r[3], r[4], r[5], "R-" + r[6], r[7], r[8] }), ["시각(UTC)", "원천", "종류", "기능명", "원본 값", "동작", "근거", "source_record_id", "회차"]);
                if(tables["event"].Contains("step"))
                    Write("action_steps",Query($"SELECT e.action_id,e.step,n.source_type,n.utc_s,e.value,e.matched_by,n.record_id,n.rel_s,n.rel_clock FROM event e JOIN norm_record n USING(record_id) WHERE n.analysis_run_id={run} AND e.action_id IS NOT NULL ORDER BY e.action_id,n.utc_s IS NULL,n.utc_s,e.event_id").Select(r=>new[]{r[0],r[1],r[2],r[3]=="미확인"?"UTC 미확정 · "+r[7]:Utc(r[3]),r[4],r[5],r[6],"R-"+r[6]}),["동작","단계","원천","시각(UTC)","원문 값","연결 근거","기록","근거"]);
                if(tables.ContainsKey("identity"))
                    Write("identities",Query($"SELECT i.id_kind,min(i.id_masked),group_concat(DISTINCT n.source_type),group_concat(DISTINCT n.session_id),count(*),'R-'||min(n.record_id),i.id_hash FROM identity i JOIN norm_record n USING(record_id) WHERE n.analysis_run_id={run} GROUP BY i.id_kind,i.id_hash ORDER BY i.id_kind,i.id_hash"),["종류","마스킹 식별값","원천","회차","관측 기록 수","대표 근거","식별 해시"]);
                Write("action_counts",Query($"SELECT request_verdict,execute_verdict,count(*) FROM action WHERE action_id IN ({actions}) GROUP BY request_verdict,execute_verdict ORDER BY request_verdict,execute_verdict"),["request_verdict","execute_verdict","count"]);
                Write("event_counts",Query($"SELECT e.event_type,count(*) FROM event e JOIN norm_record n USING(record_id) WHERE n.analysis_run_id={run} GROUP BY e.event_type ORDER BY e.event_type"),["event_type","count"]);
                Write("action_reasons",Query($"SELECT reason,count(*) FROM action WHERE action_id IN ({actions}) GROUP BY reason ORDER BY count(*) DESC,reason"),["reason","count"]);
                Write("session_link_counts",Query($"SELECT state,count(*) FROM session_link WHERE aircraft_session_id IN ({sessions}) AND device_session_id IN ({sessions}) GROUP BY state ORDER BY state"),["state","count"]);
                Write("track_breaks",Query($"SELECT session_id,record_id,utc_s,rel_s,rel_clock,break_before FROM norm_record WHERE analysis_run_id={run} AND break_before IS NOT NULL ORDER BY session_id,record_id").Select(r=>new[]{r[0],"R-"+r[1],r[2]=="미확인"?"UTC 미확정 · "+r[3]+" / "+r[4]:Utc(r[2]),r[5]}),["회차","근거","시각(UTC)","단절 사유"]);
                Write("unresolved_actions",Query($"SELECT action_id,session_id,request_verdict,execute_verdict,missing_links,reason FROM action WHERE action_id IN ({actions}) AND (execute_verdict='undetermined' OR (missing_links IS NOT NULL AND missing_links NOT IN ('[]','{{}}','null',''))) ORDER BY action_id"),["action_id","session_id","request_verdict","execute_verdict","missing_links","reason"]);
                Write("source_mismatches",Query($"SELECT link_id,aircraft_session_id,device_session_id,state,mismatched FROM session_link WHERE (aircraft_session_id IN ({sessions}) AND device_session_id IN ({sessions})) AND mismatched IS NOT NULL AND mismatched NOT IN ('[]','{{}}','null','') ORDER BY link_id"),["link_id","aircraft_session_id","device_session_id","state","mismatched"]);
                var inventory = evidence.ToDictionary(f => f.InputId + "/" + f.FileId, StringComparer.OrdinalIgnoreCase);
                if (!string.IsNullOrEmpty(result.CommonDatabase))
                {
                    using var attach = db.CreateCommand(); attach.CommandText = "ATTACH DATABASE $path AS common_source";
                    if(!File.Exists(result.CommonDatabase))throw new FileNotFoundException("연결된 Common DB를 찾을 수 없습니다.",result.CommonDatabase);
                    attach.Parameters.AddWithValue("$path", Path.GetFullPath(result.CommonDatabase)); attach.ExecuteNonQuery();
                    using(var readOnly=db.CreateCommand()){readOnly.CommandText="PRAGMA query_only=ON";readOnly.ExecuteNonQuery();}
                    Write("original_records", Query($"SELECT n.record_id,n.source_record_id,lower(hex(s.source_input_ref)),lower(hex(s.source_file_ref)),s.record_locator FROM norm_record n LEFT JOIN common_source.source_record s USING(source_record_id) WHERE n.analysis_run_id={run} ORDER BY n.record_id")
                        .Select(r => { inventory.TryGetValue(r[2] + "/" + r[3], out var f); return new[] { "R-" + r[0], r[2], f?.OriginalUri ?? "Evidence DB 미연결", f?.LogicalPath ?? "Evidence DB 미연결", f is { Sha256.Length: 64 } ? f.Sha256 : "Evidence DB에 유효한 SHA-256 없음", r[4], r[1] }; }),
                        ["근거 번호", "입력", "원본 경로(Evidence)", "파일 경로(Evidence)", "SHA-256(Evidence)", "기록 위치(Common)", "source_record_id"]);
                }
                else
                    Write("original_records", Query($"SELECT record_id,source_record_id FROM norm_record WHERE analysis_run_id={run} ORDER BY record_id").Select(r => new[] { "R-" + r[0], "Evidence DB 미연결", "Evidence DB 미연결", "Evidence DB 미연결", "Evidence DB 미연결", "Common DB 미연결 · 원본 위치 확인 불가", r[1] }),
                        ["근거 번호", "입력", "원본 경로(Evidence)", "파일 경로(Evidence)", "SHA-256(Evidence)", "기록 위치(Common)", "source_record_id"]);

                var report = BuildDocument(data, details, stamp, sheets, evidence, inputs);
                var document = package.CreateEntry("분석 보고서.docx", CompressionLevel.Optimal); using (var stream = document.Open()) stream.Write(report);
                var manifest = new { format = "cerberus-report-1", createdUtc = stamp, details, result.AnalysisRunId, result.EngineVersion,
                    analysisSha256 = Hash(result.AnalysisDatabase), result.CommonSha256, timeZone = "UTC", previewRows = PreviewRows,
                    templateSha256 = TemplateHash(), attachments = sheets.Values.Select(s => new { path = s.File, rows = s.Count, sha256 = s.Hash }),
                    csvFormulaEscaping = "Cells beginning with =, +, -, @, TAB or CR have a leading apostrophe; database values are unchanged.",
                    limits = "입력 증거·세션·시각 기준과 GNSS 궤적은 전체를 포함하며, 상세 기록 표는 최대 10행입니다. 전체 값은 data CSV에 포함됩니다. 미확인 값은 추정하지 않습니다. 원본 파일은 포함하지 않습니다." };
                using (var writer = new StreamWriter(package.CreateEntry("manifest.json").Open(), new UTF8Encoding(false))) writer.Write(JsonSerializer.Serialize(manifest, new JsonSerializerOptions { WriteIndented = true }));
                using (var writer = new StreamWriter(package.CreateEntry("readme.txt").Open(), new UTF8Encoding(true))) writer.Write("DOCX는 첨부 양식에 맞춘 사건 분석 보고서입니다. 모든 시각은 UTC입니다. 입력 증거·세션·시각 기준 및 GNSS 궤적은 모두 포함합니다. 상세 기록 표는 최대 10행이며 전체 데이터는 data 폴더의 CSV에 있습니다.\r\n원본 경로와 증거 SHA-256은 Evidence DB 저장값입니다. DB SHA-256과 증거 파일 SHA-256은 서로 다릅니다. 실제 파일 재계산은 파일 탐색기의 SHA-256 기능을 사용하세요.\r\n식별값은 Analysis DB의 마스킹된 값을 유지합니다. CSV의 수식 시작 문자는 실행 방지를 위해 작은따옴표를 덧붙였습니다.\r\n");
                transaction.Commit();
            }
            cancellation.ThrowIfCancellationRequested();
            if (!Hash(result.AnalysisDatabase).Equals(result.AnalysisSha256, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("저장 도중 Analysis DB가 변경되었습니다. 보고서를 다시 저장하세요.");
            File.Move(temporary, destination, overwrite: true);
            return new(destination, sheets.Count);
        }
        finally { if (File.Exists(temporary)) File.Delete(temporary); }
    }

    private static byte[] Template()
    {
        using var source = typeof(ForensicReportExporter).Assembly.GetManifestResourceStream("Cerberus.Desktop.Assets.Templates.ForensicReport.docx") ?? throw new FileNotFoundException("보고서 양식이 없습니다.");
        using var memory = new MemoryStream(); source.CopyTo(memory); return memory.ToArray();
    }
    private static string TemplateHash() => Convert.ToHexString(SHA256.HashData(Template())).ToLowerInvariant();
    private static byte[] BuildDocument(CasePresentation data, ReportDetails details, DateTimeOffset stamp, Dictionary<string, Sheet> sheets, ReportEvidenceFile[] evidence, ReportEvidenceInput[] inputs)
    {
        using var memory = new MemoryStream(); memory.Write(Template());
        using (var archive = new ZipArchive(memory, ZipArchiveMode.Update, leaveOpen: true))
        {
            var part = archive.GetEntry("word/document.xml")!; XDocument xml; using (var stream = part.Open()) xml = XDocument.Load(stream);
            var body = xml.Root!.Element(W + "body")!; var original = body.Elements().ToArray();
            void Text(XElement target, string text)
            {
                var paragraphs = target.Name == W + "p" ? new[] { target } : target.Elements(W + "p").ToArray();
                var p = paragraphs.FirstOrDefault() ?? new XElement(W + "p"); if (p.Parent is null && p != target) target.Add(p);
                var properties = p.Elements(W + "r").FirstOrDefault()?.Element(W + "rPr");
                p.Elements().Where(e => e.Name != W + "pPr").Remove();
                var lines = text.Split('\n');
                for (var i = 0; i < lines.Length; i++) p.Add(new XElement(W + "r", properties is null ? null : new XElement(properties), i > 0 ? new XElement(W + "br") : null, new XElement(W + "t", new XAttribute(XNamespace.Xml + "space", "preserve"), lines[i])));
                paragraphs.Skip(1).Remove();
            }
            string Compact(string value,int limit)
            {
                if(value.StartsWith('{')||value.StartsWith('['))
                    try
                    {
                        using var doc=JsonDocument.Parse(value);
                        string Summarize(JsonElement item,int depth)=>item.ValueKind switch
                        {
                            JsonValueKind.Array=>$"{item.GetArrayLength()}개 항목"+(depth==0&&item.GetArrayLength()>0?" · "+Summarize(item[0],1):""),
                            JsonValueKind.Object=>string.Join("; ",item.EnumerateObject().Take(3).Select(p=>p.Name+": "+(depth<2?Summarize(p.Value,depth+1):p.Value.ValueKind==JsonValueKind.Array?"배열":p.Value.ValueKind==JsonValueKind.Object?"객체":p.Value.ToString()))),
                            _=>item.ToString()
                        };
                        value=Summarize(doc.RootElement,0);
                    }
                    catch(JsonException){}
                return value.Length>limit?value[..(limit-1)]+"…":value;
            }
            void Rows(int index, IEnumerable<string[]> values, string? note = null, bool all = false, bool complete = false)
            {
                var table = original[index]; var rows = table.Elements(W + "tr").ToArray(); var prototype = new XElement(rows.Length > 1 ? rows[1] : rows[0]);
                var header = rows[0]; header.Element(W + "trPr")?.Element(W + "tblHeader")?.Remove();
                var props = header.Element(W + "trPr"); if (props is null) { props = new XElement(W + "trPr"); header.AddFirst(props); } props.Add(new XElement(W + "tblHeader"));
                rows.Skip(1).Remove(); var items = (all ? values : values.Take(PreviewRows)).ToArray();
                if (items.Length == 0) items = [Enumerable.Range(0, prototype.Elements(W + "tc").Count()).Select(i => i == 0 ? "기록 없음" : "—").ToArray()];
                foreach (var valuesRow in items)
                {
                    var row = new XElement(prototype); var cells = row.Elements(W + "tc").ToArray();
                    for (var i = 0; i < cells.Length; i++)
                    {
                        var value=i<valuesRow.Length?valuesRow[i]:"해당 없음";
                        var hash=value.Length==64&&value.All(Uri.IsHexDigit);
                        Text(cells[i],hash || complete ? value : Compact(value,cells.Length>=8?44:cells.Length>=6?64:150));
                    }
                    table.Add(row);
                }
                if (note is not null) { var paragraph = new XElement(W + "p"); Text(paragraph, note); table.AddAfterSelf(paragraph); }
            }
            void Fields(int index, params string[] values)
            {
                var rows = original[index].Elements(W + "tr").ToArray();
                for (var i = 0; i < rows.Length; i++) Text(rows[i].Elements(W + "tc").Last(), i < values.Length ? values[i] : "분석 결과에 저장된 값 없음");
            }
            void Headers(int index, params string[] names)
            {
                var cells=original[index].Elements(W+"tr").First().Elements(W+"tc").ToArray();
                for(var i=0;i<cells.Length;i++)Text(cells[i],i<names.Length?names[i]:"참고");
            }
            void Layout(int index,string[] names,int[] widths)
            {
                var table=original[index];var grid=table.Element(W+"tblGrid");
                if(grid is not null){grid.RemoveNodes();foreach(var width in widths)grid.Add(new XElement(W+"gridCol",new XAttribute(W+"w",width)));}
                foreach(var row in table.Elements(W+"tr"))
                {
                    var cells=row.Elements(W+"tc").ToArray();foreach(var extra in cells.Skip(names.Length))extra.Remove();
                    for(var i=0;i<Math.Min(cells.Length,widths.Length);i++)
                    {
                        var properties=cells[i].Element(W+"tcPr");if(properties is null){properties=new XElement(W+"tcPr");cells[i].AddFirst(properties);}
                        properties.Elements(W+"tcW").Remove();properties.Elements(W+"gridSpan").Remove();properties.AddFirst(new XElement(W+"tcW",new XAttribute(W+"w",widths[i]),new XAttribute(W+"type","dxa")));
                    }
                }
                Headers(index,names);
            }
            string S(string table, string[] row, string column) => sheets.TryGetValue(table, out var sheet) && Array.IndexOf(sheet.Columns, column) is var i && i >= 0 ? row[i] : "미확인";
            IEnumerable<string[]> Select(string table, params string[] columns) => sheets.TryGetValue(table, out var sheet) ? (sheet.Full ?? sheet.Preview).Select(r => columns.Select(c => S(table, r, c)).ToArray()) : [];
            void SheetRows(int index, string table, params string[] columns) => Rows(index, Select(table, columns), sheets.TryGetValue(table, out var sheet) ? $"전체 {sheet.Count:N0}행: {sheet.File}. 본문은 최대 {PreviewRows}행이며, 생략된 행은 첨부 CSV를 확인하세요." : "현재 스키마에 해당 결과가 저장되지 않았습니다.");
            var flights = data.Flights.Count > 0 ? data.Flights : FlightPresentation.Build(data);
            var sessions = data.Sessions.OrderBy(s => s.Id).ToList(); var result = data.Result;
            var acquisition = string.Join(", ", sessions.Select(s => CasePresentation.SourceName(s.Source)).Distinct());
            var model = string.Join(", ", sessions.Select(s => s.Model).Where(s => s.Length > 0).Distinct());
            var times = sessions.Where(s => s.Start.HasValue && s.End.HasValue).ToArray();
            var range = times.Length == 0 ? "UTC 미확정" : Utc(times.Min(s => s.Start)) + " — " + Utc(times.Max(s => s.End));
            var runRow = sheets["analysis_run"].Preview.Single();
            string Run(string key) => S("analysis_run", runRow, key);
            string Counts(string table) => sheets.TryGetValue(table,out var sheet) ? string.Join("; ",sheet.Preview.Select(r=>string.Join(" / ",r))) + (sheet.Count>PreviewRows ? "; 전체 집계는 "+sheet.File : "") : "현재 결과에 집계 대상 없음";
            Text(original[6], details.CaseName);
            Fields(7, details.CaseName, $"{details.CaseName}-{result.AnalysisRunId}-{stamp:yyyyMMddHHmmss}", Utc(stamp.ToUnixTimeMilliseconds() / 1000d), $"{result.AnalysisRunId} / 엔진 {result.EngineVersion}", string.IsNullOrWhiteSpace(details.Author) ? "작성자 미기재" : details.Author, string.IsNullOrWhiteSpace(details.Organization) ? "소속 미기재" : details.Organization, "CERBERUS Desktop " + Assembly.GetExecutingAssembly().GetName().Version);
            var coverRows=original[7].Elements(W+"tr").ToArray();
            coverRows[3].Remove();
            coverRows[6].Remove();
            Fields(36, details.CaseName, "사건 생성 시각 미저장 · 보고서 생성 " + Utc(stamp.ToUnixTimeMilliseconds() / 1000d), model, string.Join(", ", sessions.GroupBy(s => s.Source).Select(g => $"{CasePresentation.SourceName(g.Key)} {g.Count()}회차")), "Evidence 파일 목록 CSV SHA-256: "+sheets["evidence_files"].Hash);
            Text(original[36].Elements(W+"tr").ElementAt(3).Elements(W+"tc").Last(), inputs.Length > 0
                ? string.Join(", ", inputs.GroupBy(i => i.Source).Select(g => CasePresentation.SourceName(g.Key) + " 입력 " + g.Count() + "건"))
                : "Evidence DB 미연결; 원천별 세션은 2.1 참조");
            Text(original[39], $"Evidence DB에 등록된 입력 {inputs.Length}건을 모두 표시합니다. SHA-256은 원본 입력의 등록값이며 폴더처럼 입력 해시가 없는 경우 파일별 등록값을 구분합니다. 전체 파일 목록은 data/evidence_files.csv에 있습니다.");
            Text(original[40], "표 1-2. 분석 대상 입력 증거");
            // Replace vertical input forms with an expandable inventory table.
            var inputTable = new XElement(original[55]);
            original[41].ReplaceWith(inputTable); original[41] = inputTable;
            Layout(41, ["입력명", "자료 형식", "대상 기기명", "원본 경로", "SHA-256"], [1500,1100,1500,3138,2400]);
            var inputRows = inputs.Select(i =>
            {
                var files = evidence.Where(f => f.InputId == i.Id && f.Sha256.Length == 64).ToArray();
                var hash = i.Sha256.Length == 64 ? i.Sha256 : files.Length > 0
                    ? $"입력 단위 해시 미등록; 파일별 SHA-256 {files.Length}건은 data/evidence_files.csv 참조"
                    : "입력·파일 SHA-256 미등록";
                return new[] { i.Name, i.Format, i.Model, i.OriginalUri, hash };
            }).ToArray();
            Rows(41, inputRows.Length > 0 ? inputRows : [new[] { Path.GetFileName(result.AnalysisDatabase), "SQLite Analysis DB (증거 입력 아님)", model,
                result.AnalysisDatabase, "분석 DB SHA-256: " + Hash(result.AnalysisDatabase) }], all: true, complete: true);
            original[42].Remove(); original[43].Remove(); original[44].Remove();
            Fields(47, $"Analysis 실행 {result.AnalysisRunId}: {sessions.Count}회차 / {result.RecordCount:N0}개 기록", Utc(Run("started_utc_s")) + " — " + Utc(Run("finished_utc_s")), acquisition, "저장된 판정과 연결 근거만 표시. 단독 출처·미확인 시각·누락 근거는 확정하지 않음.");
            var tracking = sheets.TryGetValue("tracking_observations", out var trackingSheet) && trackingSheet.Count > 0
                ? string.Join("; ", (trackingSheet.Full ?? trackingSheet.Preview).Take(5).Select(r => CasePresentation.SourceName(r[0]) + " " + r[1] + "=" + r[2] + " " + r[3] + "건 (" + r[4] + ")")) + (trackingSheet.Count > 5 ? $"; 전체 {trackingSheet.Count}종 상태값은 CSV 참조" : "")
                : "추적·대상 탐지 상태 기록 없음";
            Fields(50, $"{sessions.Count}세션 · {range}", $"원천별 관측시간 합계 {sessions.Sum(s => s.Duration ?? 0):N1}초 (원천 간 중복 포함)",
                tracking + ". 상태값만으로 AI 추적 실행이나 수행 시간을 판정하지 않습니다. 상세 관측은 tracking_observations.csv(제공 시) 참조.", "", "엔진 판정은 data/action.csv 참조",
                $"미확정 판정 또는 누락 연결 {sheets["unresolved_actions"].Count:N0}동작", Counts("session_link_counts"));
            var summaryRows = original[50].Elements(W+"tr").ToArray();
            Text(summaryRows[2].Elements(W+"tc").First(), "추적 상태 관측");
            summaryRows[3].Remove();
            Layout(55, ["세션", "기기", "일치 근거 / 상태", "시작 (UTC)", "종료 (UTC)"], [700,1300,3338,2150,2150]);
            var links = sheets.TryGetValue("session_link", out var linkSheet) ? linkSheet.Full ?? linkSheet.Preview : [];
            var parents = sessions.ToDictionary(s => s.Id, s => s.Id);
            long Root(long id) { while (parents[id] != id) id = parents[id]; return id; }
            foreach (var link in links.Where(l => S("session_link", l, "state") == "linked"))
                if (long.TryParse(S("session_link", link, "aircraft_session_id"), out var aircraft) && long.TryParse(S("session_link", link, "device_session_id"), out var device) && parents.ContainsKey(aircraft) && parents.ContainsKey(device))
                { var a = Root(aircraft); var d = Root(device); parents[Math.Max(a,d)] = Math.Min(a,d); }
            var sessionRows = new List<string[]>();
            foreach (var group in sessions.GroupBy(s => Root(s.Id)).OrderBy(g => g.Key))
            {
                var first = true;
                foreach (var session in group.OrderBy(s => s.Source == "aircraft" ? 0 : 1).ThenBy(s => s.Id))
                {
                    var basis = links.Where(l => S("session_link", l, "aircraft_session_id") == session.Id.ToString() || S("session_link", l, "device_session_id") == session.Id.ToString())
                        .Select(l => S("session_link", l, "state") + ": " + Compact(S("session_link", l, "matched"), 160)).Distinct();
                    sessionRows.Add([first ? group.Key.ToString() : "", CasePresentation.SourceName(session.Source) + " (#" + session.Id + ")", string.Join("; ", basis.DefaultIfEmpty("연결 근거 없음; 독립 세션")), Utc(session.Start), Utc(session.End)]);
                    first = false;
                }
            }
            Rows(55, sessionRows, "세션 번호 오름차순입니다. linked(동일 비행 연결 확정)인 기체·단말만 같은 세션으로 묶습니다. 시각이 같아도 pending(근거 부족으로 보류)·unlinked(연결되지 않음)는 별도 표시합니다. 원천별 원래 세션 ID는 기기 열의 #번호이며 전체 값은 data/flight_session.csv에 있습니다.", all: true, complete: true);
            Text(original[54], "표 2-1. 원천별 비행 세션과 연결 근거");
            Text(original[56], "결과 상태: user_request는 사용자 요청 근거, aircraft_internal은 기체 내부 동작 근거, undetermined는 판정 근거 부족입니다. 관측 없음은 동작이 없었다는 뜻이 아닙니다.");
            original[57].Remove(); original[58].Remove();
            Layout(62,["회차","원본 상대시각","분석 UTC 구간","시각 상태","근거 / 상대시계"],[600,1900,2500,1100,3538]);
            Rows(62, Select("flight_session", "session_id", "start_raw", "end_raw", "start_utc_s", "end_utc_s", "time_status", "rel_clock", "boundary").Select(r =>new[]{r[0],r[1]+" — "+r[2],Utc(r[3])+" — "+Utc(r[4]),r[5],Compact(r[7],65)+" / clock="+Compact(r[6],24)}), "원본 값은 변환하지 않고 보존합니다. 절대시각은 UTC만 사용하며 시차를 다시 적용하지 않습니다. 전체 시계 식별값·근거: data/flight_session.csv, data/session_link.csv.");
            Text(original[63], "이 표는 원본 시계의 특정 값이 어느 UTC에 대응하는지 기록한 변환 근거입니다. 비행 시작·종료 시각 목록은 표 2-3입니다.");
            Text(original[64], "표 2-4. UTC 산정에 사용된 원본 시각과 대응 기준");
            Headers(65, "기준 종류", "산정 방법", "원천", "원본 기준값", "대응 UTC", "정렬 차이 (초)", "근거 기록");
            Rows(65,Select("time_basis","basis_kind","method","source_type","ref_raw","ref_utc_s","offset_s","basis_records").Select(r=>{r[4]=Utc(r[4]);return r;}),"power_on은 전원 인가 기준, clock_align은 시계 간 정렬 기준입니다. 원본 기준값과 대응 UTC, 정렬 차이(초), 근거 기록을 함께 표시합니다. 정렬 차이는 이미 반영된 저장값이며 보고서에서 다시 적용하지 않습니다. 전체 원문: data/time_basis.csv.", all: true, complete: true);
            var positions = flights.SelectMany(f => f.Samples).SelectMany(p => p).ToArray();
            string Endpoint(string column) => string.Join("; ", Select("flight_session", "session_id", column).Where(r => r[1] != "미확인").Select(r => "세션 " + r[0] + ": R-" + r[1]).DefaultIfEmpty("판정 기록 미저장"));
            Fields(70, string.Join(", ", sessions.Select(s => s.PositionKind).Where(k => !string.IsNullOrEmpty(k)).Distinct()),
                Endpoint("takeoff_record_id"), Endpoint("landing_record_id"),
                positions.Length > 0 ? $"GNSS 경도 {positions.Min(p => p.Longitude):F7}~{positions.Max(p => p.Longitude):F7}, 위도 {positions.Min(p => p.Latitude):F7}~{positions.Max(p => p.Latitude):F7}" : "유효 GNSS 좌표 없음",
                "높이 기준은 data/norm_record.csv의 height_ref, height_basis_ref 참조",
                $"GNSS {positions.Length:N0}표본, 궤적 {flights.Count}세션", "제외·단절 사유는 data/norm_record.csv의 pos_status, break_before, segment_no 참조");
            Text(original[73].Elements(W + "tr").First().Elements(W + "tc").First(), "궤적 좌표와 고도: data/norm_record.csv. 유효한 segment_no별로 분리해서 확인하며 단절 구간을 연결하지 않습니다. 화면의 비행 궤적에서 시각화할 수 있습니다.");
            var figureCell = original[73].Elements(W+"tr").First().Elements(W+"tc").First();
            var figureAnchor = original[73];
            foreach (var flight in flights.Where(f => f.Samples.SelectMany(s => s).Any()).OrderBy(f => f.SessionId))
            {
                var figure = new XElement(original[73]);
                figureAnchor.AddAfterSelf(figure); figureAnchor = figure;
                var cell = figure.Elements(W+"tr").First().Elements(W+"tc").First();
                Text(cell, "");
                var caption = new XElement(W + "p");
                Text(caption, $"세션 {flight.SessionId}: {CasePresentation.SourceName(flight.Source)} · {flight.Model}");
                cell.Add(caption);
                using(var image=archive.CreateEntry($"word/media/cerberus-track-{flight.SessionId}.png").Open())image.Write(ReportTrackFigure.Render(flight));
                cell.Add(XElement.Parse($"""
                    <w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:r><w:drawing>
                    <wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
                    <wp:extent cx="5303520" cy="2828544"/><wp:docPr id="{9001 + flight.SessionId}" name="GNSS 관측 궤적 {flight.SessionId}" descr="저장된 구간과 고도 기준을 유지한 세션 궤적"/>
                    <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="cerberus-track.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rIdCerberusTrack{flight.SessionId}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="5303520" cy="2828544"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>
                    </wp:inline></w:drawing></w:r></w:p>
                    """));
                XNamespace rel="http://schemas.openxmlformats.org/package/2006/relationships";
                var relationships=archive.GetEntry("word/_rels/document.xml.rels")!;XDocument rels;using(var input=relationships.Open())rels=XDocument.Load(input);
                rels.Root!.Add(new XElement(rel+"Relationship",new XAttribute("Id",$"rIdCerberusTrack{flight.SessionId}"),new XAttribute("Type","http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"),new XAttribute("Target",$"media/cerberus-track-{flight.SessionId}.png")));
                relationships.Delete();using(var output=archive.CreateEntry("word/_rels/document.xml.rels").Open())rels.Save(output);
                XNamespace ct="http://schemas.openxmlformats.org/package/2006/content-types";var types=archive.GetEntry("[Content_Types].xml")!;XDocument content;using(var input=types.Open())content=XDocument.Load(input);
                if(!content.Root!.Elements(ct+"Default").Any(e=>(string?)e.Attribute("Extension")=="png"))content.Root.Add(new XElement(ct+"Default",new XAttribute("Extension","png"),new XAttribute("ContentType","image/png")));
                types.Delete();using(var output=archive.CreateEntry("[Content_Types].xml").Open())content.Save(output);
            }
            if (flights.Any(f => f.Samples.SelectMany(s => s).Any())) original[73].Remove();
            else Text(figureCell, "그릴 수 있는 GNSS 좌표가 없습니다. 원천별 위치 상태와 제외 사유는 data/norm_record.csv에서 확인할 수 있습니다.");
            Headers(76,"회차","근거","시각(UTC)","단절 사유");
            SheetRows(76,"track_breaks","회차","근거","시각(UTC)","단절 사유");
            SheetRows(81, "events_utc", "시각(UTC)", "원천", "종류", "기능명", "원본 값", "동작", "근거");
            Headers(85,"종류","마스킹 식별값","관측 원천","회차","관측 기록 수","대표 근거");
            SheetRows(85, "identities", "종류", "마스킹 식별값", "원천", "회차", "관측 기록 수", "대표 근거");
            Rows(89,Select("action","action_id","session_id","function_name","exec_from_utc_s","request_verdict","execute_verdict","reason","link_state","acquisition","rule_id").Select(r=>{var raw=sheets["action"].Preview.First(a=>S("action",a,"action_id")==r[0]);r[3]=Utc(r[3])+" — "+Utc(S("action",raw,"exec_to_utc_s"));return r;}),"전체 동작·판정: data/action.csv. 실행 구간은 UTC, 판정은 엔진 저장값 원문입니다. 적용 규칙 버전은 analysis_run.rule_versions에 있습니다.");
            Text(original[91],"표 2-10. 동작 사유별 건수 (엔진 저장 사유 원문)");
            SheetRows(92,"action_reasons","reason","count");
            Fields(97, $"전체 {result.ActionCount:N0}동작 (data/action.csv)", "request_verdict / execute_verdict / reason 저장값", "link_keys 저장값 (action.csv)", "confirmed_facts 저장값 (action.csv)", "missing_links 저장값 (action.csv)", "exec_from_utc_s / exec_to_utc_s / end_kind", "movement 저장값만 사용; 근거 없는 거리 계산 없음", "position_gap 저장값 (action.csv)");
            Layout(100,["동작","단계","원천","시각(UTC)","원문 값","연결 근거","기록","근거"],[500,1000,800,2100,2100,1700,700,738]);
            SheetRows(100, "action_steps", "동작", "단계", "원천", "시각(UTC)", "원문 값", "연결 근거", "기록", "근거");
            Rows(104, new[] {
                new[]{"비행 세션 식별",$"{sessions.Count}회차; 연결 근거는 session_link.csv","2.1"},
                new[]{"시각 재구성",$"UTC 관측 회차 {times.Length}, UTC 미확정 회차 {sessions.Count-times.Length}; {range}","2.2"},
                new[]{"비행 경로 재구성",$"GNSS 화면 궤적 {flights.Count}회차; 좌표·높이 기준은 저장값 유지","2.3"},
                new[]{"비행 중 사건 분석",$"{result.EventCount:N0}개 사건 기록 (실제 사건 횟수와 다름); "+Counts("event_counts"),"2.4"},
                new[]{"사용자·장치 귀속 분석","마스킹 식별값과 해시를 identity.csv로 제공; 실제 사용자 신원으로 단정하지 않음","2.5"},
                new[]{"제어 주체 판별",$"{result.ActionCount:N0}동작의 요청·실행 판정을 원문으로 보존","2.6"},
                new[]{"동작 수행 과정 재구성","단계별 event와 action의 연결값을 제공; 누락 연결을 성공으로 간주하지 않음","2.7"}
            });
            Rows(107, sessions.Where(s => !s.Start.HasValue || !s.End.HasValue).Take(4).Select(s => new[]{"UTC 미확정", "회차 "+s.Id, "상대시계 "+Compact(s.Clock??"없음",32)+" · 절대시각 근거 미저장", "2.2"})
                .Concat(Select("unresolved_actions","action_id","session_id","missing_links").Take(6).Select(r=>new[]{"판정 또는 연결 미확정","동작 "+r[0]+" / 회차 "+r[1],r[2],"2.6"}))
                .Concat(new[]{new[]{"근거 미연결", "원본 추적", string.IsNullOrEmpty(result.CommonDatabase) ? "Common DB 미연결" : evidence.Length==0 ? "Evidence DB 미연결" : "원본 파일 접근 여부는 별도 확인", "부록 A"}}), "전체 누락 연결: action.csv missing_links, session_link.csv mismatched, norm_record.csv time_status.");
            Headers(110,"연결 번호","기체 회차","단말 회차","연결 상태","불일치 근거 원문");
            SheetRows(110, "source_mismatches", "link_id", "aircraft_session_id", "device_session_id", "state", "mismatched");
            Layout(114,["근거","Evidence 원본 URI / 논리 경로","SHA-256(Evidence)","Common 기록 위치"],[700,3500,2800,2638]);
            var origins=Select("original_records","근거 번호","원본 경로(Evidence)","파일 경로(Evidence)","SHA-256(Evidence)","기록 위치(Common)");
            Rows(114,origins.Take(evidence.Length==0?1:PreviewRows).Select(r=>new[]{r[0],r[1]+" / "+r[2],r[3],r[4]}),$"전체 {sheets["original_records"].Count:N0}행의 source_record_id·입력 ID·파일 경로·위치: data/original_records.csv. 본문은 연결된 원본만 요약하고 근거가 없으면 그 사유를 표시합니다.");
            Rows(117, new[]{new[]{"분석",runRow[Array.IndexOf(sheets["analysis_run"].Columns,"analysis_run_id")],$"선택한 실행 {result.AnalysisRunId}",Run("status"),result.RecordCount.ToString(),result.EngineVersion+" / "+Run("rule_versions"),Utc(Run("started_utc_s")),Utc(Run("finished_utc_s"))},new[]{"보고서 저장",result.AnalysisRunId.ToString(),"Analysis DB SHA-256: "+Hash(result.AnalysisDatabase),"읽기 전용 내보내기",sheets.Count.ToString(),"CERBERUS report-1",Utc(stamp.ToUnixTimeMilliseconds()/1000d),"manifest.json 참조"}}, "입력 등록·파싱 이력은 Analysis DB만으로 복원하지 않습니다. Evidence file access_state와 hash_status는 evidence_files.csv에 보존합니다.");
            Rows(120, evidence.Where(f=>f.Access!="READY").Take(PreviewRows).Select(f=>new[]{f.LogicalPath,f.Kind,f.Access,"Evidence DB 저장 상태; 제외 여부는 원문 처리 이력과 함께 확인"}), "상태가 READY가 아닌 파일을 표시합니다. 상태만으로 파싱 실패라고 단정하지 않습니다. 전체: data/evidence_files.csv.");
            Rows(123, sheets.Values.Select(s=>new[]{s.File,$"전체 {s.Count:N0}행",s.Hash}), "전체 첨부 파일 목록과 SHA-256: manifest.json.");
            Text(original[68],"아래 표는 사건 전체의 위치 기록 요약입니다. 회차별 세부 범위는 flight_session.csv의 bounds와 norm_record.csv를 확인하세요.");
            Text(original[79],"선택한 분석 실행의 사건 기록을 UTC 시각순으로 표시합니다. 원본의 기능명·값을 보존하며 상대시각만 있는 기록은 별도 표시합니다.");
            Text(original[95],"동작 정보와 단계 기록을 아래에 요약합니다. event.action_id와 action.action_id로 전체 CSV의 동작별 기록을 연결할 수 있습니다.");
            Text(original[69],"표 2-5. 사건 전체 위치 요약");Text(original[72],"그림 2-1. 궤적 확인 자료");Text(original[75],"표 2-6. 궤적 단절 근거");Text(original[80],"표 2-7. 사건 기록");Text(original[96],"표 2-11. 동작 정보 요약");Text(original[99],"표 2-12. 동작 단계 기록");
            // Keep a readable contents list without stale page numbers or automatic field prompts.
            foreach(var paragraph in original.Skip(10).Take(22))
            {
                var title=string.Concat(paragraph.Descendants(W+"t").Select(t=>t.Value));
                Text(paragraph,System.Text.RegularExpressions.Regex.Replace(title,@"\d+$",""));
            }
            foreach(var t in body.Descendants(W+"t"))t.Value=t.Value.Replace("KST (UTC)","UTC").Replace("KST","UTC").Replace("YYYY-MM-DD HH:MM:SS UTC","UTC 미확정");
            foreach(var header in archive.Entries.Where(e=>e.FullName.StartsWith("word/header",StringComparison.Ordinal)&&e.FullName.EndsWith(".xml",StringComparison.Ordinal)).ToArray())
            {
                XDocument doc;using(var input=header.Open())doc=XDocument.Load(input);
                foreach(var paragraph in doc.Descendants(W+"p").Where(p=>string.Concat(p.Descendants(W+"t").Select(t=>t.Value)).Contains("사건명")))Text(paragraph,details.CaseName+" · 분석 실행 #"+result.AnalysisRunId);
                var name=header.FullName;header.Delete();using var output=archive.CreateEntry(name).Open();doc.Save(output);
            }
            foreach (var height in body.Descendants(W + "trHeight").ToArray()) height.Remove();
            part.Delete(); using(var output=archive.CreateEntry("word/document.xml").Open())xml.Save(output);
            var settings=archive.GetEntry("word/settings.xml"); if(settings is not null){XDocument doc;using(var input=settings.Open())doc=XDocument.Load(input);doc.Root!.Elements(W+"updateFields").Remove();doc.Root.Add(new XElement(W+"updateFields",new XAttribute(W+"val","false")));settings.Delete();using var output=archive.CreateEntry("word/settings.xml").Open();doc.Save(output);}
            // Apply explicit black to template styles and generated text, including headers and footers.
            foreach (var entry in archive.Entries.Where(e => e.FullName.StartsWith("word/", StringComparison.Ordinal)
                && e.FullName.EndsWith(".xml", StringComparison.Ordinal)).ToArray())
            {
                XDocument document;
                using (var input = entry.Open()) document = XDocument.Load(input);
                foreach (var color in document.Descendants(W + "color"))
                {
                    color.RemoveAttributes();
                    color.SetAttributeValue(W + "val", "000000");
                }
                foreach (var run in document.Descendants(W + "r"))
                {
                    var properties = run.Element(W + "rPr");
                    if (properties is null) { properties = new XElement(W + "rPr"); run.AddFirst(properties); }
                    if (properties.Element(W + "color") is null)
                        properties.Add(new XElement(W + "color", new XAttribute(W + "val", "000000")));
                }
                foreach (var paragraph in document.Descendants(W + "p"))
                {
                    var tableText = paragraph.Ancestors(W + "tc").Any();
                    var style = (string?)paragraph.Element(W + "pPr")?.Element(W + "pStyle")?.Attribute(W + "val") ?? "";
                    var heading = style.Contains("Heading", StringComparison.OrdinalIgnoreCase) || style is "Title" or "Subtitle" or "1" or "2" or "3" or "21"
                        || paragraph.Parent?.Name == W + "body" && new[] { "드론 포렌식 분석 보고서", details.CaseName, "목차" }.Contains(string.Concat(paragraph.Descendants(W + "t").Select(t => t.Value)));
                    if (!tableText && heading) continue;
                    var paragraphProperties = paragraph.Element(W + "pPr");
                    if (paragraphProperties is null) { paragraphProperties = new XElement(W + "pPr"); paragraph.AddFirst(paragraphProperties); }
                    paragraphProperties.Elements(W + "spacing").Remove();
                    paragraphProperties.Add(new XElement(W + "spacing", new XAttribute(W + "before", tableText ? "20" : "60"), new XAttribute(W + "after", tableText ? "20" : "60"), new XAttribute(W + "line", "260"), new XAttribute(W + "lineRule", "auto")));
                    foreach (var run in paragraph.Elements(W + "r"))
                    {
                        var properties = run.Element(W + "rPr")!;
                        properties.Elements(W + "sz").Remove(); properties.Elements(W + "szCs").Remove();
                        properties.Add(new XElement(W + "sz", new XAttribute(W + "val", tableText ? "18" : "20")),
                            new XElement(W + "szCs", new XAttribute(W + "val", tableText ? "18" : "20")));
                    }
                }
                var name = entry.FullName;
                entry.Delete();
                using var output = archive.CreateEntry(name).Open();
                document.Save(output);
            }
            var core=archive.GetEntry("docProps/core.xml");
            if(core is not null)
            {
                XDocument props;using(var input=core.Open())props=XDocument.Load(input);
                XNamespace dc="http://purl.org/dc/elements/1.1/";XNamespace cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties";
                props.Root!.SetElementValue(dc+"title",details.CaseName+" · 드론 포렌식 분석 보고서");
                props.Root.SetElementValue(dc+"creator",string.IsNullOrWhiteSpace(details.Author)?"CERBERUS":details.Author);props.Root.SetElementValue(cp+"lastModifiedBy","CERBERUS");
                XNamespace dt="http://purl.org/dc/terms/";XNamespace xsi="http://www.w3.org/2001/XMLSchema-instance";
                foreach(var key in new[]{"created","modified"})props.Root.SetElementValue(dt+key,stamp.UtcDateTime.ToString("yyyy-MM-ddTHH:mm:ssZ",CultureInfo.InvariantCulture));
                foreach(var time in props.Root.Elements().Where(e=>e.Name==dt+"created"||e.Name==dt+"modified"))time.SetAttributeValue(xsi+"type","dcterms:W3CDTF");
                core.Delete();using var output=archive.CreateEntry("docProps/core.xml").Open();props.Save(output);
            }
        }
        return memory.ToArray();
    }
}
