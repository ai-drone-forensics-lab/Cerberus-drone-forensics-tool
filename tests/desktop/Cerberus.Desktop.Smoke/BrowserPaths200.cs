using System.IO;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.EngineClient;
using Microsoft.Data.Sqlite;

internal static partial class Program
{
    private static void VerifyBrowserPaths200()
    {
        var folder=Path.Combine(Path.GetTempPath(),"cerberus-paths200-"+Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(Path.Combine(folder,"desktop-evidence","cache"));
        try
        {
            var bytes=System.Text.Encoding.UTF8.GetBytes("name,value\noriginal,42\n");
            File.WriteAllBytes(Path.Combine(folder,"desktop-evidence/cache/member.csv"),bytes);
            var input=Guid.NewGuid().ToString();var file=Guid.NewGuid().ToString("N");
            var path="android/archive.tar/data/AA:BB:CC:DD:EE:FF/13:47:05.csv";
            using(var db=new SqliteConnection("Data Source="+Path.Combine(folder,"desktop-evidence/index.sqlite3")))
            {
                db.Open();using var query=db.CreateCommand();
                query.CommandText="CREATE TABLE entry(input_id TEXT,file_id TEXT,root_key TEXT,display_path TEXT,kind TEXT,size INTEGER,relative_file TEXT,status TEXT); INSERT INTO entry VALUES($input,$file,'android',$path,'file',$size,'cache/member.csv','READY'); INSERT INTO entry VALUES($input,'unsafe','android','android/unsafe.csv','file',$size,'cache/member.csv:stream','READY')";
                query.Parameters.AddWithValue("$input",input);query.Parameters.AddWithValue("$file",file);query.Parameters.AddWithValue("$path",path);query.Parameters.AddWithValue("$size",bytes.Length);query.ExecuteNonQuery();
            }
            var result=new DesktopRunResult("test",folder,"","",1,"test",0,0,0,0,null,null,[new("android",1,"",input,"READY")],false,"","");
            var browser=EvidenceBrowserIndex.Load(result)!;
            Check(browser.Nodes.ContainsKey(path),"Colon member retains its original display path and hierarchy");
            Check(browser.TryOrigin(input,file,out var node)&&node.Path==path,"Original UUID resolves to the same colon member");
            Check(browser.Nodes["android/unsafe.csv"].FullPath is null,"Colon in a physical cache path remains rejected");
            var workspace=new EvidenceWorkspace();workspace.Configure(false,new EvidenceIntakeSelection("Potensic","Atom 2",new Dictionary<string,string>{{"android",folder}},[],""),browser);
            using(var stream=workspace.Open(node)){using var reader=new StreamReader(stream);Check(reader.ReadToEnd().Contains("original,42"),"Colon member original text opens from its registered cache");}
            Check(EvidenceReader.Read(workspace,node,"HEX",0).Text.Contains("6E 61 6D 65"),"Colon member HEX reads the original bytes");
            Check(EvidenceReader.Read(workspace,node,"표 보기",0).Table?.Rows.Count==1,"Colon member table preview reads the registered CSV");
            Check(SourceLocator.RelativePath("../outside", "",displayOnly:true) is null&&SourceLocator.RelativePath("/outside","",displayOnly:true) is null,"Display labels still reject traversal and absolute paths");
        }
        finally{SqliteConnection.ClearAllPools();Directory.Delete(folder,true);}
    }
}
