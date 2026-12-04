using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using Cerberus.Desktop.Services;

namespace Cerberus.Desktop.Views;

public partial class RecordsView
{
    private void ShowAssessment(CasePresentation data,long id,Action closeInspector,Action<long> showSession)
    {
        var assessment=AssessmentPresentation.Detail(data,id);
        var title=AssessmentPresentation.RuleLabel(assessment.Rule)+" · "+AssessmentPresentation.StatusLabel(assessment.Status);
        var dialog=new Window{Owner=Window.GetWindow(this),Title=UiLanguage.Get(title),Width=780,Height=640,MaxHeight=SystemParameters.WorkArea.Height*.9,WindowStartupLocation=WindowStartupLocation.CenterOwner,FontFamily=(FontFamily)FindResource("BodyFont"),Foreground=Brush("#405866"),Background=Brush("#EDF2F7F9")};
        var layout=new DockPanel{Margin=new Thickness(22)};var header=new DockPanel{Margin=new Thickness(0,0,0,14)};
        var close=Button("×",(_,_)=>dialog.Close());DockPanel.SetDock(close,Dock.Right);header.Children.Add(close);header.Children.Add(new TextBlock{Text=UiLanguage.Get(title),FontSize=19,FontWeight=FontWeights.Bold});DockPanel.SetDock(header,Dock.Top);layout.Children.Add(header);
        var body=new StackPanel();layout.Children.Add(new ScrollViewer{Content=body,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled});
        void TextLine(string value,bool strong=false){body.Children.Add(new TextBlock{Text=UiLanguage.Get(value),TextWrapping=TextWrapping.Wrap,Margin=new Thickness(0,0,0,10),FontSize=12,FontWeight=strong?FontWeights.SemiBold:FontWeights.Normal});}
        void Raw(string heading,string raw){body.Children.Add(new Expander{Header=UiLanguage.Get(heading),Content=new TextBox{Text=UiLanguage.Get(AssessmentPresentation.Explain(raw)),IsReadOnly=true,TextWrapping=TextWrapping.Wrap,Background=Brush("#80FFFFFF"),BorderThickness=new Thickness(0),Padding=new Thickness(10)},Margin=new Thickness(0,0,0,12)});}
        void GoSession(long session)
        {dialog.Close();showSession(session);}
        TextLine(data.Session(assessment.Session)?.Label??"평가 세션 미확인",true);
        TextLine(AssessmentPresentation.LimitsNotice);
        TextLine($"규칙: {assessment.Rule} · 버전 {assessment.Version}\n평가 시각: {assessment.From:R} — {assessment.To:R}\n평가 시계: {assessment.Timeline} / {assessment.Clock??"미기록"}");
        Raw("저장된 임계값·파라미터",assessment.Parameters);Raw("미충족 요구사항",assessment.Missing);Raw("판정 한계",assessment.Limits);
        body.Children.Add(new TextBox{Text=UiLanguage.Get("결합 판정·보류 사유")+"\n"+UiLanguage.Get(AssessmentPresentation.Explain(assessment.Detail)),IsReadOnly=true,TextWrapping=TextWrapping.Wrap,Background=Brush("#50FFFFFF"),BorderThickness=new Thickness(0),Padding=new Thickness(10),Margin=new Thickness(0,0,0,14)});
        TextLine("연결된 세션과 시계 관계",true);
        if(assessment.Links.Length==0)TextLine("연결된 세션 없음 · 다른 시계의 근거를 임의로 결합하지 않습니다.");
        foreach(var link in assessment.Links)
        {
            var row=new StackPanel{Orientation=Orientation.Horizontal};
            foreach(var session in new[]{link.Aircraft,link.Device})row.Children.Add(Button(data.Session(session)?.Label??"세션 미확인",(_,_)=>GoSession(session)));
            body.Children.Add(row);TextLine(AssessmentPresentation.LinkDescription(link));
        }
        TextLine($"평가 근거 {assessment.Evidence.Length}개 · 원시 시각과 평가 시계 보정 시각을 구분합니다.",true);
        foreach(var evidence in assessment.Evidence)
        {
            TextLine(AssessmentPresentation.BearingLabel(evidence.Bearing)+" · "+evidence.Role+" · "+evidence.First.Source,true);
            TextLine(evidence.TimeDescription);
            TextLine("출처 세션: "+(data.Session(evidence.First.SessionId)?.Label??"미확인")+(evidence.LinkId is null?" · 상대 세션 연결 미사용":" · 저장된 세션 연결 사용"));
            var buttons=new WrapPanel();
            buttons.Children.Add(Button("근거 기록",(_,_)=>ShowDetail("평가 근거 · "+AssessmentPresentation.BearingLabel(evidence.Bearing),evidence.Kind,evidence.TimeDescription,[evidence.First],AssessmentPresentation.LimitsNotice)));
            if(evidence.First.RecordId!=evidence.Last.RecordId)buttons.Children.Add(Button("마지막 근거 기록",(_,_)=>ShowDetail("마지막 평가 근거",evidence.Kind,"",[evidence.Last],AssessmentPresentation.LimitsNotice)));
            var original=Button("원본 위치 열기",(_,_)=>{dialog.Close();closeInspector();OriginalRequested?.Invoke(evidence.First.Path,evidence.First.Locator);});
            original.IsEnabled=evidence.First.CanOpenOriginal&&evidence.First.Path.Length>0;original.ToolTip=original.IsEnabled?evidence.First.Locator:"검증된 원본 파일 경로가 연결되지 않았습니다.";buttons.Children.Add(original);
            if(evidence.First.SessionId is {} session)buttons.Children.Add(Button("출처 세션으로 이동",(_,_)=>GoSession(session)));
            body.Children.Add(buttons);Raw("저장된 근거 상세",evidence.Detail);
        }
        dialog.Content=layout;dialog.PreviewKeyDown+=(_,e)=>{if(e.Key==System.Windows.Input.Key.Escape)dialog.Close();};dialog.ShowDialog();
    }
}
