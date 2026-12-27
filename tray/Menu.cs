using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace MicTray;

sealed partial class Tray
{
    // Machine-generated command IDs are independent of the captions, even if a
    // saved preset contains Unicode, an ampersand, a tab or the word "Quit".
    static string Caption(string value) =>
        new string(value.Select(c => char.IsControl(c) ? ' ' : c).ToArray()).Replace("&", "&&");

    void Flash(string message, bool red)
    {
        if (production && !closed) osd.Flash(message, red);
    }

    sealed record MenuRequest(Point Point, Action<IntPtr> WhenReady, bool FromDesktop, long Start);
    MenuRequest reopen;

    void CancelMenu()
    {
        reopen = null;
        popup?.Cancel();
    }

    void QueueMenu(Point point, Action<IntPtr> onReady = null, bool fromDesktop = false, long received = 0)
    {
        if (closed || quitting) return;
        long started = received != 0 ? received : Stopwatch.GetTimestamp();
        counters?.Input(fromDesktop);
        DispatchMenu(new MenuRequest(point, onReady, fromDesktop, started));
    }

    void DispatchMenu(MenuRequest request)
    {
        if (closed || quitting) return;
        if (confirming)
        {
            // The normal modal message pump is healthy even when another
            // application covers the confirmation. Do not open a second menu.
            var pending = prompt;
            ui.Post(_ =>
            {
                if (closed || pending == null || prompt != pending) return;
                pending.Restore();
                Flash("Review the quit confirmation", false);
            }, null);
            return;
        }
        if (popup != null)
        {
            // Coalesce a burst while the first popup is still opening. A
            // second click must never cancel a menu the user hasn't seen.
            // During dismissal keep only the most recent request to reopen.
            if (popup.Closing) reopen = request;
            else if (popup.FromDesktop != request.FromDesktop)
            {
                // Switching between a title button and Explorer should open
                // the menu at the new location with one click.
                reopen = request;
                popup.Cancel();
            }
            else if (popup.Displayed) popup.Cancel();
            return;
        }
        var (point, onReady, fromDesktop, started) = request;
        var session = popup = new TrayPopup(fromDesktop);
        // Finish handling the shell notification before opening the menu.
        ui.Post(async state =>
        {
            MenuEntry selected = null;
            counters?.Begin(fromDesktop);
            try
            {
                if (closed) return;
                var entries = MenuSnapshot();
                var action = session.Show(point, entries, owner =>
                {
                    counters?.Ready(fromDesktop, started);
                    onReady?.Invoke(owner);
                });
                if (lastPing == null || Environment.TickCount64 - refreshedAt >= 1500) _ = Refresh();
                selected = await action;
            }
            catch
            {
                counters?.Error(fromDesktop);
                Flash("Menu unavailable. Left-click to open.", true);
            }
            finally
            {
                counters?.End(fromDesktop);
                popup = null;
                var next = reopen;
                reopen = null;
                if (selected == null && next != null && Stopwatch.GetElapsedTime(next.Start).TotalMilliseconds < 1200)
                    DispatchMenu(next);
                UpdateIcon();
            }
            if (!closed && !quitting && selected?.Run != null)
            {
                try { await selected.Run(); }
                catch { Flash("Action not confirmed", true); }
            }
        }, null);
    }

    bool Matches(string expected)
    {
        if (!closed && !quitting && lastPing != null && revision == expected) return true;
        Flash("Settings changed. Reopen the menu.", true);
        return false;
    }

    MenuEntry[] MenuSnapshot()
    {
        // Capture what was displayed. No dynamic text or command updates while
        // navigating the menu. A click to mute can never become an unmute.
        bool fresh = lastPing != null && Environment.TickCount64 - refreshedAt < 6000;
        bool muteTarget = unmuting || !isMuted;
        bool stop = monitorOn;
        string version = revision;
        string source = cable ? "cable" : disconnected ? "preview" : "mic";
        string status = fresh ? menuStatus : refreshedAt == 0 ? "Connecting…" : "Reconnecting…";
        if (!fresh) status += "   ·   Reopen to refresh";
        if (fresh && gain != null) status += "   ·   " + gain;
        if (fresh && dirty) status += "   ·   " + DraftLabel;
        string mute = !fresh || !micConnected ? "Mute unavailable" :
                      !confirmed && isMuted ? (cable ? "Cable mute pending" : "Mute unconfirmed") :
                      (muteTarget ? "&Mute " : "Un&mute ") + (cable ? "cable only" : "mic");
        if (hotkeyRegistered && hotkey.Length != 0 && CanMute) mute += "\t" + HotkeyWindow.Pretty(hotkey);
        string monitor = !fresh ? "Monitor unavailable" :
            stop ? (monitorRunning ? "Stop &listening" : "Stop &listening (waiting)") :
            cable ? "Monitor &cable" : disconnected ? "Preview in &headphones" : "Monitor in &headphones";
        var rows = new List<MenuEntry>
        {
            new("&Open Mic Control", () => OpenWindow(), Default: true),
            new(status, Enabled: false),
            MenuEntry.Separator,
            new(mute, () => muteTarget || Matches(version) ? ChangeMute(muteTarget, version) : Task.CompletedTask,
                fresh && CanMute && (!muting || unmuting)),
            new(monitor, () => SwitchMonitor(stop, source, version), fresh && monitorEnabled && !monitorBusy, stop && fresh),
            new("&Voice check…", () => OpenWindow("voice-check"), native || !production),
        };
        if (presets.Length != 0)
        {
            var items = new List<MenuEntry>(presets.Length + 1);
            bool saved = false;
            foreach (var p in presets)
            {
                if (!p.Builtin && !saved)
                {
                    saved = true;
                    if (items.Count > 0) items.Add(MenuEntry.Separator);
                }
                items.Add(new(Caption(p.Name), () => UsePreset(p, version), Checked: activePreset == p.Name));
            }
            string label = !presetEnabled || activePreset == null ? "Voice &preset" : "Voice &preset   ·   " + Caption(activePreset);
            rows.Add(new(label, Enabled: fresh && presetEnabled && !switchingPreset, Children: items.ToArray()));
        }
        if (soundEnabled)
        {
            var items = Modes.Select(m => new MenuEntry(m.Name, () => Sound(m.Id, version), Checked: m.Id == soundMode));
            string name = Array.Find(Modes, m => m.Id == soundMode).Name ?? "Off";
            rows.Add(new((soundHeld ? "&Sound paused" : "&Sound mode") + "   ·   " + name,
                Enabled: fresh && !disconnected && !switchingMode, Children: items.ToArray()));
        }
        if (miniAvailable) rows.Insert(1, new("M&ini controls", () => OpenWindow("mini")));
        rows.Add(MenuEntry.Separator);
        rows.Add(new(cable ? "Stop Rust Live and &quit" : disconnected ? "&Quit Mic Control" : "&Quit and keep saved sound",
            () => RequestQuit(false, version), fresh && !measuring));
        if (fresh && !disconnected) rows.Add(new("&Disconnect and quit…", () => RequestQuit(true, version), !measuring));
        return rows.ToArray();
    }

    async Task SwitchMonitor(bool stop, string source, string expected)
    {
        if (monitorBusy || !monitorEnabled || !Matches(expected)) return;
        monitorBusy = true;
        try
        {
            string json = stop ? JsonSerializer.Serialize(new { on = false, expectedRevision = expected }) :
                JsonSerializer.Serialize(new { on = true, source, expectedRevision = expected });
            await Post("api/monitor", json);
        }
        finally { monitorBusy = false; }
    }

    async Task UsePreset(Preset preset, string expected)
    {
        if (switchingPreset || !presetEnabled || !Matches(expected)) return;
        switchingPreset = true;
        try
        {
            string json = JsonSerializer.Serialize(new { name = preset.Name, builtin = preset.Builtin, expectedRevision = expected });
            if (await Post("api/presets/use", json) != null) Flash(preset.Name, false);
        }
        finally { switchingPreset = false; }
    }

    async Task Sound(string mode, string expected)
    {
        if (switchingMode || !soundEnabled || disconnected || !Matches(expected)) return;
        switchingMode = true;
        try { await Post("api/sound", JsonSerializer.Serialize(new { mode, expectedRevision = expected })); }
        finally { switchingMode = false; }
    }
}
