using System.Collections.ObjectModel;
using System.Diagnostics;
using Cerberus.Desktop.Infrastructure;

namespace Cerberus.Desktop.ViewModels;

public enum AnalysisStage { Detection, Parsing, Mapping, Normalization, CommonDatabase, Analysis, AnalysisDatabase }

public sealed class AnalysisStep(AnalysisStage stage, string title) : ObservableObject
{
    public AnalysisStage Stage { get; } = stage;
    public string Title { get; } = title;
    private string state = "대기";
    public string State { get => state; internal set => Set(ref state, value); }
}

// UI state only. An engine adapter must supply real stage reports on the UI dispatcher.
public sealed class AnalysisProgressViewModel : ObservableObject
{
    private readonly Stopwatch clock = new();
    private int current = -1;
    private bool terminal;
    public ObservableCollection<AnalysisStep> Steps { get; } =
    [new(AnalysisStage.Detection, "탐지"), new(AnalysisStage.Parsing, "파싱"),
     new(AnalysisStage.Mapping, "매핑"), new(AnalysisStage.Normalization, "정규화"),
     new(AnalysisStage.CommonDatabase, "Common DB 저장"), new(AnalysisStage.Analysis, "사건 분석"),
     new(AnalysisStage.AnalysisDatabase, "Analysis DB 생성")];
    private string title = "분석 준비", detail = "", context = "", error = "", count = "", elapsed = "00:00";
    private bool running, canReturn = true;
    private double? percentage;
    public string Title { get => title; private set => Set(ref title, value); }
    public string Detail { get => detail; private set => Set(ref detail, value); }
    public string Context { get => context; private set => Set(ref context, value); }
    public string Error { get => error; private set { Set(ref error, value); Changed(nameof(HasError)); } }
    public bool HasError => Error.Length > 0;
    public string Count { get => count; private set => Set(ref count, value); }
    public string Elapsed { get => elapsed; private set => Set(ref elapsed, value); }
    public bool Running { get => running; private set { Set(ref running, value); Changed(nameof(CanStop)); System.Windows.Input.CommandManager.InvalidateRequerySuggested(); } }
    public bool CanReturn { get => canReturn; private set { if (Set(ref canReturn, value)) System.Windows.Input.CommandManager.InvalidateRequerySuggested(); } }
    public bool Indeterminate => Running && percentage is null;
    public double Percentage => percentage ?? 0;
    public string ProgressLabel => percentage is { } p ? $"현재 단계 {p:0}%" : Running ? "처리 중" : "대기";
    private bool stopAllowed, stopping;
    public bool CanStop => Running && stopAllowed && !stopping;
    public event Action? StopRequested;
    public RelayCommand Stop { get; }
    public void AllowStop() { stopAllowed = true; Changed(nameof(CanStop)); }
    public void RequestStop()
    {
        if (!CanStop) return;
        stopping = true; Title = "분석 중지 중"; Detail = "분석 중지 중 · 엔진 종료 대기";
        Changed(nameof(CanStop)); System.Windows.Input.CommandManager.InvalidateRequerySuggested(); StopRequested?.Invoke();
    }
    public void Cancelled()
    {
        if (terminal) return;
        terminal = true; clock.Stop(); Running = false; CanReturn = true;
        if (current >= 0) Steps[current].State = "중지";
        Title = "분석 중지"; Detail = "분석을 중지했습니다. 생성된 작업 파일은 보존됩니다.";
        Error = ""; SetProgress(null); Tick();
    }
    public event Action? ReturnRequested;
    public RelayCommand Return { get; }
    public AnalysisProgressViewModel()
    {
        Return = new(_ => ReturnRequested?.Invoke(), _ => CanReturn);
        Stop = new(_ => RequestStop(), _ => CanStop);
    }
    public void Prepare(EvidenceIntakeSelection selection)
    {
        stopAllowed = stopping = false; Changed(nameof(CanStop)); clock.Reset(); current = -1; terminal = false; Running = false; CanReturn = true;
        foreach (var step in Steps) step.State = "대기";
        Title = "분석 준비";
        Context = $"{selection.Manufacturer} {selection.Model} · 입력 {selection.SourcePaths.Count}개";
        Detail = "입력 등록 완료 · 엔진 연결 대기";
        Error = Count = ""; Elapsed = "00:00"; SetProgress(null);
    }
    public void BeginSource(string context)
    {
        if (terminal) return;
        current = -1;
        foreach (var step in Steps) step.State = "대기";
        Context = context;
    }
    public void Report(AnalysisStage stage, string detail, long? processed = null, long? total = null)
    {
        if (terminal || stopping) return;
        var index = Steps.ToList().FindIndex(s => s.Stage == stage);
        if (index < 0) throw new ArgumentOutOfRangeException(nameof(stage));
        if (index < current) return;
        // A skipped stage is not evidence that it completed.
        if (current >= 0 && index > current) Steps[current].State = "완료";
        current = index; Steps[index].State = "진행 중";
        Running = true; CanReturn = false; clock.Start();
        Title = Steps[index].Title; Detail = detail;
        Count = processed is >= 0 ? total is > 0 ? $"{processed:N0} / {total:N0}" : $"{processed:N0} 처리" : "";
        SetProgress(processed is >= 0 && total is > 0 ? Math.Clamp(100.0 * processed.Value / total.Value, 0, 100) : null);
    }
    public void Fail(string summary, string diagnostic)
    {
        if (terminal) return;
        terminal = true; clock.Stop(); Running = false; CanReturn = true;
        if (current >= 0) Steps[current].State = "실패";
        Title = "분석 중단"; Detail = summary; Error = diagnostic; SetProgress(null); Tick();
    }
    public void Complete()
    {
        if (terminal || current != Steps.Count - 1) return;
        terminal = true; clock.Stop(); Running = false; CanReturn = true;
        Steps[current].State = "완료"; Title = "분석 완료"; Detail = "분석 결과 준비 완료"; SetProgress(100); Tick();
    }
    public void Tick() => Elapsed = clock.Elapsed.TotalHours >= 1 ? clock.Elapsed.ToString(@"hh\:mm\:ss") : clock.Elapsed.ToString(@"mm\:ss");
    private void SetProgress(double? value)
    { percentage = value; Changed(nameof(Percentage)); Changed(nameof(Indeterminate)); Changed(nameof(ProgressLabel)); }
}
