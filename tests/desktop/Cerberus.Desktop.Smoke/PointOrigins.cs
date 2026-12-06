using System.IO;
using System.Windows;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.Views;
using Microsoft.Web.WebView2.Wpf;
using Microsoft.Web.WebView2.Core;

internal static partial class Program
{
    private static void VerifyPointOrigins(string manifest)
    {
        var opened=ExternalAnalysisReader.Open(manifest);var data=new CasePresentation(opened.Result);
        data.ConfigureOrigins(opened.Manifest.SourceFolders!,opened.Manifest.EvidenceLinks??[]);data.LoadFlights();
        var card=data.Flights.First();
        Check(data.Events(card.SessionId).Total==0,"Synthetic position-only session has no event from which to borrow an origin");
        Check(card.Samples.SelectMany(g=>g).All(p=>data.Origin(p.SourceRecordId!).Available),"Position samples independently resolve their actual linked originals");
        var app=new Cerberus.Desktop.App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var view=new FlightView();var host=new Window{Content=view,Width=1280,Height=800};
        host.Loaded+=async(_,_)=>
        {
            try
            {
                await view.Open(card.Id,false,data);var browser=view.Children.OfType<WebView2>().Single();
                var passed=false;
                for(var i=0;i<100;i++)
                {
                    var actual=await browser.CoreWebView2.ExecuteScriptAsync("!!window.enginePointOrigins && Object.values(window.enginePointOrigins).some(o=>o.path==='aircraft/flight.csv') && !!document.querySelector('[data-original]:not(:disabled)')");
                    if(actual=="true"){passed=true;break;}await Task.Delay(100);
                }
                Check(passed,"Live map enables the original-row action for a point with no timeline event");
                using var image=File.Create(Path.Combine(Path.GetDirectoryName(Path.GetFullPath(manifest))!,"point-origin-live.png"));
                await browser.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,image);
                Console.WriteLine("PASS: Independent point origins verified.");
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{view.Dispose();host.Close();app.Shutdown();}
        };
        host.Show();app.Run();
    }
}
