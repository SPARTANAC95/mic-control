using System.Globalization;
using System.Numerics;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Input;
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
        Warm = Brush("#FFCE80"), Red = Brush("#FF8693"), Well = Brush("#101418"),
        LowMids = Brush("#7BBEFF"), Presence = Brush("#B8A4FF"), Sibilance = Brush("#FF95A7"),
        Air = Brush("#FFC478"), Cut = Brush("#C6D1DC");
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

public sealed partial class ResponsePlot : FrameworkElement
{
    private readonly List<Eq> filters = [];
    private readonly record struct Marker(double Hz,string Label,Brush Color,string Editor,double? Gain=null);
    private readonly List<Marker> markers = [];
    private static readonly string[] BandKeys=["bass","mud","presence","sibilance","air"];
    private static readonly string[] BandLabels=["Bass","Low mids","Presence","Sibilance","Air"];
    private static readonly Brush[] BandColors=[Paint.Mint,Paint.LowMids,Paint.Presence,Paint.Sibilance,Paint.Air];
    internal bool Preview {get; init;}
    internal event Action<string>? EditBand;
    private int inspected=-1, hovered=-1, linked=-1;
    // Kept with the cached drawing so labels, nodes and hit targets agree.
    private Rect[] captions=[];
    private Point[] nodes=[];
    private JsonElement previous;
    private static readonly int[] Ticks = [40, 100, 250, 500, 1000, 2500, 5000, 10000, 20000];
    private static readonly Pen Guide=PenFor(Paint.Label,1);
    private static readonly Pen PointLine=PenFor(Paint.Well,1.5);
    private static readonly GlyphTypeface? ReadoutFont=Paint.Text.TryGetGlyphTypeface(out var face)?face:null;
    private static Pen PenFor(Brush color,double weight)
    {
        var pen=new Pen(color,weight); pen.Freeze(); return pen;
    }
    private double? cursor;
    private bool configured;
    private DrawingGroup? responseLayer;
    private Size responseSize;
    private double responseDpi;
    private int bound;
    private const double LeftEdge=39, TopEdge=19;

    public ResponsePlot()
    {
        MouseMove += (_, e) => {
            if(!configured) return;
            Point p=e.GetPosition(this);
            int hit=FindMarker(p);
            double x=hit>=0?nodes[hit].X:Math.Round(p.X);
            if (cursor==x && hovered==hit) return;
            cursor=x; hovered=hit;
            Cursor=hit>=0?Cursors.Hand:Cursors.Cross;
            InvalidateVisual();
        };
        MouseLeave += (_, _) => { cursor=null; hovered=-1; InvalidateVisual(); };
        MouseLeftButtonDown+=(_,e)=>{
            int hit=FindMarker(e.GetPosition(this));
            if(hit>=0) { e.Handled=true; EditBand?.Invoke(markers[hit].Editor); }
        };
        GotKeyboardFocus+=(_,_)=>Inspect(0);
        LostKeyboardFocus+=(_,_)=>{inspected=-1; InvalidateVisual();};
        KeyDown+=(_,e)=>{
            if(Keyboard.Modifiers!=ModifierKeys.None || !configured || markers.Count==0) return;
            int selection=hovered>=0?hovered:inspected;
            if(e.Key==Key.Enter && selection>=0)
            {
                e.Handled=true;
                if(!e.IsRepeat) EditBand?.Invoke(markers[selection].Editor);
                return;
            }
            int i=e.Key switch {
                Key.Left=>Math.Max(0,selection-1), Key.Right=>Math.Min(selection+1,markers.Count-1),
                Key.Home=>0, Key.End=>markers.Count-1, _=>-1 };
            if(i<0) return;
            Inspect(i); e.Handled=true;
        };
    }
    internal void Highlight(string? editor)
    {
        int next=editor==null?-1:markers.FindIndex(m=>m.Editor==editor);
        if(linked==next) return;
        linked=next;
        InvalidateVisual();
    }
    private int FindMarker(Point p)
    {
        if(!configured || responseSize!=RenderSize) return -1;
        for(int i=0;i<captions.Length;i++)
            if(captions[i].Contains(p)) return i;
        int index=-1;
        double nearest=12*12;
        // For coincident centers, the last dot is painted on top.
        for(int i=nodes.Length-1;i>=0;i--)
        {
            double distance=(nodes[i]-p).LengthSquared;
            if(distance<nearest) { index=i; nearest=distance; }
        }
        return index;
    }
    private void Inspect(int i)
    {
        if(i<0 || i>=markers.Count) return;
        inspected=i; hovered=-1; cursor=null;
        var marker=markers[i];
        AutomationProperties.SetName(this,$"{marker.Label}, {marker.Hz:0} Hz, combined EQ {Response(marker.Hz):0.0} dB");
        InvalidateVisual();
    }
    private bool Unchanged(JsonElement next)
    {
        if(!configured || next.ValueKind!=JsonValueKind.Object) return false;
        if(!JsonElement.DeepEquals(previous.Get("lowcut"),next.Get("lowcut")) ||
           !JsonElement.DeepEquals(previous.Get("hicut"),next.Get("hicut"))) return false;
        foreach(string key in BandKeys)
            if(!JsonElement.DeepEquals(previous.Get(key),next.Get(key))) return false;
        return true;
    }

    internal void Configure(JsonElement mix)
    {
        // Mute, boost and route-only updates do not change the linear EQ.
        if(Unchanged(mix)) return;
        previous=mix;
        inspected=hovered=linked=-1; cursor=null;
        captions=[]; nodes=[];
        responseLayer=null;
        configured = mix.ValueKind == JsonValueKind.Object;
        filters.Clear();
        markers.Clear();
        if (mix.Get("lowcut").Flag("on"))
        {
            double hz = mix.Get("lowcut").Number("freq");
            filters.Add(Eq.Design("HPQ", hz, .54));
            filters.Add(Eq.Design("HPQ", hz, 1.31));
            markers.Add(new(hz,"Low cut",Paint.Cut,"eq-lowcut"));
        }
        for(int i=0;i<BandKeys.Length;i++)
        {
            string key=BandKeys[i];
            JsonElement band = mix.Get(key);
            double gain = band.Number("gain");
            if (gain == 0) continue;
            double hz = band.Number("freq");
            filters.Add(Eq.Design(key switch { "bass" => "LSC", "air" => "HSC", _ => "PK" },
                                  hz, band.Number("q", 1), gain));
            markers.Add(new(hz,BandLabels[i],BandColors[i],"eq-"+key,gain));
        }
        if (mix.Get("hicut").Flag("on"))
        {
            double hz = mix.Get("hicut").Number("freq");
            filters.Add(Eq.Design("LPQ", hz, .71));
            markers.Add(new(hz,"Hiss cut",Paint.Cut,"eq-hicut"));
        }
        if(!Preview)
        {
            markers.Sort((a,b)=>a.Hz.CompareTo(b.Hz));
            Focusable=markers.Count>0;
            Cursor=configured?Cursors.Cross:Cursors.Arrow;
            AutomationProperties.SetName(this,"Frequency response of configured EQ");
            if(IsKeyboardFocused) Inspect(0);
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
        if(Preview)
        {
            var mini=new StreamGeometry();
            using(var path=mini.Open())
            {
                for(int i=0;i<=48;i++)
                {
                    double hz=35*Math.Pow(500,i/48d);
                    var point=new Point(1+(ActualWidth-2)*i/48,(.5-Math.Clamp(Response(hz),-8,8)/18)*ActualHeight);
                    if(i==0) path.BeginFigure(point,false,false);
                    else path.LineTo(point,true,true);
                }
            }
            g.DrawLine(new Pen(Paint.Grid,1),new Point(0,ActualHeight/2),new Point(ActualWidth,ActualHeight/2));
            g.DrawGeometry(null,new Pen(Paint.Mint,1.6),mini);
            return;
        }
        // The axes, labels and 321-point response curve are independent of
        // pointer position. Retain the vector drawing until the inputs change.
        double dpi=VisualTreeHelper.GetDpi(this).PixelsPerDip;
        double w=ActualWidth-60, h=ActualHeight-46;
        if(responseLayer==null || responseSize!=RenderSize || responseDpi!=dpi)
        {
            var layer=new DrawingGroup();
            using(var dc=layer.Open()) DrawResponse(dc,w,h);
            layer.Freeze();
            responseSize=RenderSize;
            responseDpi=dpi;
            responseLayer=layer;
        }
        g.DrawDrawing(responseLayer);
        if(!configured || w<45 || h<28) return;
        if(IsKeyboardFocused) g.DrawRoundedRectangle(null,new Pen(Paint.Blue,1),new Rect(.5,.5,ActualWidth-1,ActualHeight-1),8,8);
        int index=cursor.HasValue?hovered:inspected>=0?inspected:linked;
        double cx=index>=0?X(markers[index].Hz,w):cursor??-1;
        if(cx<LeftEdge || cx>LeftEdge+w) return;
        double freq=index<0?Frequency(cx,w):markers[index].Hz, level=Response(freq);
        if(index>=0) cx=X(freq,w);
        Brush accent=index<0?Paint.Mint:markers[index].Color;
        g.DrawLine(Guide,new Point(cx,TopEdge),new Point(cx,TopEdge+h));
        var node=new Point(cx, Math.Clamp(HeightAt(level,h),TopEdge,TopEdge+h));
        if(index>=0)
        {
            g.DrawEllipse(null,new Pen(accent,1.3),node,11.5,11.5);
            if(!captions[index].IsEmpty) g.DrawRoundedRectangle(null,new Pen(accent,1),captions[index],5,5);
        }
        g.DrawEllipse(accent,PointLine,node,6.5,6.5);
        string label=index<0?$"{freq:0} Hz   {level:+0.0;-0.0;0.0} dB":
            $"{markers[index].Label}   ·   {freq:0} Hz"+
            (markers[index].Gain is double gain?$"   {gain:+0.##;-0.##;0} dB":"")+"   ↗";
        DrawReadout(g,label,cx,w,index<0?null:accent,dpi);
    }

    // Only the short numeric readout changes at pointer speed. Shaping a
    // paragraph per pointer event was most of the chart's redraw cost.
    private void DrawReadout(DrawingContext g,string label,double x,double width,Brush? accent,double dpi)
    {
        const double em=13;
        double Left(double textWidth)=>Math.Max(4,Math.Min(x+8,LeftEdge+width-textWidth-10));
        if(accent==null && ReadoutFont is {} font)
        {
            var ids=new ushort[label.Length];
            var advances=new double[ids.Length];
            double total=0;
            for(int i=0;i<ids.Length;i++)
            {
                if(!font.CharacterToGlyphMap.TryGetValue(label[i],out ids[i])) break;
                total+=advances[i]=font.AdvanceWidths[ids[i]]*em;
            }
            if(advances[^1]>0)
            {
                double left=Left(total);
                var run=new GlyphRun(font,0,false,em,(float)dpi,ids,new Point(left+8,9+em*font.Baseline),
                    advances,null,null,null,null,null,null);
                g.DrawRoundedRectangle(Paint.Grid,null,new Rect(left,5,total+16,em*font.Height+8),5,5);
                g.DrawGlyphRun(Brushes.White,run);
                return;
            }
        }
        // Keep font fallback for arrows, localized symbols and band names.
        var info=Paint.Format(this,label,Brushes.White,em);
        double tx=Left(info.Width);
        g.DrawRoundedRectangle(Paint.Grid,accent==null?null:new Pen(accent,.8),new Rect(tx,5,info.Width+16,info.Height+8),5,5);
        g.DrawText(info,new Point(tx+8,9));
    }

    private static double Frequency(double x,double w) => 20*Math.Pow(10,3*(x-LeftEdge)/w);
    private static double X(double hz,double w) => LeftEdge+w*Math.Log10(hz/20)/3;
    private double HeightAt(double db,double h) => TopEdge+h/2-db*h/(2*bound);

    private void DrawResponse(DrawingContext g,double w,double h)
    {
        var r = new Rect(0,0,ActualWidth,ActualHeight);
        g.DrawRoundedRectangle(Paint.Well, null, r, 8, 8);
        if (w < 45 || h < 28) return;
        const double left = LeftEdge, top = TopEdge;
        double At(double hz) => left + w * Math.Log10(hz / 20) / 3;
        bound = 6;
        foreach(var marker in markers)
        {
            double level=Math.Abs(Response(marker.Hz));
            if(marker.Hz>=60 && level>bound) bound=level<=12?12:18;
        }
        double Y(double db) => HeightAt(db,h);
        Pen grid = new(Paint.Faint, 1);
        for (int i = -2; i <= 2; i++)
        {
            int db = bound * i / 2;
            var text = Paint.Format(this, db==0?"0 dB":db.ToString("+0;-0;0"));
            g.DrawText(text, new Point(left - 9 - text.Width, Y(db) - text.Height / 2));
            g.DrawLine(i == 0 ? new Pen(Paint.Grid, 1.2) : grid, new Point(left,Y(db)), new Point(left + w,Y(db)));
        }
        foreach (double hz in Ticks)
        {
            double x = At(hz);
            g.DrawLine(grid,new Point(x,top), new Point(x,top+h));
            if (w < 430 && hz is 500 or 5000) continue;
            var text = Paint.Format(this, hz >= 1000 ? $"{hz / 1000:0.#}k" : hz==40?"40 Hz":$"{hz:0}");
            g.DrawText(text, new Point(x - text.Width / 2, top + h + 4));
        }
        if (!configured)
        {
            EmptyPlot(g,w,h,"EQ inactive");
            return;
        }
        g.PushClip(new RectangleGeometry(new Rect(left,top-5,w,h+5)));
        var curve = new StreamGeometry();
        var fill = new StreamGeometry();
        Span<double> heights=stackalloc double[321];
        using (var line = curve.Open())
        using (var area = fill.Open())
        {
            area.BeginFigure(new Point(left,top+h),true,true);
            for (int i=0;i<=320;i++)
            {
                double x = left + w*i/320;
                var point = new Point(x, Y(Response(Frequency(x,w))));
                heights[i]=point.Y;
                if (i == 0) line.BeginFigure(point,false,false);
                else line.LineTo(point,true,true);
                area.LineTo(point,true,true);
            }
            area.LineTo(new Point(left+w,top+h),true,false);
        }
        // Place the gradient in plot coordinates. A steep low cut can take
        // the path hundreds of pixels below the clipped chart.
        var wash=new LinearGradientBrush(Color.FromArgb(108,91,224,181),Color.FromArgb(8,54,161,157),
            new Point(0,top),new Point(0,top+h)) {MappingMode=BrushMappingMode.Absolute};
        g.DrawGeometry(wash,null,fill);
        foreach(var marker in markers)
        {
            if(marker.Hz<20 || marker.Hz>20000) continue;
            var basePoint=new Point(At(marker.Hz),Y(Response(marker.Hz)));
            g.PushOpacity(.28);
            g.DrawLine(new Pen(marker.Color,1) {DashStyle=DashStyles.Dash},basePoint,new Point(basePoint.X,top+h));
            g.Pop();
        }
        g.DrawGeometry(null,new Pen(Paint.Mint,2.25),curve);
        for(int i=0;i<markers.Count;i++)
        {
            var marker=markers[i];
            if(marker.Hz<20 || marker.Hz>20000) continue;
            double radius=i+1<markers.Count && markers[i+1].Hz==marker.Hz?9:5.8;
            g.DrawEllipse(marker.Color,new Pen(Paint.Well,2),new Point(At(marker.Hz),Y(Response(marker.Hz))),radius,radius);
        }
        g.Pop();
        if(markers.Count==0) EmptyPlot(g,w,h,"Flat EQ");
        else DrawCaptions(g,w,h,heights);
    }

    private void EmptyPlot(DrawingContext g,double w,double h,string label)
    {
        var text=Paint.Format(this,label,Paint.Cut,13);
        double x=LeftEdge+(w-text.Width)/2, y=TopEdge+(h-text.Height)/2;
        g.DrawRoundedRectangle(Paint.Well,null,new Rect(x-8,y-4,text.Width+16,text.Height+8),5,5);
        g.DrawText(text,new Point(x,y));
    }

    private static readonly Brush CaptionFill=Paint.Brush("#F51B2127");
    // Place against the actual combined response. Opposing filters can share
    // a frequency and hence a node, but each caption is its own edit target.
    private void DrawCaptions(DrawingContext g,double w,double h,ReadOnlySpan<double> heights)
    {
        nodes=new Point[markers.Count];
        captions=new Rect[markers.Count];
        for(int i=0;i<nodes.Length;i++)
        {
            captions[i]=Rect.Empty;
            nodes[i]=new Point(X(markers[i].Hz,w),Math.Clamp(HeightAt(Response(markers[i].Hz),h),TopEdge,TopEdge+h));
        }
        if(w<200 || h<72) return;
        for(int i=0;i<nodes.Length;i++)
        {
            var node=nodes[i];
            if(node.X<LeftEdge || node.X>LeftEdge+w) continue;
            var text=Paint.Format(this,markers[i].Label,markers[i].Color,12.5);
            double width=Math.Ceiling(text.Width)+14, height=Math.Ceiling(text.Height)+6;
            double dy=node.Y<TopEdge+h/2?-1:1;
            // Prefer the open side of a peak/dip, then try the opposite
            // side and both flanks. Leave very crowded bands keyboard-accessible.
            double side=markers[i].Editor=="eq-lowcut"?-1:1;
            (double X,double Y)[] choices=[
                (0,dy),(side,0),(-side,0),(0,-dy),(side,dy*.6),(-side,dy*.6),
                (side,dy),(-side,dy),(side,-dy),(-side,-dy),(0,dy*2),(0,-dy*2),(0,dy*2.75),(0,-dy*2.75),
                (0,4),(0,-4)];
            foreach(var offset in choices)
            {
                double x=Math.Clamp(node.X+offset.X*(width/2+13)-width/2,LeftEdge,LeftEdge+w-width);
                double y=Math.Clamp(node.Y+offset.Y*(height/2+14)-height/2,
                    TopEdge-5,TopEdge+h-height-1);
                var box=new Rect(Math.Round(x),Math.Round(y),width,height);
                if(!ClearBox(box,heights,w)) continue;
                captions[i]=box;
                if(Math.Abs(y-node.Y+height/2)>height+10)
                {
                    g.PushOpacity(.54);
                    double direction=Math.Sign(y-node.Y);
                    g.DrawLine(new Pen(markers[i].Color,1) {DashStyle=DashStyles.Dash},
                        new Point(node.X,node.Y+direction*9),new Point(node.X,y+height/2));
                    g.Pop();
                }
                g.DrawRoundedRectangle(CaptionFill,null,box,5,5);
                g.DrawText(text,new Point(box.X+7,box.Y+(height-text.Height)/2));
                break;
            }
        }
    }

    private bool ClearBox(Rect box,ReadOnlySpan<double> heights,double width)
    {
        var hit=Rect.Inflate(box,12,12);
        foreach(var point in nodes) if(hit.Contains(point)) return false;
        box.Inflate(4,4);
        foreach(var other in captions) if(box.IntersectsWith(other)) return false;
        double scale=(heights.Length-1)/width;
        int first=Math.Max(0,(int)Math.Floor((box.Left-LeftEdge)*scale));
        int last=Math.Min(heights.Length-1,(int)Math.Ceiling((box.Right-LeftEdge)*scale));
        for(int k=first;k<=last;k++)
            if(heights[k]>=box.Top && heights[k]<=box.Bottom) return false;
        return true;
    }
}

public sealed class GainScale : FrameworkElement
{
    private static readonly Brush Rail=Paint.Brush("#424750"), Tick=Paint.Brush("#7D8793");
    private double value,saved;
    private DrawingGroup? markings;
    private double scaleWidth,scaleDpi;

    internal void Set(double current,double savedGain,bool enabled)
    {
        Opacity=enabled?1:.52;
        if(current==value && savedGain==saved) return;
        value=current; saved=savedGain;
        InvalidateVisual();
    }

    // The horizontal range mirrors WPF Track, excluding half the 16 DIP thumb.
    private double Position(double db)=>8+(ActualWidth-16)*(Math.Clamp(db,-12,24)+12)/36;
    protected override void OnRender(DrawingContext g)
    {
        if(ActualWidth<85) return;
        double dpi=VisualTreeHelper.GetDpi(this).PixelsPerDip;
        if(markings==null || scaleWidth!=ActualWidth || scaleDpi!=dpi)
        {
            var scale=new DrawingGroup();
            using(var dc=scale.Open())
            {
                dc.DrawRoundedRectangle(Rail,null,new Rect(6,7.5,ActualWidth-12,5),2.5,2.5);
                for(int db=-12;db<=24;db+=3)
                {
                    double x=Position(db);
                    bool major=db%12==0;
                    if(!major && ActualWidth<155 && db%6!=0) continue;
                    dc.DrawRoundedRectangle(db==0?Paint.Cut:Tick,null,
                        new Rect(x-(major?1:.5),major?4:6,major?2:1,major?12:8),1,1);
                    if(!major) continue;
                    var label=Paint.Format(this,db.ToString("+0;-0;0"),db==0?Paint.Cut:Paint.Label,11.5);
                    dc.DrawText(label,new Point(Math.Clamp(x-label.Width/2,1,ActualWidth-label.Width-1),16));
                }
            }
            scale.Freeze();
            markings=scale; scaleWidth=ActualWidth; scaleDpi=dpi;
        }
        g.DrawDrawing(markings);
        double zero=Position(0),current=Position(value);
        g.DrawRoundedRectangle(value<0?Paint.LowMids:Paint.Mint,null,
            new Rect(Math.Min(zero,current),7.5,Math.Abs(current-zero),5),2.5,2.5);
        if(value!=saved)
            g.DrawRoundedRectangle(Paint.Warm,null,new Rect(Position(saved)-1,3,2,14),1,1);
    }
}

public sealed class LevelBar : FrameworkElement
{
    private double value;
    private DrawingGroup? ruler;
    private double rulerWidth,rulerDpi;
    internal void Set(double peak)
    {
        double next = Math.Clamp(1 + 20 * Math.Log10(Math.Max(peak, .001)) / 60,0,1);
        int count=SegmentCount;
        int before=LitSegments(count);
        value = next;
        if(before!=LitSegments(count)) InvalidateVisual();
    }
    private int SegmentCount=>Math.Clamp((int)(ActualWidth/4.5),1,48);
    private int LitSegments(int count)=>(int)Math.Ceiling(value*count);
    internal int Lit=>LitSegments(SegmentCount);
    protected override void OnRender(DrawingContext g)
    {
        int n=SegmentCount, lit=LitSegments(n);
        double width = ActualWidth / n;
        if (width <= 2) return;
        bool calibrated=ActualHeight>=26 && ActualWidth>=210;
        for(int i=0; i<n; i++)
            g.DrawRoundedRectangle(i>=lit?Paint.Grid:i>=n-Math.Max(1,n/24)?Paint.Red:i>=n*41/48?Paint.Warm:Paint.Mint,
                null, new Rect(i*width,0,width-1.8,calibrated?8:ActualHeight),1.4,1.4);
        if(!calibrated) return;
        double dpi=VisualTreeHelper.GetDpi(this).PixelsPerDip;
        if(ruler==null || rulerWidth!=ActualWidth || rulerDpi!=dpi)
        {
            var group=new DrawingGroup();
            using(var dc=group.Open())
                for(int db=-60;db<=0;db+=12)
                {
                    var text=Paint.Format(this,db==0?"0 dBFS":db.ToString(),Paint.Label,11.5);
                    double x=ActualWidth*(1+db/60d)-text.Width/2;
                    dc.DrawText(text,new Point(Math.Clamp(x,0,ActualWidth-text.Width),10));
                }
            group.Freeze();
            ruler=group; rulerWidth=ActualWidth; rulerDpi=dpi;
        }
        g.DrawDrawing(ruler);
    }
}

public sealed class HealthTrace : FrameworkElement
{
    private JsonElement trend;
    internal void Set(JsonElement data)
    {
        if(data.ValueKind!=JsonValueKind.Array && trend.ValueKind!=JsonValueKind.Array) return;
        if(data.ValueKind==JsonValueKind.Array && trend.ValueKind==JsonValueKind.Array && JsonElement.DeepEquals(data,trend)) return;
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
            if (row.ValueKind!=JsonValueKind.Array || row.GetArrayLength()!=4 ||
                row[0].ValueKind!=JsonValueKind.Number || !row[0].TryGetInt32(out int age) || age is <0 or >=60 ||
                row[3].ValueKind!=JsonValueKind.Number || !row[3].TryGetInt32(out int risk)) continue;
            double x=w-(age+.5)*step;
            if (risk>0) g.DrawRectangle(risk>1 ? Paint.Red : Paint.Warm,null,new Rect(x-1,0,2,h));
            for(int k=0;k<2;k++)
            {
                if(row[k+1].ValueKind!=JsonValueKind.Number || !row[k+1].TryGetDouble(out var sample) || !double.IsFinite(sample))
                    {prev[k]=null;continue;}
                var point=new Point(x,h-3-(h-6)*Math.Clamp(sample/100,0,1));
                if(prev[k] is Point p && before==age+1) g.DrawLine(lines[k],p,point);
                else g.DrawEllipse(lines[k].Brush,null,point,1.4,1.4);
                prev[k]=point;
            }
            before=age;
        }
    }
}
