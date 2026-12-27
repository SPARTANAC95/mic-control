using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Media;

namespace MicControl;

public partial class MainWindow
{
    // One window, one set of commands, one polling loop. The compact surface
    // mirrors the overview. It never opens an audio endpoint on entry or exit.
    private const double MiniWidth=364, MiniHeight=124;
    private bool miniMode, restoreMaximized;
    private Rect? fullBounds;
    private Size fullSize, fullMinimum;
    private Point? lastMini;
    private static readonly Brush MiniNormal=Paint.Brush("#16181B"), MiniMuted=Paint.Brush("#231B1F");

    private void Mini_Click(object sender,RoutedEventArgs e)=>RequestMini();
    private void MiniExact_Click(object sender,RoutedEventArgs e)=>FocusExactGain();
    private void RestoreMini_Click(object sender,RoutedEventArgs e)=>RestoreFull();
    private void PinMini_Click(object sender,RoutedEventArgs e)=>SetMiniPin(!Topmost);
    private void CloseMini_Click(object sender,RoutedEventArgs e)
    {
        if(!miniMode || closing) return;
        if(!tray || !connected) { Close(); return; }
        WindowState=WindowState.Minimized;
    }

    private void SetMiniPin(bool pinned)
    {
        Topmost=miniMode && pinned;
        MiniPin.Tag=Topmost?"on":null;
        string label=Topmost?"Unpin Mini":"Keep Mini above other windows";
        MiniPin.ToolTip=label;
        AutomationProperties.SetName(MiniPin,label);
    }

    internal void RequestMini()
    {
        if(closing || quitting) return;
        // Requests that arrive during launch must not toggle a pre-selected
        // compact mode back off. The regular Show request restores Overview.
        if(wakePending && miniMode) RenderMini();
        if(WindowState==WindowState.Minimized) WindowState=WindowState.Normal;
        if(!miniMode)
        {
            if(Editor.Visibility==Visibility.Visible)
            {
                if(!loadingEditor && !busy && editorReady?.Task.IsCompletedSuccessfully==true)
                {
                    // Only Studio knows whether a take, edit, dialog or pending
                    // write is active. Do not invoke the dialog-closing Home path.
                    try
                    {
                        if(browser?.CoreWebView2 is {} web)
                        {
                            target="mini";
                            web.PostWebMessageAsString("mini");
                        }
                    }
                    catch(Exception ex) when(ex is InvalidOperationException or COMException)
                    { EditorError("Studio stopped. Choose Studio to reopen it."); }
                }
            }
            else TryEnterMini();
        }
        if(!IsVisible || !IsActive || wakePending) PresentWindow();
    }

    private void TryEnterMini(bool studioApproved=false)
    {
        if(miniMode || closing || quitting || loadingEditor || Editor.Visibility==Visibility.Visible) return;
        if(busy || typingGain || draggingGain || gainDraft!=null || !studioApproved && (state.Flag("dirty") || Measuring))
        {
            if(typingGain || draggingGain || gainDraft!=null)
                GainMessage("Finish this gain edit before opening Mini.",Paint.Warm);
            else if(connected && !busy)
            {
                ShowActionError("Finish the measurement or apply or revert your Studio changes before opening Mini.");
                RenderLive();
            }
            return;
        }
        EnterMini();
    }

    private void EnterMini()
    {
        if(miniMode) return;
        CloseShortcuts();
        restoreMaximized=WindowState==WindowState.Maximized;
        if(WindowState!=WindowState.Normal) WindowState=WindowState.Normal;
        fullSize=new Size(Width,Height);
        fullMinimum=new Size(MinWidth,MinHeight);
        fullBounds=double.IsFinite(Left) && double.IsFinite(Top)?new Rect(new Point(Left,Top),fullSize):null;
        miniMode=true;
        Overview.Visibility=TopBar.Visibility=Visibility.Collapsed;
        MiniView.Visibility=Visibility.Visible;
        ResizeMode=ResizeMode.NoResize;
        MinWidth=MiniWidth;
        MinHeight=MiniHeight;
        Width=MiniWidth;
        Height=MiniHeight;
        if(fullBounds is {} full)
            Place(lastMini??new Point(full.Right-MiniWidth,full.Top),MiniWidth,MiniHeight);
        SetMiniPin(false);
        RenderMini();
        if(!testMode && IsActive) MiniExpand.Focus();
    }

    private void RestoreFull()
    {
        if(!miniMode) return;
        if(WindowState==WindowState.Minimized) WindowState=WindowState.Normal;
        if(double.IsFinite(Left) && double.IsFinite(Top)) lastMini=new Point(Left,Top);
        SetMiniPin(false);
        miniMode=false;
        MiniView.Visibility=Visibility.Collapsed;
        TopBar.Visibility=Overview.Visibility=Visibility.Visible;
        ResizeMode=ResizeMode.CanResize;
        MinWidth=fullMinimum.Width;
        MinHeight=fullMinimum.Height;
        Width=fullSize.Width;
        Height=fullSize.Height;
        if(fullBounds is {} area) Place(area.Location,Width,Height);
        else if(lastMini is {} p)
            Place(new Point(p.X+(MiniWidth-Width)/2,p.Y+(MiniHeight-Height)/2),Width,Height);
        if(restoreMaximized) WindowState=WindowState.Maximized;
        if(!testMode && IsActive) MiniButton.Focus();
    }

    // Clamp against the nearest monitor's work area, including negative desktop
    // coordinates, if a monitor was unplugged or the taskbar moved while pinned.
    private void Place(Point desired,double width,double height)
    {
        if(!testMode && PresentationSource.FromVisual(this)?.CompositionTarget is {} display)
        {
            var screen=display.TransformToDevice.Transform(desired);
            var handle=MonitorFromPoint(new NativePoint((int)Math.Round(screen.X),(int)Math.Round(screen.Y)),2);
            var info=new MonitorInfoData {Size=Marshal.SizeOf<MonitorInfoData>()};
            if(handle!=IntPtr.Zero && GetMonitorInfo(handle,ref info))
            {
                var work=info.Work;
                var min=display.TransformFromDevice.Transform(new Point(work.Left,work.Top));
                var max=display.TransformFromDevice.Transform(new Point(work.Right,work.Bottom));
                desired=ClampLocation(desired,width,height,new Rect(min,max));
            }
        }
        Left=desired.X;
        Top=desired.Y;
    }

    private static Point ClampLocation(Point desired,double width,double height,Rect work)=>new(
        Math.Clamp(desired.X,work.Left,Math.Max(work.Left,work.Right-width)),
        Math.Clamp(desired.Y,work.Top,Math.Max(work.Top,work.Bottom-height)));

    [StructLayout(LayoutKind.Sequential)]
    private readonly struct NativePoint(int x,int y) { public readonly int X=x,Y=y; }
    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect { public int Left,Top,Right,Bottom; }
    [StructLayout(LayoutKind.Sequential)]
    private struct MonitorInfoData { public int Size; public NativeRect Area,Work; public int Flags; }
    [DllImport("user32.dll")] private static extern IntPtr MonitorFromPoint(NativePoint point,uint flags);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] private static extern bool GetMonitorInfo(IntPtr monitor,ref MonitorInfoData info);

    // Reuse the report already validated for Overview. Never start a capture
    // session just to display a meter, or treat missing data as silence.
    private double? miniPeak;
    private void RenderMini()
    {
        if(!miniMode) return;
        bool cable=live.Flag("active");
        bool detached=!cable && state.Get("apo").Flag("detached");
        bool available=connected && (cable || state.Get("apo").Flag("micConnected") && !detached);
        bool changing=MuteText.Text is "Muting…" or "Unmuting…" or "Switching…";
        bool acknowledged=MuteText.Text is "Cable muted" or "Mic muted";
        bool recovering=!cable && MicStatus.Text is "Offline" or "Reconnecting";
        bool blocked=wakePending || !available || changing || recovering;
        bool off=available && !blocked && (muted || acknowledged);
        bool draft=state.Flag("dirty"), bypass=state.Flag("bypass") || !AudibleMix.Flag("enabled");
        string route=cable?"Cable":"Mic";
        bool listening=connected && monitor.Flag("on");
        bool privateMix=listening?monitor.Str("source",MonitorSource())=="preview":MonitorSource()=="preview";
        string CurrentStatus()
        {
            if(wakePending) return "Refreshing…";
            if(!connected) return Retry.Visibility==Visibility.Visible?"Engine offline":"Connecting…";
            // Disconnecting the effects leaves a physical Windows mic usable by calls.
            if(detached) return listening && privateMix?"Private preview":"Mic effects off";
            if(recovering) return MicStatus.Text=="Offline"?"Mic offline":"Mic reconnecting";
            if(!available) return "Check mic setup";
            if(changing) return (cable?"Cable  ·  ":"")+MuteText.Text;
            if(off) return route+" muted";
            if(cable) return Status.Text.StartsWith("Cable",StringComparison.Ordinal)?Status.Text:"Cable  ·  "+Status.Text;
            if(Measuring) return "Measuring";
            if(bypass) return "Mic on  ·  Effects off";
            if(draft) return live.Flag("protected")?"Mic on  ·  Saved":"Mic on  ·  Preview";
            return MicStatus.Text=="Connected"?"Mic unmuted":"Mic on  ·  "+MicStatus.Text;
        }
        MiniControls.IsEnabled=!wakePending;
        MiniView.Background=off?MiniMuted:MiniNormal;
        MiniStatus.Text=CurrentStatus();
        MiniStatus.Foreground=blocked?Paint.Warm:off?Paint.Red:cable?Status.Foreground:MicStatus.Foreground;
        MiniStatus.ToolTip=connected && detached?"Mic Control effects are disconnected. Other apps can still use the Windows mic.":
            cable?"Mute controls the virtual cable only. Your Windows input is separate.":Hint.Text;
        string input=connected?WindowsInput.ToolTip as string??InputLabel():"Mic Control";
        string problem=connected && !wakePending?(actionError!=null && DateTime.UtcNow<errorUntil? actionError:monitor.Str("error")):"";
        MiniDevice.Text=wakePending?"Checking the selected input…":problem.Length>0?problem:input;
        MiniDevice.ToolTip=problem.Length>0?input+"\n"+problem:connected?input:FooterText.Text;
        MiniDevice.Foreground=problem.Length>0?Paint.Warm:Paint.Label;
        bool showPeak=miniPeak.HasValue && !off && !blocked && problem.Length==0;
        MiniLevel.Set(showPeak?miniPeak.GetValueOrDefault():0);
        MiniLevel.Visibility=showPeak?Visibility.Visible:Visibility.Collapsed;
        AutomationProperties.SetName(MiniLevel,cable?"Cable output peak":"Monitored microphone peak");
        MiniMute.Visibility=Retry.Visibility==Visibility.Visible?Visibility.Collapsed:Visibility.Visible;
        MiniMute.Background=blocked?ActionFill:off?StopFill:Paint.Mint;
        MiniMute.Foreground=blocked?Brushes.White:off?Paint.Red:StartText;
        MiniListenMark.Visibility=listening && !wakePending?Visibility.Visible:Visibility.Collapsed;
        AutomationProperties.SetName(MiniListen,!connected?"Monitor unavailable":
            privateMix?(listening?"Stop private headphone preview":"Preview microphone mix in headphones only"):ListenText.Text);
        UpdateMiniGain();
        string close=connected && tray?"Hide in tray":"Close window";
        MiniClose.ToolTip=close;
        AutomationProperties.SetName(MiniClose,close);
    }

    private void UpdateMiniGain()
    {
        if(!miniMode) return;
        MiniGain.Foreground=gainDraft!=null || savingGain ? Paint.Warm : GainSlider.IsEnabled?Paint.Mint:Paint.Label;
        MiniGainTitle.Text=gainDraft!=null?"Adjusting":savingGain?"Saving…":"Input gain";
        MiniExact.ToolTip=GainEntry.IsEnabled && gainDraft==null && !savingGain?
            "Enter an exact gain in Overview"+(RegisteredMute()=="ctrl+g"?"":" (Ctrl+G)")+
                (undoGain==null?"":"\n"+UndoGain.ToolTip):GainNote.Text;
    }
}
