namespace Cerberus.Desktop.Services;

// Display stored verdicts independently of the presence of direct observations.
public static class BehaviorPresentation
{
    public static string ExecutionLabel(ActionChoice? action) => "실행 · " + (action?.Execute switch
    {
        "user_request" => "요청 귀속",
        "aircraft_internal" => "기체 내부 귀속",
        _ => "판정 미확정"
    });

    public static string ExecutionDetail(ActionChoice? action, BehaviorObservation[] observations)
    {
        var direct = observations.Count(o => o.Phase == "execute");
        var adopted = observations.Count(o => o.Phase == "execute" && o.Accepted);
        var states = observations.Count(o => o.Phase == "state_change" && o.Accepted);
        return ExecutionLabel(action) + (action?.Execute == "user_request" ? " · 요청에 따른 실행 판정" : "")
            + $"\n직접 실행 관측 {direct}건 · 채택 {adopted}건\n채택된 상태 변화 {states}건"
            + "\n엔진의 실행 귀속 판정이며 물리적인 목표 달성·성공을 뜻하지 않습니다."
            + (action is null ? "" : $"\n엔진 판정: {action.Execute}\n판정 사유: {action.Reason}\n미확정 근거: {action.Missing}");
    }

    public static string ConnectionLabel(bool hasContext, IEnumerable<LinkedSessionChoice> links) =>
        hasContext ? "현재 비행 · 연결 확정/선택" : links.Any(l => l.State == "pending")
            ? "현재 비행 · 연결 보류" : "현재 비행 · 연결 없음";

    public static string RecordTitle(string title)
    {
        if (title.Contains("command_state") || title.Contains("control_input")) return "명령 상태 기록";
        var fields = new Dictionary<string, string> { ["flight_mode"] = "비행 모드", ["flight_task"] = "비행 작업", ["motor_state"] = "모터 상태", ["flight_state"] = "비행 상태", ["on_ground"] = "지상 여부" };
        foreach (var pair in fields)
            if (title.Contains(pair.Key))
            {
                var index = title.IndexOf('=');
                var value = index >= 0 ? title[(index + 1)..].Trim() : "";
                value = value switch { "in air" => "공중", "on ground" => "지상", _ => value };
                return pair.Value + (value.Length > 0 && value.Length < 40 && !value.Contains('{') ? " · " + value : " 기록");
            }
        return title.Replace("basic_cmd_go_home", "귀환 요청").Replace("basic_cmd_exit_landing", "착륙 중단 요청").Replace("basic_cmd_auto_landing", "자동 착륙 요청").Replace("Tracking on", "추적 시작 기록");
    }

    public static string ConnectionDetail(IEnumerable<LinkedSessionChoice> links)
    {
        var summaries = new List<string>();
        foreach (var link in links)
        {
            var state = link.State switch { "linked" => "연결 확정", "pending" => "연결 보류", _ => "연결 미확정" };
            var start = link.Label.Contains(" · ") ? link.Label[(link.Label.IndexOf(" · ", StringComparison.Ordinal) + 3)..] : "미확인";
            var lines = new List<string> { $"연결 출처   {link.Source}", $"대상 비행 시작   {start}", $"연결 판정   {state}" };
            try
            {
                using var json = System.Text.Json.JsonDocument.Parse(link.Matched.Length > 0 ? link.Matched : "{}");
                var root = json.RootElement;
                if (root.TryGetProperty("aircraft_serial", out var serial) && serial.ValueKind == System.Text.Json.JsonValueKind.Array)
                    lines.Add("기체 식별   일련번호 일치: " + string.Join(", ", serial.EnumerateArray().Select(v => v.ToString())));
                if (root.TryGetProperty("position", out var position) && position.ValueKind == System.Text.Json.JsonValueKind.Object)
                {
                    if (position.TryGetProperty("pairs", out var pairs)) lines.Add($"위치 비교   기록 {pairs}쌍 비교");
                    if (position.TryGetProperty("median_m", out var median)) lines.Add($"위치 차이   중앙값 {median} m");
                }
            }
            catch (System.Text.Json.JsonException) { lines.Add("일치 근거   요약할 수 없는 형식입니다. 원본 분석 데이터를 확인하세요."); }
            summaries.Add(string.Join("\n", lines));
        }
        return summaries.Count == 0 ? "이 출처에 대한 비행 연결 정보가 없습니다." : string.Join("\n\n", summaries);
    }
}
