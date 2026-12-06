using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using Cerberus.Desktop.Infrastructure;

namespace Cerberus.Desktop.Controls;

public sealed class TimelineDatePicker : DatePicker
{
    public RelayCommand CloseCalendar { get; }
    public RelayCommand ShowRecordDate { get; }

    public TimelineDatePicker()
    {
        CloseCalendar = new(_ => { IsDropDownOpen = false; Focus(); });
        ShowRecordDate = new(_ => { DisplayDate = SelectedDate ?? DisplayDate; });
        CalendarOpened += (_, _) =>
        {
            if (Template.FindName("PART_Popup", this) is Popup { Child: Calendar calendar }) calendar.Tag = this;
        };
        Unloaded += (_, _) => IsDropDownOpen = false;
    }
}
