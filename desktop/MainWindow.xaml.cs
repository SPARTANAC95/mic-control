using System.ComponentModel;
using System.Windows.Automation;
using System.Diagnostics;
using System.Globalization;
using System.Net.Http;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace MicControl;

public partial class MainWindow : Window
{
    private static readonly Brush StopFill=Paint.Brush("#493036"), StartText=Paint.Brush("#092A20");
    private static readonly Brush ReadyFill=Paint.Brush("#203730"), AlertFill=Paint.Brush("#392F25"),
        MutedEdge=Paint.Brush("#74404A"), CardEdge=Paint.Brush("#2C3035");
    private static Brush IndicatorFill(Brush text) => text==Paint.Mint?ReadyFill:text==Paint.Red?StopFill:AlertFill;
    private bool wide;
    private readonly ControlClient api;
    private readonly bool testMode;
    private readonly SemaphoreSlim flight = new(1,1);
    private readonly DispatcherTimer clock = new(DispatcherPriority.Background);
    private CancellationTokenSource? pollRequest;
    private bool foregroundRefresh, pollingForeground, wakePending;
    private JsonElement state, live, monitor, directHealth, voice;
    private bool showStats, watchingMic;
    private string effectDelay="-";
    private bool connected, busy, connecting, closing, tray, muted, quitting;
    private bool Measuring=>state.Flag("voiceMeasuring") || state.Flag("levelMeasuring");
    private string? actionError;
    private DateTime errorUntil;
    private Task<string?>? priorityMute;

    internal MainWindow(bool testing, bool attached, HttpMessageHandler? fixture=null, bool checkOnStart=false,
        bool miniOnStart=false, EventWaitHandle? takeSignal=null)
    {
        testMode=testing;
        this.takeSignal=takeSignal;
        checkRequested=checkOnStart;
        api=new ControlClient(testing,fixture);
        InitializeComponent();
        SelectTab("overview");
        SetupQuickGain();
        foreach(var button in new[]{MuteButton,MiniMute,Listen,MiniListen,LiveButton}) WatchPress(button);
        OverviewTabs.PreviewKeyDown+=(_,e)=>{
            if(e.KeyboardDevice.Modifiers!=ModifierKeys.None || !DirectStatsButton.IsEnabled) return;
            if(e.Key is not (Key.Left or Key.Right or Key.Home or Key.End)) return;
            var tab=e.Key is Key.Left or Key.Home?ToneTab:DirectStatsButton;
            e.Handled=true;
            tab.Focus();
            Signal_Click(tab,new RoutedEventArgs());
        };
        // A title-button press takes focus before Click runs. Intercept it
        // before focus loss can discard a partially typed exact value.
        void ProtectGainEdit(object sender,MouseButtonEventArgs e)
        {
            if(e.ChangedButton is not (MouseButton.Left or MouseButton.Right)) return;
            if(!typingGain || (TryReadGain(GainEntry.Text,out var gain) && gain==SavedGain)) return;
            e.Handled=true;
            GainMessage("Enter to save your edit first   ·   Esc to cancel",Paint.Warm);
        }
        MiniButton.PreviewMouseLeftButtonDown+=ProtectGainEdit;
        TrayMenu.PreviewMouseDown+=ProtectGainEdit;
        MiniTrayMenu.PreviewMouseDown+=ProtectGainEdit;
        Response.EditBand+=OpenBand;
        var bands=new[]{LowCutEdit,BassEdit,MidsEdit,PresenceEdit};
        void LinkBand()
        {
            var selected=bands.FirstOrDefault(b=>b.IsMouseOver)??bands.FirstOrDefault(b=>b.IsKeyboardFocused);
            Response.Highlight(selected?.Tag as string);
        }
        foreach(var button in bands)
        {
            button.MouseEnter+=(_,_)=>LinkBand();
            button.MouseLeave+=(_,_)=>LinkBand();
            button.IsKeyboardFocusedChanged+=(_,_)=>LinkBand();
        }
        SizeChanged += (_,e)=>FitDashboard(e.NewSize);
        Trace.ToolTip="Last 30 seconds. Mint shows local delay (0–100 ms). Blue shows the audio thread (0–100% of one core).";
        Latency.Foreground=Paint.Mint;
        Cpu.Foreground=Paint.Blue;
        clock.Tick += async (_,_)=>await Refresh();
        trayCheckTimer.Tick+=(_,_)=>UpdateTrayCheck();
        Shortcuts.IsVisibleChanged+=(_,_)=>{ if(!Shortcuts.IsVisible) StopTrayCheck(); };
        Closed+=(_,_)=>StopTrayCheck();
        if(!testing)
        {
            Loaded += async (_,_)=>await Connect(!attached);
            Closing += ConfirmClose;
            Closed += async (_,_)=>await DisconnectWindow();
        }
        StateChanged += OnWindowStateChanged;
        PreviewKeyDown += Keys;
        DisableActions();
        if(miniOnStart) EnterMini();
    }

    private void FitDashboard(Size size)
    {
        if(miniMode) return;
        // Interpolate between minimum and default sizes. A single compact
        // breakpoint used to add a scrollbar as the window became taller.
        double height=Math.Clamp((size.Height-650)/158,0,1);
        double width=Math.Clamp((size.Width-925)/255,0,1);
        double V(double small,double large)=>Math.Round(small+(large-small)*height);
        double edge=Math.Round(22+8*width), inset=Math.Round(17+5*width);
        Dashboard.Margin=new Thickness(edge,V(11,23),edge,V(11,21));
        UpperGap.Height=LowerGap.Height=new GridLength(V(10,17));
        MicCard.Padding=EqCard.Padding=EngineCard.Padding=new Thickness(inset,V(10,19),inset,V(11,19));
        HealthCard.Padding=new Thickness(inset,V(9,17),inset,V(9,16));
        DirectStats.Margin=ToneRow.Margin=HealthRow.Margin=new Thickness(0,V(6,14),0,V(6,13));
        Response.MinHeight=V(147,186);
        // Leave space for a quiet-voice recommendation and active peak meter
        // together, even at the minimum height.
        InputSummary.Margin=new Thickness(0,V(2,9),0,V(4,10));
        VoiceInfo.Margin=new Thickness(0,V(2,9),0,0);
        MicLevel.Height=Levels.Height=height>.6?27:7;
        MicLevel.Margin=new Thickness(0,V(3,10),0,0);
        GainPanel.Padding=new Thickness(0,V(4,10),0,V(6,12));
        PhonesRow.Margin=new Thickness(0,V(5,14),0,V(5,14));
        RouteHint.Padding=new Thickness(0,V(7,11),0,0);
        WindowsInput.FontSize=V(18,21);
        MixName.FontSize=Math.Round(27+4*width);
        wide=size.Width>=1070;
        MuteButton.Width=Math.Round(153+42*Math.Clamp((size.Width-925)/145,0,1));
        CheckMic.FontSize=DeviceSettings.FontSize=size.Width>=1010?13.5:12.5;
        DisplayKeyHints();
    }

    private void OnWindowStateChanged(object? sender,EventArgs e)
    {
        bool maximized=WindowState==WindowState.Maximized;
        FrameBorder.Margin=new Thickness(maximized?SystemParameters.WindowResizeBorderThickness.Left+
            SystemParameters.WindowNonClientFrameThickness.Left:0);
        MaxIcon.Data=Geometry.Parse(maximized?"M0,3 H8 V11 H0 Z M3,3 V0 H11 V8 H8":"M0,0 H10 V10 H0 Z");
        if(WindowState==WindowState.Minimized)
        {
            if(Shortcuts.Visibility==Visibility.Visible) CloseShortcuts();
            wakePending=connected;
            if(miniMode) SetMiniPin(false);
            if(tray && connected) Hide();
        }
        else if(wakePending)
        {
            // A taskbar restore can arrive without the tray's Show signal.
            RenderMini();
            Dispatcher.InvokeAsync(()=>{
                if(wakePending && pollRequest==null && WindowState!=WindowState.Minimized) _=Refresh(true);
            },DispatcherPriority.Background);
        }
        Schedule();
    }

    internal void Reveal()
    {
        if(closing) return;
        if(target=="mini") target=labOpen?"lab":"studio";
        RestoreFull();
        PresentWindow();
    }
    private void PresentWindow()
    {
        if(testMode && (!wakePending || ShowInTaskbar || ShowActivated)) return;
        if(!IsVisible) Show();
        if(WindowState==WindowState.Minimized) WindowState=WindowState.Normal;
        if(!testMode) Activate();
        if(!connected && !connecting) _=Connect(true);
        else _=Refresh(true);
    }
    internal void ServiceQuit()
    {
        if(closing) return;
        quitting=true;
        Close();
    }

    private async void Quit_Click(object sender,RoutedEventArgs e)
    {
        if(!connected || busy || closing) return;
        // Confirmation belongs to the state shown in this dialog. Polls and
        // tray actions may change it while the modal message loop is open.
        string revision=state.Str("revision");
        bool wasDirty=state.Flag("dirty"), discardTake=temporaryAudio;
        string notice=state.Get("apo").Flag("detached") ?
            "This stops the virtual cable feed, monitoring and Mic Control." :
            "This stops the virtual cable feed and monitoring. Saved Windows processing stays active. To remove it too, use Disconnect and quit in the tray.";
        if(wasDirty) notice+=" Unapplied Studio changes will be lost.";
        if(discardTake) notice+=" The current recording will be discarded.";
        if(MessageBox.Show(this,notice+"\n\nQuit Mic Control?","Mic Control",MessageBoxButton.YesNo,
            MessageBoxImage.Question,MessageBoxResult.No)!=MessageBoxResult.Yes || closing) return;
        await ConfirmedQuit(revision,wasDirty,discardTake);
    }

    private async Task ConfirmedQuit(string revision,bool wasDirty,bool discardTake=false)
    {
        if(!connected || busy || closing) return;
        BeginCommand();
        await flight.WaitAsync();
        try
        {
            if(closing || !connected) return;
            try
            {
                if(string.IsNullOrEmpty(revision) || revision!=state.Str("revision"))
                    throw new InvalidOperationException("Your settings changed during confirmation. Review them before quitting.");
                if(temporaryAudio && !discardTake)
                    throw new InvalidOperationException("A recording just finished. Review it before quitting.");
                var response=await api.Request("quit",new {expectedRevision=revision, fromDesktop=true,
                    discardPreview=wasDirty,discardTake});
                if(!response.Flag("ok")) throw new InvalidOperationException(response.Str("error","The service did not confirm quit."));
            }
            catch(InvalidOperationException ex)
            {
                ShowActionError(ex.Message);
                await ReadStatus(true);
                return;
            }
            ServiceQuit();
        }
        catch(Exception ex) {Offline(ex);}
        finally {busy=false;flight.Release();Schedule();}
    }

    private void Minimize_Click(object sender,RoutedEventArgs e) => WindowState=WindowState.Minimized;
    private void Maximize_Click(object sender,RoutedEventArgs e) =>
        WindowState=WindowState==WindowState.Maximized?WindowState.Normal:WindowState.Maximized;
    private void Close_Click(object sender,RoutedEventArgs e) => Close();
    private void ConfirmClose(object? sender,CancelEventArgs e)
    {
        if(quitting || closing) return;
        string? message = temporaryAudio ?
            "Close Studio and discard the current recording? Choose No to return to it." :
            state.Flag("dirty") || Measuring ?
            "Close the editor with unfinished changes or measurements? You can also return to Studio first." :
            !tray && (live.Flag("active") || state.Get("monitor").Flag("on")) ?
            "The tray is unavailable. Closing this window can stop live audio. Close anyway?" : null;
        if(message!=null) e.Cancel=MessageBox.Show(this,message,"Mic Control",MessageBoxButton.YesNo,
             MessageBoxImage.Question,MessageBoxResult.No)!=MessageBoxResult.Yes;
    }
    private async Task DisconnectWindow()
    {
        closing=true; clock.Stop(); gainTimer.Stop(); pollRequest?.Cancel();
        DisposeEditor();
        if(!quitting && connected)
        {
            using var deadline=new CancellationTokenSource(TimeSpan.FromSeconds(1));
            try { await api.Request("closing",new {},deadline.Token); }
            catch(Exception) { /* The local service may already have exited. */ }
        }
        api.Dispose();
        Application.Current.Shutdown();
    }

    private void Schedule()
    {
        if(closing || testMode || connecting || busy) return;
        double sec = WindowState==WindowState.Minimized ? 6 :
            Editor.IsVisible ? 3 : live.Flag("active") && connected ? .45 : monitor.Flag("on") && connected ? 1 : 2.4;
        clock.Interval=TimeSpan.FromSeconds(sec);
        clock.Start();
    }

    private async Task Connect(bool launch)
    {
        if(connecting || closing || busy) return;
        connecting=true; clock.Stop(); DisableActions();
        pollRequest?.Cancel();
        Retry.Visibility=Visibility.Collapsed;
        FooterText.Text="Connecting to the local engine…";
        RenderMini();
        await flight.WaitAsync();
        try
        {
            if(closing) return;
            var handshake=await api.Connect(launch);
            await ReadStatus(true,handshake:handshake);
        }
        catch(Exception ex) { Offline(ex); }
        finally { connecting=false; flight.Release(); Schedule(); TryVoiceCheck(); }
    }
    private void Retry_Click(object sender,RoutedEventArgs e) => _=Connect(true);

    private async Task Refresh(bool force=false)
    {
        if(closing || connecting || busy) return;
        if(!flight.Wait(0))
        {
            // Coalesce foreground requests that race a slow background read.
            // The last read may be a minimized lifecycle-only heartbeat.
            if(force && !pollingForeground && pollRequest!=null)
            {
                foregroundRefresh=true;
                pollRequest.Cancel();
            }
            return;
        }
        clock.Stop();
        using var pending=new CancellationTokenSource();
        pollingForeground=force;
        pollRequest=pending;
        try { await ReadStatus(force,pending.Token); }
        catch(Exception) when(pending.IsCancellationRequested) { /* Superseded by a user action. */ }
        catch(Exception ex) { Offline(ex); }
        finally
        {
            pollRequest=null;
            pollingForeground=false;
            flight.Release();
            if(foregroundRefresh) { foregroundRefresh=false; _=Refresh(true); }
            else Schedule();
        }
    }
    private async Task ReadStatus(bool force,CancellationToken token=default,JsonElement handshake=default)
    {
        var ping=handshake.ValueKind==JsonValueKind.Object ? handshake :
            await api.Ping(WindowState!=WindowState.Minimized,token);
        if(closing || token.IsCancellationRequested) return;
        if(ping.Flag("quitting") && !testMode)
        {
            ServiceQuit(); return;
        }
        // Minimized windows need service lifecycle only. Reveal refreshes the
        // mixer, so background heartbeats needn't keep a device scan active.
        if(!force && connected && WindowState==WindowState.Minimized) return;
        if(force || wakePending || !connected || state.Str("revision")!=ping.Str("revision") || state.Str("engine")!=ping.Str("engine"))
        {
            var fresh=await api.Request("state",token:token);
            if(closing || token.IsCancellationRequested) return;
            if(!IsSnapshot(fresh)) throw new InvalidOperationException("Incomplete mixer response.");
            ApplySnapshot(fresh);
            return;
        }
        var latest=ping.Get("live");
        var health=ping.Get("directHealth");
        // Studio has its own live meters. The Overview refreshes on return.
        if(Editor.IsVisible && !testMode) return;
        if(actionError==null && !latest.Flag("active") && !monitor.Flag("on") && !ping.Get("monitor").Flag("on") &&
            tray==ping.Flag("tray") && JsonElement.DeepEquals(voice,ping.Get("voice")) &&
            JsonElement.DeepEquals(directHealth,health) && JsonElement.DeepEquals(live,latest)) return;
        bool changedProtection=state.Flag("dirty") && live.Flag("protected")!=latest.Flag("protected");
        live=latest;
        directHealth=health;
        voice=ping.Get("voice");
        monitor=ping.Get("monitor");
        if(changedProtection) RenderMix();
        Online(ping.Flag("tray"));
    }

    private static bool IsSnapshot(JsonElement data) =>
        data.Get("revision").ValueKind==JsonValueKind.String && data.Has("tray") &&
        data.Get("current").ValueKind==JsonValueKind.Object && data.Get("applied").ValueKind==JsonValueKind.Object &&
        data.Get("live").ValueKind==JsonValueKind.Object && data.Get("monitor").ValueKind==JsonValueKind.Object &&
        data.Get("apo").ValueKind==JsonValueKind.Object;

    private void ApplySnapshot(JsonElement fresh)
    {
        if(WindowState!=WindowState.Minimized) wakePending=false;
        state=fresh;
        directHealth=fresh.Get("directHealth");
        voice=fresh.Get("voice");
        monitor=fresh.Get("monitor");
        live=fresh.Get("live");
        RenderMix();
        Online(fresh.Flag("tray"));
    }

    private void Online(bool hasTray)
    {
        connected=true; tray=hasTray;
        Retry.Visibility=Visibility.Collapsed;
        CloseButton.ToolTip=tray?"Close window and keep Mic Control in the tray":"Close window";
        RenderLive();
    }

    private void BeginCommand(string route="quit")
    {
        bool canMute=route is not ("mixer" or "quit") && MuteButton.IsEnabled && !muted;
        busy=true; clock.Stop();
        if(route!="boost") CancelGainChange();
        DisableActions();
        MuteButton.IsEnabled=canMute;
        // A background GET must never hold a mute click behind a slow
        // heartbeat or device scan. No writes share the poll's token.
        pollRequest?.Cancel();
    }

    private async Task Command(string route, object body)
    {
        if(closing || connecting || busy || !connected) return;
        BeginCommand(route);
        await flight.WaitAsync();
        try
        {
            if(closing || !connected) return;
            actionError=null;
            JsonElement result=default;
            try
            {
                try { result=await api.Request(route,body); }
                catch(InvalidOperationException ex) { ShowActionError(ex.Message); }
                if(closing) return;
                // Game checks and refusals may send only an acknowledgement.
                if(priorityMute==null && !IsSnapshot(result)) result=await api.Request("state");
            }
            catch(Exception ex) when(priorityMute!=null) { ShowActionError(ex.Message); }
            if(closing) return;
            if(priorityMute is {} urgent)
            {
                // A second write overtook this request. Never reveal a stale
                // unmuted result, even if the older response arrived last.
                string? failure=await urgent;
                if(closing) return;
                if(failure!=null) ShowActionError(failure);
                await ReadStatus(true);
            }
            else if(IsSnapshot(result)) ApplySnapshot(result);
            else throw new InvalidOperationException("Incomplete mixer response.");
        }
        catch(Exception ex) { Offline(ex); }
        finally { priorityMute=null; busy=false; flight.Release(); Schedule(); TryVoiceCheck(); }
    }

    private void ShowActionError(string message)
    {
        actionError=message;
        errorUntil=DateTime.UtcNow.AddSeconds(9);
    }

    private async Task<string?> SendPriorityMute()
    {
        try
        {
            var ack=await api.Request("mixer",new {micMute=true});
            var next=ack.Get("live");
            if(!closing && next.Flag("desiredMute") && !next.Flag("mutePending") &&
                (!next.Flag("active") || next.Get("status").Flag("muted") && next.Get("pulse").Str("link")=="muted"))
            {
                MuteText.Text=next.Flag("active")?"Cable muted":"Mic muted";
                MuteButton.Foreground=Paint.Red;
                AutomationProperties.SetName(MuteButton,MuteText.Text);
                RenderMini();
            }
            return null;
        }
        catch(Exception ex) { return "Mute not confirmed. "+ex.Message; }
    }

    private string MonitorSource() => live.Flag("active") ? "cable" :
        state.Get("apo").Flag("detached") ? "preview" : "mic";

    private async void Listen_Click(object sender,RoutedEventArgs e)
    {
        if(!connected || busy || closing || wakePending || !Listen.IsEnabled || !AcceptPress(sender)) return;
        if (monitor.Flag("on")) await Command("monitor",new {on=false});
        else await Command("monitor",new {on=true,source=MonitorSource(),expectedRevision=state.Str("revision"),deviceId=state.Str("deviceId")});
    }

    private void Preset_Click(object sender,RoutedEventArgs e)
    {
        if(connected && !busy && !closing && PresetButton.IsEnabled)
        {
            CancelGainChange();
            PresetMenu().IsOpen=true;
        }
    }
    private async void Boost_Click(object sender,RoutedEventArgs e)
    {
        if(BoostButton.IsEnabled && !muted && voice.Str("status")=="quiet" && voice.Has("boost"))
            await SaveGain(voice.Number("boost"));
    }
    private async void QuietOk_Click(object sender,RoutedEventArgs e) => await Command("voice-level/dismiss",new {});

    private void RenderVoice(bool apo)
    {
        double gain=state.Get("applied").Number("gain"), missing=voice.Number("short");
        string status=voice.Str("status");
        bool quiet=status=="quiet";
        VoiceInfo.Visibility=apo?Visibility.Visible:Visibility.Collapsed;
        VoiceText.Text=muted?"Unmute to check your voice level.":status switch {
            "clipping"=>"Overloading. Turn down the gain knob on your interface or mic.",
            "quiet"=>$"Speech {voice.Number("speech"):0.#} dBFS   ·   {missing:0} dB too quiet",
            "ok"=>$"Speech {voice.Number("speech"):0.#} dBFS   ·   "+(missing<=-9?"louder than needed":"good level"),
            _=>"Use Monitor mic to see live levels." };
        VoiceText.Foreground=muted?Paint.Label:status=="clipping"?Paint.Red:quiet?Paint.Warm:status=="ok"?Paint.Mint:Paint.Label;
        VoiceText.ToolTip=muted?"Unmute to check your voice level.":quiet && voice.Flag("knob")?
            "Turn up the gain knob on your interface or mic, then run Auto level.":
            "Windows' own level meter, read while other apps use the mic. No audio is recorded.";
        bool fixable=voice.Number("boost")-gain>=3;
        VoiceFix.Visibility=quiet && !muted && !voice.Flag("dismissed")?Visibility.Visible:Visibility.Collapsed;
        BoostButton.Visibility=fixable?Visibility.Visible:Visibility.Collapsed;
        BoostButton.Content=$"Set gain to {voice.Number("boost"):+0.#;-0.#;0} dB";
        // Command renders the confirmed state before dropping its busy guard.
        // Gating on busy here would leave these disabled until another change.
        QuietOk.IsEnabled=connected && apo && !Measuring && !state.Flag("bypass");
        BoostButton.IsEnabled=QuickGainIssue()==null;
    }

    private async void Mute_Click(object sender,RoutedEventArgs e)
    {
        if(!connected || closing || wakePending && muted || !MuteButton.IsEnabled || priorityMute!=null) return;
        if(!AcceptPress(sender)) return;
        bool desired=!muted;
        MuteText.Text=desired?"Muting…":"Unmuting…";
        AutomationProperties.SetName(MuteButton,MuteText.Text);
        MuteButton.IsEnabled=false;
        RenderMini();
        if(!busy) await Command("mixer",new {micMute=desired,expectedRevision=state.Str("revision"),
            expectedCable=live.Flag("active"),deviceId=state.Str("deviceId")});
        else if(desired) priorityMute=SendPriorityMute();
    }
    private async void Live_Click(object sender,RoutedEventArgs e)
    {
        if(!connected || busy || closing || wakePending || !LiveButton.IsEnabled || !AcceptPress(sender)) return;
        switch(LiveAction)
        {
            case Intent.StopCable: await Command("live",new {start=false}); break;
            case Intent.ConnectMic:
                await Command("hook",new {expectedRevision=state.Str("revision"),deviceId=state.Str("deviceId")});
                break;
            case Intent.EditVoice: await OpenEditor("mic"); break;
            default: await OpenEditor("settings"); break;
        }
    }
    private async void Standard_Click(object sender,RoutedEventArgs e) {
        if(live.Flag("adaptive")) await Command("live",new {adaptive=false});
    }
    private async void Adaptive_Click(object sender,RoutedEventArgs e) {
        if(!live.Flag("adaptive")) await Command("live",new {adaptive=true});
    }
    private async void Game_Click(object sender,RoutedEventArgs e) =>
        await Command("live/game",new {action=live.Get("game").Flag("active")?"finish":"begin"});

    private void EnableEffectLinks(bool enabled) =>
        DenoiseEdit.IsEnabled=GateEdit.IsEnabled=CeilingEdit.IsEnabled=RatioEdit.IsEnabled=
        LowCutEdit.IsEnabled=BassEdit.IsEnabled=MidsEdit.IsEnabled=PresenceEdit.IsEnabled=enabled;

    private void DisableActions()
    {
        EnableEffectLinks(false);
        GainPanel.IsEnabled=AutoLevel.IsEnabled=ToneTab.IsEnabled=DirectStatsButton.IsEnabled=
        PresetButton.IsEnabled=BoostButton.IsEnabled=QuietOk.IsEnabled=CompareTake.IsEnabled=CheckMic.IsEnabled=
        Quit.IsEnabled=Listen.IsEnabled=LiveButton.IsEnabled=MuteButton.IsEnabled=Standard.IsEnabled=Adaptive.IsEnabled=Game.IsEnabled=false;
    }

    private void Offline(Exception ex)
    {
        if(closing) return;
        wakePending=false;
        connected=false;
        ResetQuickGain();
        DisableActions();
        if(!IsVisible && !testMode) RevealOffline();
        Retry.Visibility=Visibility.Visible;
        Response.Configure(default); Trace.Set(default); Levels.Set(0); miniPeak=null;
        PresetArrow.Visibility=VoiceInfo.Visibility=Visibility.Collapsed;
        MixName.Text="Engine offline"; InputAdapter.Text=""; InputName.Text="No fresh microphone or cable status";
        MixName.ToolTip=MixName.Text; InputName.ToolTip=InputName.Text; CloseButton.ToolTip="Close window";
        ListenText.Text="Monitor"; Listen.Foreground=Brushes.White; Listen.Background=ActionFill; EqTitle.Text="Voice EQ";
        PhoneIcon.Stroke=MonitorInfo.Foreground=Paint.Label;
        AutomationProperties.SetName(Listen,"Monitor unavailable");
        showStats=watchingMic=false;
        DirectStats.Visibility=MicLevel.Visibility=Visibility.Collapsed; MicLevel.Set(0);
        ShowRoute(false); ToneRow.Visibility=Visibility.Visible; SetTab(ToneTab,true); SetTab(DirectStatsButton,false);
        EditHint.Visibility=Visibility.Collapsed; DisplayKeyHints();
        MicStatus.Text="Offline"; MicStatus.Foreground=MicDot.Fill=Paint.Warm;
        MicIndicator.Background=AlertFill; MicCard.BorderBrush=CardEdge;
        WindowsInput.Text="Unavailable"; Adapter.Text=""; MonitorInfo.Text="Headphone monitor"; Phones.Text="No status";
        WindowsInput.ToolTip=Adapter.ToolTip=Phones.ToolTip=Listen.ToolTip=MuteButton.ToolTip=LiveButton.ToolTip=null;
        LowCut.Text=Bass.Text=Mids.Text=Presence.Text=Ratio.Text="-";
        LiveText.Text="Edit voice"; VoiceIcon.Visibility=Visibility.Visible; RunIcon.Visibility=Visibility.Collapsed;
        LiveButton.Background=Paint.Mint; LiveButton.Foreground=StartText;
        AutomationProperties.SetName(LiveButton,"Voice editing unavailable");
        MuteText.Text="Mute unavailable"; Game.Content="Start game check";
        MuteButton.Background=ActionFill; MuteButton.Foreground=Brushes.White; MicIcon.Data=ActiveMic;
        AutomationProperties.SetName(MuteButton,MuteText.Text);
        Standard.Tag=Adaptive.Tag=null;
        GateLabel.Text="Gate";
        Denoise.Text=Gate.Text=Ceiling.Text=Latency.Text=Cpu.Text=OutputPeak.Text="—";
        Denoise.ToolTip=Gate.ToolTip=null;
        Denoise.Foreground=Brushes.White;
        foreach(var button in new[]{DenoiseEdit,GateEdit,CeilingEdit,RatioEdit,LowCutEdit,BassEdit,MidsEdit,PresenceEdit})
        {
            button.ToolTip="Reconnect to edit your voice.";
            AutomationProperties.SetName(button,"Voice effect unavailable");
        }
        AutomationProperties.SetName(Denoise,"Noise suppression unavailable");
        Counters(default);
        Dot.Fill=Status.Foreground=Paint.Warm; Status.Text="Offline";
        Hint.Text="Audio controls are paused. Reconnect only if you want the local service running.";
        Hint.ToolTip=Hint.Text; Hint.Foreground=Paint.Warm;
        FooterText.Text=ex.Message; FooterText.ToolTip=ex.Message; FooterRight.Text="Disconnected";
        RenderMini();
    }
    private void RevealOffline()
    {
        Show();WindowState=WindowState.Normal;
    }

    // Mirror the controller's audible() selection, including edits arriving
    // from Studio while Mini or Overview was already open.
    private JsonElement AudibleMix=>state.Get(live.Flag("protected")?"applied":"current");
    private void RenderMix()
    {
        var mix=AudibleMix;
        bool enabled=mix.Flag("enabled") && !state.Flag("bypass");
        var dev=state.List("devices").FirstOrDefault(d=>d.Str("id")==state.Str("deviceId"));
        double rate=dev.Number("rate");
        string rateLabel=rate>0?$"{rate/1000:0.#} kHz":"Rate unknown";
        // The service reports active paths independently. The slower one
        // determines the displayed effects delay. Older engines may only
        // report the mic path. Never guess a 48 kHz clock for a missing device.
        double delay=state.Number("latency",-1);
        if(dev.Number("channels")>=2) delay=Math.Max(delay,state.Number("guitarLatency",-1));
        effectDelay=rate>0 && delay>=0?$"{delay:0.#} ms":"-";
        string channel=dev.Number("channels")==1 ? (mix.Str("route")=="in2" ? "Input 2 unavailable" : "Mono input") : mix.Str("route") switch {
            "guitar" when !mix.Get("guitar").Flag("mute")=>"Mic + guitar",
            "in2"=>"Input 2", "mix"=>"Mono mix", "stereo"=>"Stereo", _=>"Input 1"
        };
        // The service already identifies the current preset, including custom
        // boost. Only an applied sound held behind edits may need local matching.
        bool held=state.Flag("dirty") && live.Flag("protected");
        MixName.Text=!enabled?"Effects bypassed":held || !state.TryGetProperty("voicePreset",out _) ?
            state.Preset(mix):state.Str("voicePreset","Custom sound");
        MixName.ToolTip=MixName.Text;
        // Keep the route and sample rate legible even with long device names.
        string adapter=dev.Str("adapter");
        InputAdapter.Text=dev.Has("id")?(string.IsNullOrWhiteSpace(adapter)?dev.Str("name"):adapter):"";
        InputName.Text=dev.Has("id")?
            $"   ·   {channel}   ·   {rateLabel}"
            +(live.Flag("active")?$"   ·   Gain {ShowGain(mix.Number("gain"))} dB":""):
            "Select an available microphone in Settings";
        InputAdapter.ToolTip=InputName.ToolTip=dev.Has("id")?InputLabel()+InputName.Text:InputName.Text;
        WindowsInput.Text=dev.Str("name","Choose microphone");
        Adapter.Text=dev.Str("adapter","No connected device");
        WindowsInput.ToolTip=Adapter.ToolTip=InputLabel();
        static string Band(JsonElement b) => $"{ShowGain(b.Number("gain"))} dB";
        LowCut.Text=mix.Get("lowcut").Flag("on")?$"{mix.Get("lowcut").Number("freq"):0.#} Hz":"Off";
        Bass.Text=Band(mix.Get("bass")); Mids.Text=Band(mix.Get("mud")); Presence.Text=Band(mix.Get("presence"));
        Describe(LowCutEdit,"low cut",LowCut.Text);
        Describe(BassEdit,"bass",Bass.Text);
        Describe(MidsEdit,"low mids",Mids.Text);
        Describe(PresenceEdit,"presence",Presence.Text);
        Ratio.Text=enabled && mix.Get("comp").Flag("on")?$"{mix.Get("comp").Number("ratio"):0.#} : 1":"Off";
        Describe(RatioEdit,"compression",Ratio.Text);
        Response.Configure(enabled?mix:default);
        var suppress=mix.Get("denoise");
        bool paused=enabled && suppress.Flag("on") && !live.Flag("active") && rate!=48000;
        Denoise.Text=paused?"Paused":enabled && suppress.Flag("on")?suppress.Str("model")=="df3"?"DeepFilterNet3":"RNNoise":"Off";
        Denoise.Foreground=paused?Paint.Warm:Brushes.White;
        Describe(DenoiseEdit,"noise suppression",Denoise.Text);
        Denoise.ToolTip=paused?"Windows noise suppression requires a 48 kHz input.":DenoiseEdit.ToolTip;
        if(paused) DenoiseEdit.ToolTip=Denoise.ToolTip;
        AutomationProperties.SetName(Denoise,paused?"Noise suppression paused. 48 kHz input required.":"Noise suppression "+Denoise.Text);
        bool gating=enabled && mix.Get("gate").Flag("on");
        Gate.Text=gating?$"{mix.Get("gate").Number("thresh"):0.#} dB":"Off";
        Ceiling.Text=enabled && mix.Get("limiter").Flag("on")?$"{mix.Get("limiter").Number("ceiling"):0.#} dB":"Off";
        Describe(CeilingEdit,"peak limiter",Ceiling.Text);
    }

    private static void Describe(Button button,string label,string current)
    {
        button.ToolTip=$"Edit {label} in Studio";
        AutomationProperties.SetName(button,$"Edit {label}, {current}");
    }

    private void Counters(JsonElement sample)
    {
        static void Set(TextBlock element, JsonElement source, string field)
        {
            element.Text=source.Has(field)?$"{source.Number(field):N0}":"—";
            element.Foreground=source.Number(field)>0?Paint.Warm:Brushes.White;
        }
        Set(Dropouts,sample,"dropouts"); Set(Crackles,sample,"crackles");
        Set(Repeats,sample,"repeats"); Set(Underruns,sample,"underruns"); Set(OverBudget,sample,"overBudget");
    }

    private string InputLabel()
    {
        var d=state.List("devices").FirstOrDefault(x=>x.Str("id")==state.Str("deviceId"));
        if(!d.Has("id")) return "your selected microphone";
        string name=d.Str("name"),adapter=d.Str("adapter");
        return string.IsNullOrWhiteSpace(adapter) || name==adapter?name:$"{name} ({adapter})";
    }

    private bool CanConnectMic()
    {
        var apo=state.Get("apo");
        return apo.Flag("installed") && apo.Flag("onDevice") && !apo.Flag("restartNeeded");
    }

    private void ShowRoute(bool cable)
    {
        OverviewTabs.Visibility=MicCard.Visibility=cable?Visibility.Collapsed:Visibility.Visible;
        CompareTake.Visibility=!cable && state.Flag("voiceReference")?Visibility.Visible:Visibility.Collapsed;
        if(cable) EditHint.Visibility=ToneRow.Visibility=DirectStats.Visibility=MicLevel.Visibility=Visibility.Collapsed;
        SessionTitle.Visibility=EngineCard.Visibility=HealthRow.Visibility=DiagnosticsLink.Visibility=EqEdit.Visibility=
            cable?Visibility.Visible:Visibility.Collapsed;
    }

    private void Signal_Click(object sender,RoutedEventArgs e)
    {
        if(!connected || busy || live.Flag("active")) return;
        showStats=sender==DirectStatsButton;
        RenderLive();
    }

    private string DirectReadout(bool apo,bool listening,bool hearing,bool measuring)
    {
        bool watching=listening && monitor.Str("source")=="mic";
        if(watching!=watchingMic) showStats=watchingMic=watching;
        bool direct=!live.Flag("active") && !state.Get("apo").Flag("detached");
        ToneTab.IsEnabled=DirectStatsButton.IsEnabled=direct;
        CompareTake.IsEnabled=CheckMic.IsEnabled=direct && apo && !measuring && !listening && !muted;
        string? blocked=!direct || !apo?"Connect the microphone first.":muted?"Unmute the mic first.":
            listening?"Stop monitoring first.":measuring?"Finish the current measurement first.":null;
        CheckMic.ToolTip=blocked??"Compare your input with voice chat. Recording starts only when you press Record.";
        CompareTake.ToolTip=blocked??"Compare your saved recording with the approved and current effects at matched volume.";
        if(!direct) showStats=false;
        if(live.Flag("active")) return "";
        ToneRow.Visibility=showStats?Visibility.Collapsed:Visibility.Visible;
        DirectStats.Visibility=showStats?Visibility.Visible:Visibility.Collapsed;
        SetTab(ToneTab,!showStats); SetTab(DirectStatsButton,showStats);
        EditHint.Visibility=!showStats && !measuring?Visibility.Visible:Visibility.Collapsed;
        if(!direct) { MicLevel.Visibility=Visibility.Collapsed; return ""; }
        var s=monitor.Get("status");
        double inputPeak=s.Number("inputPeak",-1);
        bool fresh=watching && hearing && apo && !muted && !live.Flag("mutePending") &&
            directHealth.Str("status") is not ("disconnected" or "recovering") &&
            monitor.Flag("fresh") && monitor.Number("ageMs",9999) is >=0 and <2200 &&
            s.Number("capturedFrames")>0 && s.Number("captureAgeMs",9999) is >=0 and <250 && inputPeak>=0;
        double peak=fresh?inputPeak:0;
        miniPeak=fresh?peak:null;
        if(watching && !muted && !voice.Has("status"))
        {
            VoiceText.Text=!fresh?"Waiting for fresh microphone data.":peak>=1?"Input clipping":"Input peak";
            VoiceText.Foreground=peak>=1?Paint.Red:Paint.Label;
            VoiceText.ToolTip="Peak reported by the selected microphone before headphone volume.";
        }
        MicLevel.Set(peak);
        MicLevel.Visibility=fresh?Visibility.Visible:Visibility.Collapsed;
        DirectPeak.Text=!fresh?"-":peak<0.000001?"Silent":$"{20*Math.Log10(peak):0.0} dBFS";
        DirectPeak.Foreground=!fresh?Paint.Label:peak>=1?Paint.Red:Paint.Mint;
        InputReading.Text=DirectPeak.Text;
        InputReading.Foreground=DirectPeak.Foreground;
        InputReading.Visibility=fresh && !voice.Has("status")?Visibility.Visible:Visibility.Collapsed;
        DirectDelay.Text=apo?effectDelay:"-";
        DirectClips.Text=fresh && s.Has("inputClippedFrames")?$"{s.Number("inputClippedFrames"):N0}":"-";
        DirectClips.Foreground=fresh && s.Number("inputClippedFrames")>0?Paint.Red:Brushes.White;
        DirectGaps.Text=fresh && s.Has("micGlitches")?$"{s.Number("micGlitches"):N0}":"-";
        DirectGaps.Foreground=fresh && s.Number("micGlitches")>0?Paint.Warm:Brushes.White;
        DirectRestarts.Text=directHealth.Has("recoveries")?$"{directHealth.Number("recoveries"):N0}":"-";
        var last=directHealth.Has("lastRecoveryMs")?$"   Last recovery {directHealth.Number("lastRecoveryMs")/1000:0.0} s":"";
        DirectRecoveryInfo.ToolTip=$"Windows mic interruptions since startup: {directHealth.Number("interruptions"):N0}.{last}";
        string route=directHealth.Str("status");
        if(route is "disconnected" or "recovering")
        {
            MicStatus.Text=route=="disconnected"?"Offline":"Reconnecting";
            MicDot.Fill=MicStatus.Foreground=Paint.Warm;
            return directHealth.Str("lastReason","Waiting for the selected Windows microphone.");
        }
        if(watching && muted && hearing)
        {
            MonitorInfo.Text="Headphone monitor on";
            MonitorInfo.Foreground=Paint.Label;
            return "The microphone is muted. The headphone monitor is still on.";
        }
        if(watching && !fresh && hearing)
        {
            MonitorInfo.Text="Waiting for microphone data";
            MonitorInfo.Foreground=Paint.Warm;
            return "Waiting for a fresh report from the selected microphone.";
        }
        if(!showStats || !apo || muted || measuring) return "";
        if(!watching) return "Start Monitor mic for live levels and gaps, or use Voice check for a six-second recording.";
        MonitorInfo.Text=$"{s.Number("latencyMs"):0.#} ms monitor delay   ·   {s.Number("underruns"):N0} underruns";
        if(s.Number("inputClippedFrames")>0) return "Input clipping detected during monitoring. Lower the interface gain if it continues.";
        if(s.Number("invalidFrames")>0 || s.Number("micGlitches")>0 || s.Number("repeatedPackets")>0)
            return $"Input events this session   /   {s.Number("micMissingMs"):0.#} ms missing   /   {s.Number("repeatedPackets"):N0} possible repeats   /   {s.Number("invalidFrames"):N0} invalid frames";
        if(s.Number("underruns")>0 || s.Flag("rebuffering")) return "The headphone buffer ran short. Check output timing in Device settings.";
        return "Levels are measured on the Windows input before headphone volume. Effects delay excludes hardware and Discord.";
    }

    private void RenderLive()
    {
        Quit.IsEnabled=true;
        bool active=live.Flag("active"), adaptive=live.Flag("adaptive"), pending=live.Flag("pending");
        var status=live.Get("status"); var pulse=live.Get("pulse"); var game=live.Get("game");
        string link=pulse.Str("link"), error=active?live.Str("error"):"";
        muted=live.Flag("desiredMute");
        bool fresh=active && live.Flag("running") && link is not ("stale" or "" or "starting") && !status.Flag("ended");
        bool mutePending=live.Flag("mutePending") || (active && muted && (!fresh || !status.Flag("muted") || link!="muted"));
        bool ready=fresh && !pending && !mutePending && error.Length==0 && !live.Has("reconnectSec");
        bool measuring=Measuring || state.Flag("bypass");
        EnableEffectLinks(!measuring);
        bool editing=state.Flag("dirty") || measuring;
        bool allowed=!editing && !pending && live.Flag("available") && !live.Get("check").Flag("busy");
        bool changeable=allowed && !(active && live.Flag("protected"));
        bool apo=state.Get("apo").Flag("micConnected") && !state.Get("apo").Flag("detached");
        bool listening=monitor.Flag("on"), detached=state.Get("apo").Flag("detached");
        string source=listening?monitor.Str("source",MonitorSource()):MonitorSource();
        string monitorError=monitor.Str("error");
        bool hearing=listening && monitor.Flag("running") && !monitor.Flag("pending") && monitorError.Length==0;
        string listenLabel=source switch { "cable"=>"Monitor cable", "preview"=>"Preview mix", _=>"Monitor mic" };
        ListenText.Text=listening?"Stop monitor":listenLabel;
        Listen.Foreground=hearing?Paint.Mint:listening || monitorError.Length>0?Paint.Warm:Brushes.White;
        Listen.Background=hearing?ReadyFill:listening || monitorError.Length>0?AlertFill:ActionFill;
        AutomationProperties.SetName(Listen,ListenText.Text);
        Listen.IsEnabled=listening || (!measuring && !live.Get("check").Flag("busy") &&
            (active ? ready && (link is "signal" or "quiet" or "muted") : detached ? live.Flag("available") : apo));
        string output=state.Get("monitor").Str("output");
        string outputName=state.Get("monitor").List("outputs").FirstOrDefault(o=>o.Str("id")==output)
            .Str("name",output=="default"?"Windows default":"Select headphones in Settings");
        Listen.ToolTip=listening?(source=="preview"?"Stop private headphone preview":"Stop headphone monitoring"):source switch {
            "preview"=>"Preview the microphone mix in headphones only. Windows voice effects stay disconnected. Nothing is sent to CABLE Input.\n"+outputName,
            "cable"=>"Hear CABLE Output, including other clips, before Discord.\n"+outputName,
            _=>"Hear the Windows mic through "+outputName };
        ShowRoute(active);
        // Protected mode and the cable own the sound while they run; unsaved Studio edits must not be thrown away.
        PresetButton.IsEnabled=!active && !measuring && !live.Flag("protected") && !state.Flag("dirty") && state.List("voicePresets").Any();
        PresetButton.ToolTip=state.Flag("dirty")?"Studio has unsaved changes. Apply or revert them first.":
            active?"Stop the cable to switch presets.":RegisteredMute()=="ctrl+p"?"Find and switch voice presets":"Find and switch voice presets (Ctrl+P)";
        AutomationProperties.SetName(PresetButton,"Voice preset, "+MixName.Text);
        PresetArrow.Visibility=PresetButton.IsEnabled?Visibility.Visible:Visibility.Collapsed;
        DisplayKeyHints();
        RenderVoice(apo);
        RenderGain();
        var current=AudibleMix;
        bool bypassed=measuring || !current.Flag("enabled");
        bool smart=active || (listening && source=="preview") ? live.Flag("smartGate") || live.Flag("adaptive") :
            apo && state.Get("apo").Flag("smartActive");
        bool smartGate=smart && !bypassed && current.Get("gate").Flag("on");
        string threshold=$"{current.Get("gate").Number("thresh"):0.#} dB";
        GateLabel.Text=smartGate?"Smart Gate":"Gate";
        Gate.Text=smartGate?"Adaptive":!bypassed && current.Get("gate").Flag("on")?threshold:"Off";
        Describe(GateEdit,"gate",Gate.Text);
        Gate.ToolTip=smartGate?$"Adapts to your voice and background noise. Configured threshold {threshold}.":GateEdit.ToolTip;
        bool missing=state.Get("apo").List("missingPlugins").Any() || state.List("crashGuard").Any();
        EqTitle.Text=active?"Voice EQ  /  Cable":apo?"Voice EQ":
            listening && source=="preview"?"Voice EQ  /  Headphones":"Voice EQ  /  Inactive";
        MicStatus.Text=!apo?(detached?"Effects off":"Check setup"):mutePending?"Switching":muted?"Muted":
            bypassed?"Bypassed":missing?"Check effects":"Connected";
        MicDot.Fill=MicStatus.Foreground=!apo || mutePending?Paint.Warm:muted?Paint.Red:bypassed || missing?Paint.Warm:Paint.Mint;
        Phones.Text=outputName; Phones.ToolTip=outputName;
        MonitorInfo.Text=monitorError.Length>0?"Check headphones":!listening?"Headphone monitor off":
            !hearing?"Connecting headphones…":source=="preview"?"Private preview":"Listening to microphone";
        MonitorInfo.Foreground=hearing?Paint.Mint:monitorError.Length>0?Paint.Warm:Paint.Label;
        Standard.Tag=adaptive?null:"on"; Adaptive.Tag=adaptive?"on":null;
        Standard.IsEnabled=Adaptive.IsEnabled=changeable;
        bool reconnect=detached && CanConnectMic();
        LiveButton.IsEnabled=active || !reconnect || (!editing && !listening && !live.Get("check").Flag("busy"));
        LiveText.Text=active?"Stop cable":reconnect?"Connect mic":apo?"Edit voice":"Set up mic";
        AutomationProperties.SetName(LiveButton,LiveText.Text);
        LiveButton.ToolTip=active?"Stop sending your voice to the virtual cable":!reconnect?LiveText.Text:
            listening?"Stop monitoring before connecting the microphone":"Apply the saved effects to your Windows microphone";
        RunIcon.Visibility=active?Visibility.Visible:Visibility.Collapsed;
        VoiceIcon.Visibility=active?Visibility.Collapsed:Visibility.Visible;
        LiveButton.Background=active?StopFill:Paint.Mint;
        LiveButton.Foreground=active?Paint.Red:StartText;
        bool recovering=!active && directHealth.Str("status") is "disconnected" or "recovering";
        // An explicit mute interrupts measurement. Unmute waits for a confirmed input.
        MuteButton.IsEnabled=(active || apo) && (!muted || (!Measuring && !recovering && !mutePending && (!active || !live.Has("reconnectSec"))));
        MuteText.Text=mutePending?"Switching…":muted?"Unmute":active?"Mute cable":"Mute mic";
        MuteButton.Foreground=muted?Paint.Red:Brushes.White;
        MicIcon.Data=muted?MutedMic:ActiveMic;
        MuteButton.Background=muted?StopFill:ActionFill;
        string muteTarget=active?"Rust Live cable only":"processed Windows microphone";
        AutomationProperties.SetName(MuteButton,(mutePending?"Switching ":muted?"Unmute ":"Mute ")+muteTarget);
        MuteButton.ToolTip=Measuring && !muted?"Mute now and stop the current measurement.":
            recovering && muted?"Wait for the selected microphone before unmuting.":
            active || apo?(muted?"Unmute the ":"Mute the ")+muteTarget+" (Ctrl+M)":"Connect the microphone first.";
        string info=!active?"Off":live.Has("reconnectSec")?$"Retrying · {live.Number("reconnectSec"):0} s":
            error.Length>0?"Interrupted":link=="stale"?"No fresh data":pending || mutePending?"Switching":
            !fresh?"Starting":muted || status.Flag("muted")?"Muted":link switch {
                "signal"=>"Cable signal","quiet"=>"Cable quiet","waiting"=>"No cable write","buffering"=>"Buffering", _=>"Waiting"};
        Status.Text=info;
        Dot.Fill=Status.Foreground=error.Length>0 || info=="Muted"?Paint.Red:!active?Paint.Label:
            !ready || link is "waiting" or "buffering"?Paint.Warm:Paint.Mint;
        CableIndicator.Background=IndicatorFill(Status.Foreground);
        EngineCard.BorderBrush=Status.Foreground==Paint.Red?MutedEdge:CardEdge;
        double outputPeak=status.Number("peak",-1);
        bool cableMeter=ready && (link is "signal" or "quiet") && !muted && !status.Flag("muted") && outputPeak>=0;
        double peak=cableMeter?outputPeak:0;
        miniPeak=cableMeter?peak:null;
        Levels.Set(peak);
        OutputPeak.Text=peak>0?$"{20*Math.Log10(peak):0.0} dBFS":ready && muted?"Muted":"—";
        Latency.Text=fresh && pulse.Has("pathMs")?$"{pulse.Number("pathMs"):0.0} ms":"—";
        Cpu.Text=fresh && status.Has("recentCpuPct")?$"{status.Number("recentCpuPct"):0.0} %":"—";
        Trace.Set(fresh?pulse.Get("trend"):default);
        bool checking=game.Flag("active");
        bool completed=!checking && game.Has("blocks");
        Game.IsEnabled=checking || ready;
        Game.Content=checking?"Finish game check   "+Elapsed(game.Number("seconds")):"Start game check";
        var sample=fresh?status:default;
        if(active) SessionTitle.Text=checking?"Game check   ·   "+Elapsed(game.Number("seconds")):
            "Session health";
        Counters(checking?game:sample);
        string directHint=DirectReadout(apo,listening,hearing,measuring);
        if(!active && (recovering || mutePending))
        {
            VoiceText.Text=recovering?"Waiting for the microphone.":"Waiting for mute confirmation.";
            VoiceText.Foreground=Paint.Warm;
            VoiceText.ToolTip=VoiceText.Text;
            VoiceFix.Visibility=Visibility.Collapsed;
        }
        MicIndicator.Background=IndicatorFill(MicStatus.Foreground);
        MicCard.BorderBrush=MicStatus.Foreground==Paint.Red?MutedEdge:CardEdge;
        PhoneIcon.Stroke=MonitorInfo.Foreground;
        if(DateTime.UtcNow>=errorUntil) actionError=null;
        string warning=actionError ?? (monitorError.Length>0?monitorError:error);
        string listeningHint=source switch {
            "preview"=>"Private preview in headphones only. Stop monitoring and choose Connect mic to use this preset in your apps.",
            "cable"=>"Listening to CABLE Output before Discord, including any other audio on the cable.",
            _=>"Listening to the Windows mic. Turn off Direct Monitor on your audio interface if you hear two voices." };
        if(listening && !hearing) listeningHint=monitor.Flag("pending")?"Updating the headphone mix.":"Waiting for headphone audio.";
        if(listening && hearing && source=="preview" && (monitor.Get("status").Flag("muted") || muted))
            listeningHint="The saved mix is muted. Stop monitoring, choose Connect mic and unmute when ready.";
        if(listening && monitorError.Length==0 && hearing && state.Get("monitor").Number("volume",1)==0)
            warning="Monitor volume is zero. Raise it in Settings to hear the mix.";
        if(warning.Length==0 && active)
        {
            var alert=pulse.Get("alert");
            if(link=="stale") warning="No recent audio report. Check the connection before relying on this output.";
            else if(link=="waiting") warning="No new writes to CABLE Input. Check the output in Diagnostics.";
            else if(live.Has("reconnectSec")) warning="Waiting for the same audio devices. Stop Rust Live to cancel recovery.";
            else if(alert.Has("overBudget")) warning="Processing crossed the 10 ms block budget. Check CPU load in Diagnostics.";
            else if(alert.Has("underruns") || alert.Has("micGlitches")) warning="An audio buffer ran short. Inspect device timing in Diagnostics.";
            else if(alert.Has("clipRuns") || alert.Has("dspClipped") || alert.Has("clippedFrames")) warning="Clipping detected. Lower the input gain and check the limiter.";
            else if(alert.ValueKind==JsonValueKind.Object && alert.EnumerateObject().Any()) warning="A signal issue was detected. Open Diagnostics for the event history.";
        }
        string hint=warning.Length>0?warning:
            mutePending?"Changing mute state. Wait for confirmation before relying on this output.":
            editing && live.Flag("protected")?"Protected mode is holding the applied sound. Review changes in Studio.":
            editing?"Finish the current measurement or apply or revert Studio edits first.":
            directHint.Length>0?directHint:
            listening?listeningHint:
            active && completed?$"Last game   ·   {Elapsed(game.Number("seconds"))}   ·   {game.Number("dropouts")} dropouts   ·   {game.Number("interruptions")} interruptions   ·   {game.Number("overBudget")} slow blocks":
            !active && live.Get("check").Flag("busy")?"An offline performance check is running. Open Diagnostics for progress.":
            !active && apo && muted?"Your microphone is muted for apps using this input.":
            !active && apo && bypassed?"Effects are bypassed. Open Studio to restore your voice settings.":
            !active && apo && missing?"Some effects are unavailable. Check your plugins in Settings.":
            !active && apo?$"Use {InputLabel()} as your microphone in Discord and games.":
            !active && !apo && !reconnect?"Choose Set up mic to check the Windows microphone connection.":
            !active && detached?$"Your voice effects are disconnected. Choose Connect mic to apply them to {InputLabel()}.":
            muted?"The virtual cable is muted. The physical microphone is separate.":
            $"Local output   ·   {live.Number("recoveries")} recoveries   ·   {sample.Number("micGlitches")} microphone gaps   ·   {sample.Number("clipRuns")} clipping events";
        Hint.Text=hint; Hint.ToolTip=hint;
        Hint.Foreground=warning.Length>0 || (!active && !apo && !listening)?Paint.Warm:Paint.Label;
        FooterText.Text=listening?(hearing?"Listening   /   ":"Monitor waiting   /   ")+outputName:active?"Microphone   →   Rust Live   →   CABLE Input":
            recovering || mutePending?"Windows microphone   /   "+MicStatus.Text:
            apo?"Windows microphone   /   "+(muted?"Muted":bypassed?"Effects off":"Direct input"):
            detached?"Windows microphone   /   Effects off":"Check microphone settings";
        FooterText.ToolTip=FooterText.Text;
        FooterRight.Text=active?Elapsed(status.Number("elapsedSec"))+"   ·   "+(adaptive?"Adaptive":"Standard"):
            tray?"Closing keeps Mic Control in the tray":"Local controls";
        RenderMini();
    }
    private static string Elapsed(double seconds)
    {
        var time=TimeSpan.FromSeconds(Math.Clamp(seconds,0,315360000));
        string minutes=time.ToString(@"mm\:ss",CultureInfo.InvariantCulture);
        return time.TotalHours<1 ? minutes : ((int)time.TotalHours).ToString("00",CultureInfo.InvariantCulture)+":"+minutes;
    }
}
