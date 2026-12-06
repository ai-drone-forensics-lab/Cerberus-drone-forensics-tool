using Microsoft.Win32;
using System.Windows;

namespace Cerberus.Desktop.Services;

public interface IIntakeDialogs
{
    string? PickFolder(string title);
    string[] PickFlightRecords();
    string? PickEvidenceFile(string title) => null;
    string? PickEvidence(string title) => PickFolder(title);
    string? PickKeyMemo(string platform) => null;
    string? PickDjiKeyFile(string platform) => PickKeyMemo(platform);
    string? PickKeyTemplateDestination() => null;
    void ShowInformation(string message);
}

public sealed class IntakeDialogs : IIntakeDialogs
{
    public string? PickEvidence(string title)
    {
        return EvidencePathDialog.Show(Application.Current.MainWindow, title);
    }
    public string? PickFolder(string title)
    {
        var dialog = new OpenFolderDialog { Title = title, Multiselect = false };
        return dialog.ShowDialog(Application.Current.MainWindow) == true ? dialog.FolderName : null;
    }
    public const string EvidenceFileFilter = "증거 파일 (*.zip;*.tar;*.tar.gz;*.img)|*.zip;*.tar;*.tar.gz;*.img|개별 파일 (*.*)|*.*";
    public string? PickEvidenceFile(string title)
    {
        var dialog=new OpenFileDialog {Title=title,CheckFileExists=true,Multiselect=false,Filter=EvidenceFileFilter};
        return dialog.ShowDialog(Application.Current.MainWindow)==true?dialog.FileName:null;
    }
    public string[] PickFlightRecords()
    {
        var dialog = new OpenFileDialog
        {
            Title = "DJI Fly 준비된 번들 선택", Multiselect = true, CheckFileExists = true,
            Filter = "준비된 번들 (*.bin)|*.bin|모든 파일 (*.*)|*.*"
        };
        return dialog.ShowDialog(Application.Current.MainWindow) == true ? dialog.FileNames : [];
    }
    public string? PickDjiKeyFile(string platform)
    {
        var dialog = new OpenFileDialog { Title = $"DJI Fly {platform} 로컬 키/IV 메모", CheckFileExists = true, Filter = "키 메모 (*.txt)|*.txt|모든 파일 (*.*)|*.*" };
        return dialog.ShowDialog(Application.Current.MainWindow) == true ? dialog.FileName : null;
    }
    public string? PickKeyTemplateDestination()
    {
        var dialog = new SaveFileDialog { Title = "키/IV TXT 양식 저장", FileName = "FlightRecord_key_iv_template.txt", DefaultExt = ".txt", Filter = "TXT 양식 (*.txt)|*.txt", AddExtension = true, OverwritePrompt = true };
        return dialog.ShowDialog(Application.Current.MainWindow) == true ? dialog.FileName : null;
    }
    public void ShowInformation(string message) =>
        MessageBox.Show(Application.Current.MainWindow, message, "CERBERUS", MessageBoxButton.OK, MessageBoxImage.Information);
}
