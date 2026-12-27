using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Text.Json;
using System.Threading;
using System.Windows.Forms;

namespace MicTray;

sealed partial class Tray
{
    // The app logo is a second way to reach the same popup, including when
    // Windows puts our icon in the notification area overflow.
    const string MenuSignal = @"Local\MicControl.Tray.Menu.47820";
    const string MenuStats = @"Local\MicControl.Tray.Stats.47820";
    EventWaitHandle menuSignal;
    RegisteredWaitHandle menuWait;
    MenuCounters counters;

    void StartMenuAccess()
    {
        try { counters = new MenuCounters(MenuStats); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
        try
        {
            menuSignal = new EventWaitHandle(false, EventResetMode.AutoReset, MenuSignal);
            menuWait = ThreadPool.RegisterWaitForSingleObject(menuSignal, (_, _) =>
            {
                var started = Stopwatch.GetTimestamp();
                try
                {
                    ui.Post(_ =>
                    {
                        if (closed) return;
                        var anchor = counters?.TakeAnchor();
                        if (Stopwatch.GetElapsedTime(started).TotalMilliseconds < 1200)
                            QueueMenu(anchor ?? Cursor.Position, fromDesktop: true, received: started);
                    }, null);
                }
                catch (InvalidOperationException) { } // shutting down
            }, null, Timeout.Infinite, false);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or WaitHandleCannotBeOpenedException) { }
    }

    void StopMenuAccess()
    {
        menuWait?.Unregister(null);
        menuSignal?.Dispose();
        counters?.Dispose();
    }

    internal static int PrintMenuStatus()
    {
        try
        {
            Console.WriteLine(MenuCounters.Read(MenuStats));
            return 0;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            Console.WriteLine(@"{""available"":false}");
            return 1;
        }
    }
}

// Local counters disappear with the tray. Diagnostics contain no history,
// device names, actions or coordinates. No timers, disk I/O or network calls.
// Count ready only on Windows' first menu idle message for each real popup.
internal sealed class MenuCounters : IDisposable
{
    const int Size = 64;
    readonly MemoryMappedFile map;
    readonly MemoryMappedViewAccessor view;
    bool disposed;
    int desktopInputs, explorerInputs;

    public MenuCounters(string name)
    {
        // A short-lived status reader can still be holding the previous
        // mapping just after a recovery. Publish a clean session in that case.
        map = MemoryMappedFile.CreateOrOpen(name, Size);
        try
        {
            view = map.CreateViewAccessor(0, Size);
            for (int offset = 0; offset < Size; offset += 8) view.Write(offset, 0L);
            view.Write(0, Environment.ProcessId);
        }
        catch { map.Dispose(); throw; }
    }

    // Bytes 4..7 are a one-shot position from the desktop title button.
    // Consume it on the UI thread. Never include this field in status output.
    internal Point? TakeAnchor()
    {
        if (disposed) return null;
        int packed = view.ReadInt32(4);
        view.Write(4, 0);
        return packed == 0 ? null : new Point((short)packed, packed >> 16);
    }

    public void Input(bool desktop)
    {
        // Only the tray UI thread writes these two aligned slots and disposes
        // the view. Publish once, without waiting on the popup thread's lock.
        // Restoring a quit dialog may never produce a later menu update.
        if (disposed) return;
        if (desktop) view.Write(60, ++desktopInputs);
        else view.Write(56, ++explorerInputs);
    }

    public void Begin(bool desktop) => Update(desktop, 0);
    public void Ready(bool desktop, long start) => Update(desktop, 4, Stopwatch.GetElapsedTime(start).TotalMilliseconds);
    public void End(bool desktop) => Update(desktop, 8);
    public void Error(bool desktop) => Update(desktop, 12);

    void Update(bool desktop, int field, double ms = 0)
    {
        lock (view)
        {
            if (disposed) return;
            int offset = desktop ? 32 : 8;
            if (field == 4)
            {
                int us = (int)Math.Min(int.MaxValue, Math.Round(ms * 1000));
                view.Write(offset + 16, us);
                view.Write(offset + 20, Math.Max(us, view.ReadInt32(offset + 20)));
            }
            view.Write(offset + field, view.ReadInt32(offset + field) + 1);
        }
    }

    internal static string Read(string name)
    {
        using var source = MemoryMappedFile.OpenExisting(name, MemoryMappedFileRights.Read);
        using var v = source.CreateViewAccessor(0, Size, MemoryMappedFileAccess.Read);
        object Counts(int offset) => new {
            inputs = v.ReadInt32(offset == 8 ? 56 : 60),
            requests = v.ReadInt32(offset), shown = v.ReadInt32(offset + 4),
            closed = v.ReadInt32(offset + 8), errors = v.ReadInt32(offset + 12),
            lastMs = v.ReadInt32(offset + 16) / 1000.0, maxMs = v.ReadInt32(offset + 20) / 1000.0
        };
        return JsonSerializer.Serialize(new { available = true, pid = v.ReadInt32(0),
            explorer = Counts(8), desktop = Counts(32) });
    }

    public void Dispose()
    {
        lock (view)
        {
            if (disposed) return;
            disposed = true;
            view.Dispose();
            map.Dispose();
        }
    }
}
