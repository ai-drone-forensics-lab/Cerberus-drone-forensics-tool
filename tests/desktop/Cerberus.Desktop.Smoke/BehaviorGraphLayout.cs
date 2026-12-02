using System.IO;
using System.Security.Cryptography;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.Views;
using Microsoft.Data.Sqlite;

internal static partial class Program
{
    private static void VerifyBehaviorGraphLayout(string manifest)
    {
        var opened=ExternalAnalysisReader.Open(manifest);
        var original=SHA256.HashData(File.ReadAllBytes(opened.Result.AnalysisDatabase));
        var output=Path.GetFullPath(".local/behavior-graph-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(output);
        var copy=Path.Combine(output,"analysis.sqlite3");File.Copy(opened.Result.AnalysisDatabase,copy);
        var result=opened.Result with{AnalysisDatabase=copy};
        var app=new Cerberus.Desktop.App();app.InitializeComponent();app.ShutdownMode=ShutdownMode.OnExplicitShutdown;
        var workspace=new EvidenceWorkspace();workspace.Configure(false);
        var host=new Window{Width=1080,Height=720,Title="CERBERUS · 출처별 관측 그래프"};
        void Capture(string name)
        {
            var bitmap=new RenderTargetBitmap((int)host.ActualWidth,(int)host.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(host);
            var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using var stream=File.Create(Path.Combine(output,name+".png"));encoder.Save(stream);
        }
        host.Loaded+=async(_,_)=>
        {
            try
            {
                foreach(var count in new[]{0,1,12,18})
                {
                    using(var db=new SqliteConnection($"Data Source={copy};Pooling=False"))
                    {
                        db.Open();using var query=db.CreateCommand();query.CommandText="DELETE FROM event; UPDATE session_link SET state='linked' WHERE link_id IN (1,2)";query.ExecuteNonQuery();
                        foreach(var record in new[]{1,2,3})for(var i=1;i<=count;i++)
                        {
                            query.Parameters.Clear();query.CommandText="INSERT INTO event(record_id,event_type,state_item,value,meaning) VALUES($record,'state_change',$name,$value,'confirmed')";
                            query.Parameters.AddWithValue("$record",record);query.Parameters.AddWithValue("$name","test_state_"+i);query.Parameters.AddWithValue("$value",i.ToString());query.ExecuteNonQuery();
                        }
                    }
                    workspace.Presentation=new CasePresentation(result);
                    var view=new RecordsView(workspace,true);host.Content=view;view.SelectSession(1);
                    foreach(var size in new[]{(1080,720),(800,540)})
                    {
                        host.Width=size.Item1;host.Height=size.Item2;await System.Threading.Tasks.Task.Delay(60);host.UpdateLayout();
                        var canvas=(Canvas)view.FindName("Canvas");
                        var leaves=canvas.Children.OfType<Button>().Where(b=>Convert.ToString(b.Tag)?.StartsWith("behavior-")==true).ToArray();
                        Check(leaves.Length==3*Math.Min(12,count),$"All sources show equal observation capacity for {count} types at {size}");
                        if(count==12)Check(leaves.All(b=>!((TextBlock)b.Content).Text.Contains("추가")),"Twelve types remain individually visible for iOS and Android");
                        Check(!canvas.Children.OfType<Button>().Any(b=>b.ToolTip?.ToString()?.StartsWith("관측 없음")==true),"Unused observation placeholders are absent");
                        var bounds=leaves.Select(b=>new Rect(Canvas.GetLeft(b),Canvas.GetTop(b),b.Width,b.Height)).ToArray();
                        Check(bounds.All(b=>b.Left>=0&&b.Right<=canvas.Width&&b.Top>=175&&b.Bottom<425)&&!bounds.SelectMany((a,i)=>bounds.Skip(i+1).Select(b=>a.IntersectsWith(b))).Any(v=>v),"Observation nodes stay inside their lanes without overlap");
                        var allNodes=canvas.Children.OfType<Button>().Select(b=>new Rect(Canvas.GetLeft(b),Canvas.GetTop(b),b.Width,b.Height)).ToArray();
                        Check(!allNodes.SelectMany((a,i)=>allNodes.Skip(i+1).Select(b=>a.IntersectsWith(b))).Any(v=>v),"Category, source, evidence and other graph nodes do not overlap");
                        var scroller=(ScrollViewer)view.FindName("Scroller");
                        Check(scroller.ExtentWidth<=scroller.ViewportWidth+1&&scroller.ExtentHeight<=scroller.ViewportHeight+1,"The complete graph fits without scrolling at default zoom");
                        Capture($"observations-{count}-{size.Item1}x{size.Item2}");
                    }
                    if(count==18)
                    {
                        var viewCanvas=(Canvas)view.FindName("Canvas");
                        Check(viewCanvas.Children.OfType<Button>().Count(b=>b.Content is TextBlock text&&text.Text=="추가 7종 보기")==3,"Overflow is explicit and identical across all sources");
                        var timer=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(80)};
                        timer.Tick+=(_,_)=>
                        {
                            var popup=app.Windows.OfType<Window>().FirstOrDefault(w=>w.Owner==host);if(popup is null)return;timer.Stop();
                            try
                            {
                                var text=string.Join("\n",Descendants<TextBlock>(popup).Select(t=>t.Text));
                                Check(Enumerable.Range(12,7).All(i=>text.Contains("test_state_"+i+" = "+i)),"Opening iOS overflow retains every remaining representative observation");
                            }
                            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
                            finally{popup.Close();}
                        };
                        timer.Start();viewCanvas.Children.OfType<Button>().Single(b=>Convert.ToString(b.Tag)=="behavior-2-11").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));timer.Stop();
                    }
                }
                Check(original.SequenceEqual(SHA256.HashData(File.ReadAllBytes(opened.Result.AnalysisDatabase))),"Layout verification leaves the input Analysis database unchanged");
                Console.WriteLine("Screenshots: "+output);
            }
            catch(Exception error){Console.Error.WriteLine(error);Environment.ExitCode=1;}
            finally{host.Close();app.Shutdown();}
        };
        host.Show();app.Run();
    }
}
