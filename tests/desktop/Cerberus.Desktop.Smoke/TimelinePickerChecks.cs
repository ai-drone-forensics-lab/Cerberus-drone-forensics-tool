using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop;
using Cerberus.Desktop.Controls;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.Desktop.Views;

internal static partial class Program
{
    private static void VerifyTimelinePickers(string analysis)
    {
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var shell=new MainWindow(new WaitingEngine());
        var output=Path.GetFullPath(".local/ui-date-time-20261203/screenshots");Directory.CreateDirectory(output);
        void Capture(FrameworkElement element,string name)
        {
            element.UpdateLayout();var bitmap=new RenderTargetBitmap((int)Math.Ceiling(element.ActualWidth),(int)Math.Ceiling(element.ActualHeight),96,96,PixelFormats.Pbgra32);bitmap.Render(element);
            var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var file=File.Create(Path.Combine(output,name+".png"));encoder.Save(file);
        }
        shell.Loaded+=async(_,_)=>
        {
            try
            {
                await shell.OpenResultAsync(analysis);
                var dashboard=(DashboardView)shell.FindName("Dashboard");var vm=(DashboardViewModel)dashboard.DataContext;
                Check(vm.Presentation is not null,"Analysis result opens for picker verification");
                vm.Navigate.Execute("timeline");shell.UpdateLayout();
                var view=(RecordsView)((ContentControl)dashboard.FindName("PageHost")).Content;
                var start=(TimelineDatePicker)view.FindName("StartDate");var end=(TimelineDatePicker)view.FindName("EndDate");
                var startTime=(TimelineTimePicker)view.FindName("StartTime");var endTime=(TimelineTimePicker)view.FindName("EndTime");
                Check(((ComboBoxItem)((ComboBox)view.FindName("Scope")).Items[0]).Content?.ToString()=="전체 기록","All-records selector has a scope-only label");
                var savedDate=start.SelectedDate;var savedTime=startTime.SelectedTime;
                start.IsDropDownOpen=true;await Task.Delay(150);shell.UpdateLayout();
                var calendar=(Calendar)((Popup)start.Template.FindName("PART_Popup",start)).Child;calendar.ApplyTemplate();
                var item=(CalendarItem)calendar.Template.FindName("PART_CalendarItem",calendar);item.ApplyTemplate();
                Check(calendar.Style==app.FindResource("PopupCalendar")&&calendar.CalendarDayButtonStyle==app.FindResource("CalendarDay"),"DatePicker applies the explicit rounded calendar and day styles");
                Check(calendar.Tag==start,"Calendar footer is connected to its owning date selector");Capture(calendar,"calendar");
                start.SelectedDate=new DateTime(2028,2,29);calendar.DisplayDate=start.SelectedDate.Value;calendar.UpdateLayout();
                Check(Descendants<CalendarDayButton>(calendar).Any(b=>b.DataContext is DateTime date&&date==new DateTime(2028,2,29)&&b.IsSelected),"Leap-day selection is represented by the native calendar");
                ((Button)item.Template.FindName("PART_NextButton",item)).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Check(calendar.DisplayDate.Month==3&&start.SelectedDate==new DateTime(2028,2,29),"Month navigation does not change the selected evidence date");
                start.ShowRecordDate.Execute(null);Check(calendar.DisplayDate.Month==2,"Record-date action returns to the selected month");
                start.CloseCalendar.Execute(null);Check(!start.IsDropDownOpen,"Calendar close dismisses the popup");start.SelectedDate=savedDate;
                ((Button)startTime.FindName("Launch")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));await Task.Delay(100);
                var popup=(Popup)startTime.FindName("TimePopup");
                Check(popup.IsOpen&&!Descendants<TextBox>(startTime).Any(t=>t.IsVisible&&!t.IsReadOnly),"Time opens selection controls without editable time text");
                var hour=(ComboBox)startTime.FindName("Hour");var minute=(ComboBox)startTime.FindName("Minute");var second=(ComboBox)startTime.FindName("Second");
                Check(hour.Items.Count==24&&minute.Items.Count==60&&second.Items.Count==60,"Time selections enforce valid hours, minutes and seconds");
                Capture((FrameworkElement)popup.Child,"time");
                hour.SelectedIndex=23;minute.SelectedIndex=59;second.SelectedIndex=59;
                ((Button)startTime.FindName("Cancel")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Check(startTime.SelectedTime==savedTime&&!popup.IsOpen,"Cancel preserves the original filter value");
                ((Button)startTime.FindName("Launch")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));await Task.Delay(50);
                hour.SelectedIndex=23;minute.SelectedIndex=59;second.SelectedIndex=59;
                ((Button)startTime.FindName("Confirm")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Check(startTime.SelectedTime==new TimeSpan(23,59,59)&&!popup.IsOpen,"Confirm commits the selected time and closes the popup");
                ((ComboBox)view.FindName("Scope")).SelectedIndex=0;
                var facts=vm.Presentation!.TimelineFacts;var last=facts.Max(f=>f.Utc);var dateTime=CasePresentation.Utc(last);
                start.SelectedDate=end.SelectedDate=dateTime.Date;startTime.SelectedTime=endTime.SelectedTime=dateTime.TimeOfDay;
                ((Button)view.FindName("ApplyRange")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                var shown=(Dictionary<string,TimelineFact>)typeof(RecordsView).GetField("timelineFacts",System.Reflection.BindingFlags.Instance|System.Reflection.BindingFlags.NonPublic)!.GetValue(view)!;
                Check(shown.Values.Any(f=>f.Utc==last),"Selecting the final second retains its fractional final record");
                start.SelectedDate=dateTime.Date.AddDays(1);((Button)view.FindName("ApplyRange")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Check(((TextBlock)view.FindName("Count")).Text.Contains("종료 시각"),"Reversed ranges show a validation message");
                view.Reset();shell.UpdateLayout();Capture(shell,"timeline");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{shell.Close();app.Shutdown();}
        };
        shell.Show();app.Run();
    }
}
