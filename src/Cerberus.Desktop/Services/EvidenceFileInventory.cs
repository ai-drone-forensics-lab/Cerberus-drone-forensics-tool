using System.IO;
using Cerberus.Desktop.ViewModels;

namespace Cerberus.Desktop.Services;

public sealed record EvidenceFileCount(string Key, long Count, bool Complete);

public static class EvidenceFileInventory
{
    // Count the same non-link filesystem entries exposed by the explorer.
    public static IReadOnlyList<EvidenceFileCount> Count(EvidenceIntakeSelection selection, CancellationToken cancellation = default, EvidenceBrowserIndex? browser = null)
    {
        var counts = new List<EvidenceFileCount>();
        foreach (var (key, root) in selection.SourcePaths)
        {
            if(browser?.Counts.FirstOrDefault(c=>c.Key==key) is {} registered){counts.Add(registered);continue;}
            long count = 0; var complete = true; var pending = new Stack<string>(); pending.Push(root);
            while (pending.TryPop(out var directory))
            {
                cancellation.ThrowIfCancellationRequested();
                try
                {
                    var attributes = File.GetAttributes(directory);
                    if ((attributes & FileAttributes.ReparsePoint) != 0) continue;
                    if ((attributes & FileAttributes.Directory) == 0) { count++; continue; }
                    foreach (var path in Directory.EnumerateFileSystemEntries(directory))
                    {
                        cancellation.ThrowIfCancellationRequested();
                        try
                        {
                            attributes = File.GetAttributes(path);
                            if ((attributes & FileAttributes.ReparsePoint) != 0) continue;
                            if ((attributes & FileAttributes.Directory) != 0) pending.Push(path); else count++;
                        }
                        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { complete = false; }
                    }
                }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException) { complete = false; }
            }
            counts.Add(new(key,count,complete));
        }
        if (selection.FlightRecords.Count > 0)
        {
            long count = 0; var complete = true;
            foreach (var path in selection.FlightRecords)
                try { if ((File.GetAttributes(path) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) == 0) count++; else complete = false; }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException) { complete = false; }
            counts.Add(new("flightrecord",count,complete));
        }
        return counts;
    }
}
