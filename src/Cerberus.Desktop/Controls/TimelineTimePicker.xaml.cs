using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace Cerberus.Desktop.Controls;

public partial class TimelineTimePicker : UserControl
{
    public static readonly DependencyProperty SelectedTimeProperty = DependencyProperty.Register(
        nameof(SelectedTime), typeof(TimeSpan?), typeof(TimelineTimePicker),
        new FrameworkPropertyMetadata(null, FrameworkPropertyMetadataOptions.BindsTwoWayByDefault,
            (sender, _) => ((TimelineTimePicker)sender).RefreshText(),
            (_, value) => value is TimeSpan time ? TimeSpan.FromSeconds(Math.Floor(time.TotalSeconds)) : null),
        value => value is null || value is TimeSpan time && time >= TimeSpan.Zero && time < TimeSpan.FromDays(1));

    public static readonly DependencyProperty PickerTitleProperty = DependencyProperty.Register(
        nameof(PickerTitle), typeof(string), typeof(TimelineTimePicker), new PropertyMetadata("시간 선택"));

    public TimeSpan? SelectedTime { get => (TimeSpan?)GetValue(SelectedTimeProperty); set => SetValue(SelectedTimeProperty, value); }
    public string PickerTitle { get => (string)GetValue(PickerTitleProperty); set => SetValue(PickerTitleProperty, value); }

    public TimelineTimePicker()
    {
        InitializeComponent();
        Hour.ItemsSource = Enumerable.Range(0, 24).Select(n => n.ToString("D2", CultureInfo.InvariantCulture));
        Minute.ItemsSource = Second.ItemsSource = Enumerable.Range(0, 60).Select(n => n.ToString("D2", CultureInfo.InvariantCulture)).ToArray();
        Unloaded += (_, _) => ClosePopup();
        RefreshText();
    }

    private void RefreshText()
    {
        if (Display is not null) Display.Text = SelectedTime?.ToString(@"hh\:mm\:ss", CultureInfo.InvariantCulture) ?? "시간 선택";
    }

    public void ClosePopup() => TimePopup.IsOpen = false;
    private void OpenPicker(object sender, RoutedEventArgs e) => TimePopup.IsOpen = true;
    private void PopupOpened(object? sender, EventArgs e)
    {
        var time = SelectedTime ?? TimeSpan.Zero;
        Hour.SelectedIndex = time.Hours; Minute.SelectedIndex = time.Minutes; Second.SelectedIndex = time.Seconds;
        Hour.Focus();
    }

    private void ConfirmSelection(object sender, RoutedEventArgs e)
    {
        if (Hour.SelectedIndex < 0 || Minute.SelectedIndex < 0 || Second.SelectedIndex < 0) return;
        SetCurrentValue(SelectedTimeProperty, new TimeSpan(Hour.SelectedIndex, Minute.SelectedIndex, Second.SelectedIndex));
        ClosePopup(); Launch.Focus();
    }

    private void CancelSelection(object sender, RoutedEventArgs e) { ClosePopup(); Launch.Focus(); }
    private void PopupKeyDown(object sender, KeyEventArgs e)
    {
        if (Hour.IsDropDownOpen || Minute.IsDropDownOpen || Second.IsDropDownOpen) return;
        if (e.Key == Key.Escape) { CancelSelection(sender, e); e.Handled = true; }
        else if (e.Key == Key.Enter) { ConfirmSelection(sender, e); e.Handled = true; }
    }
}
