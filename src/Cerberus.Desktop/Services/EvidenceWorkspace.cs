using System.Collections.ObjectModel;
using System.IO;
using System.Text;
using Cerberus.Desktop.Models;
using Cerberus.Desktop.ViewModels;

namespace Cerberus.Desktop.Services;

public sealed class EvidenceNode
{
    public required string Name { get; init; }
    public required string Path { get; init; }
    public string? FullPath { get; init; }
    public bool IsDirectory { get; init; }
    public bool IsDemo { get; init; }
    public long? Bytes { get; init; }
    public string Size => Bytes is long n ? n < 1024 ? $"{n} B" : n < 1048576 ? $"{n / 1024.0:0.0} KB" : $"{n / 1048576.0:0.0} MB" : "미확인";
    public string Type => IsDirectory ? "폴더" : System.IO.Path.GetExtension(Name).TrimStart('.').ToUpperInvariant();
    public string Modified { get; init; } = "미확인";
    public string Created { get; init; } = "미확인";
    public ObservableCollection<EvidenceNode> Children { get; } = [];
    public bool Loaded { get; set; }
    public string? UnavailableReason { get; init; }
    public override string ToString() => Name;
}

public sealed class EvidenceWorkspace
{
    public bool IsDemo { get; private set; }
    public CasePresentation? Presentation { get; set; }
    public EvidenceIntakeSelection? Selection { get; private set; }
    public ObservableCollection<EvidenceNode> Roots { get; } = [];
    public string Warning { get; private set; } = "";
    public void ReportWarning(string warning) => Warning=warning;
    public EvidenceBrowserIndex? Browser { get; private set; }
    public void Configure(bool demo, EvidenceIntakeSelection? selection = null, EvidenceBrowserIndex? browser = null)
    {
        Browser=demo?null:browser;
        Presentation = null; IsDemo = demo; Selection = demo ? null : selection; Roots.Clear(); Warning = "";
        if (demo)
        {
            var paths = CaseFixture.Current.Previews.Keys.Order(StringComparer.OrdinalIgnoreCase);
            foreach (var path in paths)
            {
                ObservableCollection<EvidenceNode> siblings = Roots;
                var parts = path.Split('/'); var current = "";
                for (var i = 0; i < parts.Length; i++)
                {
                    current = current.Length == 0 ? parts[i] : current + "/" + parts[i];
                    var item = siblings.FirstOrDefault(n => n.Name == parts[i]);
                    if (item is null)
                    {
                        var database = System.IO.Path.Combine(AppContext.BaseDirectory, "Assets", "Fixtures", "demo-db", parts[i]);
                        var physical = path.StartsWith("android/databases/") && File.Exists(database) ? database : null;
                        item = new EvidenceNode { Name = parts[i], Path = current, IsDirectory = i < parts.Length - 1, IsDemo = true, Loaded = true,
                            FullPath = physical, Bytes = i == parts.Length - 1 ? physical is null ? Encoding.UTF8.GetByteCount(CaseFixture.Current.Previews[path]) : new FileInfo(physical).Length : null };
                        siblings.Add(item);
                    }
                    siblings = item.Children;
                }
            }
        }
        else if (selection is not null)
        {
            foreach (var (key, path) in selection.SourcePaths)
                try
                {
                    if(Browser?.Roots.FirstOrDefault(n=>n.Path==key) is {} registered){Roots.Add(registered);continue;}
                    if(Directory.Exists(path))Roots.Add(LocalNode(path,key,key=="aircraft-sd"?"SD":key));
                    else
                    {
                        var root=new EvidenceNode{Name=key=="aircraft-sd"?"SD":key,Path=key,IsDirectory=true,Loaded=true};
                        root.Children.Add(LocalNode(path,key+"/"+System.IO.Path.GetFileName(path)));Roots.Add(root);
                    }
                } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Warning = ex.Message; }
            foreach (var path in selection.FlightRecords)
                try { Roots.Add(LocalNode(path, "flightrecord/" + System.IO.Path.GetFileName(path))); } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Warning = ex.Message; }
        }
    }
    public static EvidenceNode LocalNode(string fullPath, string relativePath, string? name = null)
    {
        var info = File.GetAttributes(fullPath);
        if ((info & FileAttributes.ReparsePoint) != 0) throw new IOException("연결된 경로는 자동으로 탐색하지 않습니다.");
        bool directory = (info & FileAttributes.Directory) != 0;
        static string Time(DateTime value) => value.ToUniversalTime().ToString("yyyy-MM-dd HH:mm:ss");
        var node = new EvidenceNode { Name = name ?? System.IO.Path.GetFileName(fullPath), Path = relativePath, FullPath = fullPath, IsDirectory = directory,
            Bytes = directory ? null : new FileInfo(fullPath).Length, Modified = Time(File.GetLastWriteTimeUtc(fullPath)), Created = Time(File.GetCreationTimeUtc(fullPath)) };
        if (directory) node.Children.Add(new EvidenceNode { Name = "불러오는 중…", Path = "" });
        return node;
    }
    public void Load(EvidenceNode node)
    {
        if (!node.IsDirectory || node.Loaded) return;
        var entries = Directory.EnumerateFileSystemEntries(node.FullPath!).Where(p => (File.GetAttributes(p) & FileAttributes.ReparsePoint) == 0)
            .Select(p => LocalNode(p, node.Path + "/" + System.IO.Path.GetFileName(p))).OrderByDescending(n => n.IsDirectory).ThenBy(n => n.Name, StringComparer.OrdinalIgnoreCase).ToArray();
        node.Children.Clear(); foreach (var child in entries) node.Children.Add(child); node.Loaded = true;
    }
    public EvidenceNode? Find(string path)
    {
        if(Browser?.Nodes.TryGetValue(path,out var registered)==true)return registered;
        var pieces = path.Replace('\\', '/').Split('/');
        IEnumerable<EvidenceNode> nodes = Roots; EvidenceNode? result = null;
        for (var i = 0; i < pieces.Length; i++)
        {
            result = nodes.FirstOrDefault(n => n.Name == pieces[i] || (i == 0 && n.Path == pieces[i]));
            if (result is null) return null;
            if (i < pieces.Length - 1) Load(result);
            nodes = result.Children;
        }
        return result;
    }
    public Stream Open(EvidenceNode node)
    {
        if (node.IsDirectory) throw new IOException("폴더는 파일로 열 수 없습니다.");
        if(node.FullPath is not null&&Browser?.Nodes.ContainsKey(node.Path)==true)EvidenceBrowserIndex.ValidateReadable(node);
        if (node.FullPath is not null) return new FileStream(node.FullPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        if (node.IsDemo && CaseFixture.Current.Previews.TryGetValue(node.Path, out var raw)) return new MemoryStream(Encoding.UTF8.GetBytes(raw));
        throw new IOException("파일 내용을 사용할 수 없습니다. "+node.UnavailableReason);
    }
}
