using System.Diagnostics;
using System.IO;
using System.Text.Json;
using Cerberus.EngineClient;

internal static partial class Program
{
    private static void VerifyProcessCancellation(string python)
    {
        var root=Path.Combine(Path.GetTempPath(),"cerberus-cancel-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(Path.Combine(root,"eng"));
        var child=new TaskCompletionSource<int>(TaskCreationOptions.RunContinuationsAsynchronously);
        using var cancellation=new CancellationTokenSource();
        try
        {
            File.WriteAllText(Path.Combine(root,"eng","desktop_bridge.py"),"""
                import json,subprocess,sys,time
                child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(600)'])
                print(json.dumps({'type':'progress','stage':'Parsing','detail':'child:'+str(child.pid),'processed':None,'total':None}),flush=True)
                time.sleep(600)
                """);
            var config=Path.Combine(root,"config.json");File.WriteAllText(config,JsonSerializer.Serialize(new{python=Path.GetFullPath(python)}));
            var progress=new Progress<EngineProgress>(p=>{if(p.Detail.StartsWith("child:"))child.TrySetResult(int.Parse(p.Detail[6..]));});
            var task=new DesktopEngineClient(root,config).RunAsync(new("HOVERAir","X1 Pro",new Dictionary<string,string>(),[],Path.Combine(root,"case")),progress,cancellation.Token);
            var pid=child.Task.WaitAsync(TimeSpan.FromSeconds(20)).GetAwaiter().GetResult();cancellation.Cancel();
            var cancelled=false;try{task.WaitAsync(TimeSpan.FromSeconds(20)).GetAwaiter().GetResult();}catch(OperationCanceledException){cancelled=true;}
            Check(cancelled,"Actual process transport reports cancellation rather than a completed result");
            var stopped=false;try{using var process=Process.GetProcessById(pid);stopped=process.HasExited;}catch(ArgumentException){stopped=true;}
            Check(stopped,"Stopping analysis terminates the Python child process tree");
            Console.WriteLine("PASS: Actual process cancellation verified.");
        }
        finally{cancellation.Cancel();Directory.Delete(root,true);}
    }
}
