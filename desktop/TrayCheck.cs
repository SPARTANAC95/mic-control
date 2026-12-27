using System.Diagnostics;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Media;
using System.Windows.Threading;

namespace MicControl;

public partial class MainWindow
{
    private readonly DispatcherTimer trayCheckTimer=new(DispatcherPriority.Background)
        { Interval=TimeSpan.FromMilliseconds(200) };
    private TraySample? trayCheckStart;
    private long trayCheckTime;
    private bool trayClickReceived;
    private int traySecondsLeft;

    // MenuCounters in tray/MenuAccess.cs publishes separate counters for
    // Explorer and the desktop. Never read the position or desktop fields.
    private readonly record struct TraySample(int Pid,int Requests,int Shown,int Closed,int Errors,
        int LastUs,int MaxUs,int Inputs)
    {
        internal static TraySample? Read(Func<long,int> read)
        {
            int pid=read(0);
            var s=new TraySample(pid,read(8),read(12),read(16),read(20),read(24),read(28),read(56));
            if(pid<=0 || read(0)!=pid || s.Requests<0 || s.Shown<0 || s.Closed<0 ||
                s.Errors<0 || s.Inputs<0 || s.LastUs<0 || s.MaxUs<s.LastUs ||
                s.Requests<s.Shown || s.Requests<s.Closed || s.Requests<s.Errors) return null;
            return s;
        }

        internal bool SameSession(TraySample first)=>Pid==first.Pid && Requests>=first.Requests &&
            Shown>=first.Shown && Closed>=first.Closed && Errors>=first.Errors &&
            Inputs>=first.Inputs && MaxUs>=first.MaxUs;
        internal string Timing=>LastUs<100?"<0.1 ms":$"{LastUs/1000d:0.#} ms";
    }

    private TraySample? ReadTraySample()
    {
        if(testMode) return trayCheckFixture==null?null:TraySample.Read(trayCheckFixture);
        try
        {
            using var source=MemoryMappedFile.OpenExisting(TrayStatsName,MemoryMappedFileRights.Read);
            using var view=source.CreateViewAccessor(0,64,MemoryMappedFileAccess.Read);
            // A menu may be publishing its duration and shown count between
            // reads. Retry one inconsistent snapshot without retaining a handle.
            return TraySample.Read(view.ReadInt32)??TraySample.Read(view.ReadInt32);
        }
        catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or ArgumentException)
        { return null; }
    }

    private void StopTrayCheck()
    {
        trayCheckTimer.Stop();
        trayCheckStart=null;
        trayClickReceived=false;
        traySecondsLeft=0;
    }

    private void TrayCountdown(int seconds)
    {
        // Keep the button's accessible name stable. Announce only meaningful
        // changes of state, not every tick, through the live title.
        if(traySecondsLeft==seconds) return;
        traySecondsLeft=seconds;
        TrayCheckButton.Content=$"Cancel  ·  {seconds}s";
    }

    private void TrayMessage(string title,string hint,Brush? tone=null)
    {
        TrayCheckTitle.Text=title;
        TrayCheckTitle.Foreground=tone??Brushes.White;
        TrayCheckHint.Text=hint;
        TrayCheckButton.Content=trayCheckStart==null?"Check tray":"Cancel";
        AutomationProperties.SetName(TrayCheckButton,trayCheckStart==null?"Check tray":"Cancel tray check");
        AutomationProperties.SetName(TrayCheckTitle,$"{title}. {hint}");
        if(AutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(TrayCheckTitle)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private void ShowTraySummary()
    {
        StopTrayCheck();
        if(ReadTraySample() is {Inputs:>0,Shown:>0} sample)
            TrayMessage($"Last tray menu   ·   {sample.Timing}","Last successful icon right-click this session.");
        else TrayMessage("Tray menu","Check the icon’s right-click response.");
    }

    private void TrayCheck_Click(object sender,RoutedEventArgs e)
    {
        if(closing || quitting || !Shortcuts.IsVisible || WindowState==WindowState.Minimized) return;
        if(trayCheckStart!=null) { ShowTraySummary(); return; }
        if(ReadTraySample() is not {} first)
        {
            TrayMessage("Tray timing unavailable","Check that Mic Control is running in the Windows tray, then try again.",Paint.Warm);
            return;
        }
        if(first.Requests>first.Closed)
        {
            TrayMessage("Tray menu still active","Close any open tray menu with Esc, then select Check tray again.",Paint.Warm);
            return;
        }
        trayCheckStart=first;
        trayCheckTime=Stopwatch.GetTimestamp();
        TrayMessage("Waiting for a right-click",
            "Right-click Mic Control by the clock or under Show hidden icons. Esc closes the menu.",Paint.LowMids);
        TrayCountdown(20);
        trayCheckTimer.Start();
    }

    private void UpdateTrayCheck()
    {
        if(trayCheckStart is not {} first || closing || quitting || !Shortcuts.IsVisible || WindowState==WindowState.Minimized)
        {
            // A hidden, restored HWND can change WindowState without raising
            // another StateChanged event. Do not leave a stale Cancel button.
            if(WindowState==WindowState.Minimized) CloseShortcuts();
            StopTrayCheck();
            return;
        }
        // The popup takes focus. Keep checking while the sheet is visible,
        // even when Explorer owns the foreground window.
        var reading=ReadTraySample();
        if(reading is not {} s || !s.SameSession(first))
        {
            StopTrayCheck();
            TrayMessage("Tray session changed","The tray stopped or restarted. Check again when its icon returns.",Paint.Warm);
            return;
        }
        bool received=s.Inputs>first.Inputs;
        bool clicked=received && s.Requests>first.Requests;
        if(clicked && s.Errors>first.Errors)
        {
            StopTrayCheck();
            TrayMessage("The tray reported an error","Your right-click arrived. Try again or use the Mic Control menu above.",Paint.Warm);
        }
        else if(clicked && s.Shown>first.Shown)
        {
            StopTrayCheck();
            TrayMessage($"Menu opened in {s.Timing}",
                "Windows confirmed the menu was ready. Esc closes an open menu.",Paint.Mint);
        }
        else if(received && !trayClickReceived)
        {
            // The click and the native menu confirmation arrive separately.
            // Even a last-second click gets time to finish opening.
            trayClickReceived=true;
            trayCheckTime=Stopwatch.GetTimestamp();
            TrayMessage("Right-click received","Waiting for Windows to confirm the menu.",Paint.LowMids);
            traySecondsLeft=0;
            TrayCountdown(4);
        }
        else
        {
            int left=(trayClickReceived?4:20)-(int)Stopwatch.GetElapsedTime(trayCheckTime).TotalSeconds;
            if(left>0) { TrayCountdown(left); return; }
            StopTrayCheck();
            if(received)
                TrayMessage("Right-click received","Windows didn’t confirm a new menu. Close any quit prompt or press Esc, then try again.",Paint.Warm);
            else TrayMessage("No right-click detected","Look under Show hidden icons by the clock, or use the Mic Control menu above.",Paint.Warm);
        }
    }
}
