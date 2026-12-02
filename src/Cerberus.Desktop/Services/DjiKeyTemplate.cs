using System.IO;
using System.Text;

namespace Cerberus.Desktop.Services;

public static class DjiKeyTemplate
{
    public static void Save(string path)
    {
        using var source = typeof(DjiKeyTemplate).Assembly.GetManifestResourceStream("Cerberus.Desktop.Assets.Templates.FlightRecord_key_iv.txt")
            ?? throw new InvalidOperationException("키/IV 양식을 찾을 수 없습니다.");
        // Never replace an existing key file or evidence artifact.
        using var target = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        source.CopyTo(target);
    }
}
