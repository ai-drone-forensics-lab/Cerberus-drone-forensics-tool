using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using Cerberus.Desktop.Services;

namespace Cerberus.Desktop.Views;

public partial class RecordsView
{
    private sealed record ObservationRow(Models.CaseRecord Record)
    {
        public string Label => UiLanguage.Get($"{Record.Date} {Record.Time} · {Record.Source} · {Record.Title}");
    }
    private void ObservationsClick(object sender,RoutedEventArgs e)
    {
        if(workspace.Presentation is not {} data)return;
        var dialog=new Window {Owner=Window.GetWindow(this),Title=UiLanguage.Get("기록 목록"),Width=720,Height=530,WindowStartupLocation=WindowStartupLocation.CenterOwner,FontFamily=(FontFamily)FindResource("BodyFont"),WindowStyle=WindowStyle.None,AllowsTransparency=true,Background=Brush("#00000000"),Foreground=Brush("#405866")};
        var grid=new Grid {Margin=new Thickness(18)};grid.RowDefinitions.Add(new(){Height=GridLength.Auto});grid.RowDefinitions.Add(new());grid.RowDefinitions.Add(new(){Height=GridLength.Auto});
        var picker=new ComboBox {ItemsSource=new[]{"상태 구간","RC 관측","보고 측정값","관측 흐름","사건 평가"},Style=(Style)FindResource("GlassSelect"),Margin=new Thickness(0,0,0,10)};
        var optionTemplate = new DataTemplate();
        var optionLabel = new FrameworkElementFactory(typeof(TextBlock));
        optionLabel.SetBinding(TextBlock.TextProperty, new System.Windows.Data.Binding { Converter = new UiTextConverter() });
        optionTemplate.VisualTree = optionLabel; picker.ItemTemplate = optionTemplate;
        var summary=new TextBlock{TextWrapping=TextWrapping.Wrap,FontSize=11,Margin=new Thickness(0,0,0,8)};
        var list=new ListBox {Background=Brush("#50FFFFFF"),BorderThickness=new Thickness(0),DisplayMemberPath="Label"};Grid.SetRow(list,1);
        var footer=new DockPanel {Margin=new Thickness(0,10,0,0)};Grid.SetRow(footer,2);var label=new TextBlock {VerticalAlignment=VerticalAlignment.Center};
        var previous=Button("이전",(_,_)=>{});var next=Button("다음",(_,_)=>{});DockPanel.SetDock(previous,Dock.Left);DockPanel.SetDock(next,Dock.Right);footer.Children.Add(previous);footer.Children.Add(next);footer.Children.Add(label);
        var page=0;var generation=0;var inspectedSession=SelectedSession;
        async void Refresh()
        {
            var version=++generation;list.IsEnabled=false;previous.IsEnabled=next.IsEnabled=false;
            try
            {
                var kind=(string)picker.SelectedItem;var session=inspectedSession;var index=page;
                var slice=await Task.Run(()=>ObservationPresentation.Read(data,kind,session,index));
                if(version!=generation)return;
                list.ItemsSource=slice.Records.Select(r=>new ObservationRow(r));label.Text=$"{slice.Total:N0}개{(kind=="사건 평가"?" 평가 · 사건 수와 별개":"")} · {page+1} 페이지";
                summary.Text=(session is {} selected?data.Session(selected)?.Label+" · ":"사건 전체 · ")+(kind=="사건 평가"?AssessmentPresentation.Summary(data,session):"");summary.Visibility=Visibility.Visible;
                previous.IsEnabled=page>0;next.IsEnabled=(page+1)*18<slice.Total;
            }
            catch(Exception error) when(error is Microsoft.Data.Sqlite.SqliteException or System.IO.IOException){label.Text=error.Message;}
            finally{if(version==generation)list.IsEnabled=true;}
        }
        picker.SelectionChanged+=(_,_)=>{page=0;Refresh();};previous.Click+=(_,_)=>{page--;Refresh();};next.Click+=(_,_)=>{page++;Refresh();};
        list.MouseDoubleClick+=(_,_)=>
        {
            if(list.SelectedItem is not ObservationRow row)return;
            if(row.Record.Id.StartsWith("assessment:")&&long.TryParse(row.Record.Id[11..],out var id))ShowAssessment(data,id,()=>dialog.Close(),session=>{inspectedSession=session;page=0;Refresh();});
            else ShowDetail(row.Record.Title,row.Record.Source,"",[row.Record],"관측·후보·근거 부족은 요청 또는 실행 확정과 구분됩니다. 시각·기준·판정 한계는 원래 엔진 결과를 따릅니다.");
        };
        var filters=new StackPanel();filters.Children.Add(picker);filters.Children.Add(summary);
        grid.Children.Add(filters);grid.Children.Add(list);grid.Children.Add(footer);var container=new DockPanel();var header=new DockPanel{Margin=new Thickness(18,10,12,0)};
        var close=Button("×",(_,_)=>dialog.Close());DockPanel.SetDock(close,Dock.Right);header.Children.Add(close);header.Children.Add(new TextBlock{Text=UiLanguage.Get("기록 목록"),VerticalAlignment=VerticalAlignment.Center,FontWeight=FontWeights.Bold});
        header.MouseLeftButtonDown+=(_,_)=>dialog.DragMove();DockPanel.SetDock(header,Dock.Top);container.Children.Add(header);container.Children.Add(grid);
        dialog.Content=new Border{CornerRadius=new CornerRadius(18),BorderBrush=Brush("#D9FFFFFF"),BorderThickness=new Thickness(1),Background=Brush("#EDF2F7F9"),Child=container};
        dialog.PreviewKeyDown+=(_,e)=>{if(e.Key==System.Windows.Input.Key.Escape)dialog.Close();};dialog.Closed+=(_,_)=>generation++;picker.SelectedIndex=0;dialog.ShowDialog();
    }
}
