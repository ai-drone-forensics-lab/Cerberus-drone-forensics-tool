using Microsoft.Win32;
using System.Windows;

namespace Cerberus.Desktop.Services;

public interface IIntakeDialogs
{
    string? PickFolder(string title);
    string[] PickFlightRecords();
    string? PickKeyMemo(string platform) => null;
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
    public string? PickKeyMemo(string platform)
    {
        var dialog = new OpenFileDialog { Title = $"{platform} 키/IV 메모 선택", CheckFileExists = true,
            Filter = "키/IV 메모 (*.txt;*.json)|*.txt;*.json|모든 파일 (*.*)|*.*" };
        return dialog.ShowDialog(Application.Current.MainWindow) == true ? dialog.FileName : null;
    }
    public void ShowInformation(string message) =>
        MessageBox.Show(Application.Current.MainWindow, message, "CERBERUS", MessageBoxButton.OK, MessageBoxImage.Information);
}
