using System.Windows;
using Cerberus.Desktop.Services;
using Cerberus.EngineClient;
using Microsoft.Web.WebView2.Core;
using Microsoft.Data.Sqlite;
using System.IO;
using System.Text.Json;

namespace Cerberus.Desktop;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        if (e.Args.Length == 2 && e.Args[0] == "--verify-installation")
        {
            ShutdownMode = ShutdownMode.OnExplicitShutdown;
            try
            {
                using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(90));
                Task.Run(() => new DesktopEngineClient().VerifyInstallationAsync(timeout.Token)).GetAwaiter().GetResult();
                var webView2 = CoreWebView2Environment.GetAvailableBrowserVersionString();
                using var database = new SqliteConnection("Data Source=:memory:");
                database.Open();
                using var query = database.CreateCommand();
                query.CommandText = "SELECT sqlite_version()";
                var sqlite = query.ExecuteScalar();
                File.WriteAllText(e.Args[1], JsonSerializer.Serialize(new { status = "ok", webView2, sqlite }));
                Shutdown(0);
            }
            catch (Exception error)
            {
                File.WriteAllText(e.Args[1], error.ToString());
                Shutdown(1);
            }
            return;
        }
        UiLanguage.Initialize();
        base.OnStartup(e);
    }
}
