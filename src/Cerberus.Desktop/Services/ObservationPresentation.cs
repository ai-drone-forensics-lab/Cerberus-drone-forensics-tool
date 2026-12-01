using System.Text.Json;
using Cerberus.Desktop.Models;

namespace Cerberus.Desktop.Services;

public sealed record ObservationSlice(CaseRecord[] Records, long Total);

// Expose stored observations and assessments without promoting them to actions or UTC.
public static class ObservationPresentation
{
    private static string DisplayTitle(string title)
    {
        foreach(var (key,label) in new[]{("record_end.flight_phase","비행 단계 기반 기록 종료"),("record_end.without_landing","착륙 확인 없는 기록 종료"),("mode.reentry","모드 재진입"),("tracking.target_lost","추적 대상 상실 평가"),("impact","충격 관련 평가")})
            if(title.StartsWith(key+" · ",StringComparison.Ordinal))return label+title[key.Length..];
        return title;
    }
    public static ObservationSlice Read(CasePresentation data, string kind, long? session = null, int page = 0)
    {
        var version=AnalysisResultReader.SchemaVersion(data.Result.AnalysisDatabase);
        var queryText=kind switch
        {
            "상태 구간" when version>=6 => ("e.state_item || ' · ' || coalesce(e.value,'')", "state_interval s JOIN event e USING(event_id) JOIN norm_record n ON n.record_id=e.record_id", "json_object('from',s.from_at,'last_observation',s.to_at,'next_observation',s.next_at,'clock',s.clock,'samples',s.records,'ended_by',s.ended_by,'until_record_id',s.until_record_id)", ""),
            "RC 관측" when version>=6 => ("'RC · ' || s.axis || ' · ' || s.activity", "control_input_axis s JOIN event e USING(event_id) JOIN norm_record n ON n.record_id=e.record_id", version>=7 ? "json_object('samples',s.records,'min',s.min_value,'max',s.max_value,'neutral',s.neutral,'non_neutral',s.non_neutral,'unknown',s.unknown,'activity',s.activity,'definitions',json((SELECT json_group_array(json_object('axis',d.axis,'unit',d.unit,'min',d.minimum,'max',d.maximum,'neutral_low',d.neutral_low,'neutral_high',d.neutral_high,'direction',d.direction,'basis',json(d.basis))) FROM control_input_part p JOIN control_input_part_axis pa ON pa.part_id=p.part_id JOIN control_axis_definition d ON d.definition_ref=pa.definition_ref WHERE p.event_id=e.event_id AND pa.axis=s.axis)))" : "json_object('samples',s.records,'min',s.min_value,'max',s.max_value,'activity',s.activity)", ""),
            "보고 측정값" when version>=7 => ("s.quantity || ' · ' || s.value_kind || ' · ' || s.unit", "measurement_series s JOIN norm_record n ON n.record_id=s.first_record_id", "json_object('first',s.first_value,'last',s.last_value,'min',s.min_value,'max',s.max_value,'unit',s.unit,'kind',s.value_kind,'reference_kind',s.reference_kind,'reference_status',s.reference_status,'samples',s.samples,'timeline',s.timeline,'clock',s.clock,'basis',json(s.basis))", ""),
            "관측 흐름" when version>=6 => ("s.kind || ' · ' || s.item || ' · ' || s.reading", "session_flow s JOIN norm_record n ON n.record_id=s.record_id", "json_object('from',s.from_at,'to',s.to_at,'reading',s.reading,'placed_by',s.placed_by,'time_error_s',s.time_error_s,'shift_s',s.shift_s,'link_id',s.link_id,'clock',s.clock)", " AND ($session IS NULL OR s.session_id=$session)"),
            "사건 평가" when version>=8 => ("s.rule_id || ' · ' || CASE s.status WHEN 'observed' THEN '관측' WHEN 'candidate' THEN '후보' ELSE '근거 부족' END", "assessment s JOIN norm_record n ON n.record_id=s.record_id", "json_object('rule_id',s.rule_id,'rule_version',s.rule_version,'status',s.status,'from',s.from_at,'to',s.to_at,'timeline',s.timeline,'clock',s.clock,'parameters',json(s.parameters),'missing_requirements',json(s.missing_requirements),'limits',json(s.limits),'detail',json(s.detail),'evidence',json((SELECT json_group_array(json_object('role',ae.role,'kind',ae.kind,'record_id',ae.record_id,'until_record_id',ae.until_record_id,'from',ae.from_at,'to',ae.to_at,'detail',json(ae.detail))) FROM assessment_evidence ae WHERE ae.assessment_id=s.assessment_id)))", " AND s.analysis_run_id=$run"),
            _ => default
        };
        if(queryText.Item1 is null)return new([],0);
        using var db=AnalysisResultReader.Open(data.Result.AnalysisDatabase);using var query=db.CreateCommand();
        var where=" FROM "+queryText.Item2+" WHERE n.analysis_run_id=$run AND ($session IS NULL OR n.session_id=$session)"+queryText.Item4;
        query.Parameters.AddWithValue("$run",data.Result.AnalysisRunId);query.Parameters.AddWithValue("$session",(object?)session??DBNull.Value);
        query.CommandText="SELECT count(*)"+where;var total=Convert.ToInt64(query.ExecuteScalar());
        query.CommandText="SELECT "+queryText.Item1+",n.source_type,n.utc_s,n.record_id,n.source_record_id,"+queryText.Item3+where+" ORDER BY n.utc_s IS NULL,n.utc_s,n.record_id LIMIT 18 OFFSET $offset";
        query.Parameters.AddWithValue("$offset",Math.Max(0,page)*18L);
        using var rows=query.ExecuteReader();var output=new List<CaseRecord>();
        while(rows.Read())
        {
            var utc=rows.IsDBNull(2)?(double?)null:rows.GetDouble(2);var origin=data.Origin(rows.GetString(4));
            using var detail=JsonDocument.Parse(rows.GetString(5));
            var raw=JsonSerializer.Serialize(detail.RootElement,new JsonSerializerOptions{WriteIndented=true});
            output.Add(new("observation:"+rows.GetInt64(3),utc is {} t?CasePresentation.Utc(t).ToString("yyyy-MM-dd"):"",utc is {} at?CasePresentation.Utc(at).ToString("HH:mm:ss.fff"):"UTC 미확정",DisplayTitle(rows.GetString(0)),CasePresentation.SourceName(rows.GetString(1)),origin.Path,origin.Locator,raw,null,utc,SessionId:session,RecordId:rows.GetInt64(3),CanOpenOriginal:origin.Available));
        }
        return new(output.ToArray(),total);
    }
}
