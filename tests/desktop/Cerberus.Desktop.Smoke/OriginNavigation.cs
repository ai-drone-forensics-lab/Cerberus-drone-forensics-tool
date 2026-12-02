using System.IO;
using System.Text;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Controls;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.Views;
using Cerberus.Desktop.ViewModels;
using Microsoft.Data.Sqlite;

internal static partial class Program
{
    private static void VerifyOriginNavigation()
    {
        var root=Path.Combine(Path.GetTempPath(),"cerberus-origins-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(root);
        var path=Path.Combine(root,"ios.log");
        var prefix=string.Concat(Enumerable.Repeat("prefix\rembedded\n",10000));
        var text=prefix+"TARGET observed state\n"+new string('x',150000);File.WriteAllText(path,text,new UTF8Encoding(false));
        var offset=Encoding.UTF8.GetByteCount(prefix);var workspace=new EvidenceWorkspace();
        workspace.Configure(false,new("Potensic","ATOM 2",new Dictionary<string,string>{{"ios",root}},[],root+"-output"));
        var node=EvidenceWorkspace.LocalNode(path,"ios/ios.log");
        var byLine=EvidenceReader.Read(workspace,node,"원문 보기",0,lineNumber:10001);
        var byByte=EvidenceReader.Read(workspace,node,"원문 보기",0,lineNumber:20001,byteOffset:offset);
        Check(byLine.Text.Substring(byLine.SelectionStart,byLine.SelectionLength)=="TARGET observed state","LF-only locators ignore embedded CR bytes");
        Check(byByte.Text.Substring(byByte.SelectionStart,byByte.SelectionLength)=="TARGET observed state","Source byte anchors override inconsistent decoded line numbers");
        Check(byByte.PageIndex>0&&byByte.HasNext,"Anchored long logs retain absolute previous/next pages");
        var previous=EvidenceReader.Read(workspace,node,"원문 보기",byByte.PageIndex-1);
        var next=EvidenceReader.Read(workspace,node,"원문 보기",byByte.PageIndex+1);
        Check(previous.PageIndex==byByte.PageIndex-1&&next.PageIndex==byByte.PageIndex+1&&previous.Text!=next.Text,"Navigation moves before and after an origin without reanchoring");
        var dbPath=Path.Combine(root,"media.db");
        using(var db=new SqliteConnection($"Data Source={dbPath};Pooling=False")){db.Open();using var sql=db.CreateCommand();sql.CommandText="CREATE TABLE media_info(ID INTEGER PRIMARY KEY,v TEXT);INSERT INTO media_info VALUES(9,'target');";sql.ExecuteNonQuery();}
        var binary=Path.Combine(root,"CAMLinux.bin");File.WriteAllBytes(binary,Encoding.UTF8.GetBytes("first\nTARGET state\n").Select(b=>(byte)(b^0x55)).ToArray());
        var hashes=Directory.GetFiles(root).ToDictionary(f=>f,f=>SHA256.HashData(File.ReadAllBytes(f)));
        Check(SourceLocator.Display("{\"locator\":{\"plist_key_path\":\"items\",\"array_index\":3,\"record_byte_start\":42}}")=="byte 42 · plist_key_path items · array_index 3","Extended plist and record byte locators remain visible");
        var app=new Cerberus.Desktop.App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var view=new FilesView(workspace);var host=new Window{Content=view,Width=1280,Height=800};
        host.Loaded+=async(_,_)=>
        {
            try
            {
                await view.OpenPath("ios/media.db","media_info · rowid 9 · byte 6");
                var rows=(DataGrid)view.FindName("Rows");
                Check(rows.SelectedItem is System.Data.DataRowView r&&Convert.ToInt64(r["__cerberus_rowid"])==9,"SQLite INTEGER PRIMARY KEY origins select the matching row in WPF");
                Check(rows.Visibility==Visibility.Visible,"SQLite row locators take precedence over a secondary byte anchor");
                await view.OpenPath("ios/ios.log",$"line 20001 · byte {offset}–{offset+21}");
                Check(((TextBox)view.FindName("Raw")).SelectedText=="TARGET observed state","Native raw viewer selects source bytes rather than the wrong CR-counted line");
                Check(((System.Windows.Media.SolidColorBrush)((TextBox)view.FindName("Raw")).SelectionBrush).Color==System.Windows.Media.Color.FromRgb(255,219,112),"Raw source locations use a persistent yellow highlight");
                await view.OpenPath("ios/CAMLinux.bin","line 2 · byte 6–18");
                var modes=((StackPanel)view.FindName("ViewModes")).Children.OfType<RadioButton>();
                Check(modes.Single(b=>(string)b.Tag=="HEX").IsChecked==true&&!modes.Single(b=>(string)b.Tag=="원문 보기").IsEnabled,"Encoded CAMLinux bytes open in HEX without claiming decoded text is original");
                Check(((TextBox)view.FindName("Raw")).SelectedText=="01","HEX origins select the exact encoded source byte");
                Check(hashes.All(pair=>SHA256.HashData(File.ReadAllBytes(pair.Key)).SequenceEqual(pair.Value)),"Origin navigation preserves every source byte");
                Console.WriteLine("PASS: Original navigation verified.");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally {view.Deactivate();host.Close();app.Shutdown();Directory.Delete(root,true);}
        };
        host.Show();app.Run();
    }
}
