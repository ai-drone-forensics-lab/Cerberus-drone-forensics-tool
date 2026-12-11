using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;

namespace Cerberus.Desktop.Services;

/// <summary>
/// Keeps the main window inside the monitor work area. When the display scale leaves less room
/// than the layout's minimum size, the content is scaled down uniformly instead of being cut off.
/// </summary>
public static class DisplayFit
{
    private const double MinimumScale = 0.5;

    /// <summary>Uniform scale applied to the window content; 1 when the layout fits unscaled.</summary>
    public static double Scale { get; private set; } = 1;
    public static event Action? Changed;

    public static void Attach(Window window, FrameworkElement content)
    {
        var designMinimum = new Size(window.MinWidth, window.MinHeight);
        var monitor = IntPtr.Zero;
        void Fit(bool place)
        {
            var handle = new WindowInteropHelper(window).Handle;
            if (handle == IntPtr.Zero || WorkArea(window, handle) is not { } work) return;
            // The window frame is not scaled with the content.
            var frame = new Size(Math.Max(0, window.ActualWidth - content.ActualWidth * Scale), Math.Max(0, window.ActualHeight - content.ActualHeight * Scale));
            if (content.ActualWidth <= 0) frame = new Size(16, 40);
            var scale = Math.Clamp(Math.Min((work.Width - frame.Width) / (designMinimum.Width - frame.Width), (work.Height - frame.Height) / (designMinimum.Height - frame.Height)), MinimumScale, 1);
            scale = Math.Floor(scale * 100) / 100;
            if (Math.Abs(scale - Scale) > 0.001)
            {
                Scale = scale;
                content.LayoutTransform = scale < 1 ? new ScaleTransform(scale, scale) : Transform.Identity;
                Changed?.Invoke();
            }
            window.MinWidth = Math.Min(work.Width, frame.Width + (designMinimum.Width - frame.Width) * scale);
            window.MinHeight = Math.Min(work.Height, frame.Height + (designMinimum.Height - frame.Height) * scale);
            if (window.WindowState != WindowState.Normal) return;
            var width = Math.Min(window.Width, work.Width); var height = Math.Min(window.Height, work.Height);
            var reduced = width < window.Width || height < window.Height;
            if (width < window.Width) window.Width = width;
            if (height < window.Height) window.Height = height;
            if (place && reduced)
            {
                window.Left = work.Left + (work.Width - width) / 2;
                window.Top = work.Top + (work.Height - height) / 2;
            }
        }
        void Refit(bool place) => window.Dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Loaded, new Action(() => Fit(place)));
        window.SourceInitialized += (_, _) => { monitor = MonitorFromWindow(new WindowInteropHelper(window).Handle, 2); Fit(true); };
        window.Loaded += (_, _) => Fit(true);
        window.DpiChanged += (_, _) => Refit(false);
        window.LocationChanged += (_, _) =>
        {
            var current = MonitorFromWindow(new WindowInteropHelper(window).Handle, 2);
            if (current == monitor) return;
            monitor = current; Refit(false);
        };
        SystemParameters.StaticPropertyChanged += (_, e) => { if (e.PropertyName == nameof(SystemParameters.WorkArea)) Refit(false); };
    }

    private static Rect? WorkArea(Visual visual, IntPtr handle)
    {
        var info = new MonitorInfo { Size = Marshal.SizeOf<MonitorInfo>() };
        if (!GetMonitorInfo(MonitorFromWindow(handle, 2), ref info)) return null;
        var dpi = VisualTreeHelper.GetDpi(visual);
        return new Rect(info.Work.Left / dpi.DpiScaleX, info.Work.Top / dpi.DpiScaleY,
            (info.Work.Right - info.Work.Left) / dpi.DpiScaleX, (info.Work.Bottom - info.Work.Top) / dpi.DpiScaleY);
    }

    [StructLayout(LayoutKind.Sequential)] private struct NativeRect { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] private struct MonitorInfo { public int Size; public NativeRect Monitor, Work; public uint Flags; }
    [DllImport("user32.dll")] private static extern IntPtr MonitorFromWindow(IntPtr window, uint flags);
    [DllImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)] private static extern bool GetMonitorInfo(IntPtr monitor, ref MonitorInfo info);
}
