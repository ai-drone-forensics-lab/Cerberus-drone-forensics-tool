using System.Text.Json;
using Cerberus.Desktop.Models;

namespace Cerberus.Desktop.Services;

public sealed record TimelineEvidence(long Id, bool Position = false);
public sealed record TimelineFact(string Category, string Title, string Source, long? Session, double Utc, string Domain, TimelineEvidence[] Evidence);
public sealed record TimelineStory(string Category, TimelineFact[] Facts);

// Labels describe observed records, not new execution or causality verdicts.
public static class TimelineNarrative
{
    public static TimelineFact[] Read(CasePresentation data)
    {
        var facts = new List<TimelineFact>();
        using var db = AnalysisResultReader.Open(data.Result.AnalysisDatabase); using var query = db.CreateCommand();
        query.CommandText = "SELECT e.event_id,n.source_type,n.session_id,n.utc_s,e.event_type,coalesce(e.function_name,a.function_name,''),e.state_item,e.value,e.action_id,e.reference FROM event e JOIN norm_record n ON n.record_id=e.record_id LEFT JOIN action a ON a.action_id=e.action_id WHERE n.analysis_run_id=$run AND n.utc_s IS NOT NULL ORDER BY n.utc_s,e.event_id";
        query.Parameters.AddWithValue("$run", data.Result.AnalysisRunId);
        using (var reader = query.ExecuteReader())
        while (reader.Read())
        {
            string S(int i) => reader.IsDBNull(i) ? "" : reader.GetString(i);
            var type=S(4);var function=S(5);var item=S(6);var value=S(7); var label=Describe(type,function,item,value);
            if(label is null)
            {
                label=Fallback(type,item,value);
                if(!reader.IsDBNull(9))
                    try { using var reference=JsonDocument.Parse(S(9)); if(reference.RootElement.ValueKind==JsonValueKind.Object&&reference.RootElement.TryGetProperty("label",out var codeLabel)&&codeLabel.ValueKind==JsonValueKind.String&&codeLabel.GetString() is {Length:>0} text) label=(label.Value.Category,label.Value.Category+" 기록 · "+text); } catch(JsonException) { }
            }
            var domain = type is "request" or "response" ? type+":"+function+":"+(reader.IsDBNull(8)?reader.GetInt64(0):reader.GetInt64(8)) : type+":"+item;
            facts.Add(new(label.Value.Category,label.Value.Title,S(1),reader.IsDBNull(2)?null:reader.GetInt64(2),reader.GetDouble(3),domain,[new(reader.GetInt64(0))]));
        }
        query.CommandText = "WITH points AS (SELECT record_id,source_type,session_id,utc_s,break_before,lag(record_id) OVER (PARTITION BY session_id ORDER BY utc_s,source_order,record_id) AS previous_record,lag(utc_s) OVER (PARTITION BY session_id ORDER BY utc_s,source_order,record_id) AS previous_utc FROM norm_record WHERE analysis_run_id=$run AND session_id IS NOT NULL AND segment_no IS NOT NULL AND pos_kind='gnss' AND pos_status='valid' AND utc_s IS NOT NULL) SELECT record_id,source_type,session_id,utc_s,previous_record,previous_utc,break_before FROM points WHERE break_before IN ('gap','missing','reset','time_reverse')";
        using (var reader=query.ExecuteReader()) while(reader.Read())
        {
            var source=reader.GetString(1);var session=reader.GetInt64(2);var end=reader.GetDouble(3);
            var reason=BoundaryLabel(reader.GetString(6));
            if (!reader.IsDBNull(4)) facts.Add(new("위치 기록 끊김",reason+" 전 위치 표본",source,session,reader.GetDouble(5),"gap-start",[new(reader.GetInt64(4),true)]));
            facts.Add(new("위치 기록 끊김",$"구간 시작 · {reason}",source,session,end,"gap-end",[new(reader.GetInt64(0),true)]));
        }
        var output=new List<TimelineFact>();var latest=new Dictionary<(string,long?,string),int>();
        foreach(var fact in facts.OrderBy(f=>f.Utc).ThenBy(f=>f.Evidence[0].Id))
        {
            var key=(fact.Source,fact.Session,fact.Domain);
            if(!fact.Domain.StartsWith("gap")&&latest.TryGetValue(key,out var index)&&output[index].Title==fact.Title&&fact.Utc-output[index].Utc<=2)
                output[index]=output[index] with {Evidence=output[index].Evidence.Concat(fact.Evidence).ToArray()};
            else {latest[key]=output.Count;output.Add(fact);}
        }
        return output.ToArray();
    }
    public static (string Category,string Title)? Describe(string type,string function,string item,string value)
    {
        if(type is "request" or "response")
        {
            var meaning=function switch {
                "takeoff_request" or "takeOff" => ("이륙","이륙"), "pre_takeoff_request" => ("이륙","이륙 준비"),
                "force_land_request" => ("착륙","강제 착륙"), "land" => ("착륙","착륙"),
                "camera_start_video_request" => ("촬영","동영상 촬영 시작"),
                "set_flight_mode_to_manual_request" => ("비행 모드","수동 비행 전환"),
                "set_flight_mode_request" or "set_trajectory_public_params_request" => ("비행 모드","비행 모드 설정 변경"),
                "abort_flight_new_request" or "abort_flight_request" => ("비행 중단","비행 중단"),
                "manual_control_takeover_request" => ("비행 모드","수동 조종 전환"), _ => ((string,string)?)null};
            return meaning is {} m ? (m.Item1,m.Item2+(type=="request"?" 요청 기록":" 요청 응답 기록")) : null;
        }
        if(type=="capture") return ("촬영","촬영물 기록 확인");
        if(type=="warning")
        {
            if(value.Contains("TRACKING_TARGET_LOST")) return ("자동 추적","추적 대상 상실 경고");
            if(value.Contains("COLLISION")) return ("비행 경고","충돌 관련 경고 기록");
            if(value.Contains("EXCESSIVE_ATTITUDE")) return ("비행 경고","기체 자세 관련 경고 기록");
            return null;
        }
        if(type!="state_change") return null;
        if(item=="flight_state") return value.ToLowerInvariant() switch {
            "pre_takeoff" => ("이륙","이륙 준비 상태 확인"),
            "taking_off" or "flight_control_state_takeing_off" => ("이륙","이륙 진행 상태 확인"),
            "flying_manual" => ("수동 비행","수동 비행 상태 확인"),
            "flying_traj" => ("자동 비행","자동 비행 상태 확인"),
            "flight_control_state_flying" => ("비행","비행 상태 확인"),
            "landing" or "flight_control_state_landing" => ("착륙","착륙 진행 상태 확인"),
            "fly_back" => ("귀환","귀환 상태 확인"),
            "idle" or "flight_control_state_disarm" => ("비행 종료","대기 상태 전환 기록"), _ => null};
        if(item=="on_ground") return value switch { "0" => ("비행","공중 상태 보고"), "1" => ("비행 종료","지상 상태 보고"), _=>null };
        if(item=="flight_mode") return value switch {
            "FOLLOW"=> ("자동 추적","추종 모드 보고"), "MANUAL"=>("수동 비행","수동 모드 보고"),
            "HOVER"=>("비행 모드","호버 모드 보고"), "RETREAT_FOLLOW"=>("자동 추적","후진 추종 모드 보고"), _=>null};
        return null;
    }
    public static string BoundaryLabel(string reason) => reason switch
    {
        "gap" => "시간 공백", "missing" => "위치 관측 누락", "reset" => "시계 초기화", "time_reverse" => "기록 순서 역전", _ => "구간 경계"
    };
    public static (string Category,string Title) Fallback(string type,string item,string value)
    {
        var state = item switch {
            "flight_state" => "비행 상태", "flight_mode" => "비행 모드", "flight_substate" => "세부 비행 상태",
            "flight_task" => "비행 작업", "motor_state" => "모터 상태", "tracking_state" => "추적 상태",
            "target_detection_state" => "대상 탐지 상태", "command_state" => "명령 상태", _ => "상태" };
        var category = type switch { "request"=>"요청", "response"=>"응답", "start"=>"실행 단계", "end"=>"실행 단계", "approve"=>"요청 판정", "control_input"=>"조종 입력", "warning"=>"경고", "state_change"=>state, _=>"사건 기록" };
        // Unknown manufacturer values remain observations, never decoded verdicts.
        try { using var scalar=JsonDocument.Parse(value); if(scalar.RootElement.ValueKind==JsonValueKind.String) value=scalar.RootElement.GetString()??value; } catch(JsonException) { }
        var detail = type is "state_change" or "warning" && value.Length > 0 && value.Length <= 120 && !value.TrimStart().StartsWith('{') && !value.TrimStart().StartsWith('[') ? " · "+value : "";
        return (category, category+" 기록"+detail);
    }
    public static TimelineStory[] Stories(CasePresentation data,long? session,double? from,double? to,string? source)
    {
        HashSet<long>? scope=session is {} id ? [id] : null;
        if(scope is not null) foreach(var peer in data.LinkedSessions(session).Where(l=>l.State=="linked")) scope.Add(peer.Id);
        var facts=data.TimelineFacts.Where(f=>(scope is null||f.Session is {} s&&scope.Contains(s))&&(from is null||f.Utc>=from)&&(to is null||f.Utc<=to)&&(source is null||f.Source==source));
        var stories=new List<TimelineStory>();
        foreach(var fact in facts)
        {
            var index=stories.FindLastIndex(story => story.Category==fact.Category&&story.Facts.Length<3&&fact.Utc-story.Facts[0].Utc<=120&&(session is not null||story.Facts[0].Session==fact.Session));
            if(index>=0)
                stories[index]=stories[index] with {Facts=stories[index].Facts.Append(fact).ToArray()};
            else stories.Add(new(fact.Category,[fact]));
        }
        return stories.ToArray();
    }
    public static CaseRecord Record(CasePresentation data,TimelineFact fact)
    {
        var reference=fact.Evidence[0];CaseRecord? record;
        if(!reference.Position) record=data.Event(reference.Id);
        else
        {
            using var db=AnalysisResultReader.Open(data.Result.AnalysisDatabase);using var query=db.CreateCommand();
            query.CommandText="SELECT source_record_id,lat,lon,segment_no,break_before FROM norm_record WHERE analysis_run_id=$run AND record_id=$record";
            query.Parameters.AddWithValue("$run",data.Result.AnalysisRunId);query.Parameters.AddWithValue("$record",reference.Id);
            using var reader=query.ExecuteReader();if(!reader.Read()) throw new InvalidOperationException("위치 표본 근거를 찾을 수 없습니다.");
            var origin=data.Origin(reader.GetString(0));
            var raw=JsonSerializer.Serialize(new {Utc=fact.Utc,Latitude=reader.GetDouble(1),Longitude=reader.GetDouble(2),Segment=reader.GetInt64(3),Boundary=reader.IsDBNull(4)?null:reader.GetString(4)});
            record=new("position:"+reference.Id,CasePresentation.Utc(fact.Utc).ToString("yyyy-MM-dd"),CasePresentation.Utc(fact.Utc).ToString("HH:mm:ss.fff"),fact.Title,CasePresentation.SourceName(fact.Source),origin.Path,origin.Locator,raw,null,fact.Utc,SessionId:fact.Session,RecordId:reference.Id,CanOpenOriginal:origin.Available);
        }
        if(record is null) throw new InvalidOperationException("사건 요약의 원본 근거를 찾을 수 없습니다.");
        return record with {Title=fact.Title};
    }
}
