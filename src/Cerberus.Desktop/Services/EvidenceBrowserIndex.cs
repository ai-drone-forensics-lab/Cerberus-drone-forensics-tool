using System.IO;
using System.Globalization;
using System.Text.RegularExpressions;
using Cerberus.EngineClient;

namespace Cerberus.Desktop.Services;

// A private Desktop index over engine-prepared files, never an archive reader.
public sealed class EvidenceBrowserIndex
{
    public List<EvidenceNode> Roots { get; } = [];
    public Dictionary<string,EvidenceNode> Nodes { get; } = new(StringComparer.Ordinal);
    private readonly Dictionary<string,EvidenceNode> origins = new(StringComparer.OrdinalIgnoreCase);
    public IReadOnlyList<EvidenceFileCount> Counts => Roots.Select(root => new EvidenceFileCount(root.Path,
        Nodes.Values.LongCount(n => !n.IsDirectory && n.Path.StartsWith(root.Path+"/",StringComparison.Ordinal)),
        Nodes.Values.Where(n => !n.IsDirectory && n.Path.StartsWith(root.Path+"/",StringComparison.Ordinal)).All(n=>n.FullPath is not null))).ToArray();
    public bool TryOrigin(string input, string file, out EvidenceNode node) => origins.TryGetValue(input.Replace("-","")+"/"+file.Replace("-",""),out node!);
    public static bool Available(EvidenceNode node)
    {
        try{return node.FullPath is {} path && File.Exists(path) && new FileInfo(path).Length==node.Bytes;}
        catch(Exception error)when(error is IOException or UnauthorizedAccessException){return false;}
    }
    public static EvidenceBrowserIndex? Load(DesktopRunResult result)
    {
        var root = Path.Combine(result.CaseDirectory,"desktop-evidence"); var index=Path.Combine(root,"index.sqlite3");
        if(!File.Exists(index))return null;
        var browser=new EvidenceBrowserIndex();
        var sources=result.Sources.ToDictionary(s=>s.InputSourceId.Replace("-",""),StringComparer.OrdinalIgnoreCase);
        using var db=AnalysisResultReader.Open(index);using var query=db.CreateCommand();
        query.CommandText="SELECT count(*) FROM pragma_table_info('entry') WHERE name='modified'";
        var modified=Convert.ToInt32(query.ExecuteScalar())>0?"modified":"NULL";
        query.CommandText=$"SELECT input_id,file_id,root_key,display_path,kind,size,relative_file,status,{modified} FROM entry ORDER BY rowid";
        using var rows=query.ExecuteReader();
        EvidenceNode Folder(string path)
        {
            if(browser.Nodes.TryGetValue(path,out var known))return known;
            var slash=path.LastIndexOf('/');
            var node=new EvidenceNode{Name=slash<0?path=="aircraft-sd"?"SD":path:path[(slash+1)..],Path=path,IsDirectory=true,Loaded=true};
            browser.Nodes.Add(path,node);
            if(slash<0)browser.Roots.Add(node);else Folder(path[..slash]).Children.Add(node);
            return node;
        }
        while(rows.Read())
        {
            var input=rows.GetString(0);var file=rows.GetString(1);var key=rows.GetString(2);var path=rows.GetString(3);
            if(!sources.TryGetValue(input.Replace("-",""),out var source)||source.Key!=key||SourceLocator.RelativePath(path,"",displayOnly:true) is null||!path.StartsWith(key+"/",StringComparison.Ordinal))continue;
            if(rows.GetString(4) is "directory" or "dir"){Folder(path);continue;}
            string? physical=null;
            if(!rows.IsDBNull(6)&&SourceLocator.RelativePath(rows.GetString(6),"") is {} relative)
            {
                var candidate=Path.GetFullPath(Path.Combine(root,relative.Replace('/',Path.DirectorySeparatorChar)));
                if(candidate.StartsWith(Path.GetFullPath(root)+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
                    physical=candidate;
            }
            if(physical is null && !rows.IsDBNull(5) && File.Exists(source.Database))
            {
                using var evidence=AnalysisResultReader.Open(source.Database);using var original=evidence.CreateCommand();
                original.CommandText="SELECT i.original_uri FROM file_entry f JOIN input_source i USING(input_source_id) WHERE lower(hex(f.file_entry_id))=$file AND lower(hex(i.input_source_id))=$input AND f.parent_file_id IS NULL AND lower(f.entry_type)='file'";
                original.Parameters.AddWithValue("$file",file.ToLowerInvariant());original.Parameters.AddWithValue("$input",input.Replace("-","").ToLowerInvariant());
                if(original.ExecuteScalar() is string uri && Uri.TryCreate(uri,UriKind.Absolute,out var originalUri)&&originalUri.IsFile&&File.Exists(originalUri.LocalPath)
                    && (File.GetAttributes(originalUri.LocalPath)&FileAttributes.ReparsePoint)==0&&new FileInfo(originalUri.LocalPath).Length==rows.GetInt64(5))physical=originalUri.LocalPath;
            }
            if(browser.Nodes.ContainsKey(path))continue;
            var slash=path.LastIndexOf('/');var node=new EvidenceNode{Name=path[(slash+1)..],Path=path,FullPath=physical,Bytes=rows.IsDBNull(5)?null:rows.GetInt64(5),Loaded=true,
                Modified=rows.IsDBNull(8)?"미확인":Regex.IsMatch(rows.GetString(8),"(?:Z|[+-][0-9]{2}:[0-9]{2})$")&&DateTimeOffset.TryParse(rows.GetString(8),CultureInfo.InvariantCulture,DateTimeStyles.None,out var stamp)?stamp.UtcDateTime.ToString("yyyy-MM-dd HH:mm:ss"):"UTC 미확정",
                UnavailableReason=rows.IsDBNull(7)?"작업 사본이 없습니다.":rows.GetString(7)};
            browser.Nodes.Add(path,node);Folder(path[..slash]).Children.Add(node);browser.origins[input.Replace("-","")+"/"+file]=node;
        }
        return browser;
    }
    public static bool NeedsPreparation(DesktopRunResult result)
    {
        if(File.Exists(Path.Combine(result.CaseDirectory,"desktop-evidence/index.sqlite3")))return false;
        foreach(var source in result.Sources)
        {
            if(!File.Exists(source.Database))continue;
            using var db=AnalysisResultReader.Open(source.Database);using var query=db.CreateCommand();
            query.CommandText="SELECT count(*) FROM pragma_table_info('file_entry') WHERE name='vfs_path_spec'";
            if(Convert.ToInt32(query.ExecuteScalar())==0)continue;
            query.CommandText="SELECT 1 FROM file_entry WHERE lower(hex(input_source_id))=$id AND (json_extract(vfs_path_spec,'$.metadata.archive_format') IS NOT NULL OR json_extract(vfs_path_spec,'$.metadata.backend')='dfvfs') LIMIT 1";
            query.Parameters.AddWithValue("$id",source.InputSourceId.Replace("-","").ToLowerInvariant());
            if(query.ExecuteScalar() is not null)return true;
        }
        return false;
    }
    public static void ValidateReadable(EvidenceNode node)
    {
        if(!Available(node))throw new IOException("등록된 작업 사본이 없거나 크기가 변경되었습니다.");
        for(var current=new FileInfo(node.FullPath!) as FileSystemInfo;current is not null;current=current is FileInfo file?file.Directory:((DirectoryInfo)current).Parent)
            if((current.Attributes&FileAttributes.ReparsePoint)!=0)throw new IOException("연결된 경로의 작업 사본은 자동으로 열지 않습니다.");
    }
}
