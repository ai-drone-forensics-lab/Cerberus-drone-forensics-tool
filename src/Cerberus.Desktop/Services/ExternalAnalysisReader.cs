using System.IO;
using System.Text.Json;
using System.Security.Cryptography;
using Cerberus.EngineClient;

namespace Cerberus.Desktop.Services;

// External results are inspected read-only, without claiming a Desktop evidence intake occurred.
public sealed record ExternalEvidenceLink(string InputSourceId, string EvidenceDatabase, string RootKey, string LogicalPrefix = "");
public sealed record ExternalAnalysisManifest(string CommonDatabase, string AnalysisDatabase, long AnalysisRunId,
    string CommonSha256, string AnalysisSha256, string EngineVersion, string Manufacturer, string Model,
    string Provenance, long? SelectedSessionId = null, Dictionary<string, string>? SourceFolders = null, ExternalEvidenceLink[]? EvidenceLinks = null);

public static class ExternalAnalysisReader
{
    public static (ExternalAnalysisManifest Manifest, DesktopRunResult Result) Open(string path)
    {
        path = Path.GetFullPath(path);
        if (Directory.Exists(path))
        {
            var saved = Path.Combine(path, "external-analysis.json");
            path = File.Exists(saved) ? saved : Path.Combine(path, "analysis.sqlite3");
        }
        var manifest = Path.GetExtension(path).Equals(".json", StringComparison.OrdinalIgnoreCase)
            ? JsonSerializer.Deserialize<ExternalAnalysisManifest>(File.ReadAllText(path), DesktopEngineClient.Json)
                ?? throw new InvalidDataException("외부 분석 결과 정보가 비어 있습니다.")
            : Discover(path);
        if (string.IsNullOrWhiteSpace(manifest.Provenance) || manifest.CommonSha256.Length != 64 || manifest.AnalysisSha256.Length != 64)
            throw new InvalidDataException("외부 분석 결과의 출처와 SHA-256이 필요합니다.");
        var parent = Path.GetDirectoryName(Path.GetFullPath(path))!;
        var common = Path.GetFullPath(manifest.CommonDatabase, parent);
        var analysis = Path.GetFullPath(manifest.AnalysisDatabase, parent);
        var sources = new Dictionary<string, string>();
        foreach (var (key, folder) in manifest.SourceFolders ?? [])
        {
            if (key is not ("aircraft" or "android" or "ios") && !(key=="aircraft-sd"&&manifest.Manufacturer=="Potensic"&&manifest.Model=="ATOM 2")) throw new InvalidDataException("증거 입력 키는 aircraft, android, ios 및 Atom2의 aircraft-sd만 가능합니다.");
            var resolved = Path.GetFullPath(folder, parent);
            if (!Directory.Exists(resolved) && !File.Exists(resolved)) throw new FileNotFoundException($"증거 입력을 찾을 수 없습니다: {resolved}");
            sources.Add(key, resolved);
        }
        var links = new List<ExternalEvidenceLink>();
        foreach (var link in manifest.EvidenceLinks ?? [])
        {
            if (!Guid.TryParse(link.InputSourceId, out _) || (link.RootKey is not ("aircraft" or "android" or "ios") && !(link.RootKey=="aircraft-sd"&&manifest.Manufacturer=="Potensic"&&manifest.Model=="ATOM 2")))
                throw new InvalidDataException("evidenceLinks에는 유효한 inputSourceId와 aircraft/android/ios 또는 Atom2 aircraft-sd rootKey가 필요합니다.");
            var inventory = Path.GetFullPath(link.EvidenceDatabase, parent);
            using var evidence = AnalysisResultReader.Open(inventory); using var probe = evidence.CreateCommand();
            probe.CommandText = "SELECT count(*) FROM file_entry WHERE lower(hex(input_source_id))=$input";
            probe.Parameters.AddWithValue("$input", link.InputSourceId.Replace("-", "").ToLowerInvariant());
            if (Convert.ToInt64(probe.ExecuteScalar()) == 0) throw new InvalidDataException("Evidence DB에 지정한 입력의 파일 목록이 없습니다.");
            links.Add(link with { EvidenceDatabase = inventory });
        }
        manifest = manifest with { EvidenceLinks = links.ToArray(), CommonDatabase = common, AnalysisDatabase = analysis, SourceFolders = sources };
        AnalysisResultReader.ValidateSchema(analysis);
        using var db = AnalysisResultReader.Open(analysis);
        using var query = db.CreateCommand();
        query.Parameters.AddWithValue("$run", manifest.AnalysisRunId);
        long Count(string sql) { query.CommandText = sql; return Convert.ToInt64(query.ExecuteScalar()); }
        var records = Count("SELECT count(*) FROM norm_record WHERE analysis_run_id=$run");
        var sessions = Count("SELECT count(*) FROM flight_session WHERE analysis_run_id=$run");
        var events = Count("SELECT count(*) FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run");
        var actions = Count("SELECT count(*) FROM action WHERE action_id IN (SELECT e.action_id FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run) OR session_id IN (SELECT session_id FROM flight_session WHERE analysis_run_id=$run)");
        query.CommandText = "SELECT min(utc_s),max(coalesce(end_utc_s,utc_s)) FROM norm_record WHERE analysis_run_id=$run";
        double? start, end;
        using (var rows = query.ExecuteReader()) { rows.Read(); start = rows.IsDBNull(0) ? null : rows.GetDouble(0); end = rows.IsDBNull(1) ? null : rows.GetDouble(1); }
        var result = new DesktopRunResult("외부 분석 · " + manifest.AnalysisSha256[..8], parent, common, analysis,
            manifest.AnalysisRunId, manifest.EngineVersion, records, sessions, events, actions, start, end, [], false,
            manifest.AnalysisSha256, manifest.CommonSha256);
        AnalysisResultReader.Validate(result);
        return (manifest, result);
    }
    private static ExternalAnalysisManifest Discover(string analysis)
    {
        if (!File.Exists(analysis)) throw new FileNotFoundException("analysis.sqlite3 파일 또는 분석 결과 JSON을 선택하세요.", analysis);
        var common = Path.Combine(Path.GetDirectoryName(analysis)!, "common.sqlite3");
        if (!File.Exists(common)) throw new FileNotFoundException("같은 폴더에 분석에 사용한 common.sqlite3가 필요합니다. 별도 경로는 external-analysis.json에 지정하세요.", common);
        AnalysisResultReader.ValidateSchema(analysis);
        using var db = AnalysisResultReader.Open(analysis); using var query = db.CreateCommand();
        query.CommandText = "SELECT analysis_run_id,engine_version FROM analysis_run WHERE status='done' ORDER BY analysis_run_id DESC LIMIT 1";
        long run; string version;
        using (var row = query.ExecuteReader())
        {
            if (!row.Read()) throw new InvalidDataException("완료된 Analysis 실행이 없습니다.");
            run = row.GetInt64(0); version = row.GetString(1);
        }
        query.CommandText = "SELECT DISTINCT model FROM flight_session WHERE analysis_run_id=$run AND model IS NOT NULL AND model<>''";
        query.Parameters.AddWithValue("$run", run);
        var models = new List<string>(); using (var rows = query.ExecuteReader()) while (rows.Read()) models.Add(rows.GetString(0));
        static string Hash(string file) { using var stream = File.OpenRead(file); return Convert.ToHexString(SHA256.HashData(stream)); }
        return new(common, analysis, run, Hash(common), Hash(analysis), version, "", string.Join(" · ", models), "Operator-selected local Analysis/Common pair");
    }

}
