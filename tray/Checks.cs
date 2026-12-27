// MicTray --selftest. A hidden icon and an in-memory HTTP transport exercise
// the real refresh logic without a tray registration, global keys or windows.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Linq;
using System.Runtime.InteropServices;
using System.Net;
using System.Net.Http;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace MicTray;

sealed partial class Tray
{
    sealed class Fixture : HttpMessageHandler
    {
        internal byte[] Ping = Sample();
        internal Task<HttpResponseMessage> Delayed;
        internal TaskCompletionSource<HttpResponseMessage> UnmuteReply;
        internal int Reports;
        internal readonly List<string> Posts = new();
        internal bool RejectReport = true;

        internal static HttpResponseMessage Reply(byte[] payload) =>
            new(HttpStatusCode.OK) { Content = new ByteArrayContent((byte[])payload.Clone()) };

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            if (request.RequestUri.PathAndQuery == "/api/hotkey/status" && request.Method == HttpMethod.Post)
            {
                Reports++;
                return Task.FromResult(new HttpResponseMessage(RejectReport ? HttpStatusCode.ServiceUnavailable : HttpStatusCode.OK));
            }
            if (request.Method == HttpMethod.Post)
            {
                string path = request.RequestUri.AbsolutePath;
                string json = request.Content.ReadAsStringAsync(token).GetAwaiter().GetResult();
                Posts.Add(path + " " + json);
                if (path == "/api/mixer")
                {
                    using var body = JsonDocument.Parse(json);
                    bool mute = body.RootElement.GetProperty("micMute").GetBoolean();
                    Ping = Sample(mute);
                    if (!mute && UnmuteReply != null) return UnmuteReply.Task;
                    return Task.FromResult(Reply(JsonSerializer.SerializeToUtf8Bytes(new {
                        current = new { mute }, apo = new { detached = false, micConnected = true }
                    })));
                }
                return Task.FromResult(Reply("{\"ok\":true}"u8.ToArray()));
            }
            if (request.RequestUri.PathAndQuery != "/api/ping?client=tray" || request.Method != HttpMethod.Get)
                throw new InvalidOperationException("Unexpected API request");
            var pending = Delayed;
            Delayed = null;
            return pending ?? Task.FromResult(Reply(Ping));
        }
    }

    static byte[] Sample(bool mute = false, string link = null, bool pending = false, bool detached = false,
                         string health = "healthy", bool draft = false, bool effectsOff = false) =>
        JsonSerializer.SerializeToUtf8Bytes(new {
            ok = true, detached, micConnected = true, muted = mute,
            preview = draft, protectedDraft = draft, presetReady = !draft, effectsOff,
            revision = mute ? "rev-mute" : "rev-open", inputGain = 19, directHealth = new { status = health },
            monitor = new { on = false, running = false },
            live = new { active = link != null, running = true, mutePending = pending,
                         status = new { muted = mute }, pulse = new { link } },
            voicePresets = new[] { new { name = "A & B", builtin = true } }, voicePreset = "A & B"
        });

    MenuEntry MuteChoice => MenuSnapshot()[3];
    MenuEntry MonitorChoice => MenuSnapshot()[4];
    MenuEntry PresetChoice => MenuSnapshot().First(x => x.Text?.Contains("&preset") == true);

    async Task Check(Fixture fixture)
    {
        static void Require(bool ok, string reason)
        {
            if (!ok) throw new InvalidOperationException(reason);
        }
        Require(!icon.Visible && hotkeys == null && !poll.Enabled && !watch.Enabled, "Fixture was not isolated");
        Require(MenuSnapshot()[1].Text.Contains("Reopen"), "Cold menu omitted refresh guidance");
        Require(Trim(new string('x', 61) + "🎙Mic") == new string('x', 61) + "…", "Tooltip split a surrogate pair");
        var takeName = @"Local\MicTray.Check.Take." + Guid.NewGuid().ToString("N");
        using (var take = new EventWaitHandle(false, EventResetMode.ManualReset, takeName))
        {
            Require(!HasTemporaryTake(takeName) && QuitWarning(false, false, false) == "", "Spurious quit warning");
            take.Set();
            Require(HasTemporaryTake(takeName) && HasTemporaryTake(takeName) &&
                    QuitWarning(false, false, true).Contains("recordings"), "Temporary take discarded on quit");
            take.Reset();
            Require(!HasTemporaryTake(takeName), "Stale quit warning");
        }
        Require(!HasTemporaryTake(takeName) && QuitWarning(true, true, true).Contains("preview"),
                "Quit event cleanup or preview warning failed");
        await Refresh();
        Require(!hotkeyReported && fixture.Reports == 1, "Failed shortcut status was acknowledged");
        fixture.RejectReport = false;
        await Refresh();
        Require(hotkeyReported && fixture.Reports == 2 && MuteChoice.Enabled && !isMuted &&
                PresetChoice.Enabled && PresetChoice.Text.Contains("A && B"), "Direct mic or shortcut retry failed");
        Require(icon.Text.Contains("+19 dB") && icon.Text.Contains("A & B"), "Tooltip lost the gain or preset");
        var idle = lastPing;
        for (int i = 0; i < 50; ++i) await Refresh();
        Require(idle != null && ReferenceEquals(idle, lastPing) && fixture.Reports == 2, "Idle tray rebuilt its state");

        var late = new TaskCompletionSource<HttpResponseMessage>(TaskCreationOptions.RunContinuationsAsynchronously);
        fixture.Delayed = late.Task;
        var previous = Refresh();
        fixture.Ping = Sample(true);
        await Refresh(afterCommand: true);
        late.SetResult(Fixture.Reply(Sample()));
        await previous;
        Require(isMuted && !busy && icon.Text.Contains("Mic muted"), "Late heartbeat undid mute");
        fixture.Ping = "broken"u8.ToArray();
        await Refresh();
        Require(!MuteChoice.Enabled && !MonitorChoice.Enabled && !PresetChoice.Enabled && !isMuted, "Offline action available");
        fixture.Ping = Sample(true);
        await Refresh();
        Require(MuteChoice.Enabled && isMuted, "Identical pre-error state did not recover");
        fixture.Ping = Sample(true, health: "recovering");
        await Refresh();
        Require(!MuteChoice.Enabled && !PresetChoice.Enabled && !MonitorChoice.Enabled &&
            icon.Text.Contains("reconnecting"), "Recovering microphone offered an unmute");
        fixture.Ping = Sample(false, health: "recovering");
        await Refresh();
        Require(MuteChoice.Enabled && !isMuted, "Recovery blocked an emergency mute");

        foreach (var link in new[] { "stale", "switching", "starting", "signal" })
        {
            fixture.Ping = Sample(true, link);
            await Refresh();
            Require(!confirmed && !MuteChoice.Enabled && !PresetChoice.Enabled,
                "Stale or contradictory cable report offered unmute: " + link);
        }
        fixture.Ping = Sample(true, "muted", pending: true);
        await Refresh();
        Require(!MuteChoice.Enabled && !confirmed, "Pending worker acknowledged mute");
        fixture.Ping = Sample(true, "muted");
        await Refresh();
        Require(MuteChoice.Enabled && isMuted && confirmed, "Missing fresh cable confirmation");
        fixture.Ping = Sample(false, "stale");
        await Refresh();
        Require(MuteChoice.Enabled && !confirmed && !isMuted, "Stale cable blocked a mute request");
        fixture.Ping = Sample(true, detached: true);
        await Refresh();
        Require(!MuteChoice.Enabled && !isMuted && !PresetChoice.Enabled, "Disconnected input offered mute");
        fixture.Ping = Sample(draft: true);
        await Refresh();
        Require(icon.Text.Contains("Draft") && !icon.Text.Contains("Preview") && MenuSnapshot()[1].Text.Contains("Draft") &&
                !PresetChoice.Enabled && QuitWarning(false, true, false, true).Contains("draft"), "Protected draft appeared live");
        fixture.Ping = Sample(effectsOff: true);
        await Refresh();
        Require(!icon.Text.Contains("dB") && icon.Text.Contains("effects off") && !MenuSnapshot()[1].Text.Contains("dB"),
                "Disabled processing still showed gain");
    }

    [DllImport("user32.dll")] static extern int GetMenuItemCount(IntPtr menu);
    [DllImport("user32.dll")] static extern IntPtr GetSubMenu(IntPtr menu, int position);
    [DllImport("user32.dll")] static extern int GetGuiResources(IntPtr process, int flag);
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] static extern IntPtr GetThreadDesktop(uint thread);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool GetUserObjectInformation(IntPtr obj, int index, System.Text.StringBuilder text, int len, out int needed);

    // A --menu-test launch must use a separate desktop. Never display the test
    // popups on the user's desktop, request audio or register any real hotkeys.
    internal static bool IsTestDesktop()
    {
        var text = new System.Text.StringBuilder(256);
        return GetUserObjectInformation(GetThreadDesktop(GetCurrentThreadId()), 2, text, 512, out _)
            && text.ToString().StartsWith("MicControl.MenuTest.", StringComparison.Ordinal);
    }

    async Task CheckMenu(Fixture fixture, bool show)
    {
        static void Require(bool ok, string reason)
        {
            if (!ok) throw new InvalidOperationException(reason);
        }
        Require(!PumpGuard.Stuck(61000, 1000, 1000), "Sleep caused a false hang");
        Require(!PumpGuard.Stuck(16000, 14000, 15000), "Responsive message loop marked stalled");
        Require(PumpGuard.Stuck(16000, 14000, 2000), "Stalled pump was not detected");
        var resumedMenu = new TrayPopup();
        long resumed = Environment.TickCount64 + 86400000;
        resumedMenu.Probe(resumed, true);
        Require(!resumedMenu.Stuck(resumed + 5000) && resumedMenu.Stuck(resumed + 5500), "Suspend broke menu startup grace");
        resumedMenu.Cancel();
        Require(!resumedMenu.Stuck(resumed + 2500) && resumedMenu.Stuck(resumed + 3000), "Suspend broke cancellation grace");
        fixture.Ping = Sample();
        await Refresh();
        var before = MenuSnapshot();
        Require(before[1].Text.Contains("+19 dB") && before[3].Text.Contains("Mute mic"), "No gain or mute action");
        await before[3].Run();
        Require(isMuted && fixture.Posts.Count == 1 && fixture.Posts[0].Contains("\"micMute\":true"), "Mute did not target the displayed state");
        var old = MuteChoice;
        Require(old.Text.Contains("Un&mute mic"), "The menu didn't offer unmute");
        await before[3].Run();
        Require(isMuted && fixture.Posts.Count == 2 && fixture.Posts[1].Contains("\"micMute\":true"), "Double click toggled twice");
        await old.Run();
        Require(!isMuted && fixture.Posts.Count == 3 && fixture.Posts[2].Contains("\"expectedRevision\":\"rev-mute\""), "Missing guard on unmute");
        await old.Run();
        Require(fixture.Posts.Count == 3, "Stale menu changed the output");
        await before[5].Run();
        Require(fixture.Posts.Last().Contains("voice-check"), "Voice check routed to wrong page");
        var stalePreset = PresetChoice.Children[0];
        fixture.Ping = JsonSerializer.SerializeToUtf8Bytes(new {
            micConnected = true, muted = false, revision = "b", monitor = new { on = false },
            soundEnabled = true, soundMode = "night",
            voicePresets = Enumerable.Range(0, 77).Select(i => new { name = $"A & B\t{i}", builtin = i < 17 })
        });
        await Refresh();
        await stalePreset.Run();
        Require(fixture.Posts.Count == 4, "Stale preset action reached controller");
        var rows = MenuSnapshot();
        Require(rows[6].Children.Length == 78 && rows[6].Children[0].Text == "A && B 0" &&
                rows[6].Children[17].Text == null && rows[7].Children[2].Checked, "Submenu state, grouping or names incorrect");
        var choices = new List<MenuEntry>();
        using var process = Process.GetCurrentProcess();
        int start = GetGuiResources(process.Handle, 1);
        var watch = Stopwatch.StartNew();
        for (int i = 0; i < 500; i++)
        {
            choices.Clear();
            IntPtr root = TrayPopup.Build(rows, choices);
            try
            {
                Require(GetMenuItemCount(root) == rows.Length && GetMenuItemCount(GetSubMenu(root, 6)) == 78 &&
                        GetMenuItemCount(GetSubMenu(root, 7)) == 7 && choices.Count == 90, "Native menu lost items");
            }
            finally { TrayPopup.DestroyMenu(root); }
        }
        int change = GetGuiResources(process.Handle, 1) - start;
        Require(change <= 1, $"Native menu leaked {change} USER objects");
        Console.WriteLine($"500 native builds, 77 presets each, {watch.Elapsed.TotalMilliseconds:F1} ms total, USER objects {change:+0;-0;0}.");

        var pending = new TaskCompletionSource<HttpResponseMessage>(TaskCreationOptions.RunContinuationsAsynchronously);
        fixture.Delayed = pending.Task;
        var pollTask = Refresh();
        Require(!pollTask.IsCompleted && MenuSnapshot()[3].Enabled, "Right click waited for HTTP");
        refreshedAt = Environment.TickCount64 - 7000;
        Require(!MuteChoice.Enabled && !MonitorChoice.Enabled && !PresetChoice.Enabled && MenuSnapshot()[0].Enabled, "Outdated menu could unmute");
        pending.SetResult(Fixture.Reply(Sample()));
        await pollTask;
        Require(MuteChoice.Enabled, "Reconnection did not restore menu");
        // Another window muted between tray polls. An intent to mute must
        // stay a mute even if the engine is already muted when it arrives.
        fixture.Ping = Sample(true);
        await ChangeMute();
        Require(isMuted && fixture.Posts.Last().Contains("\"micMute\":true"), "Hotkey unexpectedly unmuted a newer mix");
        var late = fixture.UnmuteReply = new(TaskCreationOptions.RunContinuationsAsynchronously);
        var slow = ChangeMute();
        Require(unmuting && muting && !slow.IsCompleted && MuteChoice.Enabled, "No emergency mute during an unmute");
        await ChangeMute();
        Require(isMuted && !muting && fixture.Posts.Last().Contains("\"micMute\":true"), "Second press dropped");
        late.SetResult(Fixture.Reply("{\"current\":{\"mute\":false},\"apo\":{\"micConnected\":true,\"detached\":false}}"u8.ToArray()));
        await slow;
        Require(isMuted && !muting, "Delayed unmute overrode re-mute");
        fixture.Posts.Clear();
        fixture.Ping = Sample();
        await Refresh();
        if (!show) return;
        using var guard = new PumpGuard(ui);
        var openTimes = new List<double>();
        int alive = 0;
        var cancelled = new TrayPopup();
        cancelled.Cancel();
        Require(await cancelled.Show(new Point(12, 34), rows).WaitAsync(TimeSpan.FromSeconds(2)) == null,
            "A cancelled request opened a menu");
        int uiThread = Environment.CurrentManagedThreadId, menuThread = -1;
        for (int n = 0; n < 60; ++n)
        {
            if (n % 10 == 0) Console.WriteLine($"Starting popup {n + 1}");
            var menu = new TrayPopup();
            var opened = new TaskCompletionSource<(int ThreadId, ApartmentState Apartment)>(TaskCreationOptions.RunContinuationsAsynchronously);
            long began = Stopwatch.GetTimestamp();
            var closing = menu.Show(new Point(12 + n, 34), n % 2 == 0 ? rows : MenuSnapshot(), _ =>
                opened.TrySetResult((Environment.CurrentManagedThreadId, Thread.CurrentThread.GetApartmentState())));
            try
            {
                var worker = await opened.Task.WaitAsync(TimeSpan.FromSeconds(4));
                openTimes.Add(Stopwatch.GetElapsedTime(began).TotalMilliseconds);
                if (n == 0) menuThread = worker.ThreadId;
                Require(worker.ThreadId == menuThread && menuThread != uiThread && worker.Apartment == ApartmentState.STA,
                    "The menu must reuse one dedicated STA while the tray keeps polling");
                if (n == 0)
                {
                    // A Windows menu runs a nested message loop. It must not
                    // dispatch a second menu on the same thread while open.
                    var overlap = new TrayPopup();
                    var refused = overlap.Show(new Point(12, 34), rows);
                    try
                    {
                        Require(refused.IsFaulted && refused.Exception.GetBaseException() is InvalidOperationException,
                            "A second popup could enter the active menu loop");
                    }
                    finally { overlap.Cancel(); }
                }
                Require(!menu.Stuck(Environment.TickCount64 + 86400000), "Normal open menu timed out");
                fixture.Ping = Sample(n % 2 == 0);
                await Refresh();
                Require(isMuted == (n % 2 == 0), "Heartbeat blocked behind popup");
                alive++;
            }
            finally { menu.Cancel(); }
            Require(await closing.WaitAsync(TimeSpan.FromSeconds(3)) == null, "Cancellation triggered a command");
            if (n < 4) Console.WriteLine($"Opened {openTimes.Last():F2} ms, closed {Stopwatch.GetElapsedTime(began).TotalMilliseconds:F2} ms.");
            if (n == 0)
            {
                // Fail partway through building a submenu. The next iteration
                // must still be able to open a fresh owner on the same STA.
                var invalid = new MenuEntry("Broken", Children: new MenuEntry[] { rows[0], null });
                try
                {
                    await new TrayPopup().Show(new Point(12, 34), new[] { invalid }).WaitAsync(TimeSpan.FromSeconds(3));
                    throw new InvalidOperationException("A malformed menu was accepted");
                }
                catch (ArgumentNullException ex) when (ex.ParamName == "item") { }
            }
        }
        openTimes.Sort();
        Console.WriteLine($"Native popup opened and dismissed {alive} times while polling. Median {openTimes[30]:F2} ms, p95 {openTimes[56]:F2} ms, max {openTimes.Last():F2} ms.");
        Require(fixture.Posts.Count == 0, "Closing a popup sent a command");

        // Exercise Windows' real command selection on our private desktop. Messages
        // are posted only to each test popup owner, never to the global keyboard.
        var entries = MenuSnapshot();
        async Task<MenuEntry> Select(params (int message, int key)[] keys)
        {
            var session = new TrayPopup();
            try
            {
                return await session.Show(new Point(50, 50), entries, handle =>
                {
                    foreach (var (msg, key) in keys) TrayPopup.PostMessage(handle, msg, key, 1);
                }).WaitAsync(TimeSpan.FromSeconds(4));
            }
            finally { session.Cancel(); }
        }
        const int Char = 0x0102, Down = 0x0100;
        Require(ReferenceEquals(await Select((Char, 'm')), entries[3]), "Mute shortcut selected another item");
        Require(ReferenceEquals(await Select((Char, 'v')), entries[5]), "Voice check shortcut selected another item");
        Require(ReferenceEquals(await Select((Down, 0x28), (Down, 0x0d)), entries[0]), "Keyboard could not open the main window");
        Require(ReferenceEquals(await Select((Char, 'p'), (Down, 0x28), (Down, 0x0d)), entries[6].Children[0]),
                "Preset submenu keyboard navigation failed");
        Require(await Select((Down, 0x1b)) == null, "Escape selected an action");

        // Exercise real loop dispatch while the root menu, then a submenu,
        // stays open. Fast-forward the watchdog after every acknowledged probe.
        var heldMenu = new TrayPopup();
        var owner = new TaskCompletionSource<IntPtr>(TaskCreationOptions.RunContinuationsAsynchronously);
        var selected = heldMenu.Show(new Point(50, 50), entries, handle => owner.TrySetResult(handle));
        try
        {
            var hwnd = await owner.Task.WaitAsync(TimeSpan.FromSeconds(4));
            for (int i = 0; i < 8; i++)
            {
                if (i == 4)
                {
                    TrayPopup.PostMessage(hwnd, Char, 'p', 1);
                    TrayPopup.PostMessage(hwnd, Down, 0x28, 1);
                }
                long now = Environment.TickCount64;
                heldMenu.Probe(now, i == 2);
                while (heldMenu.Stuck(now + 86400000) && Environment.TickCount64 - now < 2000)
                    await Task.Delay(10);
                Require(!selected.IsCompleted && !heldMenu.Stuck(now + 86400000), "Healthy menu failed its heartbeat");
            }
            TrayPopup.PostMessage(hwnd, Down, 0x0d, 1);
            Require(ReferenceEquals(await selected.WaitAsync(TimeSpan.FromSeconds(4)), entries[6].Children[0]),
                "Long-held submenu lost keyboard selection");
        }
        finally { heldMenu.Cancel(); }

        // Test the callback that actually runs on right-click, not only the native wrapper.
        string statsName = @"Local\MicTray.Check.Menu." + Guid.NewGuid().ToString("N");
        counters = new MenuCounters(statsName);
        using (var map = System.IO.MemoryMappedFiles.MemoryMappedFile.OpenExisting(statsName))
        using (var writer = map.CreateViewAccessor(0, 8))
        {
            writer.Write(4, (65536 - 1370) | (-230 << 16));
            Require(counters.TakeAnchor() == new Point(-1370, -230) && counters.TakeAnchor() == null,
                    "Menu anchor did not track a secondary display or leaked to the next popup");
        }
        async Task Closed()
        {
            var end = Stopwatch.StartNew();
            while (popup != null && end.ElapsedMilliseconds < 6000) await Task.Delay(8);
            Require(popup == null, "Right-click callback stayed stuck open");
        }
        for (int i = 0; i < 8; i++)
        {
            var appeared = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            QueueMenu(new Point(6, 12), _ => appeared.TrySetResult());
            QueueMenu(new Point(6, 12)); // must coalesce, not swallow both clicks
            await appeared.Task.WaitAsync(TimeSpan.FromSeconds(3));
            Require(popup.Displayed && !popup.Closing, "Second click lost the opening menu");
            QueueMenu(new Point(6, 12)); // dismiss once visible
            Require(popup.Closing, "Visible popup ignored dismissal");
            QueueMenu(new Point(6, 12)); // dismissal is still in flight
            QueueMenu(new Point(6, 12), hwnd => TrayPopup.PostMessage(hwnd, Down, 0x1b, 1));
            await Closed();
        }
        Require(fixture.Posts.Count == 0, "Repeated right click ran an action");
        fixture.Ping = JsonSerializer.SerializeToUtf8Bytes(new {
            micConnected = true, muted = false, revision = "zoom", monitor = new { on = false },
            miniAvailable = true, inputGain = 19
        });
        await Refresh();
        QueueMenu(new Point(6, 12), handle => TrayPopup.PostMessage(handle, Char, 'i', 1), fromDesktop: true);
        await Closed();
        Require(fixture.Posts.Count == 1 && fixture.Posts.Last().Contains("\"mini\""), "Mini command was lost or duplicated");
        fixture.Ping = Sample();
        await Refresh();
        QueueMenu(new Point(6, 12), handle => TrayPopup.PostMessage(handle, Char, 'm', 1));
        await Closed();
        Require(isMuted && fixture.Posts.Count == 2 && fixture.Posts.Last().Contains("\"micMute\":true"),
                "Menu command did not apply the requested mute once");
        var held = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        QueueMenu(new Point(6, 12), _ => held.TrySetResult());
        await held.Task.WaitAsync(TimeSpan.FromSeconds(4));
        fixture.Ping = Sample();
        await Refresh();
        await Closed();
        Require(!isMuted && icon.Text.Contains("Mic unmuted") && fixture.Posts.Count == 2, "Menu concealed an unmute");
        using (var stats = JsonDocument.Parse(MenuCounters.Read(statsName)))
        {
            var shell = stats.RootElement.GetProperty("explorer");
            var alternate = stats.RootElement.GetProperty("desktop");
            Require(shell.GetProperty("inputs").GetInt32() == 42 && shell.GetProperty("requests").GetInt32() == 18 &&
                    shell.GetProperty("shown").GetInt32() == 18 && shell.GetProperty("closed").GetInt32() == 18 &&
                    shell.GetProperty("errors").GetInt32() == 0 &&
                    shell.GetProperty("maxMs").GetDouble() > 0 && alternate.GetProperty("shown").GetInt32() == 1 &&
                    alternate.GetProperty("closed").GetInt32() == 1, "Lost a right-click burst or mixed menu sources");
        }
        Console.WriteLine("All eight opening and dismissal bursts showed both requested menus (16/16).");
        // Exercise the exact MouseUp delegate bound to NotifyIcon. Only the
        // notification is simulated. Windows displays the actual menu on
        // this private desktop, and WM_ENTERIDLE confirms the owner is ready.
        async Task Appeared(TrayPopup previous, string scenario)
        {
            long start = Environment.TickCount64;
            while ((popup == previous || popup == null || !popup.Displayed || popup.Closing) &&
                   Environment.TickCount64 - start < 2500) await Task.Delay(5);
            Require(popup != previous && popup != null && popup.Displayed && !popup.Closing, scenario);
        }
        var right = new MouseEventArgs(MouseButtons.Right, 1, 0, 0, 0);
        int initialPosts = fixture.Posts.Count;
        for (int i = 0; i < 12; i++)
        {
            QueueMenu(new Point(34, 48), fromDesktop: true);
            await Appeared(null, "Title menu was not ready");
            var previous = popup;
            IconMouseUp(icon, right);
            await Appeared(previous, "A title menu swallowed the tray right-click");
            previous = popup;
            QueueMenu(new Point(34, 48), fromDesktop: true);
            await Appeared(previous, "A tray menu swallowed the title click");
            CancelMenu();
            await Closed();
        }
        // Losing foreground focus must also end a healthy tracking loop.
        var lostFocus = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        QueueMenu(new Point(6, 12), hwnd =>
        {
            lostFocus.TrySetResult();
            TrayPopup.PostMessage(hwnd, 0x001C, 0, 0); // WM_ACTIVATEAPP, deactivation
        });
        await lostFocus.Task.WaitAsync(TimeSpan.FromSeconds(3));
        await Closed();
        Require(fixture.Posts.Count == initialPosts, "Switching popup origin fired a command");
        Console.WriteLine("36/36 cross-window openings, including 12 NotifyIcon callbacks, and focus loss passed.");
        // Switch away from the confirmation, then retry the actual right-click
        // path. Only touch this test process's own private desktop message box.
        async Task RecoverPrompt()
        {
            await Task.Delay(80);
            long start = Environment.TickCount64;
            while (prompt?.Dialog is null or 0 && Environment.TickCount64 - start < 3000) await Task.Delay(10);
            var dialog = prompt?.Dialog ?? IntPtr.Zero;
            if (dialog == IntPtr.Zero)
            {
                Console.Error.WriteLine("Could not find the private quit confirmation.");
                Environment.Exit(1);
            }
            try
            {
                Win.ShowWindowAsync(dialog, Win.SW_HIDE);
                while (Win.IsWindowVisible(dialog) && Environment.TickCount64 - start < 4000) await Task.Delay(10);
                Require(!Win.IsWindowVisible(dialog), "Test confirmation stayed visible");
                // Restoring a prompt consumes the click without opening a menu.
                // Check tray must see that input even if no later popup ever runs.
                using var prior = JsonDocument.Parse(MenuCounters.Read(statsName));
                IconMouseUp(icon, right);
                using var updated = JsonDocument.Parse(MenuCounters.Read(statsName));
                var oldIcon = prior.RootElement.GetProperty("explorer");
                var newIcon = updated.RootElement.GetProperty("explorer");
                Require(newIcon.GetProperty("inputs").GetInt32() == oldIcon.GetProperty("inputs").GetInt32() + 1 &&
                        newIcon.GetProperty("requests").GetInt32() == oldIcon.GetProperty("requests").GetInt32() &&
                        newIcon.GetProperty("shown").GetInt32() == oldIcon.GetProperty("shown").GetInt32() &&
                        JsonElement.DeepEquals(prior.RootElement.GetProperty("desktop"), updated.RootElement.GetProperty("desktop")),
                        "Prompt restoration must immediately count an icon click without claiming a menu");
                while (!Win.IsWindowVisible(dialog) && Environment.TickCount64 - start < 5000) await Task.Delay(10);
                Require(Win.IsWindowVisible(dialog) && dialog == prompt?.Dialog && popup == null && confirming,
                    "Right click did not restore the same confirmation");
            }
            finally { TrayPopup.PostMessage(dialog, 0x0111, 7, 0); } // WM_COMMAND, IDNO
        }
        var checkPrompt = RecoverPrompt();
        await RequestQuit(true, revision);
        await checkPrompt;
        Require(!closed && !quitting && !confirming && prompt == null && fixture.Posts.Count == 2,
            "Dismissing a pending confirmation sent a quit");
        Console.WriteLine("Native selection, held submenus, Escape, right-click bursts, Mini, mute and confirmation recovery passed.");
    }

    internal static int SelfTest(bool testMenu = false, bool stall = false, bool popupStall = false, bool trackingStall = false)
    {
        int result = 1;
        if (testMenu) Console.WriteLine("Private desktop confirmed.");
        var fixture = new Fixture();
        using var tray = new Tray(47828, fixture);
        using var popupGuard = popupStall || trackingStall ? new PumpGuard(tray.ui, () => tray.popup, tray.RetirePopup) : null;
        tray.ui.Post(async _ =>
        {
            try
            {
                if (stall)
                {
                    using var guard = new PumpGuard(tray.ui);
                    Thread.Sleep(21000);
                    throw new InvalidOperationException("Guard missed a blocked test window");
                }
                if (popupStall || trackingStall)
                {
                    var visible = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
                    tray.QueueMenu(new Point(55, 55), _ =>
                    {
                        visible.TrySetResult();
                        Thread.Sleep(trackingStall ? 30000 : 16000);
                    });
                    await visible.Task.WaitAsync(TimeSpan.FromSeconds(4));
                    if (!trackingStall) tray.popup.Cancel();
                    await Task.Delay(trackingStall ? 26000 : 10000);
                    throw new InvalidOperationException("Guard missed a stuck submenu");
                }
                await tray.Check(fixture);
                await tray.CheckMenu(fixture, testMenu);
                Console.WriteLine("Tray idle, shortcut retry, late replies, recovery and mute confirmation passed.");
                result = 0;
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); }
            finally { Application.ExitThread(); }
        }, null);
        Application.Run();
        return (popupStall || trackingStall) && tray.closed ? Environment.ExitCode : result;
    }
}
