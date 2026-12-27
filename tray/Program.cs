// MicTray: Mic Control's tray icon. Started by the engine (server.py), which it talks to over the local API.
//
// - click: show the Mic Control window (or open one); minimizing the window hides it into the tray
// - menu: Open, Mute mic, Monitor, Sound mode (Off/Movie/Night/Game/...), Quit
// - the icon turns red while the mic is muted and shows a green dot while the monitor plays
// - a global shortcut (chosen in Settings, e.g. Ctrl+Alt+M) mutes the mic from any app or game; a small
//   "Mic muted" / "Mic live" label shows for a second, so you know it worked without looking at the tray
// It exits when its stdin closes (the engine went away), so it can never outlive the engine.
//
//   MicTray --port 47820

using System;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;
using System.Drawing.Drawing2D;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace MicTray;

static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--menu-status")
        {
            Environment.ExitCode = Tray.PrintMenuStatus();
            return;
        }
        if (Array.IndexOf(args, "--selftest") >= 0)
        {
            ApplicationConfiguration.Initialize();
            Environment.ExitCode = Tray.SelfTest();
            return;
        }
        if (Array.IndexOf(args, "--menu-test") >= 0)
        {
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
            ApplicationConfiguration.Initialize();
            try
            {
                Environment.ExitCode = Tray.IsTestDesktop() ?
                    Tray.SelfTest(testMenu: true, stall: Array.IndexOf(args, "--simulate-stall") >= 0,
                                  popupStall: Array.IndexOf(args, "--simulate-popup-stall") >= 0,
                                  trackingStall: Array.IndexOf(args, "--simulate-tracking-stall") >= 0) : 2;
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); Environment.ExitCode = 1; }
            return;
        }
        int port = 47820;
        int i = Array.IndexOf(args, "--port");
        if (i >= 0 && (i + 1 >= args.Length || !int.TryParse(args[i + 1], out port) || port is < 1 or > 65535))
        { Environment.ExitCode = 2; return; }
        // A tray icon lives for weeks. One failed click or a hiccup while drawing must never put up a crash
        // dialog or take the icon (and the mute shortcut) away: swallow it and carry on.
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
        Application.ThreadException += (_, _) => { };
        TaskScheduler.UnobservedTaskException += (_, e) => e.SetObserved();
        ApplicationConfiguration.Initialize();
        using var tray = new Tray(port);
        // the engine holds our stdin; when it closes, the engine is gone and so are we
        new Thread(() => { try { while (Console.In.ReadLine() != null) { } } catch { } tray.Quit(); }) { IsBackground = true }.Start();
        Application.Run();
    }
}

sealed partial class Tray : IDisposable
{
    const string Title = "Mic Control";
    readonly NotifyIcon icon;
    readonly HttpClient http;
    readonly System.Windows.Forms.Timer poll, watch;
    readonly PumpGuard pump;
    readonly bool production, native;
    sealed record Preset(string Name, bool Builtin);
    Preset[] presets = Array.Empty<Preset>();
    string revision, activePreset, gain, menuStatus = "Connecting…";
    bool monitorRunning, soundEnabled, soundHeld, presetEnabled, monitorEnabled;
    bool monitorBusy, switchingPreset, switchingMode, opening, closed, scanPending;
    bool dirty, protectedDraft, measuring, miniAvailable, confirming;
    string DraftLabel => protectedDraft ? "Draft" : "Preview";
    QuitPrompt prompt;
    long lastOpen;
    string lastPage;
    long refreshedAt, retryHotkeyAt;
    volatile TrayPopup popup;
    byte[] lastPing;
    static readonly (string Id, string Name)[] Modes =
        { ("off", "Off"), ("movie", "Movie"), ("night", "Night"), ("game", "Game"), ("competitive", "Competitive"), ("voice", "Voice"), ("music", "Music") };
    readonly SynchronizationContext ui;
    readonly Icon live, muted, liveMon, mutedMon, offline;
    Icon nextIcon;
    string nextTip;
    bool isMuted, monitorOn, busy, disconnected, quitting, micConnected, muting, cable, confirmed;
    // An unchecked, waiting cable item must never send an unmute command.
    bool CanMute => micConnected && (!isMuted || confirmed);
    int refreshVersion, muteVersion;
    bool unmuting;
    string soundMode = "off";
    IntPtr browserWindow;
    readonly HotkeyWindow hotkeys;
    readonly Osd osd = new();
    string hotkey = "";     // the shortcut the engine wants, e.g. "ctrl+alt+m" ("" = none)
    bool hotkeyReported, hotkeyRegistered = true;

    public Tray(int port, HttpMessageHandler fixture = null)
    {
        ui = SynchronizationContext.Current ?? new WindowsFormsSynchronizationContext();
        // Explorer is contacted synchronously during icon registration, so start
        // supervision before any shell call, even during cold startup.
        if (fixture == null) pump = new PumpGuard(ui, () => popup, RetirePopup);
        http = new HttpClient(fixture ?? new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false, UseCookies = false })
        {
            BaseAddress = new Uri($"http://127.0.0.1:{port}/"), Timeout = TimeSpan.FromSeconds(3),
            MaxResponseContentBufferSize = 4 * 1024 * 1024
        };
        http.DefaultRequestHeaders.Add("X-Mic-Control", "1");
        live = Draw(Color.White, false); muted = Draw(Color.FromArgb(255, 63, 84), false, slash:true);
        liveMon = Draw(Color.White, true); mutedMon = Draw(Color.FromArgb(255, 63, 84), true, slash:true);
        offline = Draw(Color.FromArgb(255, 190, 89), false);

        production = fixture == null;
        native = production && port == 47820;
        if (production) hotkeys = new HotkeyWindow(async () => await ChangeMute());
        icon = new NotifyIcon { Icon = offline, Text = Title, Visible = production };
        // Never enter a nested menu loop or synchronously message other windows from
        // Explorer's icon callback. Right-click dispatches from one cached snapshot.
        icon.MouseUp += IconMouseUp;
        icon.BalloonTipClicked += (_, _) => ui.Post(async _ => await OpenWindow(), null);

        poll = new System.Windows.Forms.Timer { Interval = 2000 };
        poll.Tick += async (_, _) => { ScanBrowser(); await Refresh(); };
        watch = new System.Windows.Forms.Timer { Interval = 400 };
        watch.Tick += (_, _) => ScanBrowser();
        if (!production) return;
        if (native) StartMenuAccess();
        ScanBrowser();
        poll.Start();
        _ = Refresh();
    }

    void IconMouseUp(object sender, MouseEventArgs e)
    {
        if (e.Button == MouseButtons.Right) QueueMenu(Cursor.Position);
        else if (e.Button == MouseButtons.Left) ui.Post(async _ =>
        {
            CancelMenu();
            await OpenWindow();
        }, null);
    }

    // Look for legacy browser windows on a worker. A stalled foreign HWND must
    // never hold the tray UI or delay the shortcut, including while minimizing.
    async void ScanBrowser()
    {
        if (closed || scanPending) return;
        scanPending = true;
        try
        {
            IntPtr previous = browserWindow;
            browserWindow = await Task.Run(() =>
            {
                IntPtr w = Win.IsApp(previous, Title) ? previous : Win.FindApp(Title);
                if (w == IntPtr.Zero || !Win.IsWindowVisible(w)) return IntPtr.Zero;
                if (!Win.IsIconic(w)) return w;
                if (Win.IsApp(w, Title)) Win.ShowWindowAsync(w, Win.SW_HIDE);
                return IntPtr.Zero;
            });
            if (!closed) watch.Enabled = browserWindow != IntPtr.Zero;
        }
        catch { if (!closed) watch.Stop(); }
        finally { scanPending = false; }
    }

    async Task ChangeMute(bool? desired = null, string expected = null)
    {
        if (quitting || closed) return;
        // A second press while unmuting is an urgent explicit re-mute. Never
        // enqueue an unmute behind a pending mute or send an ambiguous toggle.
        bool priority = muting && unmuting && desired != false;
        if (muting && !priority) return;
        bool target = priority || (desired ?? !isMuted);
        expected ??= revision;
        if (!priority && (!CanMute || (!target && (expected == null || Environment.TickCount64 - refreshedAt >= 6000))))
        {
            Flash(cable ? "Cable mute unconfirmed" : "Mute unavailable. Check Settings", true);
            return;
        }
        int request = ++muteVersion;
        muting = true;
        unmuting = !target;
        try
        {
            var command = target ? "{\"micMute\":true}" :
                JsonSerializer.Serialize(new { micMute = false, expectedRevision = expected });
            var answer = await Post("api/mixer", command, refresh:false);
            if (request != muteVersion || closed) return;
            using var ack = new CancellationTokenSource(TimeSpan.FromMilliseconds(1200));
            await Refresh(afterCommand:true, ack.Token);
            if (request != muteVersion || closed) return;
            if (answer == null) { Flash("Mute change unconfirmed", true); return; }
            using var doc = JsonDocument.Parse(answer);
            if (doc.RootElement.TryGetProperty("live", out var engine) && engine.GetProperty("active").GetBoolean())
            {
                bool wanted = doc.RootElement.GetProperty("current").GetProperty("mute").GetBoolean();
                // Wait for the audio thread, with one deadline for the entire sequence.
                for (int attempt = 0; attempt < 6 && cable && (!confirmed || isMuted != wanted); ++attempt)
                {
                    await Task.Delay(90, ack.Token);
                    if (request != muteVersion || closed) return;
                    await Refresh(afterCommand:true, ack.Token);
                    if (request != muteVersion || closed) return;
                }
                if (cable && confirmed && isMuted == wanted && wanted == target)
                    Flash(wanted ? "Cable muted" : "Cable unmuted", wanted);
                else Flash("Cable mute unconfirmed", true);
                return;
            }
            var apo = doc.RootElement.GetProperty("apo");
            if (apo.GetProperty("detached").GetBoolean() || !apo.GetProperty("micConnected").GetBoolean())
            {
                Flash("Mute unavailable. Check Settings", true);
                return;
            }
            bool nowMuted = doc.RootElement.GetProperty("current").GetProperty("mute").GetBoolean();
            if (cable || !micConnected || !confirmed || isMuted != nowMuted || nowMuted != target) Flash("Mute change unconfirmed", true);
            else Flash(nowMuted ? "Mic muted" : "Mic unmuted", nowMuted);
        }
        catch { if (request == muteVersion) Flash("Mute change unconfirmed", true); }
        finally { if (request == muteVersion) muting = unmuting = false; }
    }

    // Consult the desktop only on Quit. Completed takes have released the
    // audio lease but may still be the only copy of the user's recording.
    static bool HasTemporaryTake(string name)
    {
        try
        {
            if (!EventWaitHandle.TryOpenExisting(name, out var signal)) return false;
            using (signal) return signal.WaitOne(0);
        }
        catch (Exception ex) when (ex is UnauthorizedAccessException or WaitHandleCannotBeOpenedException)
        { return true; } // Ask before discarding when its state cannot be checked.
    }

    static string QuitWarning(bool disconnect, bool preview, bool take, bool draft = false)
    {
        string warning = disconnect
            ? "Disconnecting turns off Windows processing and Mic Control mute. Other apps may hear your raw input. " +
              "Mute in your call or on your device first.\n\nOpening Mic Control again enables processing.\n\n"
            : "";
        if (preview) warning += draft ? "Quitting will discard the unapplied Studio draft.\n\n"
                                      : "Quitting will discard the current Studio preview.\n\n";
        if (take) warning += "Temporary recordings in Studio will be lost. Save any takes you want to keep first.\n\n";
        return warning.Length == 0 ? "" : warning + (disconnect ? "Disconnect and quit?" : "Discard and quit?");
    }

    async Task RequestQuit(bool disconnect, string expected)
    {
        if (quitting || confirming || !Matches(expected)) return;
        confirming = true;
        try
        {
            const string takeEvent = @"Local\MicControl.Desktop.Take.47820";
            bool discard = dirty, discardTake = native && HasTemporaryTake(takeEvent);
            string question = QuitWarning(disconnect, discard, discardTake, protectedDraft);
            if (question.Length != 0)
            {
                using var owner = new QuitPrompt();
                prompt = owner;
                try
                {
                    if (MessageBox.Show(owner, question, Title, MessageBoxButtons.YesNo,
                        MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
                }
                finally { prompt = null; }
            }
            // A hotkey is still available while confirmation is open. Don't
            // disconnect or quit into a different state from the one reviewed.
            if (!Matches(expected) || (native && !discardTake && HasTemporaryTake(takeEvent))) return;
            quitting = true;
            var request = new { expectedRevision = expected, fromTray = true, discardPreview = discard, discardTake };
            using var content = new StringContent(JsonSerializer.Serialize(request), Encoding.UTF8, "application/json");
            using var reply = await http.PostAsync(disconnect ? "api/disconnect-and-quit" : "api/quit", content);
            using var body = JsonDocument.Parse(await reply.Content.ReadAsStringAsync());
            if (!reply.IsSuccessStatusCode && body.RootElement.TryGetProperty("error", out var reason))
            {
                if (production && !closed) icon.ShowBalloonTip(5000, Title, reason.GetString(), ToolTipIcon.Warning);
                return;
            }
            if (!reply.IsSuccessStatusCode || !body.RootElement.GetProperty("ok").GetBoolean()) throw new InvalidOperationException();
            Quit();
        }
        catch
        {
            if (production && !closed) icon.ShowBalloonTip(5000, Title, "Quit was not confirmed. Check the connection in Settings.", ToolTipIcon.Warning);
        }
        finally { quitting = confirming = false; }
    }

    // The menu has closed and its owner is gone by the time we ask about
    // quitting. Give the native confirmation a private owner so a second click
    // can restore just this dialog, even after the user switches apps.
    sealed class QuitPrompt : NativeWindow, IDisposable
    {
        [DllImport("user32.dll")] static extern IntPtr GetLastActivePopup(IntPtr window);
        public QuitPrompt() => CreateHandle(new CreateParams { Style = unchecked((int)0x80000000), ExStyle = 0x80 });
        public IntPtr Dialog
        {
            get
            {
                IntPtr dialog = GetLastActivePopup(Handle);
                return dialog != Handle ? dialog : IntPtr.Zero;
            }
        }
        public void Restore()
        {
            var dialog = Dialog;
            if (dialog != IntPtr.Zero) Win.ShowWindowAsync(dialog, 9); // SW_RESTORE also raises an obscured dialog
        }
        public void Dispose() => DestroyHandle();
    }

    async Task OpenWindow(string page = "")
    {
        if (closed || opening || quitting || (page == lastPage && Environment.TickCount64 - lastOpen < 450)) return;
        lastPage = page;
        lastOpen = Environment.TickCount64;
        opening = true;
        try
        {
            if (native)
            {
                try
                {
                    string action = page switch { "voice-check" => "Check", "mini" => "Mini", _ => "Show" };
                    if (EventWaitHandle.TryOpenExisting($@"Local\MicControl.Desktop.{action}.47820", out var signal))
                    {
                        using (signal) if (signal.Set()) return;
                    }
                }
                catch (Exception ex) when (ex is UnauthorizedAccessException or WaitHandleCannotBeOpenedException) { }
            }
            string answer = await Post("api/open-window", page == "" ? "{}" : JsonSerializer.Serialize(new { page }));
            if (answer == null && !closed) { lastPage = null; Flash("Could not open Mic Control", true); }
        }
        finally { opening = false; }
    }

    void ReadPresets(JsonElement r)
    {
        activePreset = r.TryGetProperty("voicePreset", out var a) && a.ValueKind == JsonValueKind.String ? a.GetString() : null;
        if (!r.TryGetProperty("voicePresets", out var list) || list.ValueKind != JsonValueKind.Array)
        {
            presets = Array.Empty<Preset>();
            return;
        }
        // Plain managed values only. An open menu owns its own copy, so changing a
        // preset cannot dispose a menu under Windows or change its command IDs.
        bool same = list.GetArrayLength() == presets.Length;
        if (same)
        {
            int i = 0;
            foreach (var p in list.EnumerateArray())
            {
                var known = presets[i++];
                if (!p.GetProperty("name").ValueEquals(known.Name) || p.GetProperty("builtin").GetBoolean() != known.Builtin)
                { same = false; break; }
            }
        }
        if (!same)
            presets = list.EnumerateArray().Select(p => new Preset(p.GetProperty("name").GetString(), p.GetProperty("builtin").GetBoolean())).ToArray();
    }

    // The engine follows the Windows level meter while a game or call uses the mic. Say so once when the voice
    // is far too quiet or the mic overloads: nobody watches the app window during a game.
    string levelWarning = "ok";
    void WarnAboutLevel(JsonElement r)
    {
        string now = r.TryGetProperty("voice", out var v) && v.ValueKind == JsonValueKind.Object ? v.GetProperty("status").GetString() : null;
        if (now == "quiet" && v.TryGetProperty("dismissed", out var ok) && ok.ValueKind == JsonValueKind.True) now = "ok";
        if (now == null || now == levelWarning) return;
        levelWarning = now;
        if (now == "quiet")
            icon.ShowBalloonTip(8000, "Your voice is very quiet", "The start of your sentences may be cut off. Open Mic Control to fix it.", ToolTipIcon.Warning);
        else if (now == "clipping")
            icon.ShowBalloonTip(8000, "Your mic is overloading", "Turn the gain knob on your audio interface or mic down a little.", ToolTipIcon.Warning);
    }

    static bool CableAcknowledged(JsonElement engine, bool desired)
    {
        // The last report is retained while a stalled worker reconnects. Its
        // old mute bit alone cannot confirm the current cable output.
        if (!engine.GetProperty("running").GetBoolean() ||
            (engine.TryGetProperty("mutePending", out var pending) && pending.GetBoolean()) ||
            (engine.TryGetProperty("reconnectSec", out var wait) && wait.ValueKind != JsonValueKind.Null) ||
            !engine.GetProperty("status").TryGetProperty("muted", out var ack) || ack.GetBoolean() != desired ||
            !engine.TryGetProperty("pulse", out var pulse) || !pulse.TryGetProperty("link", out var link)) return false;
        return desired ? link.GetString() == "muted" : link.GetString() is "signal" or "quiet";
    }

    async Task Refresh(bool afterCommand = false, CancellationToken cancellation = default)
    {
        if (closed || (busy && !afterCommand)) return;
        int version = ++refreshVersion;
        busy = true;
        try
        {
            byte[] bytes = await http.GetByteArrayAsync("api/ping?client=tray", cancellation);
            if (closed || version != refreshVersion) return; // a newer command overtook this poll
            // On the idle path no JSON decoding, menu changes, shell messages,
            // or icon updates are needed. Never skip recovery or a pending menu.
            refreshedAt = Environment.TickCount64;
            bool retryHotkey = !hotkeyRegistered && refreshedAt >= retryHotkeyAt;
            if (!afterCommand && hotkeyReported && !retryHotkey && lastPing != null && bytes.AsSpan().SequenceEqual(lastPing)) return;
            using var doc = JsonDocument.Parse(bytes);
            var r = doc.RootElement;
            var oldRoute = (micConnected, isMuted, cable, confirmed, disconnected);
            disconnected = r.TryGetProperty("detached", out var off) && off.GetBoolean();
            cable = r.TryGetProperty("live", out var engine) && engine.GetProperty("active").GetBoolean();
            micConnected = cable || (!disconnected && r.TryGetProperty("micConnected", out var connected) && connected.GetBoolean());
            isMuted = micConnected && r.GetProperty("muted").GetBoolean();
            bool recovering = r.TryGetProperty("directHealth", out var health) &&
                health.TryGetProperty("status", out var healthStatus) && healthStatus.GetString() is "recovering" or "disconnected";
            confirmed = cable ? CableAcknowledged(engine, isMuted) : micConnected && !recovering;
            if (lastPing != null && oldRoute != (micConnected, isMuted, cable, confirmed, disconnected))
                CancelMenu();
            revision = r.TryGetProperty("revision", out var rev) ? rev.GetString() : null;
            gain = r.TryGetProperty("inputGain", out var boost) && boost.ValueKind == JsonValueKind.Number
                ? boost.GetDouble().ToString("+0.##;-0.##;0") + " dB" : null;
            soundEnabled = r.TryGetProperty("soundEnabled", out var sound) && sound.GetBoolean();
            var mon = r.GetProperty("monitor");
            monitorOn = mon.GetProperty("on").GetBoolean();
            bool running = monitorRunning = monitorOn && mon.GetProperty("running").GetBoolean();
            string lat = running ? " - monitor on" : monitorOn ? " - monitor waiting" : "";
            if (running && mon.GetProperty("status").TryGetProperty("latencyMs", out var l) && l.ValueKind == JsonValueKind.Number) lat = $" · monitor {Math.Round(l.GetDouble())} ms";
            soundMode = r.TryGetProperty("soundMode", out var sm) ? sm.GetString() ?? "off" : "off";
            string wanted = r.TryGetProperty("muteHotkey", out var hk) ? hk.GetString() ?? "" : "";
            if (wanted != hotkey || retryHotkey)
            {
                hotkey = wanted;
                hotkeyRegistered = hotkeys?.Set(wanted) ?? false;
                retryHotkeyAt = refreshedAt + 30000;
                hotkeyReported = false;
            }
            if (production) WarnAboutLevel(r);
            ReadPresets(r);
            soundHeld = r.TryGetProperty("soundHeld", out var hold) && hold.GetBoolean();
            if (disconnected) soundMode = "off";
            string modeName = Array.Find(Modes, m => m.Id == soundMode).Name ?? "Off";
            string snd = soundMode == "off" ? "" : soundHeld ? " - sound paused" : $" - {modeName}";
            bool bypass = r.TryGetProperty("bypass", out var bp) && bp.GetBoolean();
            dirty = r.TryGetProperty("preview", out var preview) && preview.GetBoolean();
            protectedDraft = dirty && r.TryGetProperty("protectedDraft", out var heldDraft) && heldDraft.GetBoolean();
            bool effectsOff = r.TryGetProperty("effectsOff", out var disabled) && disabled.GetBoolean();
            miniAvailable = r.TryGetProperty("miniAvailable", out var mini) && mini.GetBoolean();
            measuring = (r.TryGetProperty("voiceMeasuring", out var vm) && vm.GetBoolean()) ||
                             (r.TryGetProperty("levelMeasuring", out var lm) && lm.GetBoolean());
            menuStatus = cable ? !confirmed ? "Cable waiting" : isMuted ? "Cable muted" : "Cable live" :
                disconnected ? "Mic effects off" : recovering ? "Mic reconnecting" : !micConnected ? "Mic unavailable" :
                isMuted ? "Mic muted" : measuring ? "Measuring" : bypass ? "Effects bypassed" :
                effectsOff ? "Mic effects off" : "Mic unmuted";
            presetEnabled = micConnected && !cable && !recovering && !bypass && !measuring && presets.Length > 0
                         && (!r.TryGetProperty("presetReady", out var ready) || ready.GetBoolean());
            monitorEnabled = monitorOn || (!measuring && (disconnected && !cable || confirmed));
            nextIcon = !micConnected || !confirmed ? offline :
                       isMuted ? (running ? mutedMon : muted) : (running ? liveMon : live);
            if (!micConnected || cable || bypass || effectsOff || disconnected || recovering) gain = null;
            var level = gain != null ? " · " + gain : "";
            var preset = !effectsOff && presetEnabled && !string.IsNullOrWhiteSpace(activePreset) && !dirty
                ? " · " + activePreset.Replace('\n', ' ').Replace('\r', ' ').Replace('\t', ' ') : "";
            nextTip = Trim($"{Title} · {menuStatus}{level}{(dirty ? " · " + DraftLabel : "")}{lat}{snd}{preset}");
            lastPing = bytes;
            UpdateIcon();
            if (!hotkeyReported)
            {
                // A failed status POST must not unregister a working shortcut.
                bool reported = await Report(wanted, hotkeyRegistered);
                if (version == refreshVersion) hotkeyReported = reported;
            }
        }
        catch
        {
            if (closed || version != refreshVersion) return;
            if (lastPing != null) CancelMenu();
            lastPing = null;
            revision = gain = null;
            menuStatus = "Reconnecting…";
            cable = confirmed = micConnected = presetEnabled = monitorEnabled = soundEnabled = monitorOn = isMuted = false;
            nextIcon = offline;
            nextTip = $"{Title} - engine unavailable";
            UpdateIcon();
        }
        finally { if (version == refreshVersion) busy = false; }
    }

    void UpdateIcon()
    {
        if (closed || nextIcon == null) return;
        if (!ReferenceEquals(icon.Icon, nextIcon)) icon.Icon = nextIcon;
        if (icon.Text != nextTip) icon.Text = nextTip;
    }

    // The engine's answer, or null when it couldn't be reached.
    async Task<string> Post(string path, string json, bool refresh = true)
    {
        string answer = null;
        try
        {
            using var content = new StringContent(json, Encoding.UTF8, "application/json");
            using var response = await http.PostAsync(path, content);
            string body = await response.Content.ReadAsStringAsync();
            if (response.IsSuccessStatusCode) answer = body;
            else if (path != "api/mixer")
            {
                using var failure = JsonDocument.Parse(body);
                string reason = failure.RootElement.GetProperty("error").GetString();
                if (production && !closed) icon.ShowBalloonTip(5000, Title, reason ?? "Command failed.", ToolTipIcon.Warning);
            }
        }
        catch
        {
            if (!closed && path != "api/mixer") Flash("Controller unavailable", true);
        }
        if (refresh) await Refresh(afterCommand: true);
        return answer;
    }

    // Tell the engine whether Windows gave us the shortcut (another app may own it); Settings shows it.
    async Task<bool> Report(string combo, bool ok)
    {
        try
        {
            using var content = new StringContent(JsonSerializer.Serialize(new { combo, ok }), Encoding.UTF8, "application/json");
            using var response = await http.PostAsync("api/hotkey/status", content);
            return response.IsSuccessStatusCode;
        }
        catch { return false; }
    }

    static string Trim(string s) => s.Length <= 63 ? s :
        s[..(char.IsHighSurrogate(s[61]) ? 61 : 62)].TrimEnd() + "…";

    // A microphone glyph, drawn at runtime: no icon files to ship.
    static Icon Draw(Color c, bool dot, bool slash = false)
    {
        using var bmp = new Bitmap(32, 32);
        using (var g = Graphics.FromImage(bmp))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            // A dark keyline keeps the white glyph legible on light taskbars.
            using var edge = new Pen(Color.FromArgb(218, 18, 23, 25), 5.6f) { StartCap = LineCap.Round, EndCap = LineCap.Round };
            using var pen = new Pen(c, 2.6f) { StartCap = LineCap.Round, EndCap = LineCap.Round };
            using var fill = new SolidBrush(c);
            using var body = new GraphicsPath();
            body.AddArc(11, 3, 10, 10, 180, 180);
            body.AddArc(11, 10, 10, 10, 0, 180);
            body.CloseFigure();
            g.DrawPath(edge, body);
            g.DrawArc(edge, 6.5f, 6, 19, 19, 0, 180);
            g.DrawLine(edge, 16, 25, 16, 29);
            g.DrawLine(edge, 11, 29.5f, 21, 29.5f);
            g.FillPath(fill, body);
            g.DrawArc(pen, 6.5f, 6, 19, 19, 0, 180);
            g.DrawLine(pen, 16, 25, 16, 29);
            g.DrawLine(pen, 11, 29.5f, 21, 29.5f);
            if (slash) { g.DrawLine(edge, 3, 4, 28, 27); g.DrawLine(pen, 3, 4, 28, 27); }
            if (dot)
            {
                using var green = new SolidBrush(Color.FromArgb(0, 234, 149));
                g.FillEllipse(green, 21, 0, 11, 11);
            }
        }
        IntPtr handle = bmp.GetHicon();
        try { using var borrowed = Icon.FromHandle(handle); return (Icon)borrowed.Clone(); }
        finally { Win.DestroyIcon(handle); }
    }

    void RetirePopup()
    {
        if (closed) return;
        Environment.ExitCode = PumpGuard.PopupExit;
        Quit();  // release our icon and shortcut normally while the UI still responds
    }

    public void Quit() => ui.Post(_ =>
    {
        if (closed) return;
        closed = true;
        CancelMenu();
        Application.ExitThread();
    }, null);

    public void Dispose()
    {
        closed = true; CancelMenu();
        StopMenuAccess();
        poll.Stop(); watch.Stop(); icon.Visible = false;
        hotkeys?.Dispose(); osd.Dispose();
        icon.Dispose(); http.Dispose(); poll.Dispose(); watch.Dispose();
        live.Dispose(); muted.Dispose(); liveMon.Dispose(); mutedMon.Dispose(); offline.Dispose();
        pump?.Dispose();
    }
}

// A hidden window that owns the global shortcut: Windows posts WM_HOTKEY to it from any app.
sealed class HotkeyWindow : NativeWindow, IDisposable
{
    const int WM_HOTKEY = 0x0312, Id = 1;
    readonly Action pressed;
    bool registered;

    public HotkeyWindow(Action pressed) { this.pressed = pressed; CreateHandle(new CreateParams()); }

    // "ctrl+alt+m" -> registered with Windows. False when the text isn't a shortcut or another app owns it.
    public bool Set(string combo)
    {
        if (registered) { Win.UnregisterHotKey(Handle, Id); registered = false; }
        if (string.IsNullOrEmpty(combo)) return true;
        uint mods = 0x4000;  // MOD_NOREPEAT: holding the keys down doesn't toggle over and over
        uint key = 0;
        foreach (var part in combo.Split('+'))
        {
            switch (part)
            {
                case "alt": mods |= 1; break;
                case "ctrl": mods |= 2; break;
                case "shift": mods |= 4; break;
                case "win": mods |= 8; break;
                default: key = Key(part); break;
            }
        }
        if (key == 0 || (mods & 0xF) == 0) return false;
        registered = Win.RegisterHotKey(Handle, Id, mods, key);
        return registered;
    }

    static uint Key(string k)
    {
        if (k.Length == 1 && k[0] >= 'a' && k[0] <= 'z') return (uint)(0x41 + k[0] - 'a');
        if (k.Length == 1 && k[0] >= '0' && k[0] <= '9') return (uint)(0x30 + k[0] - '0');
        if (k.Length >= 2 && k[0] == 'f' && int.TryParse(k[1..], out int n) && n >= 1 && n <= 24) return (uint)(0x70 + n - 1);
        return k switch { "pause" => 0x13u, "scrolllock" => 0x91u, "insert" => 0x2Du, "home" => 0x24u, "end" => 0x23u, "pageup" => 0x21u, "pagedown" => 0x22u, _ => 0u };
    }

    public static string Pretty(string combo)
    {
        var parts = combo.Split('+');
        for (int i = 0; i < parts.Length; i++)
            parts[i] = parts[i] switch
            {
                "ctrl" => "Ctrl", "alt" => "Alt", "shift" => "Shift", "win" => "Win", "pageup" => "PgUp", "pagedown" => "PgDn",
                "scrolllock" => "ScrLk", var k => char.ToUpperInvariant(k[0]) + k[1..],
            };
        return string.Join("+", parts);
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WM_HOTKEY) { try { pressed(); } catch { } }
        base.WndProc(ref m);
    }

    public void Dispose() { if (registered) Win.UnregisterHotKey(Handle, Id); DestroyHandle(); }
}

// "Mic muted" / "Mic live": a small label near the bottom of the screen for a second. It never takes the
// focus and clicks go straight through it, so it can't get in the way of a game or a call.
sealed class Osd : Form
{
    readonly System.Windows.Forms.Timer hide = new() { Interval = 1400 };
    string text = "";
    bool red;

    public Osd()
    {
        FormBorderStyle = FormBorderStyle.None; ShowInTaskbar = false; TopMost = true; StartPosition = FormStartPosition.Manual;
        BackColor = Color.FromArgb(19, 19, 19); Opacity = 0.95; DoubleBuffered = true;
        hide.Tick += (_, _) => { hide.Stop(); Hide(); };
    }

    protected override bool ShowWithoutActivation => true;
    protected override CreateParams CreateParams
    {
        get { var p = base.CreateParams; p.ExStyle |= 0x08000000 | 0x80 | 0x8 | 0x20; return p; }  // no-activate, tool window, topmost, click-through
    }

    public void Flash(string message, bool isRed)
    {
        text = message; red = isRed;
        float s = DeviceDpi / 96f;
        using var font = new Font("Segoe UI", 11f);
        int w = (int)(TextRenderer.MeasureText(text, font).Width + 58 * s), h = (int)(44 * s);
        var area = Screen.PrimaryScreen?.WorkingArea ?? new Rectangle(0, 0, 1280, 720);
        Bounds = new Rectangle(area.Left + (area.Width - w) / 2, area.Bottom - h - (int)(48 * s), w, h);
        using var path = new GraphicsPath();
        path.AddArc(0, 0, h, h, 90, 180); path.AddArc(w - h, 0, h, h, 270, 180); path.CloseFigure();
        Region = new Region(path);
        Invalidate();
        if (!Visible) Show();
        hide.Stop(); hide.Start();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        float s = DeviceDpi / 96f;
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        using var dot = new SolidBrush(red ? Color.FromArgb(255, 38, 67) : Color.FromArgb(0, 234, 149));
        g.FillEllipse(dot, 20 * s, Height / 2f - 5 * s, 10 * s, 10 * s);
        using var font = new Font("Segoe UI", 11f);
        TextRenderer.DrawText(g, text, font, new Rectangle((int)(38 * s), 0, Width - (int)(38 * s), Height), Color.White,
            TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.SingleLine);
    }

    protected override void Dispose(bool disposing) { if (disposing) hide.Dispose(); base.Dispose(disposing); }
}

static class Win
{
    public const int SW_HIDE = 0;
    [DllImport("user32.dll")] public static extern bool RegisterHotKey(IntPtr h, int id, uint modifiers, uint key);
    [DllImport("user32.dll")] public static extern bool UnregisterHotKey(IntPtr h, int id);
    [DllImport("user32.dll")] public static extern bool DestroyIcon(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string className, string title);

    static bool IsBrowser(IntPtr h)
    {
        var name = new StringBuilder(64);
        return GetClassName(h, name, name.Capacity) > 0 && name.ToString().StartsWith("Chrome_WidgetWin", StringComparison.Ordinal);
    }

    public static bool IsApp(IntPtr h, string title)
    {
        if (h == IntPtr.Zero || !IsBrowser(h)) return false;
        var text = new StringBuilder(title.Length + 2);
        return GetWindowText(h, text, text.Capacity) == title.Length && text.ToString() == title;
    }

    // The Chrome/Edge "app" window showing the page titled "Mic Control" (hidden ones included).
    public static IntPtr FindApp(string title)
    {
        // Ask Windows for exact title matches. The WPF host has the same
        // title, so verify the class before touching any matching window.
        IntPtr after = IntPtr.Zero;
        for (int count = 0; count < 32; count++)
        {
            IntPtr w = FindWindowEx(IntPtr.Zero, after, null, title);
            if (w == IntPtr.Zero || w == after) break;
            if (IsApp(w, title)) return w;
            after = w;
        }
        return IntPtr.Zero;
    }
}
