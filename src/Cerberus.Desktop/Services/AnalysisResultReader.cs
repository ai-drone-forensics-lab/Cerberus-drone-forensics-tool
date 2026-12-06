using System.Data;
using System.IO;
using System.Security.Cryptography;
using Cerberus.EngineClient;
using Microsoft.Data.Sqlite;

namespace Cerberus.Desktop.Services;

public static class AnalysisResultReader
{
    public static SqliteConnection Open(string path)
    {
        var connection = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = path, Mode = SqliteOpenMode.ReadOnly, Pooling = false }.ToString());
        connection.Open(); return connection;
    }
    public static void ValidateSchema(string path)
    {
        using var db = Open(path); using var query = db.CreateCommand();
        query.CommandText = "PRAGMA user_version";
        var version = Convert.ToInt64(query.ExecuteScalar());
        if (version is < 5 or > 9)
            throw new InvalidDataException("지원하지 않는 Analysis DB입니다. 현재 UI는 Analysis 스키마 5~9를 지원합니다.");
        var extensions = new Dictionary<string,string[]>
        {
            ["analysis_run"]=["analysis_run_id","status","engine_version","common_db_sha256"],
            ["norm_record"]=["record_id","analysis_run_id","source_record_id","source_type","session_id","utc_s","rel_s","rel_clock"],
            ["flight_session"]=["session_id","analysis_run_id","source_type","model","start_utc_s","end_utc_s","rel_clock","rel_start_s","rel_end_s"],
            ["event"]=["event_id","record_id","event_type","function_name","state_item","value","action_id"],
            ["action"]=["action_id","session_id","execute_verdict","request_verdict","confirmed_facts","missing_links"],
            ["session_link"]=["link_id","aircraft_session_id","device_session_id","state","offset_s","time_relation","matched","mismatched"]
        };
        if(version>=6)
        {
            extensions["state_interval"]=["event_id","until_record_id","from_at","to_at","next_at","clock","records","ended_by"];
            extensions["control_input_axis"]=["event_id","axis","records","activity","min_value","max_value"];
            extensions["session_flow"]=["flow_id","session_id","record_id","until_record_id","from_at","to_at","kind","item","reading","placed_by","time_error_s","clock"];
        }
        if(version>=7)
        {
            extensions["measurement_series"]=["series_id","analysis_run_id","first_record_id","session_id","quantity","unit","value_kind","reference_kind","reference_status","first_value","last_value","min_value","max_value","samples","timeline","clock"];
            extensions["control_input_part"]=["part_id","event_id","record_id","neutral","non_neutral","unknown","unknown_reasons"];
            extensions["control_axis_definition"]=["definition_ref","analysis_run_id","axis","basis"];
            extensions["measurement_value"]=["series_id","record_id","value","at"];
            extensions["observation_diagnostic"]=["diagnostic_id","analysis_run_id"];
        }
        if(version>=8)
        {
            extensions["assessment"]=["assessment_id","analysis_run_id","session_id","rule_id","rule_version","status","record_id","until_record_id","from_at","to_at","timeline","clock","missing_requirements","limits","detail","parameters"];
            extensions["assessment_evidence"]=["assessment_id","seq","role","kind","record_id","until_record_id","from_at","to_at","detail"];
        }
        if(version>=9)
        {
            extensions["session_link"] = [..extensions["session_link"], "clock_relation"];
            extensions["assessment_evidence"] = [..extensions["assessment_evidence"], "bearing", "link_id", "shift_s", "time_error_s"];
        }
        foreach(var (table,required) in extensions)
        {
            query.CommandText="PRAGMA table_info(\""+table+"\")";
            var columns=new HashSet<string>();using(var rows=query.ExecuteReader())while(rows.Read())columns.Add(rows.GetString(1));
            var missing=required.Where(c=>!columns.Contains(c)).ToArray();
            if(missing.Length>0)throw new InvalidDataException($"Analysis 스키마 {version}의 필수 테이블/열이 없습니다: {table} ({string.Join(", ",missing)})");
        }
        foreach (var table in new[] { "analysis_run", "norm_record", "flight_session", "event", "action", "session_link" })
        {
            query.CommandText = "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=$table";
            query.Parameters.Clear(); query.Parameters.AddWithValue("$table", table);
            if (Convert.ToInt64(query.ExecuteScalar()) != 1) throw new InvalidDataException($"필수 Analysis 테이블이 없습니다: {table}");
        }
    }
    public static int SchemaVersion(string path)
    {
        using var db=Open(path);using var query=db.CreateCommand();query.CommandText="PRAGMA user_version";return Convert.ToInt32(query.ExecuteScalar());
    }
    public static void Validate(DesktopRunResult result, bool requireCommon = true)
    {
        ValidateSchema(result.AnalysisDatabase);
        static string Hash(string path) { using var stream = File.OpenRead(path); return Convert.ToHexString(SHA256.HashData(stream)); }
        if (!Hash(result.AnalysisDatabase).Equals(result.AnalysisSha256, StringComparison.OrdinalIgnoreCase)
            || (requireCommon || !string.IsNullOrEmpty(result.CommonDatabase)) && !Hash(result.CommonDatabase).Equals(result.CommonSha256, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("생성된 분석 결과의 해시가 일치하지 않습니다.");
        using var db = Open(result.AnalysisDatabase);
        using var command = db.CreateCommand();
        command.CommandText = "SELECT status FROM analysis_run WHERE analysis_run_id=$run";
        command.Parameters.AddWithValue("$run", result.AnalysisRunId);
        if (Convert.ToString(command.ExecuteScalar()) != "done") throw new InvalidDataException("완료된 Analysis 실행이 아닙니다.");
        command.CommandText = "SELECT common_db_sha256 FROM analysis_run WHERE analysis_run_id=$run";
        if (!string.Equals(Convert.ToString(command.ExecuteScalar()), result.CommonSha256, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("Analysis가 사용한 Common DB와 선택한 파일이 다릅니다.");
        command.CommandText = "SELECT engine_version FROM analysis_run WHERE analysis_run_id=$run";
        if (Convert.ToString(command.ExecuteScalar()) != result.EngineVersion)
            throw new InvalidDataException("Analysis 엔진 버전이 결과 메타데이터와 다릅니다.");
        foreach (var (sql, expected) in new[] {
            ("SELECT count(*) FROM norm_record WHERE analysis_run_id=$run", result.RecordCount),
            ("SELECT count(*) FROM flight_session WHERE analysis_run_id=$run", result.SessionCount),
            ("SELECT count(*) FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run", result.EventCount),
            ("SELECT count(*) FROM action WHERE action_id IN (SELECT e.action_id FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run) OR session_id IN (SELECT session_id FROM flight_session WHERE analysis_run_id=$run)", result.ActionCount) })
        {
            command.CommandText = sql;
            if (Convert.ToInt64(command.ExecuteScalar()) != expected) throw new InvalidDataException("분석 집계와 실제 DB 행 수가 일치하지 않습니다.");
        }
    }
    public static DataTable Read(DesktopRunResult result, string page, int offset = 0)
    {
        using var db = Open(result.AnalysisDatabase);
        using var command = db.CreateCommand();
        // Every result query is scoped by the selected analysis run, with bounded pages.
        command.CommandText = page switch
        {
            "timeline" => "SELECT e.event_id AS 이벤트,e.record_id AS 기록,n.source_type AS 출처,n.session_id AS 세션,n.utc_s AS UTC,n.rel_s AS 상대초,n.rel_clock AS 상대시계,e.event_type AS 유형,e.function_name AS 기능,e.state_item AS 항목,e.value AS 값,e.meaning AS 의미 FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run ORDER BY n.utc_s IS NULL,n.utc_s,n.rel_clock,n.rel_s,e.event_id LIMIT 100 OFFSET $offset",
            "analysis" => "SELECT a.action_id AS 행동,a.session_id AS 세션,a.function_name AS 기능,a.link_state AS 연결상태,a.request_verdict AS 요청판정,a.execute_verdict AS 실행판정,a.confirmed_facts AS 확인사실,a.missing_links AS 누락연결,a.reason AS 근거 FROM action a WHERE a.session_id IN (SELECT session_id FROM flight_session WHERE analysis_run_id=$run) OR a.action_id IN (SELECT e.action_id FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run) ORDER BY a.action_id LIMIT 100 OFFSET $offset",
            _ => "SELECT session_id AS 세션,source_type AS 출처,model AS 기종,start_utc_s AS UTC시작,end_utc_s AS UTC종료,rel_start_s AS 상대시작초,rel_end_s AS 상대종료초,rel_clock AS 상대시계,duration_s AS 관측길이초,time_status AS 시각상태,track_pos_kind AS 좌표종류,boundary AS 경계,bounds AS 위치집계 FROM flight_session WHERE analysis_run_id=$run ORDER BY start_utc_s IS NULL,start_utc_s,session_id LIMIT 100 OFFSET $offset"
        };
        command.Parameters.AddWithValue("$run", result.AnalysisRunId); command.Parameters.AddWithValue("$offset", offset);
        using var reader = command.ExecuteReader(); var table = new DataTable(); table.Load(reader); return table;
    }
    public static string VerdictSummary(DesktopRunResult result)
    {
        using var db = Open(result.AnalysisDatabase);
        using var command = db.CreateCommand();
        command.CommandText = "SELECT execute_verdict,count(*) FROM action WHERE action_id IN (SELECT e.action_id FROM event e JOIN norm_record n ON n.record_id=e.record_id WHERE n.analysis_run_id=$run) OR session_id IN (SELECT session_id FROM flight_session WHERE analysis_run_id=$run) GROUP BY execute_verdict";
        command.Parameters.AddWithValue("$run", result.AnalysisRunId);
        using var rows = command.ExecuteReader();
        var values = new List<string>();
        while (rows.Read()) values.Add((rows.GetString(0) switch { "user_request" => "사용자 요청 귀속", "undetermined" => "미확정", var name => name }) + $" {rows.GetInt64(1):N0}건");
        return "실행 귀속 · " + (values.Count > 0 ? string.Join(" · ", values) : "행동 기록 없음");
    }
    public static string Period(DesktopRunResult result)
    {
        static string Time(double unix) => DateTimeOffset.FromUnixTimeMilliseconds(checked((long)(unix * 1000))).ToUniversalTime().ToString("yyyy-MM-dd HH:mm:ss");
        return result.StartUtc is double start && result.EndUtc is double end ? $"{Time(start)} - {Time(end)} UTC" : "UTC 관측 없음 · 상대시계는 결과에서 별도 확인";
    }
    public static DataTable SessionSummary(DesktopRunResult result)
    {
        var summary = new DataTable();
        foreach (var name in new[] { "세션", "출처", "관측 시작", "관측 종료", "관측 길이", "시각" }) summary.Columns.Add(name);
        static string Time(object utc, object relative)
        {
            if (utc is not DBNull)
                return DateTimeOffset.FromUnixTimeMilliseconds(checked((long)(Convert.ToDouble(utc) * 1000))).ToUniversalTime().ToString("MM-dd HH:mm:ss.fff");
            return relative is not DBNull ? $"상대 {Convert.ToDouble(relative):0.###}초" : "—";
        }
        foreach (DataRow row in Read(result, "flight").Rows)
        {
            var source = Convert.ToString(row["출처"]);
            summary.Rows.Add("S" + row["세션"], source switch { "aircraft" => "기체", "android" => "Android", "ios" => "iOS", _ => source },
                Time(row["UTC시작"], row["상대시작초"]), Time(row["UTC종료"], row["상대종료초"]),
                row["관측길이초"] is DBNull ? "—" : $"{Convert.ToDouble(row["관측길이초"]):0.###}초",
                row["UTC시작"] is not DBNull ? "UTC" : row["상대시작초"] is not DBNull ? "개별 상대시계" : "미확정");
        }
        return summary;
    }
}
