using System.ComponentModel;
using System.Windows.Automation;
using System.Diagnostics;
using System.Globalization;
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
    private readonly ControlClient api;
    private readonly bool testMode;
    private readonly SemaphoreSlim flight = new(1,1);
    private readonly DispatcherTimer clock = new(DispatcherPriority.Background);
    private JsonElement state, live, monitor, directHealth, voice;
    private bool showStats, watchingMic;
    private bool connected, busy, connecting, closing, tray, muted, quitting;
    private string? actionError;
    private DateTime errorUntil;

    internal MainWindow(bool testing, bool attached)
    {
        testMode=testing;
        api=new ControlClient(testing);
        InitializeComponent();
        SizeChanged += (_,_)=>{
            bool compact=ActualHeight<742;
            Dashboard.Margin=compact?new Thickness(22,11,22,11):new Thickness(30,23,30,21);
            UpperGap.Height=LowerGap.Height=new GridLength(compact?10:17);
            MicCard.Padding=EqCard.Padding=EngineCard.Padding=compact?new Thickness(17,10,17,11):new Thickness(22,19,22,19);
            HealthCard.Padding=compact?new Thickness(17,9,17,9):new Thickness(22,17,22,16);
            DirectStats.Margin=ToneRow.Margin=HealthRow.Margin=compact?new Thickness(0,6,0,6):new Thickness(0,14,0,13);
            Response.MinHeight=compact?147:186;
        };
        Trace.ToolTip="Last 30 seconds. Mint shows local delay (0–100 ms). Blue shows the audio thread (0–100% of one core).";
        Latency.Foreground=Paint.Mint;
        Cpu.Foreground=Paint.Blue;
        clock.Tick += async (_,_)=>await Refresh();
        if(!testing)
        {
            Loaded += async (_,_)=>await Connect(!attached);
            Closing += ConfirmClose;
            Closed += async (_,_)=>await DisconnectWindow();
            StateChanged += (_,_)=>{
                bool maximized=WindowState==WindowState.Maximized;
                FrameBorder.Margin=new Thickness(maximized?SystemParameters.WindowResizeBorderThickness.Left+
                    SystemParameters.WindowNonClientFrameThickness.Left:0);
                MaxIcon.Data=Geometry.Parse(maximized?"M0,3 H8 V11 H0 Z M3,3 V0 H11 V8 H8":"M0,0 H10 V10 H0 Z");
                if(WindowState==WindowState.Minimized && tray && connected) Hide();
                Schedule();
            };
            PreviewKeyDown += Keys;
        }
        DisableActions();
    }

    private void Keys(object sender, KeyEventArgs e)
    {
        if(Keyboard.Modifiers!=ModifierKeys.Control || Editor.IsVisible) return;
        if(e.Key is Key.D1 or Key.NumPad1) Home_Click(this,e);
        else if(e.Key is Key.D2 or Key.NumPad2) Studio_Click(this,e);
        else if(e.Key is Key.D3 or Key.NumPad3) Lab_Click(this,e);
        else return;
        e.Handled=true;
    }

    internal void Reveal()
    {
        if(closing) return;
        if(!IsVisible) Show();
        if(WindowState==WindowState.Minimized) WindowState=WindowState.Normal;
        Activate();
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
        string notice=state.Get("apo").Flag("detached") ?
            "This stops the virtual cable feed, monitoring and Mic Control." :
            "This stops the virtual cable feed and monitoring. Saved Windows processing stays active. To remove it too, use Disconnect and quit in the tray.";
        if(state.Flag("dirty")) notice+=" Unapplied Studio changes will be lost.";
        if(MessageBox.Show(this,notice+"\n\nQuit Mic Control?","Mic Control",MessageBoxButton.YesNo,
            MessageBoxImage.Question,MessageBoxResult.No)!=MessageBoxResult.Yes || closing) return;
        busy=true;clock.Stop();DisableActions();
        await flight.WaitAsync();
        try
        {
            var response=await api.Request("quit",new {});
            if(!response.Flag("ok")) throw new InvalidOperationException("The service did not confirm quit.");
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
        string? message = state.Flag("dirty") || state.Flag("voiceMeasuring") ?
            "Close the editor with unfinished changes or measurements? You can also return to Studio first." :
            !tray && (live.Flag("active") || state.Get("monitor").Flag("on")) ?
            "The tray is unavailable. Closing this window can stop live audio. Close anyway?" : null;
        if(message!=null) e.Cancel=MessageBox.Show(this,message,"Mic Control",MessageBoxButton.YesNo,
             MessageBoxImage.Question,MessageBoxResult.No)!=MessageBoxResult.Yes;
    }
    private async Task DisconnectWindow()
    {
        closing=true; clock.Stop();
        DisposeEditor();
        if(!quitting && connected)
        {
            try { await api.Request("closing",new {}).WaitAsync(TimeSpan.FromSeconds(1)); }
            catch(Exception) { /* The local service may already have exited. */ }
        }
        api.Dispose();
        Application.Current.Shutdown();
    }

    private void Schedule()
    {
        if(closing || testMode || connecting) return;
        double sec = WindowState==WindowState.Minimized ? 6 :
            Editor.IsVisible ? 3 : live.Flag("active") && connected ? .45 : monitor.Flag("on") && connected ? 1 : 2.4;
        clock.Interval=TimeSpan.FromSeconds(sec);
        clock.Start();
    }

    private async Task Connect(bool launch)
    {
        if(connecting || closing) return;
        connecting=true; clock.Stop(); DisableActions();
        Retry.Visibility=Visibility.Collapsed;
        FooterText.Text="Connecting to the local engine…";
        try
        {
            await api.Connect(launch);
            await Refresh(true);
        }
        catch(Exception ex) { Offline(ex); }
        finally { connecting=false; Schedule(); }
    }
    private void Retry_Click(object sender,RoutedEventArgs e) => _=Connect(true);

    private async Task Refresh(bool force=false)
    {
        if(closing || busy || !flight.Wait(0)) return;
        clock.Stop();
        try { await ReadStatus(force); }
        catch(Exception ex) { Offline(ex); }
        finally { flight.Release(); Schedule(); }
    }
    private async Task ReadStatus(bool force)
    {
        var ping=await api.Ping();
        if(closing) return;
        if(ping.Flag("quitting") && !testMode)
        {
            ServiceQuit(); return;
        }
        if(force || !connected || state.Str("revision")!=ping.Str("revision"))
        {
            var fresh=await api.Request("state");
            if(closing) return;
            if(!fresh.Has("current") || !fresh.Has("live")) throw new InvalidOperationException("Incomplete mixer response.");
            state=fresh;
            directHealth=fresh.Get("directHealth");
            voice=fresh.Get("voice");
            monitor=state.Get("monitor");
            RenderMix();
            live=state.Get("live");
        }
        else
        {
            var latest=ping.Get("live");
            var health=ping.Get("directHealth");
            bool sameVoice=JsonElement.DeepEquals(voice,ping.Get("voice"));
            // A stopped engine can go hours without a change. Do not redraw
            // when a heartbeat only confirms the same state, or while a hidden
            // dashboard is not presenting the live meters.
            if(!busy && sameVoice && JsonElement.DeepEquals(directHealth,health) && tray==ping.Flag("tray") && actionError==null && !monitor.Flag("on") && !ping.Get("monitor").Flag("on") &&
                ((!latest.Flag("active") && JsonElement.DeepEquals(live,latest))
                 || ((WindowState==WindowState.Minimized || Editor.IsVisible) && !testMode)))
                return;
            live=latest;
            directHealth=health;
            voice=ping.Get("voice");
            monitor=ping.Get("monitor");
        }
        connected=true; tray=ping.Flag("tray");
        Retry.Visibility=Visibility.Collapsed;
        CloseButton.ToolTip=tray?"Close window and keep Mic Control in the tray":"Close window";
        RenderLive();
    }

    private async Task Command(string route, object body)
    {
        if(closing || busy || !connected) return;
        busy=true; clock.Stop(); DisableActions();
        await flight.WaitAsync();
        try
        {
            if(closing || !connected) return;
            actionError=null;
            try { await api.Request(route,body); }
            catch(InvalidOperationException ex)
            {
                actionError=ex.Message;
                errorUntil=DateTime.UtcNow.AddSeconds(9);
            }
            await ReadStatus(true);
        }
        catch(Exception ex) { Offline(ex); }
        finally { busy=false; flight.Release(); Schedule(); }
    }

    private string MonitorSource() => live.Flag("active") ? "cable" :
        state.Get("apo").Flag("detached") ? "preview" : "mic";

    private async void Listen_Click(object sender,RoutedEventArgs e)
    {
        if (monitor.Flag("on")) await Command("monitor",new {on=false});
        else await Command("monitor",new {on=true,source=MonitorSource()});
    }

    // The engine applies and saves these in one step, and keeps the boost across presets.
    private void Preset_Click(object sender,RoutedEventArgs e)
    {
        if(connected && !busy && !closing) PresetMenu().IsOpen=true;
    }
    private System.Windows.Controls.ContextMenu PresetMenu()
    {
        var menu=new System.Windows.Controls.ContextMenu { Style=(Style)FindResource("presetMenu"), PlacementTarget=PresetButton, Placement=System.Windows.Controls.Primitives.PlacementMode.Bottom };
        string active=state.Str("voicePreset");
        bool saved=false;
        foreach(var preset in state.List("voicePresets"))
        {
            string name=preset.Str("name"); bool builtin=preset.Flag("builtin");
            if(!builtin && !saved) { saved=true; menu.Items.Add(new System.Windows.Controls.Separator { Style=(Style)FindResource("presetLine") }); }
            // A plain TextBlock, or an underscore in the name would become a shortcut letter.
            var item=new System.Windows.Controls.MenuItem { Style=(Style)FindResource("presetItem"), IsChecked=name==active,
                Header=new System.Windows.Controls.TextBlock {Text=name,Foreground=Brushes.White,FontFamily=FontFamily} };
            item.Click+=async (_,_)=>await Command("presets/use",new {name,builtin});
            menu.Items.Add(item);
        }
        return menu;
    }
    private async void Boost_Click(object sender,RoutedEventArgs e) => await Command("boost",new {gain=voice.Number("boost")});
    private async void QuietOk_Click(object sender,RoutedEventArgs e) => await Command("voice-level/dismiss",new {});

    private void RenderVoice(bool apo)
    {
        double gain=state.Get("applied").Number("gain"), missing=voice.Number("short");
        string status=voice.Str("status");
        bool quiet=status=="quiet";
        VoiceInfo.Visibility=apo?Visibility.Visible:Visibility.Collapsed;
        VoiceText.Text=muted?"Muted":status switch {
            "clipping"=>"Overloading. Turn down the gain knob on your interface or mic.",
            "quiet"=>$"{voice.Number("speech"):0} dB   /   about {missing:0} dB too quiet",
            "ok"=>missing<=-9?$"{voice.Number("speech"):0} dB   /   louder than needed":$"{voice.Number("speech"):0} dB   /   good level",
            _=>"Shows after you talk in a call or game" };
        VoiceText.Foreground=muted?Paint.Label:status=="clipping"?Paint.Red:quiet?Paint.Warm:status=="ok"?Paint.Mint:Paint.Label;
        VoiceText.ToolTip=quiet && voice.Flag("knob")?"Best fix: turn up the gain knob on your audio interface or mic, then run Auto level in Studio.":
            "Windows' own level meter, read while other apps use the mic. No audio is recorded.";
        bool fixable=voice.Number("boost")-gain>=3;
        VoiceFix.Visibility=quiet && !muted && !voice.Flag("dismissed")?Visibility.Visible:Visibility.Collapsed;
        BoostButton.Visibility=fixable?Visibility.Visible:Visibility.Collapsed;
        BoostButton.Content=$"Set boost to {voice.Number("boost"):+0.#;-0.#;0} dB";
        BoostButton.IsEnabled=QuietOk.IsEnabled=connected && !busy;
    }

    private async void Mute_Click(object sender,RoutedEventArgs e) => await Command("mixer",new {micMute=!muted});
    private async void Live_Click(object sender,RoutedEventArgs e)
    {
        if(!connected || busy || closing) return;
        if(live.Flag("active")) await Command("live",new {start=false});
        else if(state.Get("apo").Flag("detached") && CanConnectMic()) await Command("hook",new {});
        else if(state.Get("apo").Flag("micConnected")) await OpenEditor("mic");
        else await OpenEditor("settings");
    }
    private async void Standard_Click(object sender,RoutedEventArgs e) {
        if(live.Flag("adaptive")) await Command("live",new {adaptive=false});
    }
    private async void Adaptive_Click(object sender,RoutedEventArgs e) {
        if(!live.Flag("adaptive")) await Command("live",new {adaptive=true});
    }
    private async void Game_Click(object sender,RoutedEventArgs e) =>
        await Command("live/game",new {action=live.Get("game").Flag("active")?"finish":"begin"});

    private void DisableActions() =>
        PresetButton.IsEnabled=BoostButton.IsEnabled=QuietOk.IsEnabled=CompareTake.IsEnabled=CheckMic.IsEnabled=DirectStatsButton.IsEnabled=Quit.IsEnabled=Listen.IsEnabled=LiveButton.IsEnabled=MuteButton.IsEnabled=Standard.IsEnabled=Adaptive.IsEnabled=Game.IsEnabled=false;

    private void Offline(Exception ex)
    {
        if(closing) return;
        connected=false;
        DisableActions();
        if(!IsVisible && !testMode) RevealOffline();
        Retry.Visibility=Visibility.Visible;
        Response.Configure(default); Trace.Set(default); Levels.Set(0);
        PresetArrow.Visibility=VoiceInfo.Visibility=Visibility.Collapsed;
        MixName.Text="Engine offline"; InputName.Text="No fresh microphone or cable status";
        ListenText.Text="Monitor"; Listen.Foreground=Brushes.White; EqTitle.Text="Voice EQ";
        showStats=watchingMic=false;
        DirectStats.Visibility=MicLevel.Visibility=Visibility.Collapsed; MicLevel.Set(0);
        ShowRoute(false); ToneRow.Visibility=Visibility.Visible; SessionTitle.Text="Voice settings";
        MicStatus.Text="Offline"; MicStatus.Foreground=MicDot.Fill=Paint.Warm;
        WindowsInput.Text="Unavailable"; Adapter.Text=MonitorInfo.Text=""; Phones.Text="No status";
        LowCut.Text=Bass.Text=Mids.Text=Presence.Text=Ratio.Text="-";
        LiveText.Text="Edit voice"; RunIcon.Visibility=Visibility.Collapsed; MuteText.Text="Mute unavailable"; Game.Content="Start game check";
        Standard.Tag=Adaptive.Tag=null;
        GateLabel.Text="Gate";
        Denoise.Text=Gate.Text=Ceiling.Text=Latency.Text=Cpu.Text=OutputPeak.Text="—";
        Counters(default);
        Dot.Fill=Status.Foreground=Paint.Warm; Status.Text="Offline";
        Hint.Text="Audio controls are paused. Reconnect only if you want the local service running.";
        Hint.Foreground=Paint.Warm;
        FooterText.Text=ex.Message; FooterText.ToolTip=ex.Message; FooterRight.Text="Disconnected";
    }
    private void RevealOffline()
    {
        Show();WindowState=WindowState.Normal;
    }

    private void RenderMix()
    {
        var mix=state.Get(state.Get("live").Flag("protected")?"applied":"current");
        bool enabled=mix.Flag("enabled") && !state.Flag("bypass");
        var dev=state.List("devices").FirstOrDefault(d=>d.Str("id")==state.Str("deviceId"));
        string channel=dev.Number("channels")==1 ? (mix.Str("route")=="in2" ? "Input 2 unavailable" : "Mono input") : mix.Str("route") switch {
            "guitar" when !mix.Get("guitar").Flag("mute")=>"Mic + guitar",
            "in2"=>"Input 2", "mix"=>"Mono mix", _=>"Input 1"
        };
        MixName.Text=enabled?state.Preset(mix):"Effects bypassed";
        MixName.ToolTip=MixName.Text;
        InputName.Text=dev.Has("id")?string.Join("   ·   ",new[] {
            dev.Str("adapter",dev.Str("name")),channel,$"{dev.Number("rate")/1000:0.#} kHz",
            $"Gain {mix.Number("gain"):+0.#;-0.#;0} dB"
        }):"Select an available microphone in Settings";
        InputName.ToolTip=dev.Str("name",InputName.Text);
        WindowsInput.Text=dev.Str("name","Choose microphone");
        Adapter.Text=dev.Str("adapter","No connected device");
        WindowsInput.ToolTip=Adapter.ToolTip=InputLabel();
        static string Band(JsonElement b) => $"{b.Number("gain"):+0.#;-0.#;0} dB";
        LowCut.Text=mix.Get("lowcut").Flag("on")?$"{mix.Get("lowcut").Number("freq"):0.#} Hz":"Off";
        Bass.Text=Band(mix.Get("bass")); Mids.Text=Band(mix.Get("mud")); Presence.Text=Band(mix.Get("presence"));
        Ratio.Text=mix.Get("comp").Flag("on")?$"{mix.Get("comp").Number("ratio"):0.#} : 1":"Off";
        Response.Configure(enabled?mix:default);
        var suppress=mix.Get("denoise");
        Denoise.Text=enabled && suppress.Flag("on")?suppress.Str("model")=="df3"?"DeepFilterNet3":"RNNoise":"Off";
        bool gating=enabled && mix.Get("gate").Flag("on");
        Gate.Text=gating?$"{mix.Get("gate").Number("thresh"):0.#} dB":"Off";
        Ceiling.Text=enabled && mix.Get("limiter").Flag("on")?$"{mix.Get("limiter").Number("ceiling"):0.#} dB":"Off";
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
        return d.Has("id") ? $"{d.Str("name")} ({d.Str("adapter")})" : "your selected microphone";
    }

    private bool CanConnectMic()
    {
        var apo=state.Get("apo");
        return apo.Flag("installed") && apo.Flag("onDevice") && !apo.Flag("restartNeeded");
    }

    private void ShowRoute(bool cable)
    {
        DirectStatsButton.Visibility=MicCard.Visibility=cable?Visibility.Collapsed:Visibility.Visible;
        CompareTake.Visibility=!cable && state.Flag("voiceReference")?Visibility.Visible:Visibility.Collapsed;
        if(cable) ToneRow.Visibility=DirectStats.Visibility=MicLevel.Visibility=Visibility.Collapsed;
        EngineCard.Visibility=HealthRow.Visibility=DiagnosticsLink.Visibility=EqEdit.Visibility=
            cable?Visibility.Visible:Visibility.Collapsed;
    }

    private void Signal_Click(object sender,RoutedEventArgs e)
    {
        if(!connected || busy || live.Flag("active")) return;
        showStats=!showStats;
        RenderLive();
    }

    private string DirectReadout(bool apo,bool listening,bool hearing,bool measuring)
    {
        bool watching=listening && monitor.Str("source")=="mic";
        if(watching!=watchingMic) showStats=watchingMic=watching;
        bool direct=!live.Flag("active") && !state.Get("apo").Flag("detached");
        DirectStatsButton.IsEnabled=direct;
        CompareTake.IsEnabled=CheckMic.IsEnabled=direct && apo && !measuring && !listening && !muted;
        if(!direct) showStats=false;
        if(live.Flag("active")) return "";
        ToneRow.Visibility=showStats?Visibility.Collapsed:Visibility.Visible;
        DirectStats.Visibility=showStats?Visibility.Visible:Visibility.Collapsed;
        SessionTitle.Text=showStats?"Signal health":"Voice settings";
        DirectStatsButton.Content=showStats?"Voice settings":"Signal health";
        if(!direct) { MicLevel.Visibility=Visibility.Collapsed; return ""; }
        var s=monitor.Get("status");
        bool fresh=watching && hearing && apo && monitor.Flag("fresh") && monitor.Number("ageMs",9999)<2200 &&
            s.Number("capturedFrames")>0 && s.Number("captureAgeMs",9999)<250 && s.Has("inputPeak");
        double peak=fresh?s.Number("inputPeak"):0;
        MicLevel.Set(peak);
        MicLevel.Visibility=watching?Visibility.Visible:Visibility.Collapsed;
        DirectPeak.Text=!fresh?"-":peak<0.000001?"Silent":$"{20*Math.Log10(peak):0.0} dBFS";
        DirectPeak.Foreground=!fresh?Paint.Label:peak>=1?Paint.Red:Paint.Mint;
        DirectDelay.Text=apo && state.Has("latency")?$"{state.Number("latency"):0.#} ms":"-";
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
        if(watching && !fresh)
        {
            MonitorInfo.Text="Waiting for microphone data";
            MonitorInfo.Foreground=Paint.Warm;
            return "Waiting for a fresh report from the selected microphone.";
        }
        if(!showStats || !apo || muted || measuring) return "";
        if(!watching) return "Start Monitor mic for live levels and gaps, or use Check mic for a six-second recording.";
        MonitorInfo.Text=$"{s.Number("latencyMs"):0.#} ms monitor delay   /   {s.Number("underruns"):N0} underruns";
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
        bool fresh=active && live.Flag("running") && link is not ("stale" or "" or "starting") && !status.Flag("ended");
        bool ready=fresh && !pending && error.Length==0 && !live.Has("reconnectSec");
        bool measuring=state.Flag("voiceMeasuring") || state.Flag("bypass");
        bool editing=state.Flag("dirty") || measuring;
        bool allowed=!editing && !pending && live.Flag("available") && !live.Get("check").Flag("busy");
        bool changeable=allowed && !(active && live.Flag("protected"));
        bool apo=state.Get("apo").Flag("micConnected") && !state.Get("apo").Flag("detached");
        muted=live.Flag("desiredMute");
        bool listening=monitor.Flag("on"), detached=state.Get("apo").Flag("detached");
        string source=listening?monitor.Str("source",MonitorSource()):MonitorSource();
        string monitorError=monitor.Str("error");
        bool hearing=listening && monitor.Flag("running") && !monitor.Flag("pending") && monitorError.Length==0;
        string listenLabel=source switch { "cable"=>"Monitor cable", "preview"=>"Preview mix", _=>"Monitor mic" };
        ListenText.Text=listening?"Stop monitor":listenLabel;
        Listen.Foreground=hearing?Paint.Mint:listening?Paint.Warm:Brushes.White;
        Listen.IsEnabled=listening || (!measuring && !live.Get("check").Flag("busy") &&
            (active ? ready && (link is "signal" or "quiet" or "muted") : detached ? live.Flag("available") : apo));
        string output=state.Get("monitor").Str("output");
        string outputName=state.Get("monitor").List("outputs").FirstOrDefault(o=>o.Str("id")==output)
            .Str("name",output=="default"?"Windows default":"Select headphones in Settings");
        Listen.ToolTip=listening?"Stop headphone monitoring":source switch {
            "preview"=>"Hear the Rust mix privately. Nothing is sent to CABLE Input.\n"+outputName,
            "cable"=>"Hear CABLE Output, including other clips, before Discord.\n"+outputName,
            _=>"Hear the Windows mic through "+outputName };
        ShowRoute(active);
        // Protected mode and the cable own the sound while they run; unsaved Studio edits must not be thrown away.
        PresetButton.IsEnabled=!active && !measuring && !live.Flag("protected") && !state.Flag("dirty") && state.List("voicePresets").Any();
        PresetButton.ToolTip=state.Flag("dirty")?"Studio has unsaved changes. Apply or revert them first.":"Switch your voice preset";
        PresetArrow.Visibility=PresetButton.IsEnabled?Visibility.Visible:Visibility.Collapsed;
        RenderVoice(apo);
        var current=state.Get(live.Flag("protected")?"applied":"current");
        bool bypassed=measuring || !current.Flag("enabled");
        bool smart=active || (listening && source=="preview") ? live.Flag("smartGate") || live.Flag("adaptive") :
            apo && state.Get("apo").Flag("smartActive");
        GateLabel.Text=smart && !bypassed && current.Get("gate").Flag("on")?"Smart Gate":"Gate";
        bool missing=state.Get("apo").List("missingPlugins").Any() || state.List("crashGuard").Any();
        EqTitle.Text=active?"Voice EQ  /  Cable":apo?"Voice EQ":
            listening && source=="preview"?"Voice EQ  /  Headphones":"Voice EQ  /  Inactive";
        MicStatus.Text=!apo?(detached?"Disconnected":"Check setup"):muted?"Muted":
            bypassed?"Bypassed":missing?"Check effects":"Connected";
        MicDot.Fill=MicStatus.Foreground=!apo || bypassed || missing?Paint.Warm:muted?Paint.Red:Paint.Mint;
        Phones.Text=outputName; Phones.ToolTip=outputName;
        MonitorInfo.Text=monitorError.Length>0?"Check headphones":!listening?"Off":
            !hearing?"Connecting":source=="preview"?"Private preview":"Listening to microphone";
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
        LiveButton.Background=active?StopFill:Paint.Mint;
        LiveButton.Foreground=active?Paint.Red:StartText;
        MuteButton.IsEnabled=!measuring && (active || apo) && !live.Flag("mutePending");
        MuteText.Text=live.Flag("mutePending")?"Switching…":muted?"Unmute":active?"Mute cable":"Mute mic";
        MuteButton.Foreground=muted?Paint.Red:Brushes.White;
        MuteButton.ToolTip=active?"Mute the Rust Live cable only":apo?"Mute the processed Windows microphone":"Connect the microphone first.";
        string info=!active?"Off":live.Has("reconnectSec")?$"Retrying · {live.Number("reconnectSec"):0} s":
            error.Length>0?"Interrupted":link=="stale"?"No fresh data":pending?"Switching":
            !fresh?"Starting":muted || status.Flag("muted")?"Muted":link switch {
                "signal"=>"Cable signal","quiet"=>"Cable quiet","waiting"=>"No cable write","buffering"=>"Buffering", _=>"Waiting"};
        Status.Text=info;
        Dot.Fill=Status.Foreground=error.Length>0?Paint.Red:!active?Paint.Label:
            !ready || muted || link is "waiting" or "buffering"?Paint.Warm:Paint.Mint;
        double peak=ready && (link is "signal" or "quiet") && !muted?status.Number("peak"):0;
        Levels.Set(peak);
        OutputPeak.Text=peak>0?$"{20*Math.Log10(peak):0.0} dBFS":ready && muted?"Muted":"—";
        Latency.Text=fresh && pulse.Has("pathMs")?$"{pulse.Number("pathMs"):0.0} ms":"—";
        Cpu.Text=fresh && status.Has("recentCpuPct")?$"{status.Number("recentCpuPct"):0.0} %":"—";
        Trace.Set(fresh?pulse.Get("trend"):default);
        bool checking=game.Flag("active");
        bool completed=!checking && game.Has("blocks");
        Game.IsEnabled=checking || ready;
        Game.Content=checking?"Finish game check   "+Elapsed(game.Number("seconds")):"Start game check";
        var sample=active?status:default;
        if(active) SessionTitle.Text=checking?"Game check   ·   "+Elapsed(game.Number("seconds")):
            "Session health";
        Counters(checking?game:sample);
        string directHint=DirectReadout(apo,listening,hearing,measuring);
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
            editing && live.Flag("protected")?"Protected mode is holding the applied sound. Review changes in Studio.":
            editing?"Finish the current measurement or apply or revert Studio edits first.":
            directHint.Length>0?directHint:
            listening?listeningHint:
            active && completed?$"Last game   ·   {Elapsed(game.Number("seconds"))}   ·   {game.Number("dropouts")} dropouts   ·   {game.Number("interruptions")} interruptions   ·   {game.Number("overBudget")} slow blocks":
            !active && live.Get("check").Flag("busy")?"An offline performance check is running. Open Diagnostics for progress.":
            !active && apo && muted?"Your microphone is muted for apps using this input.":
            !active && apo && bypassed?"Effects are bypassed. Open Studio to restore your voice settings.":
            !active && apo && missing?"Some effects are unavailable. Check your plugins in Settings.":
            !active && apo?$"Choose {InputLabel()} as the microphone in Discord and games. Your preset applies directly to this input.":
            !active && !apo && !reconnect?"Choose Set up mic to check the Windows microphone connection.":
            !active && detached?$"Your voice effects are disconnected. Choose Connect mic to apply them to {InputLabel()}.":
            muted?"The virtual cable is muted. The physical microphone is separate.":
            $"Local output   ·   {live.Number("recoveries")} recoveries   ·   {sample.Number("micGlitches")} microphone gaps   ·   {sample.Number("clipRuns")} clipping events";
        Hint.Text=hint; Hint.ToolTip=hint;
        Hint.Foreground=warning.Length>0 || (!active && !apo && !listening)?Paint.Warm:Paint.Label;
        FooterText.Text=listening?(hearing?"Listening   /   ":"Monitor waiting   /   ")+outputName:active?"Microphone   →   Rust Live   →   CABLE Input":
            apo?"Windows microphone   /   "+(muted?"Muted":bypassed?"Effects off":"Direct input"):
            detached?"Windows microphone   /   Disconnected":"Check microphone settings";
        FooterText.ToolTip=FooterText.Text;
        FooterRight.Text=active?Elapsed(status.Number("elapsedSec"))+"   ·   "+(adaptive?"Adaptive":"Standard"):
            tray?"Closing keeps Mic Control in the tray":"Local controls";
    }
    private static string Elapsed(double seconds) => TimeSpan.FromSeconds(Math.Clamp(seconds,0,315360000)).ToString(seconds>=3600?@"hh\:mm\:ss":@"mm\:ss",CultureInfo.InvariantCulture);
}