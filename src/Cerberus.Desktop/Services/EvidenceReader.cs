using System.Data;
using System.IO;
using System.Text;
using System.Text.Json;
using Microsoft.Data.Sqlite;
using Microsoft.VisualBasic.FileIO;

namespace Cerberus.Desktop.Services;

public sealed record FilePreview(string Text, DataTable? Table = null, string[]? Tables = null, bool HasNext = false, int PageIndex = -1, long FirstLine = 1, int SelectionStart = -1, int SelectionLength = 0);
public static class EvidenceReader
{
    public static FilePreview Read(EvidenceWorkspace workspace, EvidenceNode node, string mode, int page, string? tableName = null, long? rowId = null, long? lineNumber = null, long? byteOffset = null)
    {
        using var stream = workspace.Open(node);
        if (mode == "HEX")
        {
            stream.Seek((long)page * 512, SeekOrigin.Begin);
            var buffer = new byte[512]; var count = stream.ReadAtLeast(buffer, 512, false); var text = new StringBuilder(); var selection = -1;
            var offsetWidth = Math.Max(8, (stream.Length > 0 ? stream.Length - 1 : 0).ToString("X").Length);
            var offsetColumn = Math.Max(offsetWidth, "Offset (h)".Length) + 2;
            text.Append("Offset (h)".PadRight(offsetColumn));
            text.Append(string.Join(" ", Enumerable.Range(0,16).Select(i => i.ToString("X2")))).AppendLine("  Decoded text");
            for (var i = 0; i < count; i += 16)
            {
                var row = buffer.AsSpan(i, Math.Min(16, count - i));
                if (byteOffset is { } target && target >= page * 512L + i && target < page * 512L + i + row.Length)
                    selection = text.Length + offsetColumn + checked((int)(target - page * 512L - i)) * 3;
                text.Append((page * 512L + i).ToString("X" + offsetWidth).PadRight(offsetColumn))
                    .Append(string.Join(" ", row.ToArray().Select(b => b.ToString("X2"))).PadRight(47)).Append("  ")
                    .AppendLine(new string(row.ToArray().Select(b => b is >= 32 and < 127 ? (char)b : '.').ToArray()));
            }
            return new(text.ToString(), HasNext: stream.Position < stream.Length, SelectionStart: selection, SelectionLength: selection >= 0 ? 2 : 0);
        }
        if (mode == "표 보기" && node.Type is "DB" or "SQLITE" or "SQLITE3")
        {
            if (stream.Length > 64L * 1024 * 1024) return new("SQLite 미리보기는 64 MiB 이하의 본체를 지원합니다.");
            // Query an isolated main-file snapshot; never create SQLite sidecars next to evidence.
            var snapshot = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cerberus-view-" + Guid.NewGuid().ToString("N") + ".db");
            try
            {
                using (var copy = new FileStream(snapshot, FileMode.CreateNew, FileAccess.Write)) stream.CopyTo(copy);
                using var connection = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = snapshot, Mode = SqliteOpenMode.ReadOnly, Pooling = false }.ToString());
                connection.Open();
                using var schema = connection.CreateCommand(); schema.CommandText = "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name";
                var names = new List<string>(); using (var reader = schema.ExecuteReader()) while (reader.Read()) names.Add(reader.GetString(0));
                if (names.Count == 0) return new("조회할 테이블이 없습니다.", Tables: []);
                var chosen = names.Contains(tableName ?? "") ? tableName! : names[0];
                var quoted = "\"" + chosen.Replace("\"", "\"\"") + "\"";
                var hasRowId = true;
                using (var probe = connection.CreateCommand())
                {
                    probe.CommandText = "SELECT rowid FROM " + quoted + " LIMIT 0";
                    try { using var ignored = probe.ExecuteReader(); } catch (SqliteException) { hasRowId = false; }
                }
                if (rowId is long target && hasRowId)
                {
                    using var position = connection.CreateCommand(); position.CommandText = "SELECT COUNT(*) FROM " + quoted + " WHERE rowid < $target";
                    position.Parameters.AddWithValue("$target", target); page = (int)(Convert.ToInt64(position.ExecuteScalar()) / 100);
                }
                using var command = connection.CreateCommand();
                command.CommandText = "SELECT " + (hasRowId ? "rowid AS __cerberus_rowid, *" : "*") + " FROM " + quoted + (hasRowId ? " ORDER BY rowid" : "") + " LIMIT 101 OFFSET $offset";
                command.Parameters.AddWithValue("$offset", page * 100L);
                using var rows = command.ExecuteReader(); var table = new DataTable();
                for (var i = 0; i < rows.FieldCount; i++) { var name = rows.GetName(i); while (table.Columns.Contains(name)) name += "_"; table.Columns.Add(name, typeof(string)); }
                var total = 0;
                while (rows.Read())
                {
                    if (++total > 100) break;
                    table.Rows.Add(Enumerable.Range(0, rows.FieldCount).Select(i => rows.IsDBNull(i) ? "NULL" : rows.GetValue(i) is byte[] b ? $"[BLOB {b.Length} B]" : Convert.ToString(rows.GetValue(i))).ToArray());
                }
                return new("SQLite 본체의 읽기 전용 사본 · WAL 변경 미포함", table, names.ToArray(), total > 100, page);
            }
            finally { File.Delete(snapshot); }
        }
        if (mode == "표 보기" && node.Type is "CSV" or "TSV")
        {
            using var parser = new TextFieldParser(stream, Encoding.UTF8) { HasFieldsEnclosedInQuotes = true };
            parser.SetDelimiters(node.Type == "TSV" ? "\t" : ","); parser.CommentTokens = ["#"];
            var header = parser.ReadFields(); var table = new DataTable(); if (header is null) return new("빈 파일입니다.", table);
            for (var i = 0; i < header.Length; i++) { var name = string.IsNullOrEmpty(header[i]) ? $"열 {i + 1}" : header[i]; while (table.Columns.Contains(name)) name += "_"; table.Columns.Add(name); }
            for (var skip = 0; skip < page * 100L && !parser.EndOfData; skip++) parser.ReadFields();
            for (var i = 0; i < 100 && !parser.EndOfData; i++)
            {
                var fields = parser.ReadFields()!; var row = table.NewRow();
                for (var col = 0; col < Math.Min(fields.Length, table.Columns.Count); col++) row[col] = fields[col]; table.Rows.Add(row);
            }
            return new("", table, HasNext: !parser.EndOfData);
        }
        if (mode == "원문 보기")
        {
            long? target = byteOffset;
            if (target is null && lineNumber is > 0)
            {
                long line = 1;
                while (line < lineNumber && stream.Position < stream.Length) if (stream.ReadByte() == 10) line++;
                if (line < lineNumber) return new("지정한 줄이 원문 범위를 벗어났습니다.");
                target = stream.Position;
            }
            if (target is < 0 || target > stream.Length) return new("지정한 바이트가 원문 범위를 벗어났습니다.");
            if (target is long anchor) page = checked((int)(anchor / 65536));
            var start = (long)page * 65536;
            stream.Position = 0; long first = 1;
            var scan = new byte[8192];
            while (stream.Position < start)
            {
                var n = stream.Read(scan,0,(int)Math.Min(scan.Length,start-stream.Position)); if(n==0)break;
                for(var i=0;i<n;i++)if(scan[i]==10)first++;
            }
            stream.Position = start;
            var bytes = new byte[65536]; var count = stream.ReadAtLeast(bytes,bytes.Length,false);
            var raw = Encoding.UTF8.GetString(bytes,0,count);
            var selection = -1; var length = 0;
            if(target is long position)
            {
                var index=(int)Math.Min(count,position-start);var begin=index;var end=index;
                while(begin>0 && bytes[begin-1]!=10)begin--;
                while(end<count && bytes[end]!=10)end++;
                selection=Encoding.UTF8.GetCharCount(bytes,0,begin);length=Encoding.UTF8.GetCharCount(bytes,begin,end-begin);
            }
            return new(raw,HasNext:stream.Position<stream.Length,PageIndex:page,FirstLine:first,SelectionStart:selection,SelectionLength:length);
        }
        stream.Seek((long)page * 65536, SeekOrigin.Begin);
        var remainingBytes = new byte[65536]; var read = stream.ReadAtLeast(remainingBytes, remainingBytes.Length, false);
        var remainingText = Encoding.UTF8.GetString(remainingBytes, 0, read);
        if (node.Type == "JSON" && page == 0 && stream.Length <= remainingBytes.Length)
            try { using var json = JsonDocument.Parse(remainingText); remainingText = JsonSerializer.Serialize(json.RootElement, new JsonSerializerOptions { WriteIndented = true }); } catch (JsonException) { }
        return new(remainingText, HasNext: stream.Position < stream.Length);
    }
}
