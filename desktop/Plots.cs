using System.Globalization;
using System.Numerics;
using System.Text.Json;
using System.Windows;
using System.Windows.Media;
using Point = System.Windows.Point;

namespace MicControl;

internal static class Paint
{
    public static SolidColorBrush Brush(string color)
    {
        var b = new SolidColorBrush((Color)ColorConverter.ConvertFromString(color));
        b.Freeze();
        return b;
    }

    public static readonly Brush Grid = Brush("#31353A"), Faint = Brush("#282D32"),
        Label = Brush("#A5ABB4"), Mint = Brush("#71E4BA"), Blue = Brush("#7BB0FF"),
        Warm = Brush("#FFCE80"), Red = Brush("#FF8693"), Well = Brush("#101215");
    public static readonly Typeface Text = new(new FontFamily("Segoe UI"), FontStyles.Normal,
                                               FontWeights.Normal, FontStretches.Normal);

    public static FormattedText Format(Visual owner, string value, Brush? color = null, double size = 12) =>
        new(value, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, Text, size, color ?? Label,
            VisualTreeHelper.GetDpi(owner).PixelsPerDip);
}

// Same EQ filters as native/src/dsp.rs at 48 kHz. This is the configured
// linear response, independent of mic signal, preamp and nonlinear effects.
internal readonly record struct Eq(double B0, double B1, double B2, double A0, double A1, double A2)
{
    internal static Eq Design(string design, double hz, double q, double db = 0)
    {
        double w = Math.Tau * hz / 48000, c = Math.Cos(w), a = Math.Pow(10, db / 40);
        double alpha = Math.Sin(w) / (2 * q);
        if (design is "HPQ" or "LPQ")
        {
            int sign = design == "HPQ" ? 1 : -1;
            double b = (1 + sign * c) / 2;
            return new(b, -2 * sign * b, b, 1 + alpha, -2 * c, 1 - alpha);
        }
        if (design == "PK")
            return new(1 + alpha * a, -2 * c, 1 - alpha * a, 1 + alpha / a, -2 * c, 1 - alpha / a);
        int s = design == "LSC" ? 1 : -1;
        double p = a + 1, m = a - 1, beta = 2 * Math.Sqrt(a) * alpha;
        return new(a * (p - s * m * c + beta), 2 * s * a * (m - s * p * c),
                   a * (p - s * m * c - beta), p + s * m * c + beta,
                   -2 * s * (m + s * p * c), p + s * m * c - beta);
    }

    internal double Level(Complex z) => 20 * Math.Log10(Complex.Abs(
        (B0 + B1 * z + B2 * z * z) / (A0 + A1 * z + A2 * z * z)));
}

public sealed class ResponsePlot : FrameworkElement
{
    private readonly List<Eq> filters = [];
    private readonly List<double> markers = [];
    private static readonly int[] Ticks = [40, 100, 250, 500, 1000, 2500, 5000, 10000, 20000];
    private static readonly LinearGradientBrush Wash = new(
        Color.FromArgb(73,87,221,177), Color.FromArgb(3,87,221,177), 90);
    private double? cursor;
    private bool configured;

    public ResponsePlot()
    {
        MouseMove += (_, e) => { cursor = e.GetPosition(this).X; InvalidateVisual(); };
        MouseLeave += (_, _) => { cursor = null; InvalidateVisual(); };
    }

    internal void Configure(JsonElement mix)
    {
        configured = mix.ValueKind == JsonValueKind.Object;
        filters.Clear();
        markers.Clear();
        if (mix.Get("lowcut").Flag("on"))
        {
            double hz = mix.Get("lowcut").Number("freq");
            filters.Add(Eq.Design("HPQ", hz, .54));
            filters.Add(Eq.Design("HPQ", hz, 1.31));
            markers.Add(hz);
        }
        foreach (string key in new[] { "bass", "mud", "presence", "sibilance", "air" })
        {
            JsonElement band = mix.Get(key);
            double gain = band.Number("gain");
            if (gain == 0) continue;
            double hz = band.Number("freq");
            filters.Add(Eq.Design(key switch { "bass" => "LSC", "air" => "HSC", _ => "PK" },
                                  hz, band.Number("q", 1), gain));
            markers.Add(hz);
        }
        if (mix.Get("hicut").Flag("on"))
        {
            double hz = mix.Get("hicut").Number("freq");
            filters.Add(Eq.Design("LPQ", hz, .71));
            markers.Add(hz);
        }
        InvalidateVisual();
    }

    internal double Response(double hz)
    {
        Complex z = Complex.FromPolarCoordinates(1, -Math.Tau * hz / 48000);
        double level = 0;
        foreach (Eq filter in filters) level += filter.Level(z);
        return double.IsFinite(level) ? level : 0;
    }

    protected override void OnRender(DrawingContext g)
    {
        var r = new Rect(0,0,ActualWidth,ActualHeight);
        g.DrawRoundedRectangle(Paint.Well, null, r, 8, 8);
        double w = ActualWidth - 60, h = ActualHeight - 43;
        if (w < 45 || h < 28) return;
        const double left = 39, top = 17;
        double At(double hz) => left + w * Math.Log10(hz / 20) / 3;
        double Hz(double x) => 20 * Math.Pow(10, 3 * (x - left) / w);
        int bound = 6;
        foreach (double hz in markers)
            if (hz >= 60 && Math.Abs(Response(hz)) > bound) bound = 12;
        double Y(double db) => top + h / 2 - db * h / (2 * bound);
        Pen grid = new(Paint.Faint, 1);
        for (int i = -2; i <= 2; i++)
        {
            int db = bound * i / 2;
            var text = Paint.Format(this, db.ToString("+0;-0;0"));
            g.DrawText(text, new Point(left - 9 - text.Width, Y(db) - text.Height / 2));
            g.DrawLine(i == 0 ? new Pen(Paint.Grid, 1.2) : grid, new Point(left,Y(db)), new Point(left + w,Y(db)));
        }
        foreach (double hz in Ticks)
        {
            double x = At(hz);
            g.DrawLine(grid,new Point(x,top), new Point(x,top+h));
            if (w < 430 && hz is 500 or 5000) continue;
            var text = Paint.Format(this, hz >= 1000 ? $"{hz / 1000:0.#}k" : $"{hz:0}");
            g.DrawText(text, new Point(x - text.Width / 2, top + h + 4));
        }
        if (!configured) return;
        g.PushClip(new RectangleGeometry(new Rect(left,top-5,w,h+5)));
        var curve = new StreamGeometry();
        var fill = new StreamGeometry();
        using (var line = curve.Open())
        using (var area = fill.Open())
        {
            area.BeginFigure(new Point(left,top+h),true,true);
            for (int i=0;i<=320;i++)
            {
                double x = left + w*i/320;
                var point = new Point(x, Y(Response(Hz(x))));
                if (i == 0) line.BeginFigure(point,false,false);
                else line.LineTo(point,true,true);
                area.LineTo(point,true,true);
            }
            area.LineTo(new Point(left+w,top+h),true,false);
        }
        g.DrawGeometry(Wash,null,fill);
        g.DrawGeometry(null,new Pen(Paint.Mint,2.25),curve);
        foreach (double hz in markers)
            if (hz >= 20 && hz <= 20000)
                g.DrawEllipse(Paint.Well,new Pen(Paint.Mint,2.3),new Point(At(hz),Y(Response(hz))),4.5,4.5);
        g.Pop();
        if (cursor is not double cx || cx < left || cx > left + w) return;
        double freq = Hz(cx), level = Response(freq);
        g.DrawLine(new Pen(Paint.Label,1),new Point(cx,top),new Point(cx,top+h));
        g.DrawEllipse(Paint.Mint,null,new Point(cx, Math.Clamp(Y(level),top,top+h)),4,4);
        var info = Paint.Format(this,$"{freq:0} Hz   {level:+0.0;-0.0;0.0} dB",Brushes.White);
        double tx = Math.Max(4, Math.Min(cx + 8,left+w-info.Width-10));
        g.DrawRoundedRectangle(Paint.Grid,null,new Rect(tx,5,info.Width+16,info.Height+8),5,5);
        g.DrawText(info,new Point(tx+8,9));
    }
}

public sealed class LevelBar : FrameworkElement
{
    private double value;
    internal void Set(double peak)
    {
        double next = Math.Clamp(1 + 20 * Math.Log10(Math.Max(peak, .001)) / 60,0,1);
        if (value == next) return;
        value = next;
        InvalidateVisual();
    }
    protected override void OnRender(DrawingContext g)
    {
        const int n = 48;
        double width = ActualWidth / n;
        if (width <= 2) return;
        for(int i=0; i<n; i++)
            g.DrawRoundedRectangle(i >= value*n ? Paint.Grid : i >= 46 ? Paint.Red : i >= 41 ? Paint.Warm : Paint.Mint,
                null, new Rect(i*width,0,width-1.8,ActualHeight),1.4,1.4);
    }
}

public sealed class HealthTrace : FrameworkElement
{
    private JsonElement trend;
    internal void Set(JsonElement data)
    {
        if(data.ValueKind!=JsonValueKind.Array && trend.ValueKind!=JsonValueKind.Array) return;
        trend=data; InvalidateVisual();
    }
    protected override void OnRender(DrawingContext g)
    {
        double w=ActualWidth, h=ActualHeight;
        if (w<10 || h<8) return;
        double step = w / 60;
        var pen = new Pen(Paint.Grid,1);
        foreach (int k in new[] { 0, 1, 2 })
            g.DrawLine(pen,new Point(0,3+(h-6)*k/2),new Point(w,3+(h-6)*k/2));
        if (trend.ValueKind!=JsonValueKind.Array || trend.GetArrayLength()==0)
        {
            var label = Paint.Format(this,"30 s history",Paint.Label,11.5);
            g.DrawRectangle(Paint.Brush("#191B1F"),null,new Rect((w-label.Width)/2-9,(h-label.Height)/2,label.Width+18,label.Height));
            g.DrawText(label,new Point((w-label.Width)/2,(h-label.Height)/2));
            return;
        }
        var prev = new Point?[2];
        int before=999;
        var lines = new[] {new Pen(Paint.Mint,1.7),new Pen(Paint.Blue,1.7)};
        foreach(var row in trend.EnumerateArray())
        {
            if (row.ValueKind!=JsonValueKind.Array || row.GetArrayLength()!=4 || !row[0].TryGetInt32(out int age)) continue;
            double x=w-(age+.5)*step;
            int risk=row[3].GetInt32();
            if (risk>0) g.DrawRectangle(risk>1 ? Paint.Red : Paint.Warm,null,new Rect(x-1,0,2,h));
            for(int k=0;k<2;k++)
            {
                if(row[k+1].ValueKind!=JsonValueKind.Number) {prev[k]=null;continue;}
                var point=new Point(x,h-3-(h-6)*Math.Clamp(row[k+1].GetDouble()/100,0,1));
                if(prev[k] is Point p && before==age+1) g.DrawLine(lines[k],p,point);
                else g.DrawEllipse(lines[k].Brush,null,point,1.4,1.4);
                prev[k]=point;
            }
            before=age;
        }
    }
}