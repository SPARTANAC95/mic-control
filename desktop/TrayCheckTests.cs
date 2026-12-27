using System.Diagnostics;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace MicControl;

public partial class MainWindow
{
    private Func<long,int>? trayCheckFixture;

    private async Task CheckTrayLifecycle()
    {
        if(!testMode) throw new InvalidOperationException();
        await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ApplicationIdle);
        trayCheckFixture=offset=>offset==0?501:0;
        HandleOverviewKey(Key.F1,ModifierKeys.None,false);
        TrayCheckButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent,TrayCheckButton));
        Require(trayCheckTimer.IsEnabled,"Check tray did not start");
        WindowState=WindowState.Minimized;
        await System.Windows.Threading.Dispatcher.Yield(System.Windows.Threading.DispatcherPriority.ApplicationIdle);
        await Until(()=>WindowState==WindowState.Minimized && !trayCheckTimer.IsEnabled);
        Require(Shortcuts.Visibility==Visibility.Collapsed && trayCheckStart==null,
            $"Minimizing left tray check active: {Shortcuts.Visibility}, pending={trayCheckStart.HasValue}, waking={wakePending}");
        trayCheckFixture=null;
        if(wakePending) Reveal();
        else WindowState=WindowState.Normal;
        await Until(()=>!wakePending && !busy && IsVisible);
    }

    // Exercise the actual button and counter layout. Test mode never opens
    // a system mapping or signals the running tray.
    private void CheckTrayDiagnostics()
    {
        if(!testMode) throw new InvalidOperationException();
        void Click()=>TrayCheckButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent,TrayCheckButton));
        void Expire()
        {
            trayCheckTime=Stopwatch.GetTimestamp()-21*Stopwatch.Frequency;
            UpdateTrayCheck();
        }
        Click();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("unavailable"),
            "A missing tray produced a synthetic timing");
        int[] stats=[501,0,4,4,4,0,8200,9300,0,0,0,0,0,0,4,0];
        trayCheckFixture=offset=>{
            Require(offset is 0 or 8 or 12 or 16 or 20 or 24 or 28 or 56,"Tray check inspected unrelated bytes");
            return stats[offset/4];
        };
        CloseShortcuts();
        HandleOverviewKey(Key.F1,ModifierKeys.None,false);
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains($"{8.2:0.#} ms"),
            "Opening F1 lost the last right-click or started polling");
        CheckLayout("tray-summary",925,650);
        Click();
        Require(TrayCheckButton.Content.ToString()!.Contains("20s"),"Missing tray countdown");
        CheckLayout("tray-waiting",925,650);
        MenuReceipt Receipt()=>MenuReceipt.Read(offset=>stats[offset/4]);
        var first=Receipt();
        trayCheckTime=Stopwatch.GetTimestamp()-8*Stopwatch.Frequency;
        stats[8]=stats[9]=stats[10]=stats[15]=1; // title button only
        UpdateTrayCheck();
        Require(Receipt()!=first && trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("Waiting") &&
            traySecondsLeft is >0 and <=12,
            "A logo click was reported as a right-click on the tray icon");
        first=Receipt();
        Click();
        Require(!trayCheckTimer.IsEnabled && TrayCheckButton.Content.ToString()=="Check tray",
            "Cancel did not stop the tray check");
        Click();
        stats[14]++; // A real click brought an existing quit prompt to the front.
        Expire();
        Require(Receipt()==first && trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("received") &&
            traySecondsLeft==4,"A late icon click was lost or acknowledged an unrelated title click");
        Expire();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("received") &&
            TrayCheckHint.Text.Contains("quit prompt"),"Restoring a quit prompt looked like a dropped click");
        CheckLayout("tray-received",925,650);
        Click();
        stats[2]++; stats[14]++;
        UpdateTrayCheck();
        Require(trayCheckTimer.IsEnabled,"A menu request counted as a confirmed popup");
        stats[3]++; stats[6]=5600;
        UpdateTrayCheck();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains($"{5.6:0.#} ms") &&
            TrayCheckHint.Text.Contains("Esc"),"A ready menu lost its real timing");
        CheckLayout("tray-ready",925,650);
        Click();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("still active"),
            "A dismissal of an existing tray menu could be mistaken for a new right-click");
        stats[4]++;
        Click(); Expire();
        CheckLayout("tray-missing",925,650);
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("No right-click"),
            "No tray input was mistaken for a failed popup");
        Click();
        stats[0]++; stats[14]++; stats[2]++; stats[3]++; stats[4]++;
        UpdateTrayCheck();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("session changed"),
            "A tray restart was counted as a successful popup");
        Click(); stats[6]=stats[7]=0;
        UpdateTrayCheck();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("session changed"),
            "Reset counters under a reused process ID were incorrectly joined");
        Click();
        stats[14]++; stats[2]++; stats[5]++; stats[4]++;
        UpdateTrayCheck();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("error"),"A tray error was ignored");
        Click(); stats[14]++; stats[2]++; Expire();
        Require(trayCheckTimer.IsEnabled,"A last-second menu was not given time to open");
        Expire();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains("received"),
            "An unconfirmed menu was reported as a missing click");
        stats[4]++;
        Click(); stats[14]++; Expire(); stats[2]++; stats[3]++; stats[4]++; stats[6]=stats[7]=12300;
        UpdateTrayCheck();
        Require(!trayCheckTimer.IsEnabled && TrayCheckTitle.Text.Contains($"{12.3:0.#} ms"),
            "A late menu confirmation was missed");
        Click(); // SmokeTest closes F1 with Esc and verifies timer shutdown.
        trayCheckFixture=null;
        Console.WriteLine("Tray check summary, icon-only input, native ready, timeout, restart and error states passed.");
    }
}
