using System.IO;
using System.Security.Cryptography;
using Cerberus.Desktop.Services;

internal static partial class Program
{
    private static void VerifyResultSchema(string manifest)
    {
        var opened=ExternalAnalysisReader.Open(manifest);var result=opened.Result;
        static string Hash(string path){using var file=File.OpenRead(path);return Convert.ToHexString(SHA256.HashData(file));}
        var before=Hash(result.AnalysisDatabase);var commonBefore=Hash(result.CommonDatabase);
        var data=new CasePresentation(result);data.ConfigureOrigins(opened.Manifest.SourceFolders!,opened.Manifest.EvidenceLinks??[]);data.LoadFlights();
        var version=AnalysisResultReader.SchemaVersion(result.AnalysisDatabase);
        Check(data.Flights.SelectMany(f=>f.Samples).SelectMany(g=>g).All(p=>p.SourceRecordId is {Length:>0}),$"Schema {version}: track points preserve their own Common source references");
        foreach(var category in new[]{"상태 구간","RC 관측","보고 측정값","관측 흐름","사건 평가"})
        {
            var slice=ObservationPresentation.Read(data,category);
            Check(slice.Total>=slice.Records.Length,$"Schema {version}: reads {category} or its explicit empty legacy result");
        }
        Check(before==Hash(result.AnalysisDatabase)&&commonBefore==Hash(result.CommonDatabase),$"Schema {version}: browsing observations does not migrate or modify input databases");
        Console.WriteLine($"PASS: Schema {version} result compatibility verified.");
    }
}
