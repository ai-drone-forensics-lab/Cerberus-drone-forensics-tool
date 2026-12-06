using System.IO;
using System.Text.Json;
using Cerberus.EngineClient;

namespace Cerberus.Desktop.Services;

// Resolve saved internal paths in memory; never rewrite a transferred case's metadata.
public static class SavedCaseReader
{
    public static (DesktopRunResult Result,DesktopRunRequest Request) Open(string manifest)
    {
        manifest=Path.GetFullPath(manifest);
        var actualCase=Path.GetDirectoryName(manifest)!;
        var result=JsonSerializer.Deserialize<DesktopRunResult>(File.ReadAllText(manifest),DesktopEngineClient.Json)
            ??throw new InvalidDataException("분석 결과 파일이 비어 있습니다.");
        var recordedCase=Path.TrimEndingDirectorySeparator(Path.GetFullPath(result.CaseDirectory));
        string? RelativeTo(string root,string path)
        {
            var relative=Path.GetRelativePath(root,path);
            return relative==".."||relative.StartsWith(".."+Path.DirectorySeparatorChar,StringComparison.Ordinal)||Path.IsPathRooted(relative)?null:relative;
        }
        string Internal(string path)
        {
            var absolute=Path.GetFullPath(path,recordedCase);
            var relative=RelativeTo(recordedCase,absolute)??RelativeTo(actualCase,absolute)
                ??throw new InvalidDataException("저장된 DB 경로가 선택한 사건 폴더 밖을 가리킵니다.");
            var resolved=Path.GetFullPath(relative,actualCase);
            if(RelativeTo(actualCase,resolved) is null)throw new InvalidDataException("사건 내부 경로를 확인할 수 없습니다.");
            return resolved;
        }
        string Input(string path)
        {
            var absolute=Path.GetFullPath(path,recordedCase);
            return RelativeTo(recordedCase,absolute) is {} relative?Path.GetFullPath(relative,actualCase):absolute;
        }
        var requestFile=Path.Combine(Path.GetDirectoryName(actualCase)!,"_desktop","request.json");
        var request=JsonSerializer.Deserialize<DesktopRunRequest>(File.ReadAllText(requestFile),DesktopEngineClient.Json)
            ??throw new InvalidDataException("사건 입력 정보를 찾을 수 없습니다.");
        var requestCase=Path.TrimEndingDirectorySeparator(Path.GetFullPath(request.CaseDirectory));
        if(!string.Equals(requestCase,recordedCase,StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("저장된 요청과 분석 결과의 사건 경로가 다릅니다.");
        var common=string.IsNullOrEmpty(result.CommonDatabase)?"":Internal(result.CommonDatabase);
        result=result with
        {
            CaseDirectory=actualCase,AnalysisDatabase=Internal(result.AnalysisDatabase),CommonDatabase=File.Exists(common)?common:"",
            Sources=result.Sources.Select(s=>s with{Database=Internal(s.Database)}).ToList()
        };
        request=request with
        {
            CaseDirectory=actualCase,SourceFolders=request.SourceFolders.ToDictionary(s=>s.Key,s=>Input(s.Value)),
            FlightRecords=request.FlightRecords.Select(Input).ToArray(),
            AdditionalInputs=request.AdditionalInputs?.Select(s=>s with{Path=Input(s.Path)}).ToArray()
        };
        return(result,request);
    }
}
