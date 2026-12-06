using System.Diagnostics;
using System.Text;
using System.Text.Json;

namespace Cerberus.EngineClient;

// Desktop transport types are not replacements for the engine's approved contracts.
public sealed record DesktopEvidenceInput(string Key, string Role, string Path, string? AcquisitionSource = null);
public sealed record DesktopRunRequest(string Manufacturer, string Model, IReadOnlyDictionary<string, string> SourceFolders,
    IReadOnlyList<string> FlightRecords, string CaseDirectory, IReadOnlyDictionary<string,string>? DjiKeys = null, string? FlightRecordPlatform = null, IReadOnlyList<DesktopEvidenceInput>? AdditionalInputs = null);
public sealed record EngineProgress(string Type, string Detail, string? Stage = null, long? Processed = null, long? Total = null);
public sealed record ResultSource(string Key, long Count, string Database, string InputSourceId, string Status, string? InputRole = null, string? AcquisitionSource = null);
public sealed record DesktopRunResult(string CaseId, string CaseDirectory, string CommonDatabase, string AnalysisDatabase,
    long AnalysisRunId, string EngineVersion, long RecordCount, long SessionCount, long EventCount, long ActionCount,
    double? StartUtc, double? EndUtc, List<ResultSource> Sources, bool Partial, string AnalysisSha256, string CommonSha256);

public interface IDesktopEngine
{
    Task<DesktopRunResult> RunAsync(DesktopRunRequest request, IProgress<EngineProgress> progress, CancellationToken cancellation);
}

public sealed class DesktopEngineClient : IDesktopEngine
{
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web) { WriteIndented = true };
    private readonly string repository, configPath;
    public DesktopEngineClient(string? repository = null, string? configPath = null)
    {
        this.repository = repository ?? LocateRepository();
        var developmentConfig = Path.Combine(this.repository, ".local", "desktop-engine.json");
        this.configPath = configPath ?? Environment.GetEnvironmentVariable("CERBERUS_ENGINE_CONFIG")
            ?? (File.Exists(developmentConfig) ? developmentConfig : Path.Combine(this.repository, "desktop-engine.json"));
    }
    private static string LocateRepository()
    {
        if (Environment.GetEnvironmentVariable("CERBERUS_REPOSITORY") is { Length: > 0 } configured) return Path.GetFullPath(configured);
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir is not null; dir = dir.Parent)
            if (File.Exists(Path.Combine(dir.FullName, "eng", "desktop_bridge.py"))) return dir.FullName;
        return AppContext.BaseDirectory;
    }

    public async Task VerifyInstallationAsync(CancellationToken cancellation)
    {
        using var config = JsonDocument.Parse(await File.ReadAllTextAsync(configPath, cancellation));
        var info = new ProcessStartInfo(ResolvePython(config.RootElement))
        {
            WorkingDirectory = repository, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true
        };
        info.ArgumentList.Add(Path.Combine(repository, "eng", "verify-runtime.py"));
        info.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        using var process = Process.Start(info) ?? throw new IOException("Unable to start bundled Python.");
        var output = process.StandardOutput.ReadToEndAsync(cancellation);
        var errors = process.StandardError.ReadToEndAsync(cancellation);
        try { await process.WaitForExitAsync(cancellation); }
        catch { if (!process.HasExited) process.Kill(entireProcessTree: true); throw; }
        var diagnostic = await output + await errors;
        if (process.ExitCode != 0) throw new IOException("Bundled engine validation failed: " + diagnostic);
    }
    public async Task PrepareEvidenceBrowserAsync(string caseDirectory)
    {
        if(File.Exists(Path.Combine(caseDirectory,"desktop-evidence","index.sqlite3")))return;
        if(!File.Exists(configPath))throw new FileNotFoundException("내부 증거 파일 준비에는 엔진 설정이 필요합니다.",configPath);
        using var config=JsonDocument.Parse(await File.ReadAllTextAsync(configPath));
        var info=new ProcessStartInfo(ResolvePython(config.RootElement)){UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8,WorkingDirectory=repository};
        foreach(var arg in new[]{"-u",Path.Combine(repository,"eng","desktop_evidence_browser.py"),"--case",caseDirectory,"--config",configPath})info.ArgumentList.Add(arg);
        info.Environment["PYTHONUTF8"]="1";info.Environment["PYTHONDONTWRITEBYTECODE"]="1";
        using var process=new Process{StartInfo=info};process.Start();
        var stdout=process.StandardOutput.ReadToEndAsync();var stderr=process.StandardError.ReadToEndAsync();await process.WaitForExitAsync();
        var output=await stdout;var errors=await stderr;
        if(process.ExitCode!=0)throw new IOException("엔진에서 기존 작업 사본을 준비하지 못했습니다.\n"+errors+output);
    }
    public async Task<DesktopRunResult> RunAsync(DesktopRunRequest request, IProgress<EngineProgress> progress, CancellationToken cancellation)
    {
        cancellation.ThrowIfCancellationRequested();
        if (!File.Exists(configPath)) throw new FileNotFoundException("엔진 설정이 없습니다. eng/configure-desktop.ps1로 Python과 엔진 경로를 설정하세요. DB 열기는 엔진 없이 사용할 수 있습니다.", configPath);
        using var config = JsonDocument.Parse(await File.ReadAllTextAsync(configPath, cancellation));
        var python = ResolvePython(config.RootElement);
        if (!Path.IsPathFullyQualified(python) || !File.Exists(python)) throw new FileNotFoundException("설정된 Python 실행 파일이 없습니다.", python);
        if (Directory.Exists(request.CaseDirectory)) throw new IOException("기존 사건 폴더에 덮어쓸 수 없습니다.");
        var control = Path.Combine(Path.GetDirectoryName(request.CaseDirectory)!, "_desktop");
        Directory.CreateDirectory(control);
        var requestPath = Path.Combine(control, "request.json");
        await File.WriteAllTextAsync(requestPath, JsonSerializer.Serialize(request, Json), new UTF8Encoding(false), cancellation);
        var logPath = Path.Combine(control, "engine.log");
        using var log = new StreamWriter(logPath, append: false, new UTF8Encoding(false)) { AutoFlush = true };
        var gate = new object();
        var tail = new StringBuilder();
        void Log(string line)
        {
            lock (gate) { log.WriteLine(line); tail.AppendLine(line); if (tail.Length > 32000) tail.Remove(0, tail.Length - 32000); }
        }
        var info = new ProcessStartInfo(python) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
            RedirectStandardError = true, StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8, WorkingDirectory = repository };
        foreach (var arg in new[] { "-u", Path.Combine(repository, "eng", "desktop_bridge.py"), "--request", requestPath, "--config", configPath }) info.ArgumentList.Add(arg);
        info.Environment["PYTHONUTF8"] = "1";
        info.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        using var process = new Process { StartInfo = info };
        progress.Report(new("progress", "엔진 시작 · 증거 등록 준비", "Detection"));
        if (!process.Start()) throw new IOException("엔진 프로세스를 시작하지 못했습니다.");
        DesktopRunResult? result = null;
        string? failure = null;
        var stdout = Task.Run(async () =>
        {
            while (await process.StandardOutput.ReadLineAsync() is { } line)
            {
                Log(line);
                using var document = JsonDocument.Parse(line);
                var item = document.RootElement;
                switch (item.GetProperty("type").GetString())
                {
                    case "progress":
                        progress.Report(new("progress", item.GetProperty("detail").GetString()!, item.GetProperty("stage").GetString(),
                            item.GetProperty("processed").ValueKind == JsonValueKind.Number ? item.GetProperty("processed").GetInt64() : null,
                            item.GetProperty("total").ValueKind == JsonValueKind.Number ? item.GetProperty("total").GetInt64() : null)); break;
                    case "source": progress.Report(new("source", item.GetProperty("detail").GetString()!)); break;
                    case "result":
                        if (result is not null) throw new InvalidDataException("엔진이 중복 완료 결과를 반환했습니다.");
                        result = item.GetProperty("result").Deserialize<DesktopRunResult>(Json); break;
                    case "error": failure = item.GetProperty("detail").GetString(); break;
                    default: throw new InvalidDataException("알 수 없는 엔진 메시지입니다.");
                }
            }
        });
        var stderr = Task.Run(async () => { while (await process.StandardError.ReadLineAsync() is { } line) Log(line); });
        try
        {
            var pending = new List<Task> { process.WaitForExitAsync(cancellation), stdout, stderr };
            while (pending.Count > 0)
            {
                var completed = await Task.WhenAny(pending);
                await completed;
                pending.Remove(completed);
            }
        }
        catch
        {
            if (!process.HasExited) process.Kill(entireProcessTree: true);
            await process.WaitForExitAsync();
            try { await Task.WhenAll(stdout, stderr); } catch { /* The original failure takes precedence. */ }
            throw;
        }
        if (process.ExitCode != 0 || failure is not null || result is null)
            throw new IOException($"{failure ?? "엔진 실행이 완료되지 않았습니다."}\n로그: {logPath}\n{tail}");
        if (!string.Equals(Path.GetFullPath(result.CaseDirectory), Path.GetFullPath(request.CaseDirectory), StringComparison.OrdinalIgnoreCase)
            || !string.Equals(Path.GetFullPath(result.AnalysisDatabase), Path.Combine(Path.GetFullPath(request.CaseDirectory), "analysis.sqlite3"), StringComparison.OrdinalIgnoreCase)
            || !string.Equals(Path.GetFullPath(result.CommonDatabase), Path.Combine(Path.GetFullPath(request.CaseDirectory), "common.sqlite3"), StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("분석 결과 경로가 요청한 사건과 다릅니다.");
        return result;
    }

    private string ResolvePython(JsonElement config) =>
        Path.GetFullPath(config.GetProperty("python").GetString()!, repository);
}
