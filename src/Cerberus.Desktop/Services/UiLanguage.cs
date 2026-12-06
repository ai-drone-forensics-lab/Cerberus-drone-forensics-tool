using System.IO;
using System.Text.Json;
using System.Windows;

namespace Cerberus.Desktop.Services;

public static class UiLanguage
{
    private static readonly Dictionary<string, string> English = LoadTranslations();
    private static readonly string SettingsPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "DAFT", "language.txt");
    public static string Current { get; private set; } = "ko";
    public static event Action? Changed;

    private static Dictionary<string, string> LoadTranslations()
    {
        using var stream = typeof(UiLanguage).Assembly.GetManifestResourceStream("Cerberus.Desktop.Localization.English.json")!;
        return JsonSerializer.Deserialize<Dictionary<string, string>>(stream)!;
    }

    public static string Get(string text) => Translate(text).Replace(" · ", " / ").Replace("·", " / ");

    private static string Translate(string text)
    {
        if (Current != "en") return text;
        if (English.TryGetValue(text, out var translated)) return translated;
        // Translate authored count captions as complete patterns; do not rewrite paths or evidence text.
        foreach (var (pattern, replacement) in CountCaptions)
            if (System.Text.RegularExpressions.Regex.IsMatch(text, pattern))
                return System.Text.RegularExpressions.Regex.Replace(text, pattern, replacement);
        if (text.Contains('\n')) return string.Join("\n", text.Split('\n').Select(Get));
        if (text.Contains(" · ", StringComparison.Ordinal))
            return string.Join(" · ", text.Split(" · ").Select(Get));
        if (text.Contains(": ", StringComparison.Ordinal))
            return string.Join(": ", text.Split(": ").Select(Get));
        return text;
    }

    private static readonly (string Pattern, string Replacement)[] CountCaptions =
    [
        (@"^(\d+)개 관측$", "$1 observations"),
        (@"^(\d+)건$", "$1 records"),
        (@"^(\d+) 페이지$", "Page $1"),
        (@"^검색 결과 (\d[\d,]*)개$", "$1 search results"),
        (@"^(\d[\d,]*)개 입력$", "$1 inputs"),
        (@"^(\d[\d,]*)\s*개 파일 이상$", "$1+ files"),
        (@"^(\d[\d,]*)\s*개 파일$", "$1 files"),
        (@"^(\d[\d,]*)개 기록$", "$1 records"),
        (@"^(\d[\d,]*)개 행동 근거 · UTC$", "$1 activity records · UTC"),
        (@"^현재 단계 (\d+)%$", "Current stage $1%"),
        (@"^(\d+)분 ([\d.]+)초$", "$1m $2s"),
        (@"^고도 (-?[0-9.]+) m$", "Altitude $1 m")
    ];

    public static void Initialize()
    {
        try { Current = File.Exists(SettingsPath) && File.ReadAllText(SettingsPath).Trim() == "en" ? "en" : "ko"; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { Current = "ko"; }
        ApplyResources();
    }

    public static void Set(string language, bool persist = true)
    {
        if (language is not ("ko" or "en") || Current == language) return;
        Current = language;
        ApplyResources();
        if (persist)
        try { Directory.CreateDirectory(Path.GetDirectoryName(SettingsPath)!); File.WriteAllText(SettingsPath, Current); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { /* Session selection remains available. */ }
        Changed?.Invoke();
    }

    private static void ApplyResources()
    {
        Application.Current.Resources["Ui.Culture"] = System.Windows.Markup.XmlLanguage.GetLanguage(Current == "en" ? "en-US" : "ko-KR");
        foreach (var text in English.Keys)
            Application.Current.Resources["Ui." + Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(text))).ToLowerInvariant()] = Get(text);
    }
}
