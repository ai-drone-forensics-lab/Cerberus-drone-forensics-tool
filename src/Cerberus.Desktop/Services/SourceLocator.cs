using System.Text.Json;

namespace Cerberus.Desktop.Services;

public static class SourceLocator
{
    public static string Display(string raw)
    {
        try
        {
            using var document = JsonDocument.Parse(raw);
            var node = document.RootElement;
            if (node.TryGetProperty("locator", out var nested) && nested.ValueKind == JsonValueKind.Object) node = nested;
            string? Get(string key) => node.TryGetProperty(key, out var value) && value.ValueKind is not (JsonValueKind.Object or JsonValueKind.Array or JsonValueKind.Null) ? value.ToString() : null;
            var parts = new List<string>();
            var start = Get("line_start") ?? Get("line"); var end = Get("line_end");
            if (start is not null) parts.Add("line " + start + (end is not null && end != start ? "–"+end : ""));
            var table = Get("table") ?? Get("table_name");
            if (Get("rowid") is { } row) parts.Add((table is null ? "" : table+" · ") + "rowid " + row);
            var offset = Get("file_byte_start") ?? Get("file_byte_offset") ?? Get("byte_offset") ?? Get("record_byte_start");
            if (offset is not null) parts.Add("byte "+offset+((Get("file_byte_end") ?? Get("record_byte_end")) is {} last ? "–"+last : ""));
            foreach (var key in new[] { "frame_index", "length", "json_pointer", "plist_key", "plist_key_path", "array_index", "match_index", "object_byte_start", "object_byte_end", "hex_byte_start", "hex_byte_end" })
                if (Get(key) is {} value) parts.Add(key+" "+value);
            return parts.Count > 0 ? string.Join(" · ", parts) : "원문 위치 정보는 기록 발췌에서 확인";
        }
        catch (JsonException) { return "원문 위치 정보는 기록 발췌에서 확인"; }
    }
    public static string? RelativePath(string logical, string prefix, bool displayOnly = false)
    {
        var path = logical.Replace('\\', '/'); var root = prefix.Replace('\\', '/').Trim('/');
        while (path.StartsWith("./")) path = path[2..];
        if (path.StartsWith('/') || (!displayOnly && path.Contains(':'))) return null;
        if (root.Length > 0)
        {
            if (!path.StartsWith(root+"/", StringComparison.Ordinal)) return null;
            path = path[(root.Length+1)..];
        }
        if (path.Split('/').Any(p => p is "" or "." or "..")) return null;
        return path;
    }
}
