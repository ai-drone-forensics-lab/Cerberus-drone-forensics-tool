using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using Cerberus.Desktop.ViewModels;

namespace Cerberus.Desktop.Views;

public partial class AnalysisProgressView : UserControl
{
    private readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromSeconds(1) };
    public AnalysisProgressView()
    {
        InitializeComponent();
        timer.Tick += (_, _) => { if (DataContext is AnalysisProgressViewModel model) model.Tick(); };
        IsVisibleChanged += (_, _) => { if (IsVisible) timer.Start(); else timer.Stop(); };
        Unloaded += (_, _) => timer.Stop();
        Loaded += (_, _) => { if (IsVisible) timer.Start(); };
    }
}
