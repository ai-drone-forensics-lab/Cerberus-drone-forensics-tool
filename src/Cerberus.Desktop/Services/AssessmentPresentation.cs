using System.Globalization;
using System.Text.Json;
using Cerberus.Desktop.Models;
using Microsoft.Data.Sqlite;

namespace Cerberus.Desktop.Services;

public sealed record AssessmentEvidence(int Sequence,string Role,string Kind,string? Bearing,CaseRecord First,CaseRecord Last,
    double From,double To,long? LinkId,double? Shift,double? Error,string Detail)
{
    public string TimeDescription => $"원시 시각: {From:R} — {To:R} · 출처 시계 { (First.UtcSeconds.HasValue ? "utc" : First.Clock ?? "미기록") }"
        + (Shift is {} shift ? $"\n평가 시계로 1회 보정: {From + shift:R} — {To + shift:R} · 원시 시각 + ({shift.ToString("+0.######;-0.######;0",CultureInfo.InvariantCulture)})초 · 오차 ±{Error?.ToString("0.######",CultureInfo.InvariantCulture)}초" : "\n교차 시계 보정 없음 · 보정 시각을 생성하지 않습니다.");
}
public sealed record AssessmentLink(long Id,long Aircraft,long Device,string State,double? Offset,string TimeRelation,string ClockRelation);
public sealed record AssessmentDetail(long Id,long Session,string Rule,string Version,string Status,string Timeline,string? Clock,
    double From,double To,string Parameters,string Missing,string Limits,string Detail,AssessmentEvidence[] Evidence,AssessmentLink[] Links);

// Stored evaluation rows are not distinct physical incidents; no verdict or clock relation is recomputed.
public static class AssessmentPresentation
{
    public const string LimitsNotice = "평가 건수는 물리 사건 수가 아닙니다. 기체·단말의 평가가 같은 사건을 설명할 수 있습니다. 관측은 기록 내용, 후보는 미확정이며 조건 불충족은 사고가 없었다는 확정 판정이 아닙니다. 충격 5g 기준은 실비행 검증 전 후보 기준입니다.";
    public static string StatusLabel(string? status) => status switch
    { "observed"=>"관측", "candidate"=>"후보", "not_met"=>"조건 불충족", "insufficient"=>"근거 부족", null=>"상태 미기록", _=>"미지원 상태 ("+status+")" };
    public static string BearingLabel(string? bearing) => bearing switch
    { "supports"=>"지지", "opposes"=>"반대", "context"=>"참고", null=>"방향 미기록 (NULL)", _=>"미지원 근거 방향 ("+bearing+")" };
    public static string RuleLabel(string rule) => rule switch
    { "impact"=>"충격 관련 평가", "mode.reentry"=>"모드 재진입", "tracking.target_lost"=>"추적 대상 상실 평가", "record_end.without_landing"=>"착륙 확인 없는 기록 종료", "record_end.flight_phase"=>"비행 단계 기반 기록 종료", _=>rule };
    public static string Explain(string raw)
    {
        if(string.IsNullOrWhiteSpace(raw))return "미기록 (NULL)";
        var descriptions=new Dictionary<string,string>
        {
            ["clock_relation_not_measured"]="시계 관계 측정 불가",["not_measured"]="측정 불가",["measured"]="측정됨",
            ["no_track_pairs"]="대응 궤적 표본 부족",["not_settled"]="보정값을 확정할 수 없음",["boundary_step_unknown"]="경계 시각 범위 미확정",["several_clocks"]="여러 시계로 단일 관계 측정 불가",
            ["clock_not_related"]="측정 관계와 다른 시계",["outside_measured_span"]="측정 유효 범위 밖",["time_error_exceeds_window"]="시간 오차로 결합 창 판정이 달라져 보류",["time_error_spans_state_change"]="시간 오차가 상태 변화 경계를 넘어 결합 보류",
            ["outside_window"]="결합 시간 창 밖",["no_sample_in_window"]="결합 창의 측정 표본 없음",["threshold_not_validated_on_flight_data"]="임계값은 실비행 데이터로 검증되지 않음",
            ["candidate_not_confirmed"]="후보이며 물리 사건 확정 아님",["no_statement_on_cause_or_damage"]="원인·손상 여부를 판정하지 않음"
        };
        foreach(var (key,label) in descriptions)raw=raw.Replace("\""+key+"\"","\""+label+" ("+key+")\"",StringComparison.Ordinal);
        try{using var json=JsonDocument.Parse(raw);return JsonSerializer.Serialize(json.RootElement,new JsonSerializerOptions{WriteIndented=true,Encoder=System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping});}
        catch(JsonException){return raw;}
    }
    public static string LinkDescription(AssessmentLink link)
    {
        var text=$"연결 상태: {link.State}\n평가의 측정 시계 관계 (clock_relation):\n";
        if(link.ClockRelation.Length==0)text+="미기록 (NULL) · 측정 성공으로 해석하지 않습니다.";
        else
        {
            using var document=JsonDocument.Parse(link.ClockRelation);var relation=document.RootElement;
            if(relation.TryGetProperty("method",out var method))text+="측정 방법: "+(method.GetString() switch{"track"=>"궤적 비교","boundaries"=>"경계 비교",var other=>other})+"\n";
            if(relation.TryGetProperty("error_s",out var error))text+="측정 오차: ±"+error.GetRawText()+"초\n";
            foreach(var (side,label) in new[]{("aircraft","기체"),("device","단말")})
                if(relation.TryGetProperty(side,out var span))text+=$"{label} 측정 유효 범위·시계: {span.GetRawText()}\n";
            if(relation.TryGetProperty("aircraft_minus_device_s",out var shift))
                text+=$"기체 시각 = 단말 시각 + ({shift.GetRawText()})초\n";
            text+=Explain(link.ClockRelation);
        }
        return text+$"\n타임라인 배치 offset_s: {(link.Offset is {} offset?offset.ToString("R",CultureInfo.InvariantCulture):"NULL")}초"
            +"\n기존 UTC/상대 시계 배치 근거 (time_relation):\n"+Explain(link.TimeRelation)
            +"\nclock_relation과 offset_s/time_relation은 서로 다른 근거입니다. 평가 근거에는 저장된 shift_s만 1회 적용하며, offset_s를 추가로 더하지 않습니다.";
    }
    private static string S(SqliteDataReader row,int index) => row.IsDBNull(index)?"":row.GetValue(index).ToString()!;
    private static double? N(SqliteDataReader row,int index) => row.IsDBNull(index)?null:row.GetDouble(index);
    public static string Summary(CasePresentation data,long? session=null)
    {
        if(AnalysisResultReader.SchemaVersion(data.Result.AnalysisDatabase)<8)return "평가 결과 없음";
        using var db=AnalysisResultReader.Open(data.Result.AnalysisDatabase);using var query=db.CreateCommand();
        query.CommandText="SELECT status,count(*) FROM assessment WHERE analysis_run_id=$run AND ($session IS NULL OR session_id=$session) GROUP BY status ORDER BY status";
        query.Parameters.AddWithValue("$run",data.Result.AnalysisRunId);query.Parameters.AddWithValue("$session",(object?)session??DBNull.Value);
        using var rows=query.ExecuteReader();var values=new List<string>();while(rows.Read())values.Add(StatusLabel(S(rows,0))+$" {rows.GetInt64(1)}개 평가");
        return (values.Count==0?"저장된 평가 없음":string.Join(" · ",values))+" · 물리 사건 수와 별개";
    }
    public static ObservationSlice Read(CasePresentation data,long? session=null,int page=0)
    {
        if(AnalysisResultReader.SchemaVersion(data.Result.AnalysisDatabase)<8)return new([],0);
        using var db=AnalysisResultReader.Open(data.Result.AnalysisDatabase);using var query=db.CreateCommand();
        var where=" FROM assessment a JOIN norm_record n ON n.record_id=a.record_id AND n.analysis_run_id=a.analysis_run_id WHERE a.analysis_run_id=$run AND ($session IS NULL OR a.session_id=$session)";
        query.Parameters.AddWithValue("$run",data.Result.AnalysisRunId);query.Parameters.AddWithValue("$session",(object?)session??DBNull.Value);
        query.CommandText="SELECT count(*)"+where;var total=Convert.ToInt64(query.ExecuteScalar());
        query.CommandText="SELECT a.assessment_id,a.session_id,a.rule_id,a.status,n.source_type,n.utc_s,n.source_record_id,a.record_id,a.from_at,a.to_at,a.timeline,a.clock,a.parameters,a.missing_requirements,a.limits,a.detail,a.rule_version"+where+" ORDER BY a.assessment_id LIMIT 18 OFFSET $offset";
        query.Parameters.AddWithValue("$offset",Math.Max(0,page)*18L);var output=new List<CaseRecord>();
        using var rows=query.ExecuteReader();while(rows.Read())
        {
            var utc=N(rows,5);var origin=data.Origin(S(rows,6));
            var raw=JsonSerializer.Serialize(new {assessment_id=rows.GetInt64(0),status=S(rows,3),from_at=rows.GetDouble(8),to_at=rows.GetDouble(9),timeline=S(rows,10),clock=S(rows,11),parameters=S(rows,12),missing_requirements=S(rows,13),limits=S(rows,14),detail=S(rows,15),rule_version=S(rows,16)},new JsonSerializerOptions{WriteIndented=true});
            output.Add(new("assessment:"+rows.GetInt64(0),utc is {} t?CasePresentation.Utc(t).ToString("yyyy-MM-dd"):"",utc is {} u?CasePresentation.Utc(u).ToString("HH:mm:ss.fff"):"UTC 미확정",RuleLabel(S(rows,2))+" · "+StatusLabel(S(rows,3)),CasePresentation.SourceName(S(rows,4)),origin.Path,origin.Locator,raw,null,utc,SessionId:rows.GetInt64(1),RecordId:rows.GetInt64(7),CanOpenOriginal:origin.Available));
        }
        return new(output.ToArray(),total);
    }
    public static AssessmentDetail Detail(CasePresentation data,long id)
    {
        var modern=AnalysisResultReader.SchemaVersion(data.Result.AnalysisDatabase)>=9;
        using var db=AnalysisResultReader.Open(data.Result.AnalysisDatabase);using var query=db.CreateCommand();
        query.CommandText="SELECT session_id,rule_id,rule_version,status,timeline,clock,from_at,to_at,parameters,missing_requirements,limits,detail FROM assessment WHERE assessment_id=$id AND analysis_run_id=$run";
        query.Parameters.AddWithValue("$id",id);query.Parameters.AddWithValue("$run",data.Result.AnalysisRunId);
        AssessmentDetail result;
        using(var row=query.ExecuteReader())
        { if(!row.Read())throw new InvalidOperationException("선택한 실행의 평가를 찾을 수 없습니다.");result=new(id,row.GetInt64(0),S(row,1),S(row,2),S(row,3),S(row,4),row.IsDBNull(5)?null:S(row,5),row.GetDouble(6),row.GetDouble(7),S(row,8),S(row,9),S(row,10),S(row,11),[],[]); }
        query.CommandText="SELECT seq,role,kind,record_id,until_record_id,from_at,to_at,detail,"+(modern?"bearing,link_id,shift_s,time_error_s":"NULL,NULL,NULL,NULL")+" FROM assessment_evidence WHERE assessment_id=$id ORDER BY seq";
        var stored=new List<(int Seq,string Role,string Kind,long First,long Last,double From,double To,string Detail,string? Bearing,long? Link,double? Shift,double? Error)>();
        using(var rows=query.ExecuteReader())while(rows.Read())stored.Add((rows.GetInt32(0),S(rows,1),S(rows,2),rows.GetInt64(3),rows.GetInt64(4),rows.GetDouble(5),rows.GetDouble(6),S(rows,7),rows.IsDBNull(8)?null:S(rows,8),rows.IsDBNull(9)?null:rows.GetInt64(9),N(rows,10),N(rows,11)));
        var evidence=stored.Select(e=>new AssessmentEvidence(e.Seq,e.Role,e.Kind,e.Bearing,Record(data,e.First),Record(data,e.Last),e.From,e.To,e.Link,e.Shift,e.Error,e.Detail)).ToArray();
        query.CommandText="SELECT l.link_id,l.aircraft_session_id,l.device_session_id,l.state,l.offset_s,l.time_relation,"+(modern?"l.clock_relation":"NULL")+" FROM session_link l JOIN flight_session a ON a.session_id=l.aircraft_session_id JOIN flight_session d ON d.session_id=l.device_session_id WHERE a.analysis_run_id=$run AND d.analysis_run_id=$run AND (l.aircraft_session_id=$session OR l.device_session_id=$session) ORDER BY l.link_id";
        query.Parameters.AddWithValue("$session",result.Session);var links=new List<AssessmentLink>();
        using(var rows=query.ExecuteReader())while(rows.Read())links.Add(new(rows.GetInt64(0),rows.GetInt64(1),rows.GetInt64(2),S(rows,3),N(rows,4),S(rows,5),S(rows,6)));
        return result with{Evidence=evidence,Links=links.ToArray()};
    }
    public static CaseRecord Record(CasePresentation data,long id)
    {
        using var db=AnalysisResultReader.Open(data.Result.AnalysisDatabase);using var query=db.CreateCommand();
        query.CommandText="SELECT source_record_id,source_type,session_id,utc_s,rel_s,rel_clock FROM norm_record WHERE record_id=$id AND analysis_run_id=$run";
        query.Parameters.AddWithValue("$id",id);query.Parameters.AddWithValue("$run",data.Result.AnalysisRunId);using var row=query.ExecuteReader();
        if(!row.Read())throw new InvalidOperationException("평가 근거의 원본 레코드 참조가 없습니다.");var utc=N(row,3);var relative=N(row,4);var origin=data.Origin(S(row,0));
        return new("norm:"+id,utc is {} t?CasePresentation.Utc(t).ToString("yyyy-MM-dd"):"",utc is {} u?CasePresentation.Utc(u).ToString("HH:mm:ss.fff"):"UTC 미확정","평가 근거 레코드",CasePresentation.SourceName(S(row,1)),origin.Path,origin.Locator,JsonSerializer.Serialize(new {record_id=id,source_record_id=S(row,0),utc_s=utc,rel_s=relative,rel_clock=S(row,5)}),null,utc,relative,S(row,5),row.IsDBNull(2)?null:row.GetInt64(2),RecordId:id,CanOpenOriginal:origin.Available);
    }
}
