using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Media;

namespace Cerberus.Desktop.Services;

public static class EvidenceExcerpt
{
    public static RichTextBox Create(string raw, FontFamily font)
    {
        var document = new FlowDocument { PagePadding = new Thickness(0) };
        var paragraph = new Paragraph { Margin = new Thickness(0) };
        var fields = new[] { "utc_s", "event_type", "function_name", "state_item", "value", "Utc", "Latitude", "Longitude", "Boundary" };
        // Highlight the stored observation fields, without changing the source data.
        foreach (var line in raw.Replace("\r\n", "\n").Split('\n'))
        {
            var run = new Run(line);
            var trimmed = line.Trim();
            if (fields.Any(field => trimmed.StartsWith("\"" + field + "\":", StringComparison.Ordinal)) && !trimmed.TrimEnd(',').EndsWith(": null", StringComparison.Ordinal))
                run.Background = new SolidColorBrush(Color.FromRgb(255, 235, 164));
            paragraph.Inlines.Add(run); paragraph.Inlines.Add(new LineBreak());
        }
        document.Blocks.Add(paragraph);
        return new RichTextBox { Document = document, IsReadOnly = true, IsReadOnlyCaretVisible = true, FontFamily = font, FontSize = 12,
            Padding = new Thickness(14), Margin = new Thickness(0,10,0,10), Background = new SolidColorBrush(Color.FromArgb(144,255,255,255)), BorderThickness = new Thickness(0),
            VerticalScrollBarVisibility = ScrollBarVisibility.Disabled, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled };
    }
}
