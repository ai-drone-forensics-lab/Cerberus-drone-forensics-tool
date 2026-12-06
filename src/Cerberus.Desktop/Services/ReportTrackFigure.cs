using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace Cerberus.Desktop.Services;

// Draw existing GNSS segments and matched heights without adding map or timing evidence.
internal static class ReportTrackFigure
{
    public static byte[] Render(FlightCard flight)
    {
        byte[]? result = null; Exception? failure = null;
        var thread = new Thread(() =>
        {
            try
            {
                var visual = new DrawingVisual(); using (var draw = visual.RenderOpen())
                {
                    draw.DrawRectangle(Brushes.White, null, new Rect(0, 0, 900, 480));
                    var ink = new SolidColorBrush(Color.FromRgb(64, 88, 102)); var pen = new Pen(ink, 2);
                    var typeface = new Typeface(new FontFamily(new Uri(Path.Combine(AppContext.BaseDirectory,"Assets","Fonts")+Path.DirectorySeparatorChar), "./#Pretendard"), FontStyles.Normal, FontWeights.Normal, FontStretches.Normal);
                    void Text(string value, double x, double y, double size = 15) => draw.DrawText(new FormattedText(value, CultureInfo.InvariantCulture, FlowDirection.LeftToRight, typeface, size, ink, 1), new Point(x, y));
                    Text($"회차 {flight.SessionId} · {flight.Source} · GNSS 관측 궤적", 24, 16, 20);
                    Text("단절된 구간은 연결하지 않습니다. 경로의 양 끝은 이륙·착륙 판정이 아닙니다.", 24, 48, 14);
                    var points = flight.Samples.SelectMany(s => s).ToArray();
                    var minLon = points.Min(p => p.Longitude); var maxLon = points.Max(p => p.Longitude);
                    var minLat = points.Min(p => p.Latitude); var maxLat = points.Max(p => p.Latitude);
                    var centerLat = (minLat + maxLat) / 2;
                    var xSpan = Math.Max((maxLon - minLon) * Math.Cos(centerLat * Math.PI / 180), .000001); var ySpan = Math.Max(maxLat - minLat, .000001);
                    var scale = Math.Min(390 / xSpan, 320 / ySpan);
                    Point Position(FlightPoint p) => new(230 + (p.Longitude - (minLon + maxLon) / 2) * Math.Cos(centerLat * Math.PI / 180) * scale, 245 - (p.Latitude - centerLat) * scale);
                    Text("위도·경도 평면", 24, 80); Text("고도 관측", 475, 80);
                    var allHeights = points.Where(p => p.Alt.HasValue).ToArray();
                    var minAlt = allHeights.Length > 0 ? allHeights.Min(p => p.Alt!.Value) : 0;
                    var maxAlt = allHeights.Length > 0 ? allHeights.Max(p => p.Alt!.Value) : 0;
                    var minTime = points.Min(p => p.Sec); var maxTime = points.Max(p => p.Sec);
                    Point Height(FlightPoint p) => new(475 + (p.Sec - minTime) / Math.Max(maxTime - minTime, .001) * 390, 390 - (p.Alt!.Value - minAlt) / Math.Max(maxAlt - minAlt, .01) * 260);
                    foreach (var segment in flight.Samples)
                    {
                        for (var i = 1; i < segment.Length; i++)
                        {
                            draw.DrawLine(pen, Position(segment[i - 1]), Position(segment[i]));
                            if (segment[i - 1].Alt.HasValue && segment[i].Alt.HasValue) draw.DrawLine(pen, Height(segment[i - 1]), Height(segment[i]));
                        }
                        if(segment.Length==1)draw.DrawEllipse(ink,null,Position(segment[0]),2,2);
                    }
                    if (allHeights.Length == 0) Text("일치하는 높이 기준의 표본 없음", 475, 210);
                    else { Text($"{minAlt:F2} — {maxAlt:F2} m", 475, 408); Text(flight.HeightBasis, 475, 435, 12); }
                    Text($"경도 {minLon:F6} — {maxLon:F6}", 24, 408, 13);
                    Text($"위도 {minLat:F6} — {maxLat:F6}", 24, 432, 13);
                    Text($"{points.Length:N0}표본 · {flight.Samples.Length}구간", 24, 454, 12);
                }
                var image = new RenderTargetBitmap(900, 480, 96, 96, PixelFormats.Pbgra32); image.Render(visual);
                var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(image)); using var output = new MemoryStream(); encoder.Save(output); result = output.ToArray();
            }
            catch(Exception error){failure=error;}
        });
        thread.SetApartmentState(ApartmentState.STA); thread.Start(); thread.Join();
        if(failure is not null)throw new InvalidOperationException("보고서 궤적 그림을 만들 수 없습니다.",failure);
        return result!;
    }
}
