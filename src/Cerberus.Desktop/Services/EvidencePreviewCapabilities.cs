using System.IO;
using System.Text;

namespace Cerberus.Desktop.Services;

public sealed record EvidencePreviewCapabilities(bool Table, bool Raw, bool Bytes, bool Media = false)
{
    public static readonly EvidencePreviewCapabilities None = new(false,false,false);
    public string DefaultMode => Table ? "표 보기" : Raw ? "원문 보기" : Media ? "미리보기" : "HEX";
    public bool Supports(string mode) => mode switch { "표 보기" => Table, "원문 보기" => Raw, "HEX" => Bytes, "파일 정보" => true, "미리보기" => Media, _ => false };
    public static EvidencePreviewCapabilities Inspect(EvidenceWorkspace workspace, EvidenceNode node)
    {
        if (node.IsDirectory) return None;
        using var stream = workspace.Open(node);
        var sample = new byte[4096]; var read = stream.ReadAtLeast(sample,sample.Length,false);
        var database = node.Type is "DB" or "SQLITE" or "SQLITE3";
        var sqlite = read >= 16 && sample.AsSpan(0,16).SequenceEqual("SQLite format 3\0"u8);
        var text = read > 0 && !sqlite;
        if (text)
        {
            try
            {
                var decoder = new UTF8Encoding(false,true).GetDecoder(); var chars = new char[4096];
                var length = decoder.GetChars(sample,0,read,chars,0,flush:stream.Position==stream.Length);
                for (var i=0;i<length;i++) if (char.IsControl(chars[i]) && chars[i] is not ('\r' or '\n' or '\t' or '\f')) { text=false; break; }
            }
            catch (DecoderFallbackException) { text=false; }
        }
        var table = database ? sqlite && stream.Length <= 64L*1024*1024 : text && read>0 && node.Type is "CSV" or "TSV";
        var media = read > 0 && node.FullPath is not null && !text && node.Type is "PNG" or "JPG" or "JPEG" or "BMP" or "GIF" or "MP4" or "MOV" or "MP3" or "WAV" or "M4A";
        return new(table, text && !media && node.Type != "BIN", true, media);
    }
}
