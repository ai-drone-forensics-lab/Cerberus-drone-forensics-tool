using System.IO;
using System.Windows;
using System.Reflection;
using System.Runtime.InteropServices;
using Cerberus.Desktop;
using Cerberus.Desktop.Services;

internal static partial class Program
{
    private static void VerifyNativePickerCallbacks()
    {
        var sinkType = typeof(EvidencePathDialog).GetNestedType("SelectionEvents", BindingFlags.NonPublic)!;
        var sink = Activator.CreateInstance(sinkType, new object?[] { null })!;
        var unknown = Marshal.GetIUnknownForObject(sink);
        try
        {
            foreach (var callback in new[] { typeof(EvidencePathDialog.IFileDialogEvents), typeof(EvidencePathDialog.IFileDialogControlEvents) })
            {
                var id = callback.GUID;
                var result = Marshal.QueryInterface(unknown, in id, out var pointer);
                try { Check(result == 0 && pointer != IntPtr.Zero, $"Shell can discover {callback.Name} callbacks"); }
                finally { if (pointer != IntPtr.Zero) Marshal.Release(pointer); }
            }
        }
        finally { Marshal.Release(unknown); }
    }

    private static void VerifyNativePicker()
    {
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        var owner = new Window { Title = "CERBERUS native picker verification", Width = 1000, Height = 700, WindowStartupLocation = WindowStartupLocation.CenterScreen };
        app.MainWindow = owner;
        owner.Loaded += (_, _) =>
        {
            try
            {
                var dialogs = new IntakeDialogs();
                var folder = dialogs.PickEvidence("CERBERUS · 폴더 선택 검증");
                if (folder is null) { Console.WriteLine("CANCELLED: Interactive folder verification was cancelled; native acceptance remains unverified."); return; }
                Check(folder is not null && Directory.Exists(folder), "Native evidence picker accepts a folder");
                var file = dialogs.PickEvidence("CERBERUS · 파일 선택 검증");
                if (file is null) { Console.WriteLine("CANCELLED: Interactive file verification was cancelled; native file acceptance remains unverified."); return; }
                Check(file is not null && File.Exists(file), "The same native evidence picker accepts a file");
                Check(dialogs.PickEvidence("CERBERUS · 취소 검증") is null, "Native evidence picker cancellation returns no replacement");
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); Environment.ExitCode = 1; }
            finally { owner.Close(); app.Shutdown(); }
        };
        owner.Show(); app.Run();
    }
}
