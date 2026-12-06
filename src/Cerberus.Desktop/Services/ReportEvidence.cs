using System.IO;
using System.Text.Json;
using Microsoft.Data.Sqlite;

namespace Cerberus.Desktop.Services;

public sealed record ReportEvidenceFile(string InputId, string FileId, string Source, string OriginalUri,
    string LogicalPath, string Sha256, string HashStatus, string Kind, string Access, string AcquiredUtc,
    string InputSha256, string Metadata);

public sealed record ReportEvidenceInput(string Id, string Name, string Format, string Model, string Source, string OriginalUri, string Sha256);

// Paths and registered hashes come from Evidence, never from a relocated working copy.
public static class ReportEvidence
{
    public static ExternalEvidenceLink[] Links(CasePresentation data) => data.EvidenceLinks
        .Concat(data.Result.Sources.Select(s => new ExternalEvidenceLink(s.InputSourceId, s.Database, s.Key)))
        .DistinctBy(l => l.InputSourceId.Replace("-", "").ToLowerInvariant()).ToArray();

    public static IEnumerable<ReportEvidenceFile> Read(CasePresentation data)
    {
        foreach (var link in Links(data))
        {
            using var db = AnalysisResultReader.Open(link.EvidenceDatabase);
            using var command = db.CreateCommand();
            command.CommandText = """
                SELECT lower(hex(i.input_source_id)),lower(hex(f.file_entry_id)),i.original_uri,
                       f.logical_path,f.sha256,f.hash_status,f.entry_type,f.access_state,
                       i.acquired_at,i.source_sha256,i.source_metadata
                FROM file_entry f JOIN input_source i USING(input_source_id)
                WHERE lower(hex(i.input_source_id))=$input ORDER BY f.logical_path,f.file_entry_id
                """;
            command.Parameters.AddWithValue("$input", link.InputSourceId.Replace("-", "").ToLowerInvariant());
            using var rows = command.ExecuteReader();
            string S(int i) => rows.IsDBNull(i) ? "" : rows.GetValue(i).ToString()!;
            while (rows.Read()) yield return new(S(0), S(1), link.RootKey, S(2), S(3), S(4), S(5), S(6), S(7), S(8), S(9), S(10));
        }
    }

    public static ReportEvidenceInput[] ReadInputs(CasePresentation data)
    {
        var inputs = new List<ReportEvidenceInput>();
        foreach (var link in Links(data))
        {
            using var db = AnalysisResultReader.Open(link.EvidenceDatabase);
            using var command = db.CreateCommand();
            command.CommandText = "SELECT original_uri,source_sha256,source_metadata FROM input_source WHERE lower(hex(input_source_id))=$input";
            command.Parameters.AddWithValue("$input", link.InputSourceId.Replace("-", "").ToLowerInvariant());
            using var row = command.ExecuteReader();
            if (!row.Read()) continue;
            var uri = row.IsDBNull(0) ? "원본 경로 미등록" : row.GetString(0);
            var hash = row.IsDBNull(1) ? "" : row.GetString(1);
            var metadata = row.IsDBNull(2) ? "{}" : row.GetString(2);
            string Meta(string key)
            {
                try { using var json = JsonDocument.Parse(metadata); return json.RootElement.ValueKind == JsonValueKind.Object && json.RootElement.TryGetProperty(key, out var value) ? value.ToString() : ""; }
                catch (JsonException) { return ""; }
            }
            var name = Meta("display_name");
            if (name.Length == 0) name = uri.Split('/', '\\').LastOrDefault(s => s.Length > 0) ?? link.InputSourceId;
            var format = Meta("input_format");
            format = format switch { "fs" => "폴더", "file" => "파일", "zip" => "ZIP 압축파일", "tar" => "TAR 압축파일", "img" => "디스크 이미지", "" => "Evidence 자료 형식 미등록", _ => format };
            var model = Meta("aircraft_model");
            if (model.Length == 0)
            {
                var models = data.Sessions.Where(s => s.Source == link.RootKey).Select(s => s.Model).Where(s => s.Length > 0).Distinct().ToArray();
                model = models.Length == 1 ? models[0] + " (동일 원천의 분석 결과)" : "대상 기기명 미등록";
            }
            inputs.Add(new(link.InputSourceId.Replace("-", "").ToLowerInvariant(), name, format, model, link.RootKey, uri, hash));
        }
        return inputs.OrderBy(i => i.Id, StringComparer.Ordinal).ToArray();
    }

    public static ReportEvidenceFile? Find(CasePresentation data, string displayPath)
    {
        var links=Links(data).ToDictionary(l=>l.InputSourceId.Replace("-", "").ToLowerInvariant());
        foreach(var file in Read(data))
            if(links.TryGetValue(file.InputId,out var link) && link.RootKey + "/" + SourceLocator.RelativePath(file.LogicalPath, link.LogicalPrefix, displayOnly:true)==displayPath)return file;
        return null;
    }
}
