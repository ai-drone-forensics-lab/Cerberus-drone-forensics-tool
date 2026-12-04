using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop;
using Cerberus.Desktop.ViewModels;

internal static partial class Program
{
    private static void VerifyKeyTemplate()
    {
        var output=Path.GetFullPath(".local/key-template-20261202");Directory.CreateDirectory(output);
        var destination=Path.Combine(output,"template-test-"+Guid.NewGuid().ToString("N")+".txt");
        var dialogs=new FakeDialogs{TemplateDestination=destination};var vm=new EvidenceIntakeViewModel(dialogs);
        vm.SelectManufacturer.Execute(vm.Manufacturers.Single(m=>m.Name=="DJI"));vm.SelectedModel="Neo 2";vm.Step=1;
        vm.AndroidKeyFile="selected-android.txt";vm.IosKeyFile="selected-ios.txt";
        vm.DownloadKeyTemplate.Execute(null);
        Check(File.Exists(destination),"Download command saves the embedded TXT template");
        var text=File.ReadAllText(destination);
        Check(text.Split('\n').Count(l=>l.Trim()=="Key (hex):")==7&&text.Split('\n').Count(l=>l.Trim()=="Initial IV (hex):")==7,"Template contains seven empty key/IV groups");
        Check(text.Contains("FlightRecord_YYYY-MM-DD_EXAMPLE.txt")&&!System.Text.RegularExpressions.Regex.IsMatch(text,"[0-9a-fA-F]{32}"),"Template has a filename placeholder and no actual key material");
        vm.DownloadKeyTemplate.Execute(null);
        Check(File.ReadAllText(destination)==text&&vm.Notice.Contains("기존 파일과 다른 저장 경로"),"Existing files are never replaced by a template download");
        dialogs.TemplateDestination=null;vm.DownloadKeyTemplate.Execute(null);
        Check(vm.AndroidKeyFile=="selected-android.txt"&&vm.IosKeyFile=="selected-ios.txt","Downloading or cancelling a template preserves selected platform key files");
        var app=new App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var shell=new MainWindow{DataContext=vm};shell.Show();shell.Dispatcher.Invoke(()=>{},System.Windows.Threading.DispatcherPriority.ContextIdle);shell.UpdateLayout();
        var button=Descendants<Button>(shell).Single(b=>ReferenceEquals(b.Command,vm.DownloadKeyTemplate));
        Check(button.IsVisible&&Convert.ToString(button.Content)=="TXT 양식 다운로드","The download button is visible in the DJI source step");
        Check(!Descendants<Expander>(shell).Any(e=>Convert.ToString(e.Header)=="복호화된 번들 직접 등록")&&!Descendants<Button>(shell).Any(b=>ReferenceEquals(b.Command,vm.PickFlightRecords)),"Prepared-bundle registration is absent from the intake UI");
        var bitmap=new RenderTargetBitmap((int)shell.ActualWidth,(int)shell.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(shell);
        var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using(var stream=File.Create(Path.Combine(output,"dji-template-ui.png")))encoder.Save(stream);
        shell.Close();app.Shutdown();File.Delete(destination);
    }
}
