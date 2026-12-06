using System.IO;
using System.Text.Json;

namespace Cerberus.Desktop.Models;

public sealed record CaseRecord(string Id, string Date, string Time, string Title, string Source, string Path, string Locator, string Raw, string? Flight, double? UtcSeconds = null, double? RelativeSeconds = null, string? Clock = null, long? SessionId = null, long? ActionId = null, long? RecordId = null, bool CanOpenOriginal = true)
{
    public double SortSeconds => UtcSeconds ?? RelativeSeconds ?? Timestamp.ToUnixTimeMilliseconds() / 1000.0;
    public DateTimeOffset Timestamp => UtcSeconds is { } utc ? DateTimeOffset.FromUnixTimeMilliseconds((long)(utc * 1000)) : DateTimeOffset.Parse($"{Date}T{Time}+09:00", System.Globalization.CultureInfo.InvariantCulture);
}
public sealed record TimelineGroup(string Title, string[] Ids, string Main);
public sealed class CaseFixture
{
    private static readonly Lazy<CaseFixture> instance = new(() => new());
    public static CaseFixture Current => instance.Value;
    public IReadOnlyList<CaseRecord> Records { get; }
    public IReadOnlyList<TimelineGroup> Groups { get; }
    public IReadOnlyDictionary<string, string> Previews { get; }
    public JsonElement Graph { get; }
    private CaseFixture()
    {
        using var document = JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Assets", "Fixtures", "case.json")));
        var root = document.RootElement;
        var options = new JsonSerializerOptions { PropertyNameCaseInsensitive = true };
        Records = root.GetProperty("events").Deserialize<CaseRecord[]>(options)!.Select(r => { var utc = r.Timestamp.ToUniversalTime(); return r with { Date = utc.ToString("yyyy-MM-dd"), Time = utc.ToString("HH:mm:ss"), UtcSeconds = utc.ToUnixTimeMilliseconds() / 1000.0 }; }).ToArray();
        Groups = root.GetProperty("groups").Deserialize<TimelineGroup[]>(options)!;
        Previews = root.GetProperty("previews").Deserialize<Dictionary<string, string>>()!;
        Graph = root.GetProperty("graph").Clone();
    }
}
