using System.IO;
using Microsoft.Data.Sqlite;

namespace Cerberus.Desktop.Services;

public sealed record ReportEvidenceFile(string InputId, string FileId, string Source, string OriginalUri,
    string LogicalPath, string Sha256, string HashStatus, string Kind, string Access, string AcquiredUtc,
    string InputSha256, string Metadata);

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

    public static ReportEvidenceFile? Find(CasePresentation data, string displayPath)
    {
        var links=Links(data).ToDictionary(l=>l.InputSourceId.Replace("-", "").ToLowerInvariant());
        foreach(var file in Read(data))
            if(links.TryGetValue(file.InputId,out var link) && link.RootKey + "/" + SourceLocator.RelativePath(file.LogicalPath, link.LogicalPrefix, displayOnly:true)==displayPath)return file;
        return null;
    }
}
