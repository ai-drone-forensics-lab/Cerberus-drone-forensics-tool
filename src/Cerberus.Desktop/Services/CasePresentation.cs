using System.Data;
using System.Globalization;
using System.Text.Json;
using Cerberus.Desktop.Models;
using Cerberus.EngineClient;
using Microsoft.Data.Sqlite;

namespace Cerberus.Desktop.Services;

public sealed record SessionChoice(long Id, string Source, string Model, double? Start, double? End,
    double? RelativeStart, double? RelativeEnd, string? Clock, double? Duration, string? PositionKind, JsonElement Bounds)
{
    public string Label => $"{CasePresentation.SourceName(Source)} · " + (Start is { } t ? CasePresentation.Utc(t).ToString("MM-dd HH:mm:ss") : "날짜·시각 미확정");
}
public sealed record EventSlice(CaseRecord[] Records, long Total);
public sealed record IdentityChoice(string Kind, string Hash, string Masked, string[] Sources, long Count);
public sealed record BehaviorObservation(string Phase, CaseRecord Record, bool Accepted, string Basis);
public sealed record LinkedSessionChoice(long Id, string Source, string Label, string State, string Matched = "", string Mismatched = "");
public sealed record ActionChoice(long Id, long? SessionId, string Function, string Request, string Execute, string LinkState, string Facts, string Missing, string Reason, string DisplayContext = "")
{
    public string Label => Function + (DisplayContext.Length > 0 ? " · " + DisplayContext : "");
}

// Presentation adaptation only: the engine's verdicts, clocks and segment boundaries are not recomputed.
public sealed class CasePresentation
{
    public static readonly JsonSerializerOptions WebJson = new(JsonSerializerDefaults.Web);
    public DesktopRunResult Result { get; }
    public IReadOnlyList<ExternalEvidenceLink> EvidenceLinks => originLinks;
    public IReadOnlyList<SessionChoice> Sessions { get; }
    public IReadOnlyList<SessionChoice> TimelineSessions { get; }
    public TimelineFact[] TimelineFacts { get; }
    public long? DefaultSession { get; }
    public IReadOnlyList<FlightCard> Flights { get; private set; } = [];
    private readonly Dictionary<long, CaseRecord> records = [];
    public CasePresentation(DesktopRunResult result)
    {
        Result = result;
        using var db = AnalysisResultReader.Open(result.AnalysisDatabase);
        using var command = db.CreateCommand();
        command.CommandText = "SELECT session_id,source_type,model,start_utc_s,end_utc_s,rel_start_s,rel_end_s,rel_clock,duration_s,track_pos_kind,bounds FROM flight_session WHERE analysis_run_id=$run ORDER BY start_utc_s IS NULL,start_utc_s,session_id";
        command.Parameters.AddWithValue("$run", result.AnalysisRunId);
        using (var reader = command.ExecuteReader())
        {
            var list = new List<SessionChoice>();
            while (reader.Read()) list.Add(new(reader.GetInt64(0), S(reader, 1), S(reader, 2), N(reader, 3), N(reader, 4), N(reader, 5), N(reader, 6), reader.IsDBNull(7) ? null : reader.GetString(7), N(reader, 8), S(reader, 9), JsonDocument.Parse(reader.IsDBNull(10) ? "{}" : reader.GetString(10)).RootElement.Clone()));
            Sessions = list;
        }
        TimelineFacts = TimelineNarrative.Read(this);
        TimelineSessions = Sessions.Where(s => s.Start.HasValue && s.End.HasValue).ToArray();
        command.CommandText = "SELECT a.session_id FROM action a JOIN flight_session s ON s.session_id=a.session_id WHERE s.analysis_run_id=$run AND a.execute_verdict='user_request' ORDER BY s.start_utc_s DESC,a.action_id DESC LIMIT 1";
        var preferred = command.ExecuteScalar();
        DefaultSession = preferred is not null and not DBNull ? Convert.ToInt64(preferred) : Sessions.FirstOrDefault(s => s.PositionKind == "gnss")?.Id ?? Sessions.FirstOrDefault()?.Id;
    }
    public void LoadFlights() => Flights = FlightPresentation.Build(this);
    private static double? N(SqliteDataReader reader, int ordinal) => reader.IsDBNull(ordinal) ? null : reader.GetDouble(ordinal);
    private static string S(SqliteDataReader reader, int ordinal) => reader.IsDBNull(ordinal) ? "" : reader.GetValue(ordinal).ToString()!;
    public static string SourceName(string value) => value switch { "aircraft" => "기체", "android" => "Android", "ios" => "iOS", _ => value };
    public static DateTimeOffset Utc(double value) => DateTimeOffset.FromUnixTimeMilliseconds(checked((long)(value * 1000))).ToUniversalTime();
    public SessionChoice? Session(long? id) => Sessions.FirstOrDefault(s => s.Id == id);
    public string[] RelativeClocks(long? session)
    {
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var command = db.CreateCommand();
        command.CommandText = "SELECT DISTINCT n.rel_clock FROM norm_record n JOIN event e ON e.record_id=n.record_id WHERE n.analysis_run_id=$run AND ($session IS NULL OR n.session_id=$session) AND n.utc_s IS NULL AND n.rel_s IS NOT NULL AND n.rel_clock IS NOT NULL ORDER BY n.rel_clock";
        command.Parameters.AddWithValue("$run", Result.AnalysisRunId); command.Parameters.AddWithValue("$session", (object?)session ?? DBNull.Value);
        using var reader = command.ExecuteReader(); var values = new List<string>(); while (reader.Read()) values.Add(reader.GetString(0)); return values.ToArray();
    }
    public EventSlice Events(long? session, string? clock = null, int page = 0, double? start = null, double? end = null, string? source = null, long? action = null, int size = 18, long? eventId = null)
    {
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var command = db.CreateCommand();
        var where = " FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run AND ($session IS NULL OR n.session_id=$session) AND ($source IS NULL OR n.source_type=$source) AND ($action IS NULL OR e.action_id=$action) AND ($event IS NULL OR e.event_id=$event)";
        if (action is null && eventId is null) where += clock is null ? " AND n.utc_s IS NOT NULL AND ($start IS NULL OR n.utc_s >= $start) AND ($end IS NULL OR n.utc_s <= $end)" : " AND n.utc_s IS NULL AND n.rel_clock=$clock AND n.rel_s IS NOT NULL";
        foreach (var pair in new (string, object?)[] { ("$event",eventId), ("$run", Result.AnalysisRunId), ("$session",session), ("$source",source), ("$action",action), ("$start",start), ("$end",end), ("$clock",clock) }) command.Parameters.AddWithValue(pair.Item1, pair.Item2 ?? DBNull.Value);
        command.CommandText = "SELECT count(*)" + where; var total = Convert.ToInt64(command.ExecuteScalar());
        command.CommandText = "SELECT e.event_id,e.record_id,n.source_type,n.session_id,n.utc_s,n.rel_s,n.rel_clock,e.event_type,e.function_name,e.state_item,e.value,e.meaning,e.action_id,e.step,e.matched_by,n.source_record_id" + where + " ORDER BY n.utc_s IS NULL,n.utc_s,n.rel_clock,n.rel_s,e.event_id LIMIT $size OFFSET $offset";
        command.Parameters.AddWithValue("$size", size); command.Parameters.AddWithValue("$offset", page * size);
        using var reader = command.ExecuteReader(); var list = new List<CaseRecord>();
        while (reader.Read())
        {
            var utc = N(reader, 4); var relative = N(reader, 5); var id = reader.GetInt64(0); var recordId = reader.GetInt64(1);
            var title = EventTitle(S(reader, 7), S(reader, 8), S(reader, 9), S(reader, 10));
            var raw = JsonSerializer.Serialize(Enumerable.Range(0, reader.FieldCount).Where(i => new[] { "source_type", "utc_s", "event_type", "function_name", "state_item", "value", "meaning" }.Contains(reader.GetName(i))).ToDictionary(reader.GetName, i => reader.IsDBNull(i) ? null : reader.GetValue(i)), new JsonSerializerOptions { WriteIndented = true });
            var origin = Origin(S(reader, 15));
            if (origin.Raw.Length > 0) { var fields = JsonSerializer.Deserialize<Dictionary<string,object>>(raw)!; fields["sourceLocator"] = origin.Raw; raw = JsonSerializer.Serialize(fields, new JsonSerializerOptions { WriteIndented = true }); }
            var row = new CaseRecord("E" + id, utc is { } t ? Utc(t).ToString("yyyy-MM-dd") : "", utc is { } u ? Utc(u).ToString("HH:mm:ss.fff") : "UTC 미확정", title, SourceName(S(reader, 2)), origin.Path, origin.Locator, raw, reader.IsDBNull(3) ? null : "S" + reader.GetInt64(3), utc, relative, S(reader, 6), reader.IsDBNull(3) ? null : reader.GetInt64(3), reader.IsDBNull(12) ? null : reader.GetInt64(12), recordId);
            row = row with { CanOpenOriginal = origin.Available };
            records[id] = row; list.Add(row);
        }
        return new(list.ToArray(), total);
    }
    public CaseRecord? Event(long id)
    {
        if (records.TryGetValue(id, out var record)) return record;
        return Events(null, size: 1, eventId: id).Records.FirstOrDefault();
    }
    public CaseRecord[] ActionEvidence(ActionChoice action)
    {
        var evidence = new Dictionary<string, CaseRecord>();
        for (var page = 0; ; page++)
        {
            var slice = Events(null, action: action.Id, page: page, size: 500);
            foreach (var record in slice.Records) evidence[record.Id] = record;
            if ((page + 1L) * 500 >= slice.Total) break;
        }
        using var facts = JsonDocument.Parse(action.Facts.Length > 0 ? action.Facts : "{}");
        foreach (var property in facts.RootElement.EnumerateObject())
            if (property.Value.ValueKind == JsonValueKind.Array)
                foreach (var entry in property.Value.EnumerateArray())
                    if (entry.ValueKind == JsonValueKind.Object && entry.TryGetProperty("event_id", out var id)
                        && Event(id.GetInt64()) is { } record) evidence[record.Id] = record;
        return evidence.Values.OrderBy(r => r.UtcSeconds is null).ThenBy(r => r.UtcSeconds).ThenBy(r => r.RelativeSeconds).ToArray();
    }
    public IReadOnlyList<IdentityChoice> Identities()
    {
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var query = db.CreateCommand();
        query.CommandText = "SELECT i.id_kind,i.id_hash,min(i.id_masked),group_concat(DISTINCT n.source_type),count(*) FROM identity i JOIN norm_record n ON n.record_id=i.record_id WHERE n.analysis_run_id=$run GROUP BY i.id_kind,i.id_hash ORDER BY i.id_kind='aircraft' DESC,count(DISTINCT n.source_type) DESC,count(*) DESC";
        query.Parameters.AddWithValue("$run", Result.AnalysisRunId);
        using var reader = query.ExecuteReader(); var list = new List<IdentityChoice>();
        while (reader.Read()) list.Add(new(S(reader, 0), S(reader, 1), S(reader, 2), S(reader, 3).Split(','), reader.GetInt64(4)));
        return list;
    }
    public BehaviorObservation[] BehaviorEvidence(ActionChoice action)
    {
        var evidence = ActionEvidence(action); var observations = new Dictionary<string, BehaviorObservation>();
        using var facts = JsonDocument.Parse(action.Facts.Length > 0 ? action.Facts : "{}");
        foreach (var category in facts.RootElement.EnumerateObject())
        {
            if (category.Value.ValueKind != JsonValueKind.Array) continue;
            foreach (var entry in category.Value.EnumerateArray())
            {
                if (entry.ValueKind != JsonValueKind.Object || !entry.TryGetProperty("event_id", out var id)) continue;
                var record = evidence.FirstOrDefault(r => r.Id == "E" + id.GetInt64()); if (record is null) continue;
                var accepted = !entry.TryGetProperty("accepted", out var flag) || flag.GetBoolean();
                var basis = entry.TryGetProperty("matched_by", out var match) ? match.GetString() ?? "" : "fact";
                observations[category.Name + ":" + record.Id] = new(category.Name, record, accepted, basis);
            }
        }
        foreach (var record in evidence.Where(r => !observations.Values.Any(o => o.Record.Id == r.Id)))
        {
            using var raw = JsonDocument.Parse(record.Raw);
            var type = raw.RootElement.TryGetProperty("event_type", out var value) ? value.GetString() : null;
            var phase = type switch { "request" => "request", "response" => "receive", "start" or "end" => "execute", "state_change" => "state_change", _ => "other" };
            observations[phase + ":" + record.Id] = new(phase, record, phase is "request" or "receive", "direct");
        }
        return observations.Values.OrderBy(o => o.Record.UtcSeconds is null).ThenBy(o => o.Record.UtcSeconds).ThenBy(o => o.Record.RelativeSeconds).ToArray();
    }
    public LinkedSessionChoice[] LinkedSessions(long? session)
    {
        if (session is null) return [];
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var query = db.CreateCommand();
        query.CommandText = "SELECT CASE WHEN l.aircraft_session_id=$session THEN l.device_session_id ELSE l.aircraft_session_id END,l.state,l.matched,l.mismatched FROM session_link l JOIN flight_session a ON a.session_id=l.aircraft_session_id JOIN flight_session d ON d.session_id=l.device_session_id WHERE a.analysis_run_id=$run AND d.analysis_run_id=$run AND (l.aircraft_session_id=$session OR l.device_session_id=$session) ORDER BY l.state='linked' DESC,l.link_id";
        query.Parameters.AddWithValue("$run", Result.AnalysisRunId); query.Parameters.AddWithValue("$session", session);
        using var reader = query.ExecuteReader(); var result = new List<LinkedSessionChoice>();
        while (reader.Read()) if (Session(reader.GetInt64(0)) is { } related) result.Add(new(related.Id, SourceName(related.Source), related.Label, reader.GetString(1), S(reader, 2), S(reader, 3)));
        return result.ToArray();
    }
    public CaseRecord[] GraphSessionEvidence(long session, bool media = false)
    {
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var query = db.CreateCommand();
        query.CommandText = "WITH ranked AS (SELECT e.event_id,n.utc_s,row_number() OVER (PARTITION BY e.event_type,e.function_name,e.state_item,e.value ORDER BY n.utc_s IS NULL,n.utc_s,e.event_id) AS rank FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run AND n.session_id=$session AND "
            + (media ? "e.event_type='capture'" : "e.event_type IN ('state_change','start','warning','approve')")
            + ") SELECT event_id FROM ranked WHERE rank=1 ORDER BY utc_s IS NULL,utc_s,event_id LIMIT 18";
        query.Parameters.AddWithValue("$run", Result.AnalysisRunId); query.Parameters.AddWithValue("$session", session);
        var ids = new List<long>(); using (var reader = query.ExecuteReader()) while (reader.Read()) ids.Add(reader.GetInt64(0));
        return ids.Select(Event).OfType<CaseRecord>().ToArray();
    }
    public CaseRecord[] IdentityEvidence(IdentityChoice identity)
    {
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var query = db.CreateCommand();
        query.CommandText = "SELECT n.record_id,n.source_record_id,n.source_type,n.utc_s,n.session_id FROM identity i JOIN norm_record n ON n.record_id=i.record_id WHERE n.analysis_run_id=$run AND i.id_kind=$kind AND i.id_hash=$hash ORDER BY n.source_type,n.record_id";
        query.Parameters.AddWithValue("$run", Result.AnalysisRunId); query.Parameters.AddWithValue("$kind", identity.Kind); query.Parameters.AddWithValue("$hash", identity.Hash);
        using var reader = query.ExecuteReader(); var list = new List<CaseRecord>(); var counts = new Dictionary<string, int>();
        while (reader.Read())
        {
            var source = S(reader, 2); counts.TryGetValue(source, out var count); if (count >= 6) continue; counts[source] = count + 1;
            var origin = Origin(S(reader, 1)); var utc = N(reader, 3);
            list.Add(new("identity:" + reader.GetInt64(0), utc is { } date ? Utc(date).ToString("yyyy-MM-dd") : "",
                utc is { } time ? Utc(time).ToString("HH:mm:ss.fff") : "UTC 미확정", identity.Masked, SourceName(source), origin.Path, origin.Locator,
                $"식별값: {identity.Masked}\n출처: {SourceName(source)}\n원본 식별 관측 · 출처별 최대 6개 표시", null, utc, SessionId: reader.IsDBNull(4) ? null : reader.GetInt64(4), RecordId: reader.GetInt64(0)));
        }
        return list.ToArray();
    }
    public IReadOnlyDictionary<string, (long Records, long Linked, long Pending)> SourceConnections()
    {
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var query = db.CreateCommand();
        query.CommandText = "SELECT source_type,count(*) FROM norm_record WHERE analysis_run_id=$run GROUP BY source_type";
        query.Parameters.AddWithValue("$run", Result.AnalysisRunId); var result = new Dictionary<string, (long, long, long)>();
        using (var reader = query.ExecuteReader()) while (reader.Read()) result[reader.GetString(0)] = (reader.GetInt64(1), 0, 0);
        query.CommandText = "SELECT d.source_type,l.state,count(*) FROM session_link l JOIN flight_session a ON a.session_id=l.aircraft_session_id JOIN flight_session d ON d.session_id=l.device_session_id WHERE a.analysis_run_id=$run AND d.analysis_run_id=$run GROUP BY d.source_type,l.state";
        using (var reader = query.ExecuteReader()) while (reader.Read())
        {
            var source = reader.GetString(0); if (!result.TryGetValue(source, out var count)) continue;
            result[source] = (count.Item1, count.Item2 + (reader.GetString(1) == "linked" ? reader.GetInt64(2) : 0), count.Item3 + (reader.GetString(1) == "pending" ? reader.GetInt64(2) : 0));
        }
        return result;
    }
    public IReadOnlyList<ActionChoice> Actions(long? session)
    {
        using var db = AnalysisResultReader.Open(Result.AnalysisDatabase); using var command = db.CreateCommand();
        command.CommandText = "SELECT a.action_id,a.session_id,a.function_name,a.request_verdict,a.execute_verdict,a.link_state,a.confirmed_facts,a.missing_links,a.reason FROM action a WHERE ($session IS NULL OR a.session_id=$session OR EXISTS (SELECT 1 FROM session_link l WHERE l.link_id=a.link_id AND (l.aircraft_session_id=$session OR l.device_session_id=$session))) AND (a.session_id IN (SELECT session_id FROM flight_session WHERE analysis_run_id=$run) OR a.action_id IN (SELECT e.action_id FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run)) ORDER BY a.execute_verdict='user_request' DESC,a.link_state='pending' DESC,a.action_id LIMIT 3000";
        command.Parameters.AddWithValue("$session", (object?)session ?? DBNull.Value); command.Parameters.AddWithValue("$run", Result.AnalysisRunId);
        using var reader = command.ExecuteReader(); var list = new List<ActionChoice>();
        while (reader.Read()) list.Add(new(reader.GetInt64(0), reader.IsDBNull(1) ? null : reader.GetInt64(1), S(reader, 2), S(reader, 3), S(reader, 4), S(reader, 5), S(reader, 6), S(reader, 7), S(reader, 8), reader.IsDBNull(1) ? "UTC 미확정" : Session(reader.GetInt64(1))?.Label ?? ""));
        return list;
    }
    private IReadOnlyDictionary<string,string> originFolders = new Dictionary<string,string>();
    private ExternalEvidenceLink[] originLinks = [];
    private bool originsConfigured;
    public EvidenceBrowserIndex? Browser { get; set; }
    public void ConfigureOrigins(IReadOnlyDictionary<string,string> folders, ExternalEvidenceLink[] links)
    { originFolders = folders; originLinks = links; originsConfigured=true; records.Clear(); }
    public (string Path, string Locator, string Raw, bool Available) Origin(string sourceRecordId)
    {
        if (string.IsNullOrEmpty(Result.CommonDatabase))
            return ("", "Common DB 미연결 · 원본 위치 확인 불가", JsonSerializer.Serialize(new {source_record_id=sourceRecordId}), false);
        using var common = AnalysisResultReader.Open(Result.CommonDatabase); using var command = common.CreateCommand();
        command.CommandText = "SELECT source_file_ref,source_input_ref,record_locator FROM source_record WHERE source_record_id=$id"; command.Parameters.AddWithValue("$id", sourceRecordId);
        using var reader = command.ExecuteReader(); if (!reader.Read()) return ("", "", "", false);
        var file = (byte[])reader.GetValue(0); var input = Convert.ToHexString((byte[])reader.GetValue(1)); var raw = S(reader, 2); var locator = raw;
        if(Browser?.TryOrigin(input,Convert.ToHexString(file),out var prepared)==true)
            return (prepared.Path,SourceLocator.Display(raw),raw,EvidenceBrowserIndex.Available(prepared));
        locator = SourceLocator.Display(raw);
        var explicitLink = originLinks.FirstOrDefault(l => l.InputSourceId.Replace("-", "").Equals(input, StringComparison.OrdinalIgnoreCase));
        var source = Result.Sources.FirstOrDefault(s => s.InputSourceId.Replace("-", "").Equals(input, StringComparison.OrdinalIgnoreCase));
        var inventory = explicitLink?.EvidenceDatabase ?? source?.Database;
        var key = explicitLink?.RootKey ?? source?.Key;
        if (inventory is null || key is null || !System.IO.File.Exists(inventory)) return ("", locator, raw, false);
        using var evidence = AnalysisResultReader.Open(inventory); using var lookup = evidence.CreateCommand();
        lookup.CommandText = "SELECT logical_path FROM file_entry WHERE file_entry_id=$id AND lower(hex(input_source_id))=$input";
        lookup.Parameters.AddWithValue("$id", file); lookup.Parameters.AddWithValue("$input", input.ToLowerInvariant());
        var logical = Convert.ToString(lookup.ExecuteScalar());
        var path = logical is null ? null : SourceLocator.RelativePath(logical, explicitLink?.LogicalPrefix ?? "");
        if (path is null) return ("", locator, raw, false);
        var available = !originsConfigured && explicitLink is null;
        if(originFolders.TryGetValue(key,out var root))
            available = System.IO.Directory.Exists(root) ? System.IO.File.Exists(System.IO.Path.Combine(root,path.Replace('/',System.IO.Path.DirectorySeparatorChar)))
                : System.IO.File.Exists(root) && path==System.IO.Path.GetFileName(root);
        return (key+"/"+path, locator, raw, available);
    }

    public static string EventTitle(string type, string function, string item, string value)
    {
        var category = type switch { "request" => "요청", "response" => "응답", "state_change" => "상태", "warning" => "경고", "start" => "시작", "end" => "종료", _ => type };
        var label = function.Length > 0 ? function : item.Length > 0 ? item : value;
        return category + " · " + label + (type == "state_change" && item.Length > 0 && value.Length > 0 ? " = " + value : "");
    }
}
