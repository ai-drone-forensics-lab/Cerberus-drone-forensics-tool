using Microsoft.Win32;
using System.Windows;

namespace Cerberus.Desktop.Services;

public interface IIntakeDialogs
{
    string? PickFolder(string title);
    string[] PickFlightRecords();
    void ShowInformation(string message);
}

public sealed class IntakeDialogs : IIntakeDialogs
{
    public string? PickFolder(string title)
    {
        var dialog = new OpenFolderDialog { Title = title, Multiselect = false };
        return dialog.ShowDialog(Application.Current.MainWindow) == true ? dialog.FolderName : null;
    }
    public string[] PickFlightRecords()
    {
        var dialog = new OpenFileDialog
        {
            Title = "DJI FlightRecord 파일 선택", Multiselect = true, CheckFileExists = true,
            Filter = "FlightRecord 파일 (*.txt;*.dat;*.log)|*.txt;*.dat;*.log|모든 파일 (*.*)|*.*"
        };
        return dialog.ShowDialog(Application.Current.MainWindow) == true ? dialog.FileNames : [];
    }
    public void ShowInformation(string message) =>
        MessageBox.Show(Application.Current.MainWindow, message, "CERBERUS", MessageBoxButton.OK, MessageBoxImage.Information);
}
