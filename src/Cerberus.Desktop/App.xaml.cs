using System.Windows;
using Cerberus.Desktop.Services;

namespace Cerberus.Desktop;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        UiLanguage.Initialize();
        base.OnStartup(e);
    }
}
