using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Media;

namespace Cerberus.Desktop.Services;

public sealed class UiTextConverter : IValueConverter
{
    public object Convert(object value, Type targetType, object parameter, CultureInfo culture) =>
        value is string text ? UiLanguage.Get(text) : value;
    public object ConvertBack(object value, Type targetType, object parameter, CultureInfo culture) => Binding.DoNothing;

    public static void Refresh(DependencyObject root)
    {
        if (root is TextBlock text) text.GetBindingExpression(TextBlock.TextProperty)?.UpdateTarget();
        if (root is ContentControl content) content.GetBindingExpression(ContentControl.ContentProperty)?.UpdateTarget();
        for (var i = 0; i < VisualTreeHelper.GetChildrenCount(root); i++) Refresh(VisualTreeHelper.GetChild(root, i));
    }
}
