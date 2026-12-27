using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Input;

namespace MicControl;

public partial class MainWindow
{
    private const string TrayStatsName=@"Local\MicControl.Tray.Stats.47820";
    [DllImport("user32.dll")]
    private static extern bool AllowSetForegroundWindow(int processId);

    // A signalled event does not guarantee the tray's message pump ran.
    // Only the title-button input count can acknowledge a desktop request.
    private readonly record struct MenuReceipt(int Pid,int Inputs)
    {
        internal static MenuReceipt Read(Func<long,int> read)=>new(read(0),read(60));
    }
    private int trayAttempt;

    private static MenuReceipt? PrepareTrayMenu(FrameworkElement button)
    {
        // Let only this installation's tray own keyboard focus while tracking
        // the native menu, so Esc and clicks outside the menu work normally.
        try
        {
            using var map=MemoryMappedFile.OpenExisting(TrayStatsName,MemoryMappedFileRights.ReadWrite);
            using var data=map.CreateViewAccessor(0,64);
            using var process=Process.GetProcessById(data.ReadInt32(0));
            var exe=Path.Combine(AppContext.BaseDirectory,"tray","bin","MicTray.exe");
            if(!string.Equals(process.MainModule?.FileName,exe,StringComparison.OrdinalIgnoreCase)) return null;
            AllowSetForegroundWindow(process.Id);
            // Send the button's screen position as a single pair of signed
            // pixels. Keyboard users may have the mouse on a different screen.
            var point=button.PointToScreen(new Point(0,button.ActualHeight+3));
            int x=(int)Math.Round(point.X), y=(int)Math.Round(point.Y);
            data.Write(4,x is >=short.MinValue and <=short.MaxValue && y is >=short.MinValue and <=short.MaxValue
                ? (ushort)x | (y<<16) : 0);
            return MenuReceipt.Read(data.ReadInt32);
        }
        catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or ArgumentException
            or InvalidOperationException or Win32Exception) { return null; } // optional while the tray restarts
    }

    private async Task CheckMenuDelivery(MenuReceipt first,int attempt,FrameworkElement button)
    {
        // The tray drops queued requests older than 1.2 s. Check once, after
        // that cutoff, without keeping a map or the menu signal open.
        await Task.Delay(1700);
        if(attempt!=trayAttempt || closing || quitting || !IsActive || !button.IsVisible ||
            WindowState==WindowState.Minimized || actionError!=null || busy) return;
        try
        {
            using var map=MemoryMappedFile.OpenExisting(TrayStatsName,MemoryMappedFileRights.Read);
            using var view=map.CreateViewAccessor(0,64,MemoryMappedFileAccess.Read);
            if(MenuReceipt.Read(view.ReadInt32)!=first) return;
        }
        catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or ArgumentException)
        { return; } // The optional counters disappeared during recovery.
        ShowActionError("Tray hasn’t responded. Try again.");
        RenderLive();
    }

    private void OpenTrayMenu_Click(object sender,RoutedEventArgs e)
    {
        e.Handled=true;
        if(closing || quitting) return;
        if(typingGain && (!TryReadGain(GainEntry.Text,out var value) || value!=SavedGain))
        {
            GainMessage("Enter to save your edit first   ·   Esc to cancel",Paint.Warm);
            return;
        }
        if(testMode) return;
        int attempt=++trayAttempt;
        try
        {
            if(EventWaitHandle.TryOpenExisting(@"Local\MicControl.Tray.Menu.47820",out var menu))
            {
                using(menu)
                {
                    var button=(FrameworkElement)sender;
                    var receipt=PrepareTrayMenu(button);
                    if(menu.Set())
                    {
                        if(receipt is {} first) _=CheckMenuDelivery(first,attempt,button);
                        return;
                    }
                }
            }
        }
        catch(Exception ex) when(ex is UnauthorizedAccessException or IOException or WaitHandleCannotBeOpenedException) { }
        ShowActionError("Tray menu unavailable. Try again in a moment.");
        RenderLive();
    }

    private void TrayMenu_RightClick(object sender,MouseButtonEventArgs e) => OpenTrayMenu_Click(sender,e);
}
