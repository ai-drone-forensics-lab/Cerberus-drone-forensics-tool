using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using Cerberus.Desktop.Models;
using Cerberus.Desktop.Services;
using WCanvas = System.Windows.Controls.Canvas;
using ShapePath = System.Windows.Shapes.Path;

namespace Cerberus.Desktop.Views;

public partial class RecordsView
{
    private void DrawActualMindmap()
    {
        var data = workspace.Presentation!;
        var action = ActionPicker.SelectedItem as ActionChoice;
        var observations = action is null ? [] : data.BehaviorEvidence(action);
        var primary = SelectedSession ?? action?.SessionId;
        var links = data.LinkedSessions(primary);
        var identities = data.Identities().Where(i => i.Kind == "aircraft").ToArray();
        var sourceNames = new[] { "기체", "Android", "iOS" };
        var sourceKeys = new[] { "aircraft", "android", "ios" };
        var contexts = sourceNames.ToDictionary(s => s, _ => new List<long>());
        if (data.Session(primary) is { } own) contexts[CasePresentation.SourceName(own.Source)].Add(own.Id);
        foreach (var link in links.Where(l => l.State == "linked")) contexts[link.Source].Add(link.Id);
        var behaviors = sourceNames.ToDictionary(s => s, s => contexts[s].Distinct().SelectMany(id => data.GraphSessionEvidence(id)).DistinctBy(r => r.Id).ToArray());
        var media = sourceNames.ToDictionary(s => s, s => contexts[s].Distinct().SelectMany(id => data.GraphSessionEvidence(id, true)).DistinctBy(r => r.Id).ToArray());
        var geometry = CaseFixture.Current.Graph.GetProperty("nodes").EnumerateArray().ToDictionary(n => n.GetProperty("id").GetString()!);
        var boxes = new Dictionary<string, (double X, double Y, double W)>();
        Empty.Visibility = Visibility.Collapsed;
        Count.Text = action is null ? "사건 식별 관측" : $"{observations.Select(o => o.Record.Id).Distinct().Count()}개 행동 근거 · UTC";
        Caption.Text = "표시 범위 · 식별은 사건 전체, 행위·촬영물은 선택 비행과 연결이 확정된 비행의 기록입니다.\n연결선 · 요청·제어 선은 분석 엔진이 찾은 근거이며, 점선은 연결이 보류된 관계입니다.\n실행 귀속 · 요청과 실행 기록이 연결됐다는 뜻이며, 실제 동작 성공을 뜻하지는 않습니다.";
        Caption.Foreground=Brush("#657D8C");
        string limit = "같은 식별값, 같은 비행, 같은 요청의 인과관계는 서로 다른 판단입니다. 연결 보류와 미관측을 확정으로 바꾸지 않습니다.";
        void Node(string id, string text, string type, CaseRecord[] rows, string detail = "", Action? open = null, double? x = null, double? y = null, double? width = null)
        {
            if (geometry.TryGetValue(id, out var position))
            { x ??= position.GetProperty("x").GetDouble(); y ??= position.GetProperty("y").GetDouble(); width ??= position.GetProperty("w").GetDouble(); }
            var box = (X: x ?? 0, Y: y ?? 0, W: width ?? 180); boxes[id] = box;
            var button = Button(text, (_, _) => { if (open is not null) open(); else ShowDetail(text, action?.Function ?? "사건 기록", detail, rows, limit); });
            button.Style = (Style)FindResource("GraphNode"); button.Width = box.W; button.Height = 30; button.FontSize = 12;
            button.Content = new TextBlock { Text = text, TextTrimming = TextTrimming.CharacterEllipsis, MaxWidth = box.W - 16, VerticalAlignment = VerticalAlignment.Center };
            button.ToolTip = text + (detail.Length > 0 ? "\n" + detail : "");
            button.Background = Brush(type is "root" ? "#2B9EB7C5" : type is "category" ? "#3DB2CBD8" : type is "shared" ? "#65DCEAF1" : "#65FFFFFF");
            button.BorderBrush = Brush(type is "weak" ? "#AD9979" : type is "empty" ? "#99C6D5DF" : "#B0FFFFFF");
            if (type == "empty") button.Opacity = .62;
            WCanvas.SetLeft(button, box.X); WCanvas.SetTop(button, box.Y - 15); Canvas.Children.Add(button);
        }
        void Wire(string from, string to, bool weak = false)
        {
            if (!boxes.TryGetValue(from, out var a) || !boxes.TryGetValue(to, out var b)) return;
            var x = a.X + a.W; var mid = (x + b.X) / 2; var radius = Math.Min(12, Math.Abs(b.Y - a.Y) / 2); var direction = Math.Sign(b.Y - a.Y);
            var path = Math.Abs(a.Y - b.Y) < 1 ? $"M{x} {a.Y} H{b.X}" : FormattableString.Invariant($"M{x} {a.Y} H{mid-radius} Q{mid} {a.Y} {mid} {a.Y+radius*direction} V{b.Y-radius*direction} Q{mid} {b.Y} {mid+radius} {b.Y} H{b.X}");
            var line = new ShapePath { Data = Geometry.Parse(path), Stroke = Brush(weak ? "#AD9979" : "#9BADB9"), StrokeThickness = 1.1, IsHitTestVisible = false };
            if (weak) line.StrokeDashArray = new DoubleCollection([3, 4.5]); Canvas.Children.Insert(0, line);
        }
        void Match(string from, string to, string label, bool weak = false, double right = 805, double? noteY = null)
        {
            var a = boxes[from]; var b = boxes[to];
            var line = new ShapePath { Data = Geometry.Parse(FormattableString.Invariant($"M{a.X+a.W} {a.Y} H{right-12} Q{right} {a.Y} {right} {a.Y+12} V{b.Y-12} Q{right} {b.Y} {right-12} {b.Y} H{b.X+b.W}")), Stroke = Brush(weak ? "#AD9979" : "#6D8E9E"), StrokeThickness = 1.2 };
            if (weak) line.StrokeDashArray = new DoubleCollection([3,4.5]); Canvas.Children.Insert(0,line);
            var note = Text(label, 10, weak ? "#AD9979" : "#7897A4"); WCanvas.SetLeft(note, right + 20); WCanvas.SetTop(note, noteY ?? (a.Y+b.Y)/2 - 7); Canvas.Children.Add(note);
        }
        Node("start", "기록", "root", []); Node("root", primary is null ? "사건 기록" : "선택 비행", "root", [], data.Session(primary)?.Label ?? "사건 전체"); Wire("start", "root");
        foreach (var pair in new[] { ("id","식별"), ("act","행위"), ("req","요청·제어"), ("media","촬영물") }) { Node(pair.Item1,pair.Item2,"category",[]); Wire("root",pair.Item1); }
        var identityNodes = new[] { "id-a", "id-d", "id-i" };
        var commonIdentity = identities.OrderByDescending(i => i.Sources.Length).ThenByDescending(i => i.Count).FirstOrDefault();
        var shownIdentities = new IdentityChoice?[3];
        for (var i=0;i<3;i++)
        {
            var source = sourceNames[i]; var found = commonIdentity?.Sources.Contains(sourceKeys[i]) == true ? commonIdentity : identities.FirstOrDefault(g => g.Sources.Contains(sourceKeys[i]));
            shownIdentities[i] = found;
            Node(identityNodes[i], source + " · " + (found?.Masked ?? "식별값 미확인"), found is null ? "empty" : "shared", [], "사건 전체의 기체 식별 관측 · 동일 비행 연결과 별개", found is null ? null : () => ShowDetail(source + " · 기체 식별", "실제 식별 관측", $"{found.Count}개 관측 · 출처별 최대 6개", data.IdentityEvidence(found), limit));
            Wire("id",identityNodes[i]);
        }
        if (shownIdentities[0] is { } first && shownIdentities[1]?.Hash == first.Hash) Match("id-a","id-d","기체 식별값 일치");
        if (shownIdentities[0] is { } aircraft && shownIdentities[2]?.Hash == aircraft.Hash) Match("id-a","id-i","기체 식별값 일치",right:825);
        var sourceNodes = new[] { "as", "ds", "is" };
        string Human(CaseRecord record)
        {
            var title=record.Title; var lower=title.ToLowerInvariant();
            if (lower.Contains("taking_off")||lower.Contains("takeing_off")) return "이륙 상태 관측";
            if (lower.Contains("landing")) return "착륙 상태 관측";
            if (lower.Contains("flying")||lower.Contains("flight_state = 5")) return "비행 상태 관측";
            if (lower.Contains("follow")) return "추종 모드 관측";
            if (lower.Contains("idle")) return "대기 상태 관측";
            if (title.StartsWith("시작")) return title.Replace("시작 · ", "절차 · ");
            return title;
        }
        for(var i=0;i<3;i++)
        {
            var source=sourceNames[i]; var rows=behaviors[source]; var sourceLinks=links.Where(l=>l.Source==source).ToArray();
            var connection = BehaviorPresentation.ConnectionDetail(sourceLinks);
            var groups=rows.GroupBy(Human).ToArray();
            var center=218+i*82;
            Node(sourceNodes[i],source+(groups.Length>0?$" · {groups.Length}종":""),contexts[source].Count>0?"shared":"empty",rows,"선택/연결 확정 비행: "+string.Join(" / ",contexts[source].Select(id=>data.Session(id)?.Label))+"\n"+connection+"\n세션별 대표 관측 최대 18개에서 유형별 표시. 선택 행동의 인과 근거와 별도입니다.",x:405,y:center,width:110); Wire("act",sourceNodes[i]);
            if(groups.Length==0)
            {
                var empty="behavior-empty-"+i;
                Node(empty,contexts[source].Count>0?"행위 관측 없음":BehaviorPresentation.ConnectionLabel(false,sourceLinks),"empty",[],connection,x:545,y:center,width:280);
                Wire(sourceNodes[i],empty);continue;
            }
            // Equal fixed-size lanes keep all sources visible without increasing canvas height.
            var count=Math.Min(12,groups.Length);var columns=Math.Min(4,count);var rowCount=(count+columns-1)/columns;
            var panel=new Border{Width=530,Height=rowCount*24+8,CornerRadius=new CornerRadius(10),Background=Brush("#22FFFFFF")};
            WCanvas.SetLeft(panel,535);WCanvas.SetTop(panel,center-panel.Height/2);Canvas.Children.Add(panel);
            var block="behavior-block-"+i;boxes[block]=(535,center,0);Wire(sourceNodes[i],block);
            for(var j=0;j<count;j++)
            {
                var overflow=j==11&&groups.Length>12;
                var sample=overflow?groups.Skip(j).SelectMany(g=>g).ToArray():groups[j].ToArray();
                var label=overflow?$"추가 {groups.Length-j}종 보기":groups[j].Key;
                var leaf="behavior-"+i+"-"+j;
                Node(leaf,label,"value",sample,connection+"\n"+(overflow?"남은 모든 유형의 대표 관측":"유형별 대표 관측")+" · 실제 상태/절차/경고 관측 · 물리적 실행 확정과 별개",x:545+(j%columns)*130,y:center+(j/columns-(rowCount-1)/2.0)*24,width:120);
                var button=Canvas.Children.OfType<Button>().Last();button.Height=22;button.FontSize=11;WCanvas.SetTop(button,boxes[leaf].Y-11);
                button.Tag=leaf;
            }
        }
        var phases=new[]{("request","요청","rq",465.0,448.0,210.0),("receive","응답","ac",465.0,490.0,210.0),("execute","실행","exec",855.0,448.0,140.0),("state_change","상태 변화","state",855.0,490.0,140.0)};
        foreach(var (phase,label,id,x,y,width) in phases)
        {
            var entries=observations.Where(o=>o.Phase==phase).ToArray(); var sources=string.Join(" / ",entries.Select(o=>o.Record.Source).Distinct());
            if (phase == "execute")
            {
                var support = observations.Where(o => o.Phase == "execute" || o.Phase == "state_change" && o.Accepted).ToArray();
                Node(id, BehaviorPresentation.ExecutionLabel(action), action?.Execute is "user_request" or "aircraft_internal" ? "shared" : "weak",
                    support.Select(o => o.Record).DistinctBy(r => r.Id).ToArray(), BehaviorPresentation.ExecutionDetail(action, observations)
                    + "\n" + string.Join("\n", support.Select(o => o.Record.Source+" · "+o.Record.Time+" UTC · "+(o.Accepted?"근거 채택":"연결 보류")+" · "+o.Basis)), x:x,y:y,width:width);
                continue;
            }
            Node(id,label+" · "+(entries.Length==0?"근거 없음":(id is "rq" or "ac"?sources+" · ":"")+entries.Length+"건"),entries.Length==0?"empty":entries.Any(e=>!e.Accepted)?"weak":"shared",entries.Select(e=>e.Record).ToArray(),string.Join("\n",entries.Select(e=>e.Record.Source+" · "+e.Record.Time+" UTC · "+(e.Accepted?"근거 채택":"연결 보류")+" · "+e.Basis))+"\n실제 요청/응답/실행/상태 기록이며, 인과 채택 여부는 엔진 판정을 유지합니다.",x:x,y:y,width:width);
        }
        Wire("req","rq"); Wire("req","ac");
        if(observations.Any(o=>o.Phase=="request")&&observations.Any(o=>o.Phase=="receive")) Match("rq","ac",action?.LinkState=="linked"?"요청·응답 근거":"요청·응답 · 연결 보류",action?.LinkState!="linked",right:790,noteY:513);
        foreach(var (phase,id) in new[]{("execute","exec"),("state_change","state")})
            if(observations.Any(o=>o.Phase=="request")&&observations.Any(o=>o.Phase==phase)) Wire("rq",id,observations.Any(o=>o.Phase==phase&&!o.Accepted));
        if (!observations.Any(o => o.Phase == "execute") && observations.Any(o => o.Phase == "request")
            && observations.Any(o => o.Phase == "state_change" && o.Accepted) && action?.Execute == "user_request")
            Wire("rq", "exec", action.LinkState != "linked");
        var mediaNodes=new[]{"p1","p2","p3"};
        for(var i=0;i<3;i++)
        {
            var source=sourceNames[i];var rows=media[source];
            Node(mediaNodes[i],source+" · "+(rows.Length>0?rows[0].Title:"촬영물 관측 없음"),rows.Length>0?"shared":"empty",rows,"연결 확정 비행의 촬영 관측입니다. 매체 ID 연결은 원본 근거가 있을 때만 확정합니다.");Wire("media",mediaNodes[i]);
        }
        // Equal filenames remain candidates; no media-ID or causality match is invented.
        if(media["Android"].Any(a=>media["iOS"].Any(b=>a.Title==b.Title))) Match("p2","p3","파일명만 일치 · 후보",true,right:870);
    }
}
