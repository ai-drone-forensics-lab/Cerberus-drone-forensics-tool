using System.Text.Json;
using Microsoft.Data.Sqlite;

namespace Cerberus.Desktop.Services;

public sealed record FlightPoint(double Sec, double Longitude, double Latitude, double? Alt, long RecordId, long Segment, string? HeightRef, string? BreakBefore = null, string? SourceRecordId = null);
public sealed record FlightCard(string Id, string Date, string StartTime, string EndTime, string Duration, string Altitude,
    string Distance, string Model, string Source, double[] Center, double[][][] Coordinates, FlightPoint[][] Samples,
    double BaseTime, bool Utc, double DurationSeconds, string HeightBasis, long SessionId);

public static class FlightPresentation
{
    public static IReadOnlyList<FlightCard> Build(CasePresentation data)
    {
        var cards = new List<FlightCard>();
        using var db = AnalysisResultReader.Open(data.Result.AnalysisDatabase);
        var selectedRecords = new HashSet<string>();
        using (var selected = db.CreateCommand())
        {
            selected.CommandText = "SELECT source_record_id FROM norm_record WHERE analysis_run_id=$run AND segment_no IS NOT NULL";
            selected.Parameters.AddWithValue("$run", data.Result.AnalysisRunId);
            using var rows = selected.ExecuteReader(); while (rows.Read()) selectedRecords.Add(rows.GetString(0));
        }
        var originRuns = new Dictionary<string, string>();
        if (!string.IsNullOrEmpty(data.Result.CommonDatabase))
        using (var common = AnalysisResultReader.Open(data.Result.CommonDatabase))
        using (var source = common.CreateCommand())
        {
            source.CommandText = "SELECT source_record_id,common_run_id FROM source_record";
            using var rows = source.ExecuteReader();
            while (rows.Read()) if (selectedRecords.Contains(rows.GetString(0))) originRuns[rows.GetString(0)] = rows.GetString(1);
        }
        foreach (var session in data.Sessions.Where(s => s.PositionKind == "gnss"))
        {
            using var command = db.CreateCommand();
            // The selected track clock can differ from the session's state-boundary clock.
            var relativeClock = Property(session.Bounds, "relative_clock")?.GetString();
            var utc = relativeClock is null;
            command.CommandText = "SELECT record_id,utc_s,rel_s,lon,lat,alt_m,segment_no,height_ref,break_before,height_basis_ref,source_record_id FROM norm_record WHERE analysis_run_id=$run AND session_id=$session AND segment_no IS NOT NULL AND pos_kind='gnss' AND pos_status='valid' AND lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180 AND " + (utc ? "utc_s IS NOT NULL ORDER BY utc_s,source_order,record_id" : "utc_s IS NULL AND rel_clock=$clock AND rel_s IS NOT NULL ORDER BY rel_s,source_order,record_id");
            command.Parameters.AddWithValue("$run", data.Result.AnalysisRunId); command.Parameters.AddWithValue("$session", session.Id); command.Parameters.AddWithValue("$clock", (object?)relativeClock ?? DBNull.Value);
            var summary = Property(session.Bounds, "summary");
            var span = summary is { } trackSummary ? Property(trackSummary, "span") : null;
            double? trackStart = span is { ValueKind: JsonValueKind.Array } && span.Value.GetArrayLength() == 2 ? span.Value[0].GetDouble() : null;
            double? trackEnd = span is { ValueKind: JsonValueKind.Array } && span.Value.GetArrayLength() == 2 ? span.Value[1].GetDouble() : null;
            var origin = trackStart ?? (utc ? session.Start : session.RelativeStart) ?? 0;
            var groups = new List<List<FlightPoint>>();
            var selectedHeight = Property(session.Bounds, "height_ref")?.GetString();
            var heightBasis = Property(session.Bounds, "height_basis");
            var selectedBasis = heightBasis is { } basis ? Property(basis, "basis_id")?.GetString() : null;
            var selectedRun = heightBasis is { } runBasis ? Property(runBasis, "common_run_id")?.GetString() : null;
            using var reader = command.ExecuteReader(); long? segment = null;
            while (reader.Read())
            {
                var current = reader.GetInt64(6);
                if (current != segment || !reader.IsDBNull(8)) { groups.Add([]); segment = current; }
                // Analysis-only viewing retains stored heights matching the selected Analysis basis tags.
                var usableHeight = !reader.IsDBNull(5) && !reader.IsDBNull(7) && reader.GetString(7) == selectedHeight
                    && selectedBasis is not null && !reader.IsDBNull(9) && reader.GetString(9) == selectedBasis
                    && selectedRun is not null && (string.IsNullOrEmpty(data.Result.CommonDatabase)
                        || originRuns.TryGetValue(reader.GetString(10), out var commonRun) && commonRun == selectedRun);
                groups[^1].Add(new((reader.GetDouble(utc ? 1 : 2) - origin), reader.GetDouble(3), reader.GetDouble(4), usableHeight ? reader.GetDouble(5) : null, reader.GetInt64(0), current, reader.IsDBNull(7) ? null : reader.GetString(7), reader.IsDBNull(8) ? null : reader.GetString(8), reader.GetString(10)));
            }
            var points = groups.SelectMany(g => g).ToArray(); if (points.Length == 0) continue;
            var height = Property(session.Bounds, "height_ref")?.GetString();
            var alt = Property(session.Bounds, "alt_m");
            double? maximum = alt is { ValueKind: JsonValueKind.Array } && alt.Value.GetArrayLength() == 2 && alt.Value[1].ValueKind == JsonValueKind.Number ? alt.Value[1].GetDouble() : null;
            var path = summary is { } summaryNode ? Property(summaryNode, "path_m") : null;
            var distance = path is { ValueKind: JsonValueKind.Number } ? $"{path.Value.GetDouble():0.#} m" : "—";
            string Clock(double? value) => value is null ? "—" : utc ? CasePresentation.Utc(value.Value).ToString("HH:mm:ss") : "UTC 미확정";
            cards.Add(new("S" + session.Id, utc ? CasePresentation.Utc(origin).ToString("yyyy. MM. dd.") + $" · {CasePresentation.SourceName(session.Source)} · UTC" : $"{CasePresentation.SourceName(session.Source)} · UTC 미확정",
                Clock(origin), Clock(trackEnd),
                trackEnd is { } ending ? ending - origin >= 60 ? $"{(int)(ending - origin) / 60}분 {(ending - origin) % 60:0.#}초" : $"{ending - origin:0.#}초" : "—",
                maximum is { } max ? $"{max:0.##} m" : "—", distance, session.Model.Length == 0 ? "기종 미기록" : session.Model, CasePresentation.SourceName(session.Source),
                [points.Average(p => p.Longitude), points.Average(p => p.Latitude)], groups.Select(g => g.Select(p => new[] { p.Longitude, p.Latitude }).ToArray()).ToArray(),
                groups.Select(g => g.ToArray()).ToArray(), origin, utc, Math.Max(.001, trackEnd is { } end ? end - origin : points.Max(p => p.Sec)),
                height switch { "relative" => "상대 높이 · 선택 원점 기준", "msl" => "해발 고도 (MSL)", _ => height ?? "고도 기준 미확정" }, session.Id));
        }
        return cards;
    }
    public static JsonElement? Property(JsonElement value, string name) => value.ValueKind == JsonValueKind.Object && value.TryGetProperty(name, out var result) ? result : null;
}
