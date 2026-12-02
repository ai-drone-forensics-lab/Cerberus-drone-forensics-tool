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

    public static string ConnectionDetail(IEnumerable<LinkedSessionChoice> links) =>
        "현재 선택한 비행 기준이며 사건 전체의 연결 상태와 별개입니다.\n" + string.Join("\n", links.Select(l =>
            $"{l.Label} · {l.State}\n일치 근거: {l.Matched}\n불일치·보류 근거: {l.Mismatched}"));
}
