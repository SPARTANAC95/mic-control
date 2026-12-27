// A fresh Windows menu per right click. Its window belongs to the popup thread.
// No HTTP, WinForms controls, Explorer calls or synchronous UI dispatch in the menu loop.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace MicTray;

internal sealed record MenuEntry(string Text, Func<Task> Run = null, bool Enabled = true,
                                 bool Checked = false, MenuEntry[] Children = null, bool Default = false)
{
    public static readonly MenuEntry Separator = new(Text: null);
}

internal sealed class TrayPopup
{
    const uint Disabled = 0x0001, Checked = 0x0008, Popup = 0x0010, Separator = 0x0800, Default = 0x1000;
    const uint RightButton = 0x0002, RightAlign = 0x0008, BottomAlign = 0x0020, ReturnCommand = 0x0100, NoAnimation = 0x4000;
    const int CancelMode = 0x001F, Heartbeat = 0x8000 + 271;
    readonly TaskCompletionSource<MenuEntry> result = new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly long created = Environment.TickCount64;
    long cancelledAt = -1, waitingSince = -1, resumedAt;
    bool Cancelled => Interlocked.Read(ref cancelledAt) >= 0;
    volatile bool entered, displayed, exiting;
    public bool FromDesktop { get; }
    public bool Displayed => displayed;
    public bool Closing => exiting || Cancelled || result.Task.IsCompleted;
    IntPtr owner;

    public TrayPopup(bool fromDesktop = false) => FromDesktop = fromDesktop;

    // Windows runs a separate message loop while a menu owns input. Test that
    // loop too, without waiting on its thread or timing out a healthy open menu.
    internal void Probe(long now, bool resumed)
    {
        if (resumed) Interlocked.Exchange(ref resumedAt, now);
        if (!entered || Cancelled || result.Task.IsCompleted) return;
        Interlocked.CompareExchange(ref waitingSince, now, -1);
        IntPtr hwnd = Volatile.Read(ref owner);
        if (hwnd != IntPtr.Zero) PostMessage(hwnd, Heartbeat, 0, 0);
    }

    internal bool Stuck(long now)
    {
        if (result.Task.IsCompleted) return false;
        long grace = Interlocked.Read(ref resumedAt);
        long cancel = Interlocked.Read(ref cancelledAt);
        if (cancel >= 0) return now - Math.Max(grace, cancel) >= 3000;
        if (!entered) return now - Math.Max(grace, created) >= 5500;
        long pending = Interlocked.Read(ref waitingSince);
        return pending >= 0 && now - Math.Max(grace, pending) >= 14000;
    }

    // No waiting for the UI, including when the engine closes during an open menu.
    public void Cancel()
    {
        if (Interlocked.CompareExchange(ref cancelledAt, Environment.TickCount64, -1) != -1) return;
        IntPtr hwnd = Volatile.Read(ref owner);
        if (hwnd != IntPtr.Zero) PostMessage(hwnd, CancelMode, 0, 0);
    }

    public Task<MenuEntry> Show(Point point, MenuEntry[] entries, Action<IntPtr> onReady = null)
    {
        if (Cancelled) result.TrySetResult(null);
        else MenuThread.Schedule(this, () => Track(point, entries, onReady));
        return result.Task;
    }

    // Reuse a single, lazy STA. A fresh thread per click retained its Windows
    // handles until finalization. Only the pump is shared: each popup still
    // creates its own owner, menu tree, cancellation and completion state.
    sealed class MenuThread
    {
        static readonly object gate = new();
        static MenuThread current;
        WindowsFormsSynchronizationContext context;
        TrayPopup active;
        Func<MenuEntry> opening;

        public static void Schedule(TrayPopup popup, Func<MenuEntry> track)
        {
            MenuThread worker;
            bool start;
            lock (gate)
            {
                // TrackPopupMenuEx itself pumps messages. Never post a nested
                // Track here. The tray already coalesces clicks in DispatchMenu.
                start = current == null;
                worker = current ??= new MenuThread();
                if (worker.active != null)
                {
                    popup.result.TrySetException(new InvalidOperationException("Another menu is still active."));
                    return;
                }
                worker.active = popup;
                worker.opening = track;
            }
            try
            {
                if (!start) worker.Post();
                else
                {
                    var thread = new Thread(worker.Run) { IsBackground = true, Name = "Mic Control menu" };
                    thread.SetApartmentState(ApartmentState.STA);
                    thread.Start();
                }
            }
            catch (Exception e) { worker.Failed(e, start ? null : popup); }
        }

        void Run()
        {
            try
            {
                using var ui = new WindowsFormsSynchronizationContext();
                context = ui;
                Post();
                Application.Run();
                Failed(new InvalidOperationException("The Windows menu loop ended."));
            }
            catch (Exception e) { Failed(e); }
        }

        void Post() => context.Post(_ =>
        {
            Func<MenuEntry> track;
            lock (gate) { track = opening; opening = null; }
            if (track == null) return;
            MenuEntry choice = null;
            Exception error = null;
            try { choice = track(); }
            catch (Exception e) { error = e; }
            // Release admission after the owner has been disposed and before
            // a continuation can immediately open the next menu.
            TrayPopup session;
            lock (gate) { session = active; active = null; }
            if (error == null) session.result.TrySetResult(choice);
            else session.result.TrySetException(error);
        }, null);

        void Failed(Exception error, TrayPopup rejected = null)
        {
            TrayPopup session;
            lock (gate)
            {
                if (current != this) return;
                // If only a Post failed, leave a running STA in service. A
                // late failure cannot release a different or already claimed job.
                if (rejected == null) current = null;
                else if (active != rejected || opening == null) return;
                session = active;
                active = null;
                opening = null;
            }
            session?.result.TrySetException(error);
        }
    }

    sealed class Owner : NativeWindow, IDisposable
    {
        Action<IntPtr> ready;
        readonly TrayPopup session;
        public Owner(TrayPopup popup, Action<IntPtr> onReady)
        {
            session = popup;
            ready = onReady;
            CreateHandle(new CreateParams { Style = unchecked((int)0x80000000), ExStyle = 0x80 });
        }
        protected override void WndProc(ref Message m)
        {
            if (m.Msg == Heartbeat)
            {
                Interlocked.Exchange(ref session.waitingSince, -1);
                return;
            }
            if (m.Msg is 0x0211 or 0x0117) session.entered = true; // WM_ENTERMENULOOP / WM_INITMENUPOPUP
            // The menu can disappear before TrackPopupMenuEx has returned.
            // In that gap the next click is a new request, not a dismissal.
            if (m.Msg == 0x0212) session.exiting = true; // WM_EXITMENULOOP
            if (m.Msg == 0x001C && m.WParam == 0 && session.entered && !session.exiting)
                session.Cancel(); // WM_ACTIVATEAPP: don't strand a menu behind another app
            // WM_ENTERIDLE with MSGF_MENU. Windows has opened the real menu and is waiting for input.
            if (!session.Closing && !session.displayed && m.Msg == 0x0121 && m.WParam == 2)
            {
                session.displayed = true;
                var callback = ready;
                ready = null;
                callback?.Invoke(Handle);
            }
            base.WndProc(ref m);
        }
        public void Dispose() => DestroyHandle();
    }

    MenuEntry Track(Point point, MenuEntry[] entries, Action<IntPtr> onReady)
    {
        if (Cancelled) return null;
        using var window = new Owner(this, onReady);
        var choices = new List<MenuEntry>();
        IntPtr menu = Build(entries, choices);
        try
        {
            Volatile.Write(ref owner, window.Handle);
            if (Cancelled) return null;
            Rectangle area = Screen.FromPoint(point).WorkingArea;
            uint flags = RightButton | ReturnCommand | NoAnimation;
            if (point.X >= area.Left + area.Width / 2) flags |= RightAlign;
            if (point.Y >= area.Top + area.Height / 2) flags |= BottomAlign;
            // Give Windows a foreground owner for outside-click dismissal. With no
            // foreground desktop (including shell transitions), asking for activation
            // can block for seconds. Never attach this thread to a stuck foreground app.
            var foreground = GetForegroundWindow();
            if (foreground != IntPtr.Zero && !IsHungAppWindow(foreground))
                SetForegroundWindow(window.Handle);
            if (Cancelled) return null;
            uint command = TrackPopupMenuEx(menu, flags, point.X, point.Y, window.Handle, IntPtr.Zero);
            return !Cancelled && command > 0 && command <= choices.Count ? choices[(int)command - 1] : null;
        }
        finally
        {
            Volatile.Write(ref owner, IntPtr.Zero);
            // Complete the notification-area focus transition before the next popup.
            PostMessage(window.Handle, 0, 0, 0);
            DestroyMenu(menu); // also owns every attached submenu
        }
    }

    internal static IntPtr Build(MenuEntry[] entries, List<MenuEntry> commands)
    {
        IntPtr menu = CreatePopupMenu();
        if (menu == IntPtr.Zero) throw new Win32Exception();
        try
        {
            foreach (var item in entries)
            {
                ArgumentNullException.ThrowIfNull(item);
                uint flags = (item.Enabled ? 0 : Disabled) | (item.Checked ? Checked : 0) | (item.Default ? Default : 0);
                IntPtr code = IntPtr.Zero;
                if (item.Text == null) flags |= Separator;
                else if (item.Children?.Length > 0)
                {
                    flags |= Popup;
                    code = Build(item.Children, commands);
                }
                else if (item.Enabled && item.Run != null)
                {
                    commands.Add(item);
                    code = commands.Count;
                }
                else flags |= Disabled;
                if (!AppendMenu(menu, flags, code, item.Text))
                {
                    int error = Marshal.GetLastWin32Error();
                    if ((flags & Popup) != 0) DestroyMenu(code);
                    throw new Win32Exception(error);
                }
            }
            return menu;
        }
        catch { DestroyMenu(menu); throw; }
    }

    [DllImport("user32.dll", SetLastError = true)] static extern IntPtr CreatePopupMenu();
    [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool AppendMenu(IntPtr menu, uint flags, IntPtr id, string text);
    [DllImport("user32.dll")] internal static extern bool DestroyMenu(IntPtr menu);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool IsHungAppWindow(IntPtr window);
    [DllImport("user32.dll")] internal static extern bool PostMessage(IntPtr window, int msg, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] static extern uint TrackPopupMenuEx(IntPtr menu, uint flags, int x, int y, IntPtr window, IntPtr paramsPtr);
}

// The audio controller supervises this disposable helper. Recover a stuck Windows message
// pump even when the operating system still reports a running process. The menu, the API
// and the state of a sound device are not heartbeats. Only dispatch on the UI thread counts.
internal sealed class PumpGuard : IDisposable
{
    internal const int RestartExit = 86;
    internal const int PopupExit = 87;
    readonly SynchronizationContext ui;
    readonly Func<TrayPopup> menu;
    readonly Action resetMenu;
    readonly System.Threading.Timer timer;
    long lastCheck, lastDispatch;
    int posted, inside;
    volatile bool stopped;
    public PumpGuard(SynchronizationContext context, Func<TrayPopup> current = null, Action recover = null)
    {
        ui = context;
        menu = current;
        resetMenu = recover;
        lastCheck = lastDispatch = Environment.TickCount64;
        timer = new System.Threading.Timer(Check, null, 2000, 2000);
    }

    internal static bool Stuck(long now, long lastCheck, long lastDispatch) =>
        now - lastCheck is >= 1000 and <= 5000 && now - lastDispatch >= 14000;

    void Check(object state)
    {
        if (stopped || Interlocked.Exchange(ref inside, 1) != 0) return;
        try
        {
            long now = Environment.TickCount64;
            // After suspend, a debugger pause or system-wide starvation, start a fresh interval.
            bool resumed = now - lastCheck > 5000 || System.Diagnostics.Debugger.IsAttached;
            if (resumed)
                Interlocked.Exchange(ref lastDispatch, now);
            if (Stuck(now, lastCheck, Interlocked.Read(ref lastDispatch)) && !stopped)
                Environment.Exit(RestartExit);
            lastCheck = now;
            if (menu?.Invoke() is { } session)
            {
                session.Probe(now, resumed);
                if (!resumed && session.Stuck(now))
                    ui.Post(_ =>
                    {
                        if (!stopped && ReferenceEquals(menu(), session) && session.Stuck(Environment.TickCount64))
                            resetMenu();
                    }, null);
            }
            if (Interlocked.Exchange(ref posted, 1) != 0) return;
            ui.Post(_ =>
            {
                Interlocked.Exchange(ref lastDispatch, Environment.TickCount64);
                Interlocked.Exchange(ref posted, 0);
            }, null);
        }
        catch (InvalidOperationException) { Interlocked.Exchange(ref posted, 0); }
        finally { Interlocked.Exchange(ref inside, 0); }
    }

    public void Dispose() { stopped = true; timer.Dispose(); }
}
