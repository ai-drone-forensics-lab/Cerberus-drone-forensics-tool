using System.Collections.ObjectModel;
using System.IO;
using Cerberus.EngineClient;
using Cerberus.Desktop.Infrastructure;
using Cerberus.Desktop.Services;

namespace Cerberus.Desktop.ViewModels;

public sealed class ManufacturerOption(string name, params string[] models) : ObservableObject
{
    public string Name { get; } = name;
    public string[] Models { get; } = models;
    public string Caption => string.Join(" · ", Models);
    private bool selected;
    public bool IsSelected { get => selected; set => Set(ref selected, value); }
}

public sealed class EvidenceSource(string key, string label) : ObservableObject
{
    public string Key { get; } = key;
    public string Label { get; } = label;
    private string? path;
    public string? Path
    {
        get => path;
        set { if (Set(ref path, value)) { Changed(nameof(DisplayName)); Changed(nameof(HasPath)); } }
    }
    public string DisplayName => Path is null ? "증거 선택" : System.IO.Path.GetFileName(System.IO.Path.TrimEndingDirectorySeparator(Path)) is { Length: > 0 } name ? name : Path;
    public bool HasPath => Path is not null;
}

// A desktop-only selection snapshot; this is not an engine API contract.
public sealed record EvidenceIntakeSelection(string Manufacturer, string Model,
    IReadOnlyDictionary<string, string> SourceFolders, IReadOnlyList<string> FlightRecords, string WorkspaceParent, IReadOnlyDictionary<string,string>? DjiKeys = null, string? FlightRecordPlatform = null, string? AtomSdPath = null, string WorkspaceName = "")
{
    public IReadOnlyList<DesktopEvidenceInput> AdditionalInputs => Manufacturer=="Potensic" && Model=="ATOM 2" && AtomSdPath is {Length:>0}
        ? [new("aircraft-sd","aircraft",AtomSdPath,"SD card")] : [];
    public IReadOnlyDictionary<string,string> SourcePaths => SourceFolders.Concat(AdditionalInputs.Select(i=>new KeyValuePair<string,string>(i.Key,i.Path))).ToDictionary(p=>p.Key,p=>p.Value);
}

public sealed class EvidenceIntakeViewModel : ObservableObject
{
    private readonly IIntakeDialogs dialogs;
    public EvidenceIntakeViewModel(IIntakeDialogs dialogs)
    {
        this.dialogs = dialogs;
        foreach (var source in Sources.Append(AtomSd))
            source.PropertyChanged += (_, e) => { if (e.PropertyName == nameof(EvidenceSource.Path)) UpdateSummary(); };
        SelectManufacturer = new(p => ChooseManufacturer((ManufacturerOption)p!));
        SelectStep = new(p => { Step = Convert.ToInt32(p); Notice = ""; });
        Next = new(_ => Advance());
        Previous = new(_ => { Step = Math.Max(0, Step - 1); Notice = ""; });
        PickSource = new(p => ChooseFolder((EvidenceSource)p!));
        PickEvidence = new(p => { var source = (EvidenceSource)p!; var path = dialogs.PickEvidence(source.Label + " 증거 선택"); if (path is not null) { source.Path = path; Notice = ""; UpdateSummary(); } });
        PickSourceFile = new(p => { var source=(EvidenceSource)p!;var path=dialogs.PickEvidenceFile(source.Label+" 증거 파일 선택");if(path is not null){source.Path=path;Notice="";UpdateSummary();} });
        RemoveSource = new(p => { ((EvidenceSource)p!).Path = null; UpdateSummary(); });
        PickWorkspace = new(_ => { var path = dialogs.PickFolder("작업 사본을 저장할 폴더 선택"); if (path is not null) WorkspacePath = path; });
        PickFlightRecords = new(p =>
        {
            var paths = dialogs.PickFlightRecords();
            if (paths.Length == 0) return;
            flightRecords = paths;
            if (p is string platform && platform is "android" or "ios") FlightRecordPlatform = platform == "android" ? "Android" : "iOS";
            Changed(nameof(FlightRecordCaption)); UpdateSummary();
        });
        PickDjiKeys = new(p =>
        {
            var platform = p as string; if(platform is not ("android" or "ios")) return;
            var path = dialogs.PickDjiKeyFile(platform); if(path is null) return;
            if(platform == "android") AndroidKeyFile = path; else IosKeyFile = path;
        });
        DownloadKeyTemplate = new(_ =>
        {
            var path = dialogs.PickKeyTemplateDestination(); if (path is null) return;
            try { DjiKeyTemplate.Save(path); Notice = "TXT 양식을 저장했습니다. 작성 후 해당 플랫폼의 키/IV 메모로 등록하세요."; }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Notice = "양식을 저장하지 못했습니다. 기존 파일과 다른 저장 경로를 선택하세요."; }
        });
        Demo = new(_ => DemoRequested?.Invoke());
    }

    public ObservableCollection<ManufacturerOption> Manufacturers { get; } =
    [new("HOVERAir", "X1 Pro"), new("DJI", "Neo", "Neo 2", "Mavic Air 2", "DJI Fly"), new("Potensic", "ATOM 2"), new("Xiaomi", "FIMI X8 SE V2")];
    public ObservableCollection<string> Models { get; } = ["기종 선택"];
    public EvidenceSource AtomSd { get; } = new("aircraft-sd","SD");
    public bool IsAtom => manufacturer?.Name=="Potensic" && SelectedModel=="ATOM 2";
    public ObservableCollection<EvidenceSource> Sources { get; } =
    [new("aircraft", "기체"), new("android", "Android"), new("ios", "iOS")];
    private ManufacturerOption? manufacturer;
    private string selectedModel = "기종 선택", notice = "", workspacePath = "";
    private string[] flightRecords = [];
    public string AndroidKeyCaption => AndroidKeyFile.Length > 0 ? "Android · " + Path.GetFileName(AndroidKeyFile) : "Android 키/IV 메모 선택";
    public string IosKeyCaption => IosKeyFile.Length > 0 ? "iOS · " + Path.GetFileName(IosKeyFile) : "iOS 키/IV 메모 선택";
    public RelayCommand PickKeyMemo => PickDjiKeys;
    private int step;
    public int Step { get => step; set { if (Set(ref step, value)) { Changed(nameof(IsPluginStep)); Changed(nameof(IsSourceStep)); Changed(nameof(IsWorkspaceStep)); Changed(nameof(NextLabel)); } } }
    public bool IsPluginStep => Step == 0;
    public bool IsSourceStep => Step == 1;
    public bool IsWorkspaceStep => Step == 2;
    public bool HasManufacturer => manufacturer is not null;
    public bool IsDji => manufacturer?.Name == "DJI";
    public bool SupportsNewAnalysis => (manufacturer?.Name, SelectedModel) is ("HOVERAir", "X1 Pro") or ("Potensic", "ATOM 2") or ("Xiaomi", "FIMI X8 SE V2")
        || IsDji && SelectedModel is "Neo" or "Neo 2" or "Mavic Air 2" or "DJI Fly";
    public const string UnsupportedNotice = "선택한 기종의 새 분석 연결을 지원하지 않습니다. 분석 결과 열기를 사용하세요.";
    public string SelectedModel { get => selectedModel; set { if (Set(ref selectedModel, value)) { if(!IsAtom)AtomSd.Path=null;Changed(nameof(IsAtom));UpdateSummary(); Notice = value != "기종 선택" && !SupportsNewAnalysis ? UnsupportedNotice : ""; } } }
    public string Notice { get => notice; set => Set(ref notice, value); }
    public string WorkspacePath { get => workspacePath; set { if (Set(ref workspacePath, value)) { PreparedSelection = null; Changed(nameof(WorkspaceCaption)); } } }
    public string WorkspaceCaption => WorkspacePath.Length == 0 ? "작업 사본을 저장할 폴더 선택" : WorkspacePath;
    public string PluginCaption => HasManufacturer && SelectedModel != "기종 선택" ? SelectedModel == "DJI Fly" ? "DJI Fly" : $"{manufacturer!.Name} {SelectedModel}" : "선택 전";
    public string SourceCaption => $"{Sources.Count(s => s.HasPath)+(IsAtom&&AtomSd.HasPath?1:0)}개 입력" + (IsDji && flightRecords.Length > 0 ? $" · FlightRecord {flightRecords.Length}개" : "");
    public string FlightRecordCaption => flightRecords.Length == 0 ? "복호화된 .bin 번들만 개별 등록 (원본·색인 파일이 같은 폴더에 필요)" : string.Join(", ", flightRecords.Select(Path.GetFileName));
    public string NextLabel => IsWorkspaceStep ? "사건 분석 시작" : "다음";
    public EvidenceIntakeSelection? PreparedSelection { get; private set; }
    public event Action? DemoRequested;
    public event Action<EvidenceIntakeSelection>? SelectionPrepared;
    public RelayCommand SelectManufacturer { get; }
    public RelayCommand SelectStep { get; }
    public RelayCommand Next { get; }
    public RelayCommand Previous { get; }
    public RelayCommand PickSource { get; }
    public RelayCommand PickEvidence { get; }
    public RelayCommand PickSourceFile { get; }
    public RelayCommand RemoveSource { get; }
    public RelayCommand PickWorkspace { get; }
    public RelayCommand PickFlightRecords { get; }
    private string androidKeyFile = "", iosKeyFile = "", flightRecordPlatform = "플랫폼 선택";
    public string AndroidKeyFile { get => androidKeyFile; set { if(Set(ref androidKeyFile,value)) { UpdateSummary(); Changed(nameof(AndroidKeyCaption)); } } }
    public string IosKeyFile { get => iosKeyFile; set { if(Set(ref iosKeyFile,value)) { UpdateSummary(); Changed(nameof(IosKeyCaption)); } } }
    public string FlightRecordPlatform { get => flightRecordPlatform; set { if(Set(ref flightRecordPlatform,value)) UpdateSummary(); } }
    public string[] FlightRecordPlatforms { get; } = ["플랫폼 선택", "Android", "iOS"];
    public RelayCommand PickDjiKeys { get; }
    public RelayCommand DownloadKeyTemplate { get; }
    public RelayCommand Demo { get; }
    private string workspaceName = "";
    public string WorkspaceName { get => workspaceName; set { if (Set(ref workspaceName, value)) PreparedSelection = null; } }

    private void ChooseManufacturer(ManufacturerOption option)
    {
        if (manufacturer == option) return;
        manufacturer = option;
        foreach (var item in Manufacturers) item.IsSelected = item == option;
        Models.Clear(); Models.Add("기종 선택");
        foreach (var model in option.Models) Models.Add(model);
        SelectedModel = "기종 선택";
        if (!IsDji) { flightRecords = []; AndroidKeyFile = IosKeyFile = ""; FlightRecordPlatform = "플랫폼 선택"; }
        PreparedSelection = null;
        Notice = SelectedModel != "기종 선택" && !SupportsNewAnalysis ? UnsupportedNotice : "";
        Changed(nameof(HasManufacturer)); Changed(nameof(IsDji)); Changed(nameof(FlightRecordCaption));
        UpdateSummary();
    }
    private void ChooseFolder(EvidenceSource source)
    {
        var path = dialogs.PickFolder($"{source.Label} 증거 폴더 선택");
        if (path is null) return;
        source.Path = path; Notice = ""; UpdateSummary();
    }
    private void UpdateSummary() { PreparedSelection = null; Changed(nameof(PluginCaption)); Changed(nameof(SourceCaption)); }
    private void Advance()
    {
        if (!HasManufacturer || SelectedModel == "기종 선택" || !Models.Contains(SelectedModel))
        { Step = 0; Notice = "제조사와 기종을 선택하세요."; return; }
        if (Step == 0) { Step = 1; Notice = SupportsNewAnalysis ? "" : UnsupportedNotice; UpdateSummary(); return; }
        if (!Sources.Any(s => s.HasPath) && !(IsAtom&&AtomSd.HasPath) && (!IsDji || flightRecords.Length == 0))
        { Step = 1; Notice = "증거 폴더 또는 파일을 선택하세요."; return; }
        if (Sources.Concat(IsAtom?[AtomSd]:Array.Empty<EvidenceSource>()).Any(s => s.Path is not null && !Directory.Exists(s.Path) && !File.Exists(s.Path)) || (IsDji && flightRecords.Any(p => !File.Exists(p))))
        { Step = 1; Notice = "선택한 증거 경로에 접근할 수 없습니다. 다시 선택하세요."; return; }
        if(IsDji)
        {
            if(SelectedModel == "DJI Fly" && Sources.Any(s => s.Key == "aircraft" && s.HasPath))
            { Notice = "DJI Fly는 앱 분석입니다. 기체 폴더는 해제하거나 기체 모델을 선택하세요."; return; }
            foreach(var source in Sources.Where(s => s.HasPath && s.Key is "android" or "ios"))
            {
                var key = source.Key == "android" ? AndroidKeyFile : IosKeyFile;
                if(key.Length > 0 && !File.Exists(key)) { Step = 1; Notice = $"{source.Label} DJI Fly 키/IV 메모 경로를 확인하세요."; return; }
            }
            if(flightRecords.Length > 0 && FlightRecordPlatform is not ("Android" or "iOS"))
            { Step = 1; Notice = "Android 또는 iOS 파일 선택 버튼으로 준비된 FlightRecord를 다시 선택하세요."; return; }
        }
        if (Step == 1) { Step = 2; Notice = ""; UpdateSummary(); return; }
        if (!Directory.Exists(WorkspacePath)) { Notice = "작업 사본을 저장할 폴더를 선택하세요."; return; }
        if (!ValidWorkspaceName(WorkspaceName)) { Notice = "작업 폴더 이름에는 경로 구분자·특수문자·예약 이름을 사용할 수 없습니다."; return; }
        if (WorkspaceName.Length > 0 && (Directory.Exists(Path.Combine(WorkspacePath, WorkspaceName)) || File.Exists(Path.Combine(WorkspacePath, WorkspaceName))))
        { Notice = "같은 이름의 작업 폴더가 이미 있습니다. 다른 이름을 입력하세요."; return; }
        if (Sources.Concat(IsAtom?[AtomSd]:Array.Empty<EvidenceSource>()).Any(s => s.Path is not null && Overlaps(s.Path, WorkspacePath)))
        { Notice = "증거 폴더와 겹치지 않는 작업 폴더를 선택하세요."; return; }
        if (!SupportsNewAnalysis) { Step = 0; Notice = UnsupportedNotice; return; }
        if(IsDji && flightRecords.Length > 0 && Sources.Any(s=>s.HasPath&&s.Key==(FlightRecordPlatform=="Android"?"android":"ios")))
        { Step=1;Notice="같은 플랫폼에는 앱 폴더와 준비된 번들 중 하나만 선택하세요.";return; }
        PreparedSelection = new(manufacturer!.Name, SelectedModel,
            Sources.Where(s => s.HasPath).ToDictionary(s => s.Key, s => s.Path!),
            IsDji ? flightRecords.ToArray() : [], WorkspacePath,
            IsDji ? new Dictionary<string,string> { ["android"] = AndroidKeyFile, ["ios"] = IosKeyFile }.Where(p => p.Value.Length > 0).ToDictionary(p => p.Key,p => p.Value) : null,
            IsDji && flightRecords.Length > 0 ? FlightRecordPlatform == "Android" ? "android" : "ios" : null, IsAtom?AtomSd.Path:null, WorkspaceName);
        Notice = "등록 준비 완료 · 엔진 연결 대기";
        SelectionPrepared?.Invoke(PreparedSelection);
    }
    private static bool Overlaps(string a, string b)
    {
        static string Canonical(string path) => Path.TrimEndingDirectorySeparator(Path.GetFullPath(path)) + Path.DirectorySeparatorChar;
        a = Canonical(a); b = Canonical(b);
        return a.StartsWith(b, StringComparison.OrdinalIgnoreCase) || b.StartsWith(a, StringComparison.OrdinalIgnoreCase);
    }
    public static bool ValidWorkspaceName(string value)
    {
        if (value.Length == 0) return true;
        if (value.Length > 100 || value != value.Trim() || value.EndsWith('.') || value.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || value.IndexOfAny(['#', '?', '%']) >= 0 || value is "." or "..") return false;
        var stem = value.Split('.')[0].ToUpperInvariant();
        return stem is not ("CON" or "PRN" or "AUX" or "NUL") && !(stem.Length == 4 && (stem.StartsWith("COM") || stem.StartsWith("LPT")) && stem[3] is >= '1' and <= '9');
    }
}
