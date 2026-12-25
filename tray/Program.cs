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
using System.Drawing;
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
        int port = 47820;
        int i = Array.IndexOf(args, "--port");
        if (i >= 0 && i + 1 < args.Length) int.TryParse(args[i + 1], out port);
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

sealed class Tray : IDisposable
{
    const string Title = "Mic Control";
    readonly NotifyIcon icon;
    readonly HttpClient http;
    readonly System.Windows.Forms.Timer poll, watch;
    readonly ToolStripMenuItem muteItem, monitorItem, presetMenu, soundMenu, quitItem, disconnectItem;
    string presetList = "";
    static readonly (string Id, string Name)[] Modes =
        { ("off", "Off"), ("movie", "Movie"), ("night", "Night"), ("game", "Game"), ("competitive", "Competitive"), ("voice", "Voice"), ("music", "Music") };
    readonly SynchronizationContext ui;
    Icon live, muted, liveMon, mutedMon;
    bool isMuted, monitorOn, busy, disconnected, quitting, micConnected, muting, cable, confirmed;
    int refreshVersion;
    string soundMode = "off";
    IntPtr hiddenWindow;
    readonly HotkeyWindow hotkeys;
    readonly Osd osd = new();
    string hotkey = "";     // the shortcut the engine wants, e.g. "ctrl+alt+m" ("" = none)
    bool hotkeyReported;

    public Tray(int port)
    {
        ui = SynchronizationContext.Current ?? new WindowsFormsSynchronizationContext();
        http = new HttpClient { BaseAddress = new Uri($"http://127.0.0.1:{port}/"), Timeout = TimeSpan.FromSeconds(3) };
        http.DefaultRequestHeaders.Add("X-Mic-Control", "1");
        live = Draw(Color.White, false); muted = Draw(Color.FromArgb(255, 38, 67), false);
        liveMon = Draw(Color.White, true); mutedMon = Draw(Color.FromArgb(255, 38, 67), true);

        var menu = new ContextMenuStrip { ShowImageMargin = false, ShowCheckMargin = true };
        menu.Items.Add(new ToolStripMenuItem("Open Mic Control", null, (_, _) => ShowWindow()) { Font = new Font(menu.Font, FontStyle.Bold) });
        muteItem = new ToolStripMenuItem("Mute mic", null, async (_, _) => await ChangeMute(false));
        monitorItem = new ToolStripMenuItem("Monitor mic", null, async (_, _) => {
            string source = cable ? "cable" : disconnected ? "preview" : "mic";
            await Post("api/monitor", monitorOn ? "{\"on\":false}" : JsonSerializer.Serialize(new { on = true, source }));
        });
        muteItem.Enabled = monitorItem.Enabled = false;
        menu.Items.Add(muteItem);
        menu.Items.Add(monitorItem);
        // your voice presets: switch in the middle of a game, the engine keeps your boost
        presetMenu = new ToolStripMenuItem("Voice preset") { Enabled = false };
        menu.Items.Add(presetMenu);
        // what you hear: the Sound modes on your outputs
        soundMenu = new ToolStripMenuItem("Sound mode") { Enabled = false, Available = false };
        foreach (var (id, name) in Modes)
            soundMenu.DropDownItems.Add(new ToolStripMenuItem(name, null, async (_, _) => await Post("api/sound", $"{{\"mode\":\"{id}\"}}")) { Tag = id });
        menu.Items.Add(soundMenu);
        menu.Items.Add(new ToolStripSeparator());
        quitItem = new ToolStripMenuItem("Quit and keep saved sound", null, async (_, _) => await RequestQuit(false));
        disconnectItem = new ToolStripMenuItem("Disconnect and quit...", null, async (_, _) => await RequestQuit(true));
        menu.Items.Add(quitItem);
        menu.Items.Add(disconnectItem);

        hotkeys = new HotkeyWindow(async () => await ChangeMute(true));
        icon = new NotifyIcon { Icon = live, Text = Title, Visible = true, ContextMenuStrip = menu };
        icon.MouseClick += (_, e) => { if (e.Button == MouseButtons.Left) ShowWindow(); };

        poll = new System.Windows.Forms.Timer { Interval = 2000 };
        poll.Tick += async (_, _) => await Refresh();
        poll.Start();
        _ = Refresh();
        // minimize = into the tray: hide the minimized app window so it leaves the taskbar
        watch = new System.Windows.Forms.Timer { Interval = 400 };
        watch.Tick += (_, _) =>
        {
            IntPtr w = Win.FindApp(Title);
            if (w != IntPtr.Zero && Win.IsIconic(w) && Win.IsWindowVisible(w)) { Win.ShowWindow(w, Win.SW_HIDE); hiddenWindow = w; }
        };
        watch.Start();
    }

    async Task ChangeMute(bool shortcut)
    {
        if (muting || quitting) return;
        if (!micConnected) { osd.Flash("Mute unavailable. Check Settings", true); return; }
        muting = true;
        muteItem.Enabled = false;
        try
        {
            // The shortcut toggles the engine's current state. A click obeys the label the user saw.
            var command = shortcut ? "{\"micMute\":\"toggle\"}" : JsonSerializer.Serialize(new { micMute = !isMuted });
            var answer = await Post("api/mixer", command);
            if (answer == null) { osd.Flash("Mute change unconfirmed", true); return; }
            using var doc = JsonDocument.Parse(answer);
            if (doc.RootElement.TryGetProperty("live", out var engine) && engine.GetProperty("active").GetBoolean())
            {
                bool wanted = doc.RootElement.GetProperty("current").GetProperty("mute").GetBoolean();
                // Wait for the audio thread to acknowledge the mute, not just the settings write.
                for (int attempt = 0; attempt < 6 && cable && (!confirmed || isMuted != wanted); ++attempt)
                {
                    await Task.Delay(90);
                    await Refresh(afterCommand: true);
                }
                if (cable && confirmed && isMuted == wanted)
                    osd.Flash(wanted ? "Cable muted" : "Cable unmuted", wanted);
                else osd.Flash("Cable mute unconfirmed", true);
                return;
            }
            var apo = doc.RootElement.GetProperty("apo");
            if (apo.GetProperty("detached").GetBoolean() || !apo.GetProperty("micConnected").GetBoolean())
            {
                osd.Flash("Mute unavailable. Check Settings", true);
                return;
            }
            bool nowMuted = doc.RootElement.GetProperty("current").GetProperty("mute").GetBoolean();
            if (!micConnected || isMuted != nowMuted) osd.Flash("Mute change unconfirmed", true);
            else osd.Flash(nowMuted ? "Mic muted" : "Mic unmuted", nowMuted);
        }
        catch { osd.Flash("Mute change unconfirmed", true); }
        finally { muting = false; muteItem.Enabled = micConnected; }
    }

    async Task RequestQuit(bool disconnect)
    {
        if (quitting) return;
        quitting = true;
        try
        {
            if (disconnect && MessageBox.Show(
                "This turns off Windows processing and Mic Control's mute. Other apps may hear your raw inputs. " +
                "Mute in your call or on your device first.\n\nYour sound and presets are kept. Opening Mic Control again turns everything back on.\n\nDisconnect and quit?",
                Title, MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;

            using var content = new StringContent("{}", Encoding.UTF8, "application/json");
            using var reply = await http.PostAsync(disconnect ? "api/disconnect-and-quit" : "api/quit", content);
            reply.EnsureSuccessStatusCode();
            using var body = JsonDocument.Parse(await reply.Content.ReadAsStringAsync());
            if (!body.RootElement.GetProperty("ok").GetBoolean()) throw new InvalidOperationException();
            Quit();
        }
        catch
        {
            icon.ShowBalloonTip(5000, Title, "Quit was not confirmed. Check the connection in Settings.", ToolTipIcon.Warning);
        }
        finally { quitting = false; }
    }

    void ShowWindow()
    {
        IntPtr w = hiddenWindow != IntPtr.Zero && Win.IsWindow(hiddenWindow) ? hiddenWindow : Win.FindApp(Title);
        hiddenWindow = IntPtr.Zero;
        if (w != IntPtr.Zero)
        {
            Win.ShowWindow(w, Win.SW_SHOW);
            Win.ShowWindow(w, Win.SW_RESTORE);
            Win.SetForegroundWindow(w);
        }
        else _ = Post("api/open-window", "{}");
    }

    void ShowPresets(JsonElement r)
    {
        if (!r.TryGetProperty("voicePresets", out var list) || list.ValueKind != JsonValueKind.Array) { presetMenu.Enabled = false; return; }
        string active = r.TryGetProperty("voicePreset", out var a) && a.ValueKind == JsonValueKind.String ? a.GetString() : null;
        string raw = list.GetRawText();
        if (raw != presetList && !presetMenu.DropDown.Visible)
        {
            presetList = raw;
            while (presetMenu.DropDownItems.Count > 0) presetMenu.DropDownItems[0].Dispose();
            bool saved = false;
            foreach (var p in list.EnumerateArray())
            {
                string name = p.GetProperty("name").GetString();
                bool builtin = p.GetProperty("builtin").GetBoolean();
                if (!builtin && !saved) { saved = true; presetMenu.DropDownItems.Add(new ToolStripSeparator()); }
                // "&" would turn into an underlined shortcut letter
                presetMenu.DropDownItems.Add(new ToolStripMenuItem(name.Replace("&", "&&"), null, async (_, _) =>
                {
                    string answer = await Post("api/presets/use", JsonSerializer.Serialize(new { name, builtin }));
                    if (answer != null) osd.Flash(name, false);
                }) { Tag = name });
            }
        }
        foreach (var item in presetMenu.DropDownItems)
            if (item is ToolStripMenuItem m) m.Checked = (string)m.Tag == active;
        presetMenu.Enabled = micConnected && !cable;
        presetMenu.Text = active == null ? "Voice preset" : "Voice preset: " + active.Replace("&", "&&");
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

    async Task Refresh(bool afterCommand = false)
    {
        if (busy && !afterCommand) return;
        int version = ++refreshVersion;
        busy = true;
        try
        {
            using var doc = JsonDocument.Parse(await http.GetStringAsync("api/ping"));
            if (version != refreshVersion) return; // a newer command overtook this poll
            var r = doc.RootElement;
            disconnected = r.TryGetProperty("detached", out var off) && off.GetBoolean();
            cable = r.TryGetProperty("live", out var engine) && engine.GetProperty("active").GetBoolean();
            confirmed = cable && engine.GetProperty("running").GetBoolean() &&
                        engine.GetProperty("status").TryGetProperty("muted", out var ack) &&
                        ack.GetBoolean() == r.GetProperty("muted").GetBoolean();
            quitItem.Text = cable ? "Stop Rust Live and quit" : disconnected ? "Quit (already disconnected)" : "Quit and keep saved sound";
            disconnectItem.Visible = !disconnected;
            micConnected = cable || (!disconnected && r.TryGetProperty("micConnected", out var connected) && connected.GetBoolean());
            muteItem.Enabled = micConnected && !muting;
            soundMenu.Available = r.TryGetProperty("soundEnabled", out var soundEnabled) && soundEnabled.GetBoolean();
            soundMenu.Enabled = soundMenu.Available && !disconnected;
            isMuted = micConnected && r.TryGetProperty("muted", out var m) && m.GetBoolean();
            var mon = r.GetProperty("monitor");
            monitorOn = mon.GetProperty("on").GetBoolean();
            bool running = monitorOn && mon.GetProperty("running").GetBoolean();
            string lat = running ? " - monitor on" : monitorOn ? " - monitor waiting" : "";
            if (running && mon.GetProperty("status").TryGetProperty("latencyMs", out var l) && l.ValueKind == JsonValueKind.Number) lat = $" · monitor {Math.Round(l.GetDouble())} ms";
            soundMode = r.TryGetProperty("soundMode", out var sm) ? sm.GetString() ?? "off" : "off";
            string wanted = r.TryGetProperty("muteHotkey", out var hk) ? hk.GetString() ?? "" : "";
            bool mustReport = wanted != hotkey || !hotkeyReported;
            bool registered = false;
            if (mustReport)
            {
                hotkey = wanted;
                registered = hotkeys.Set(wanted);
                muteItem.ShortcutKeyDisplayString = registered && wanted != "" ? HotkeyWindow.Pretty(wanted) : "";
                hotkeyReported = false;
            }
            WarnAboutLevel(r);
            ShowPresets(r);
            bool held = r.TryGetProperty("soundHeld", out var hold) && hold.GetBoolean();
            if (disconnected) soundMode = "off";
            string modeName = Array.Find(Modes, m => m.Id == soundMode).Name ?? "Off";
            foreach (ToolStripMenuItem item in soundMenu.DropDownItems) item.Checked = (string)item.Tag! == soundMode;
            soundMenu.Text = disconnected ? "Sound modes off" : held ? $"Sound paused ({modeName})" : $"Sound mode: {modeName}";
            string snd = soundMode == "off" ? "" : held ? " - sound paused" : $" - {modeName}";
            icon.Icon = isMuted && (!cable || confirmed) ? (running ? mutedMon : muted) : (running ? liveMon : live);
            bool bypass = r.TryGetProperty("bypass", out var bp) && bp.GetBoolean();
            string state = cable ? !confirmed ? "Rust Live waiting" : isMuted ? "cable muted" : "cable live" :
                disconnected ? "disconnected" : !micConnected ? "mute unavailable" :
                isMuted ? "mic muted" : bypass ? "effects bypassed" : "mic unmuted";
            icon.Text = Trim($"{Title} - {state}{snd}{lat}");
            muteItem.Text = cable ? confirmed ? "Mute cable only" : "Mute cable only (pending)" : micConnected ? "Mute mic" : "Mute unavailable";
            muteItem.Checked = isMuted && (!cable || confirmed);
            monitorItem.Enabled = monitorOn || (cable ? confirmed : disconnected || micConnected);
            monitorItem.Text = monitorOn ? (running ? "Stop monitor" : "Stop monitor (waiting)") :
                cable ? "Monitor cable" : disconnected ? "Preview mix in headphones" : "Monitor mic";
            monitorItem.Checked = monitorOn;
            if (mustReport)
            {
                bool reported = await Report(wanted, registered);
                if (version == refreshVersion) hotkeyReported = reported;
            }
        }
        catch
        {
            if (version != refreshVersion) return;
            cable = confirmed = micConnected = presetMenu.Enabled = muteItem.Enabled = monitorItem.Enabled = soundMenu.Enabled = false;
            muteItem.Checked = monitorItem.Checked = false;
            muteItem.Text = "Mute unavailable";
            monitorItem.Text = "Monitor unavailable";
            soundMenu.Text = "Sound modes unavailable";
            icon.Icon = live;
            icon.Text = $"{Title} - engine unavailable";
        }
        finally { if (version == refreshVersion) busy = false; }
    }

    // The engine's answer, or null when it couldn't be reached.
    async Task<string> Post(string path, string json)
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
                icon.ShowBalloonTip(5000, Title, reason ?? "Command failed.", ToolTipIcon.Warning);
            }
        }
        catch { icon.Text = $"{Title} · could not reach the engine"; }
        await Refresh(afterCommand: true);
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

    static string Trim(string s) => s.Length > 63 ? s[..63] : s;  // tray tooltips are limited to 63 chars

    // A microphone glyph, drawn at runtime: no icon files to ship.
    static Icon Draw(Color c, bool dot)
    {
        using var bmp = new Bitmap(32, 32);
        using (var g = Graphics.FromImage(bmp))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using var pen = new Pen(c, 2.6f) { StartCap = LineCap.Round, EndCap = LineCap.Round };
            using var fill = new SolidBrush(c);
            using var body = new GraphicsPath();
            body.AddArc(11, 3, 10, 10, 180, 180);
            body.AddArc(11, 10, 10, 10, 0, 180);
            body.CloseFigure();
            g.FillPath(fill, body);
            g.DrawArc(pen, 6.5f, 6, 19, 19, 0, 180);
            g.DrawLine(pen, 16, 25, 16, 29);
            g.DrawLine(pen, 11, 29.5f, 21, 29.5f);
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

    public void Quit() => ui.Post(_ => { icon.Visible = false; Application.ExitThread(); }, null);

    public void Dispose()
    {
        poll.Stop(); watch.Stop(); icon.Visible = false;
        hotkeys.Dispose(); osd.Dispose();
        icon.ContextMenuStrip?.Dispose(); icon.Dispose(); http.Dispose(); poll.Dispose(); watch.Dispose();
        live.Dispose(); muted.Dispose(); liveMon.Dispose(); mutedMon.Dispose();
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
    public const int SW_HIDE = 0, SW_SHOW = 5, SW_RESTORE = 9;
    [DllImport("user32.dll")] public static extern bool RegisterHotKey(IntPtr h, int id, uint modifiers, uint key);
    [DllImport("user32.dll")] public static extern bool UnregisterHotKey(IntPtr h, int id);
    [DllImport("user32.dll")] public static extern bool DestroyIcon(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    delegate bool EnumProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);

    // The Chrome/Edge "app" window showing the page titled "Mic Control" (hidden ones included).
    public static IntPtr FindApp(string title)
    {
        IntPtr found = IntPtr.Zero;
        EnumWindows((h, _) =>
        {
            var t = new StringBuilder(256); GetWindowText(h, t, 256);
            if (t.ToString() != title) return true;
            var c = new StringBuilder(256); GetClassName(h, c, 256);
            if (!c.ToString().StartsWith("Chrome_WidgetWin")) return true;
            found = h;
            return false;
        }, IntPtr.Zero);
        return found;
    }
}
