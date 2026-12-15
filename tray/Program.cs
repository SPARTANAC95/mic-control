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
    readonly ToolStripMenuItem muteItem, monitorItem, soundMenu, quitItem, disconnectItem;
    static readonly (string Id, string Name)[] Modes =
        { ("off", "Off"), ("movie", "Movie"), ("night", "Night"), ("game", "Game"), ("competitive", "Competitive"), ("voice", "Voice"), ("music", "Music") };
    readonly SynchronizationContext ui;
    Icon live, muted, liveMon, mutedMon;
    bool isMuted, monitorOn, busy, disconnected, quitting;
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

        var menu = new ContextMenuStrip { ShowImageMargin = false };
        menu.Items.Add(new ToolStripMenuItem("Open Mic Control", null, (_, _) => ShowWindow()) { Font = new Font(menu.Font, FontStyle.Bold) });
        muteItem = new ToolStripMenuItem("Mute mic", null, async (_, _) => await Post("api/mixer", $"{{\"micMute\":{(!isMuted).ToString().ToLower()}}}"));
        monitorItem = new ToolStripMenuItem("Monitor (hear yourself)", null, async (_, _) => await Post("api/monitor", $"{{\"on\":{(!monitorOn).ToString().ToLower()}}}"));
        menu.Items.Add(muteItem);
        menu.Items.Add(monitorItem);
        // what you hear: the Sound modes on your outputs
        soundMenu = new ToolStripMenuItem("Sound mode");
        foreach (var (id, name) in Modes)
            soundMenu.DropDownItems.Add(new ToolStripMenuItem(name, null, async (_, _) => await Post("api/sound", $"{{\"mode\":\"{id}\"}}")) { Tag = id });
        menu.Items.Add(soundMenu);
        menu.Items.Add(new ToolStripSeparator());
        quitItem = new ToolStripMenuItem("Quit and keep saved sound", null, async (_, _) => await RequestQuit(false));
        disconnectItem = new ToolStripMenuItem("Disconnect and quit...", null, async (_, _) => await RequestQuit(true));
        menu.Items.Add(quitItem);
        menu.Items.Add(disconnectItem);

        hotkeys = new HotkeyWindow(async () =>
        {
            if (disconnected) { osd.Flash("Disconnected. Mute unavailable", true); return; }
            string answer = await Post("api/mixer", "{\"micMute\":\"toggle\"}");
            if (answer == null) { osd.Flash("Mic Control isn't answering", true); return; }
            try
            {
                using var doc = JsonDocument.Parse(answer);
                if (doc.RootElement.GetProperty("apo").GetProperty("detached").GetBoolean())
                {
                    osd.Flash("Disconnected. Mute unavailable", true);
                    return;
                }
                bool nowMuted = doc.RootElement.GetProperty("current").GetProperty("mute").GetBoolean();
                osd.Flash(nowMuted ? "Mic muted" : "Mic live", nowMuted);
            }
            catch { }
        });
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

    async Task RequestQuit(bool disconnect)
    {
        if (quitting) return;
        quitting = true;
        try
        {
            if (disconnect && MessageBox.Show(
                "This turns off mic processing, Sound modes and Mic Control's mute. Other apps may hear your raw inputs. " +
                "Mute in your call or on your device first.\n\nSaved settings stay available. Use Settings > Reconnect to turn processing back on.\n\nDisconnect and quit?",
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

    async Task Refresh()
    {
        if (busy) return;
        busy = true;
        try
        {
            using var doc = JsonDocument.Parse(await http.GetStringAsync("api/ping"));
            var r = doc.RootElement;
            disconnected = r.TryGetProperty("detached", out var off) && off.GetBoolean();
            quitItem.Text = disconnected ? "Quit (already disconnected)" : "Quit and keep saved sound";
            disconnectItem.Visible = !disconnected;
            muteItem.Enabled = soundMenu.Enabled = !disconnected;
            isMuted = !disconnected && r.TryGetProperty("muted", out var m) && m.GetBoolean();
            var mon = r.GetProperty("monitor");
            monitorOn = mon.GetProperty("on").GetBoolean();
            string lat = "";
            if (monitorOn && mon.GetProperty("status").TryGetProperty("latencyMs", out var l)) lat = $" · monitor {Math.Round(l.GetDouble())} ms";
            soundMode = r.TryGetProperty("soundMode", out var sm) ? sm.GetString() ?? "off" : "off";
            string wanted = r.TryGetProperty("muteHotkey", out var hk) ? hk.GetString() ?? "" : "";
            if (wanted != hotkey || !hotkeyReported)
            {
                hotkey = wanted;
                bool ok = hotkeys.Set(wanted);
                muteItem.ShortcutKeyDisplayString = ok && wanted != "" ? HotkeyWindow.Pretty(wanted) : "";
                hotkeyReported = await Report(wanted, ok);
            }
            string modeName = Array.Find(Modes, m => m.Id == soundMode).Name ?? "Off";
            foreach (ToolStripMenuItem item in soundMenu.DropDownItems) item.Checked = (string)item.Tag! == soundMode;
            soundMenu.Text = $"Sound mode: {modeName}";
            string snd = soundMode == "off" ? "" : $" · {modeName}";
            icon.Icon = isMuted ? (monitorOn ? mutedMon : muted) : (monitorOn ? liveMon : live);
            icon.Text = Trim($"{Title} · {(isMuted ? "mic muted" : "live")}{snd}{lat}");
            if (disconnected) { icon.Text = Title + " - processing and mute disconnected"; soundMenu.Text = "Sound modes off"; }
            muteItem.Checked = isMuted;
            monitorItem.Checked = monitorOn;
        }
        catch { icon.Text = $"{Title} · starting..."; }
        finally { busy = false; }
    }

    // The engine's answer, or null when it couldn't be reached.
    async Task<string> Post(string path, string json)
    {
        string answer = null;
        try
        {
            using var content = new StringContent(json, Encoding.UTF8, "application/json");
            using var response = await http.PostAsync(path, content);
            response.EnsureSuccessStatusCode();
            answer = await response.Content.ReadAsStringAsync();
        }
        catch { icon.Text = $"{Title} · could not reach the engine"; }
        await Refresh();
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
