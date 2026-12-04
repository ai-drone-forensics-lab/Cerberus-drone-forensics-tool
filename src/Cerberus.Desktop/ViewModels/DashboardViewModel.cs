using System.Collections.ObjectModel;
using System.IO;
using Cerberus.EngineClient;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.Infrastructure;

namespace Cerberus.Desktop.ViewModels;

public sealed record DashboardSource(string Key, string Label, long? Count, double Share, bool Complete = true)
{
    public string CountLabel => Count is long count ? $"{count:N0} 개 파일" + (Complete ? "" : " 이상") : "집계 대기";
}
public sealed record DashboardFile(string Source, string Name, string Path);

public sealed class DashboardViewModel : ObservableObject
{
    public bool IsDemo { get; private set; }
    public DesktopRunResult? Result { get; private set; }
    public CasePresentation? Presentation { get; private set; }
    public FlightCard? SelectedFlight { get; private set; }
    public bool HasGallery => IsDemo || Presentation?.Flights.Count > 0;
    public string VerdictSummary { get; private set; } = "";
    public bool HasResults => Result is not null;
    public string PrimaryMetricLabel => HasResults ? "관측 시간" : "총 비행 시간";
    public string SecondaryMetricLabel => "최고 고도";
    public string SecondaryMetricUnit => "m";
    public string CaseId { get; private set; } = "CBR–2026–018";
    public string Plugin { get; private set; } = "HOVERAir X1 Pro";
    public string Period { get; private set; } = "2026. 11. 18.";
    public string Subtitle => IsDemo ? "기록에서 재구성한 비행과 주요 활동" : "등록한 자료에서 비행 기록을 확인하세요.";
    public string Duration => HasResults ? SelectedFlight?.Duration ?? "—" : IsDemo ? "14분 35초" : "—";
    public string Altitude => HasResults ? SelectedFlight?.Altitude.Replace(" m", "") ?? "—" : IsDemo ? "85" : "—";
    public string FlightCount => HasResults ? SelectedFlight is { } flight ? flight.Source + " · 관측 기록" : "좌표 표본 없음" : IsDemo ? "1회 비행 확인" : "분석 대기";
    public string AltitudeBasis => HasResults ? SelectedFlight?.HeightBasis ?? "고도 기준 미확정" : IsDemo ? "이륙 지점 기준" : "위치 기록 대기";
    public string FlightRange => Result is not null ? SelectedFlight is { } f ? $"{(f.Date.EndsWith(" · UTC", StringComparison.Ordinal) ? f.Date[..^6] : f.Date)}   {f.StartTime} - {f.EndTime}" : "선택 가능한 위치 기록이 없습니다." : IsDemo ? "14:05:12 - 14:19:47" : "비행 기록이 연결되면 표시됩니다.";
    public string FileCount => HasResults ? Sources.Count == 0 ? "—" : $"{Sources.Sum(s => s.Count ?? 0):N0}" + (Sources.Any(s => !s.Complete || s.Count is null) ? "+" : "") : IsDemo ? "8" : "—";
    public string FileUnit => HasResults && Sources.Count == 0 ? "분석 DB만 열림 · 증거 폴더 미등록" : HasResults && Sources.Any(s => !s.Complete) ? "개 파일 · 일부 접근 불가" : HasResults || IsDemo ? "개 파일" : "파일 집계 대기";
    public string ModeHint => Result is { } r ? r.Partial ? "일부 처리 결과" : "분석 완료" : IsDemo ? "예시 데이터" : "등록 경로 · 엔진 연결 대기";
    public string SelectedSource { get; private set; } = "";
    public ObservableCollection<DashboardSource> Sources { get; } = [];
    public ObservableCollection<DashboardFile> Files { get; } = [];
    public event Action? ReturnRequested;
    public event Action<string>? EvidenceRequested;
    public event Action? FlightRequested;
    public event Action<string>? PageRequested;
    public RelayCommand ReturnToIntake { get; }
    public RelayCommand OpenEvidence { get; }
    public RelayCommand OpenFlight { get; }
    public RelayCommand Navigate { get; }
    public DashboardViewModel()
    {
        ReturnToIntake = new(_ => ReturnRequested?.Invoke());
        OpenEvidence = new(p => { SelectedSource = p as string ?? ""; EvidenceRequested?.Invoke(SelectedSource); });
        OpenFlight = new(_ => FlightRequested?.Invoke(), _ => IsDemo || HasResults);
        Navigate = new(p => { if (p is string page && new[] { "dashboard", "files", "timeline", "flight", "analysis" }.Contains(page)) PageRequested?.Invoke(page); });
    }
    public void ShowDemo()
    {
        Presentation = null; SelectedFlight = null; Result = null; IsDemo = true; CaseId = "CBR–2026–018"; Plugin = "HOVERAir X1 Pro";
        Period = "2026. 11. 18.";
        Sources.Clear(); Files.Clear();
        Sources.Add(new("aircraft", "기체", 3, 3.0 / 8));
        Sources.Add(new("android", "Android", 4, 4.0 / 8));
        Sources.Add(new("ios", "iOS", 1, 1.0 / 8));
        AddFile("기체", "aircraft/logs/controller.log");
        AddFile("기체", "aircraft/logs/flight_001.csv");
        AddFile("기체", "aircraft/DCIM/IMG_0001.JPG");
        AddFile("Android", "android/databases/account.db");
        AddFile("Android", "android/databases/flight.db");
        AddFile("Android", "android/databases/media.db");
        AddFile("Android", "android/shared_prefs/settings.xml");
        AddFile("iOS", "ios/Documents/transfer.json");
        Refresh();
    }
    public void ShowLocal(EvidenceIntakeSelection selection)
    {
        Presentation = null; SelectedFlight = null; Result = null; IsDemo = false; CaseId = "등록 자료";
        Plugin = selection.Manufacturer + " " + selection.Model; Period = selection.WorkspaceParent;
        Sources.Clear(); Files.Clear();
        foreach (var (key, path) in selection.SourcePaths)
        {
            var label = key switch { "aircraft" => "기체", "android" => "Android", "ios" => "iOS", "aircraft-sd" => "기체 SD", _ => key };
            Sources.Add(new(key, label, null, 0));
            Files.Add(new(label, new DirectoryInfo(path).Name, path));
        }
        if (selection.FlightRecords.Count > 0)
        {
            Sources.Add(new("flightrecord", "DJI FlightRecord", selection.FlightRecords.Count, 0));
            foreach (var path in selection.FlightRecords) Files.Add(new("DJI FlightRecord", Path.GetFileName(path), path));
        }
        Refresh();
    }
    public void ShowResult(EvidenceIntakeSelection selection, DesktopRunResult result, CasePresentation? presentation = null, IReadOnlyList<EvidenceFileCount>? folderCounts = null)
    {
        ShowLocal(selection); Result = result; VerdictSummary = AnalysisResultReader.VerdictSummary(result);
        Presentation = presentation ?? new CasePresentation(result); if (presentation is null) Presentation.LoadFlights();
        SelectedFlight = Presentation.Flights.FirstOrDefault(f => f.SessionId == Presentation.DefaultSession) ?? Presentation.Flights.FirstOrDefault();
        CaseId = result.Sources.Count == 0 ? "외부 분석 결과" : "사건 분석"; Period = AnalysisResultReader.Period(result);
        Period = System.Text.RegularExpressions.Regex.Replace(Period, @"\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?", "").Replace(" UTC", "");
        Sources.Clear();
        var counts = result.Sources.GroupBy(s => s.Key).ToDictionary(g => g.Key, g => new EvidenceFileCount(g.Key,g.Sum(s => s.Count),true));
        foreach (var count in folderCounts ?? EvidenceFileInventory.Count(selection)) counts[count.Key] = count;
        var total = counts.Values.Sum(s => s.Count);
        foreach (var count in counts.Values)
            Sources.Add(new(count.Key, count.Key switch { "aircraft" => "기체", "android" => "Android", "ios" => "iOS", "aircraft-sd" => "기체 SD", "flightrecord" => "DJI FlightRecord", _ => count.Key }, count.Count, total == 0 ? 0 : (double)count.Count / total, count.Complete));
        Refresh();
    }
    public void SelectFlight(string id)
    {
        if (SelectedFlight?.Id == id) return;
        if (Presentation?.Flights.FirstOrDefault(f => f.Id == id) is { } selected) { SelectedFlight = selected; foreach (var name in new[] { nameof(SelectedFlight), nameof(Duration), nameof(Altitude), nameof(FlightCount), nameof(AltitudeBasis), nameof(FlightRange) }) Changed(name); }
    }
    private void AddFile(string source, string path) => Files.Add(new(source, Path.GetFileName(path), path));
    public void RefreshLanguage() => Refresh();
    private void Refresh()
    {
        foreach (var name in new[] { nameof(HasGallery), nameof(Presentation), nameof(SelectedFlight), nameof(VerdictSummary), nameof(HasResults), nameof(PrimaryMetricLabel), nameof(SecondaryMetricLabel), nameof(SecondaryMetricUnit), nameof(IsDemo), nameof(CaseId), nameof(Plugin), nameof(Period), nameof(Subtitle), nameof(Duration), nameof(Altitude), nameof(FlightCount), nameof(AltitudeBasis), nameof(FlightRange), nameof(FileCount), nameof(FileUnit), nameof(ModeHint) }) Changed(name);
        System.Windows.Input.CommandManager.InvalidateRequerySuggested();
    }
}
