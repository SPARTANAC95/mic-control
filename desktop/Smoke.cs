using Microsoft.Web.WebView2.Core;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace MicControl;

public partial class MainWindow
{
    private static void Require(bool ok,string hint)
    {
        if(!ok) throw new InvalidOperationException(hint);
    }
    private void SaveView(string name)
    {
        var view=(FrameworkElement)Content;
        UpdateLayout();
        RenderView(name,view);
    }

    // Remote or offscreen windows can be constrained by the current
    // display. Exercise the actual WPF layout at the requested logical
    // size independently of the HWND's maximum dimensions.
    private void CheckLayout(string name,int width,int height,double scale=1)
    {
        var view=FrameBorder;
        UpdateLayout();
        var previous=view.RenderSize;
        var targetSize=new Size(width,height);
        try
        {
            FitDashboard(targetSize);
            view.UpdateLayout();
            view.Measure(targetSize);
            view.Arrange(new Rect(targetSize));
            Require(Math.Abs(view.ActualWidth-width)<=1 && Math.Abs(view.ActualHeight-height)<=1,
                $"Layout size mismatch: {view.ActualWidth} × {view.ActualHeight}");
            RenderView(name,view,scale);
            if(Shortcuts.IsVisible)
            {
                var top=ShortcutSheet.TranslatePoint(new Point(),Shortcuts).Y;
                Require(top>=0 && top+ShortcutSheet.ActualHeight<=Shortcuts.ActualHeight+1 &&
                    TrayCheckHint.TranslatePoint(new Point(0,TrayCheckHint.ActualHeight),ShortcutSheet).Y<=ShortcutSheet.ActualHeight-8 &&
                    TrayCheckTitle.TranslatePoint(new Point(TrayCheckTitle.ActualWidth,0),ShortcutSheet).X<=
                        TrayCheckButton.TranslatePoint(new Point(),ShortcutSheet).X,
                    $"Tray check clipped the shortcut sheet at {width} × {height}");
            }
            if(name.StartsWith("direct-") || name=="shared-eq") Response.CheckCaptionTargets();
            Require(OverviewScroll.ComputedVerticalScrollBarVisibility!=Visibility.Visible,
                $"Unexpected scrolling for {name} at {width} × {height}");
            Require(HealthCard.TranslatePoint(new Point(0,HealthCard.ActualHeight),Overview).Y<=Overview.ActualHeight-38,
                $"Lower controls clipped at {width} × {height}");
            Require(LiveButton.TranslatePoint(new Point(LiveButton.ActualWidth,0),Dashboard).X<=Dashboard.ActualWidth+1 &&
                MuteButton.TranslatePoint(new Point(MuteButton.ActualWidth,0),Dashboard).X<=LiveButton.TranslatePoint(new Point(0,0),Dashboard).X &&
                (!MuteKey.IsVisible || MuteKey.TranslatePoint(new Point(MuteKey.ActualWidth,0),MuteButton).X<MuteButton.ActualWidth),
                $"Action controls clipped at {width} × {height}");
            foreach(var field in new[]{DeviceText,Denoise,Gate,Ceiling,LiveText,MuteText,ListenText})
            {
                if(!field.IsVisible) continue;
                var sample=new System.Windows.Controls.TextBlock {Text=field.Text,FontFamily=field.FontFamily,
                    FontSize=field.FontSize,FontWeight=field.FontWeight};
                TextOptions.SetTextFormattingMode(sample,TextOptions.GetTextFormattingMode(field));
                sample.Measure(new Size(double.PositiveInfinity,double.PositiveInfinity));
                Require(field.ActualWidth+1>=sample.DesiredSize.Width,$"Clipped {field.Name} at {width} × {height}");
            }
        }
        finally
        {
            FitDashboard(previous);
            view.UpdateLayout();
            view.Measure(previous);
            view.Arrange(new Rect(previous));
            UpdateLayout();
        }
    }

    private void RenderView(string name,FrameworkElement view,double scale=1)
    {
        int w=(int)Math.Ceiling(view.ActualWidth), h=(int)Math.Ceiling(view.ActualHeight);
        var image=new RenderTargetBitmap((int)Math.Ceiling(w*scale),(int)Math.Ceiling(h*scale),
            96*scale,96*scale,PixelFormats.Pbgra32);
        var background=new DrawingVisual();
        using(var dc=background.RenderOpen())
        {
            dc.DrawRectangle(Background,null,new Rect(0,0,w,h));
            dc.DrawRectangle(new VisualBrush(view){ViewboxUnits=BrushMappingMode.Absolute,Viewbox=new Rect(0,0,w,h)},null,new Rect(0,0,w,h));
        }
        image.Render(background);
        var png=new PngBitmapEncoder();
        png.Frames.Add(BitmapFrame.Create(image));
        using var file=File.Create("output/desktop-check/"+name+".png");
        png.Save(file);
    }
    private static async Task Until(Func<bool> test,int seconds=6)
    {
        for(int i=0;i<20*seconds;i++) { if(test()) return; await Task.Delay(50); }
        throw new TimeoutException("Desktop operation did not finish.");
    }

    // Only the local, synthetic --port 47828 fixture is used for this test.
    // Never connect to the real engine, issue live commands or grant permissions.
    internal async Task SmokeTest()
    {
        if(!testMode) throw new InvalidOperationException();
        Directory.CreateDirectory("output/desktop-check");
        WindowStartupLocation=WindowStartupLocation.Manual;
        ShowActivated=false; ShowInTaskbar=false; Left=-24000; Top=-24000;
        Width=1150; Height=782;
        Show();
        await Connect(false);
        Require(connected && !live.Flag("active"),"Expected the isolated idle mixer.");
        await CheckTransport(state);
        var echo=await api.Request("desktop-check",new {action="begin",micMute=true});
        Require(echo.Get("received").Flag("micMute") && echo.Get("received").Str("action")=="begin",
            "The local service did not receive the complete native control payload.");
        // This endpoint exists only on the isolated fixture. Exercise the
        // real JSON routes against its temporary mixer and never start audio.
        bool startingMute=muted, startingProfile=live.Flag("adaptive");
        await Command("detach",new {expectedRevision=state.Str("revision"),deviceId=state.Str("deviceId")});
        Require(LiveButton.IsEnabled && LiveText.Text=="Connect mic","Missing one-click reconnect");
        Live_Click(this,new RoutedEventArgs());
        await Until(()=>!busy,22);
        Require(state.Get("apo").Flag("micConnected") && !live.Flag("active") && LiveText.Text=="Edit voice",
            $"Direct reconnect failed. {FooterText.Text} {Hint.Text}");
        await Command("mixer",new {micMute=!startingMute});
        Require(muted!=startingMute,"Native mute command was not applied to the fixture.");
        await Command("mixer",new {micMute=startingMute});
        // Quick controls: one step in the engine, saved, boost kept.
        double startingBoost=state.Get("applied").Number("gain");
        await Command("boost",new {gain=12});
        Require(state.Get("applied").Number("gain")==12 && !state.Flag("dirty"),"Boost was not applied and saved");
        await Command("presets/use",new {name="Broadcast Clear",builtin=true});
        Require(MixName.Text=="Broadcast Clear" && state.Str("voicePreset")=="Broadcast Clear" && state.Get("applied").Number("gain")==12 &&
            PresetButton.IsEnabled && PresetArrow.IsVisible,"Preset switch");
        var menu=PresetMenu();
        // Never show a real popup while testing. WPF clamps popups to a visible display.
        menu.Visibility=Visibility.Visible;
        menu.Measure(new Size(500,700));
        menu.Arrange(new Rect(menu.DesiredSize));
        menu.UpdateLayout();
        Require(menu.Items.OfType<System.Windows.Controls.MenuItem>().Count()==state.List("voicePresets").Count() &&
            menu.Items.OfType<System.Windows.Controls.MenuItem>().Count(i=>i.IsChecked)==1,"Preset menu");
        var shot=new RenderTargetBitmap((int)Math.Ceiling(menu.ActualWidth),(int)Math.Ceiling(menu.ActualHeight),96,96,PixelFormats.Pbgra32);
        shot.Render(menu);
        var menuPng=new PngBitmapEncoder(); menuPng.Frames.Add(BitmapFrame.Create(shot));
        using(var stream=File.Create("output/desktop-check/preset-menu.png")) menuPng.Save(stream);
        var search=(System.Windows.Controls.TextBox)menu.Template.FindName("PresetSearch",menu);
        search.Text="broad";
        Require(menu.Items.OfType<System.Windows.Controls.MenuItem>().Count(i=>i.Visibility==Visibility.Visible)==1,
            "Preset filtering failed");
        var filterHint=(System.Windows.Controls.TextBlock)menu.Template.FindName("FilterHint",menu);
        Require(filterHint.Text.Contains("Enter"),"A unique search lost its apply shortcut");
        search.Text="a";
        Require(filterHint.Text.Contains("matches"),"Ambiguous search suggested an immediate apply");
        search.Text="no_such_voice_preset";
        Require(!menu.Items.OfType<System.Windows.Controls.MenuItem>().Any(i=>i.Visibility==Visibility.Visible),
            "Unmatched preset search left stale results");
        search.Clear();
        await Command("presets/use",new {name="Flat",builtin=true});
        await Command("boost",new {gain=startingBoost});
        BeginGainEntry();
        GainEntry.Text="+19";
        Require(await CommitGainEntry(),"A valid gain entry was refused");
        Require(GainEntry.Text=="+19" && GainSlider.Value==19 && SavedGain==19 && undoGain!=null,
            "A saved 19 dB boost was not reflected in the exact and drag controls");
        await UndoBoost();
        Require(SavedGain==startingBoost && undoGain==null,"Native fast gain undo failed");
        await Command("live",new {adaptive=!startingProfile});
        Require(live.Flag("adaptive")!=startingProfile,"Native profile change failed in the fixture.");
        await Command("live",new {adaptive=startingProfile});
        Require(muted==startingMute && live.Flag("adaptive")==startingProfile && !live.Flag("active"),
            "Original state was not restored after the native commands.");
        Console.WriteLine("Synthetic mute, unmute and profile switching passed.");
        await CheckMiniActions();
        await CheckTrayLifecycle();
        Require(!OwnPage("http://example.com/") && !OwnPage("http://127.0.0.1:47820/"),"Unexpected navigation allowed");
        var template=state.List("presets").Single(p=>p.Str("name")=="Podcast Deep").Get("settings");
        Require(state.Preset(template)=="Podcast Deep","Preset identity");
        Response.Configure(template);
        Require(Response.Response(380)<-2 && Response.Response(3800)>1 && Response.Response(35)<-15,"Filter response");
        if(Environment.GetCommandLineArgs().Contains("--measure-plot")) Response.MeasureHover();
        Require(!live.Get("game").Flag("active") && !Game.IsEnabled, "Idle game control");
        Require(browser==null,"Started the editor on the overview");
        var mixer=System.Text.Json.Nodes.JsonNode.Parse(state.GetRawText())!.AsObject();
        mixer["current"]=System.Text.Json.Nodes.JsonNode.Parse(template.GetRawText());
        mixer["voicePreset"]="Podcast Deep";
        mixer["current"]!["gain"]=5;
        mixer["current"]!["gate"]!["thresh"]=-45;
        mixer["applied"]=mixer["current"]!.DeepClone();
        mixer["live"]!["smartGate"]=true;
        mixer["live"]!["blocked"]=null;
        mixer["dirty"]=false;
        mixer["apo"]!["detached"]=true;
        state=JsonSerializer.SerializeToElement(mixer);
        live=state.Get("live");
        RenderMix();RenderLive();
        Require(MixName.Text=="Podcast Deep" && !MuteButton.IsEnabled,"Disconnected mixer");
        Require(Listen.IsEnabled && ListenText.Text=="Preview mix" && EqTitle.Text.Contains("Inactive"),"Detached route");
        var idleMonitor=monitor;
        monitor=JsonSerializer.SerializeToElement(new {on=true,source="preview",running=true});
        RenderLive();
        Require(ListenText.Text=="Stop monitor" && Hint.Text.Contains("Private preview") && !MuteButton.IsEnabled,"Private preview state");
        monitor=idleMonitor;
        RenderLive();
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        // Benchmark an actual idle snapshot. The synthetic running view is
        // only used to verify layout and guarded state transitions below.
        await ReadStatus(true);
        if(Environment.GetCommandLineArgs().Contains("--measure-idle"))
        {
            using var self=Process.GetCurrentProcess();
            await Task.Delay(3500);
            await ReadStatus(false);
            await Task.Delay(2000);
            self.Refresh();
            long before=self.WorkingSet64;
            var first=self.TotalProcessorTime;
            var timer=Stopwatch.StartNew();
            for(int k=0;k<10;k++) { await Task.Delay(2400); await ReadStatus(false); }
            self.Refresh();
            Console.WriteLine($"Idle desktop only, editor unopened: {before/1048576.0:F1} MiB resident, {self.PrivateMemorySize64/1048576.0:F1} MiB private, {(self.TotalProcessorTime-first).TotalSeconds/timer.Elapsed.TotalSeconds*100:F2}% of one core in {timer.Elapsed.TotalSeconds:F1} s.");
        }
        else
        {
            // The first second includes startup and tiered JIT work. It is
            // useful to check a heartbeat here, not to report it as idle CPU.
            await ReadStatus(false);
            await ReadStatus(false);
            Require(connected && !live.Flag("active"),"Idle heartbeat changed mixer state");
        }
        state=JsonSerializer.SerializeToElement(mixer);
        live=state.Get("live");
        RenderMix(); RenderLive();
        SaveView("idle");
        RequestMini();
        SaveView("mini-disconnected");
        Require(!MiniMute.IsEnabled && !MiniMore.IsEnabled && MiniStatus.Text=="Mic effects off" &&
            MiniStatus.ToolTip.ToString()!.Contains("still use the Windows mic"),
            "Detached Mini controls implied the physical mic was disconnected");
        Require(MiniListen.IsEnabled && MiniListen.ToolTip.ToString()!.Contains("headphones only") &&
            System.Windows.Automation.AutomationProperties.GetName(MiniListen).Contains("headphones only"),
            "Private preview was indistinguishable from monitoring an attached mic");
        monitor=JsonSerializer.SerializeToElement(new {on=true,source="preview",running=true});
        RenderLive();
        SaveView("mini-preview");
        Require(!MiniMute.IsEnabled && MiniListenMark.IsVisible && MiniStatus.Text=="Private preview" &&
            System.Windows.Automation.AutomationProperties.GetName(MiniListen).Contains("Stop"),
            "The private monitor did not expose a Stop action");
        monitor=JsonSerializer.SerializeToElement(new {on=false,source="preview",error="Headphones unavailable"});
        RenderLive();
        SaveView("mini-monitor-error");
        Require(MiniDevice.Text=="Headphones unavailable" && !MiniListenMark.IsVisible,
            "Mini failed to report the headphone error");
        monitor=idleMonitor; RenderLive();
        RestoreFull();
        Require(LiveText.Text=="Connect mic" && LiveButton.IsEnabled && EngineCard.Visibility==Visibility.Collapsed,
            "Detached overview must offer direct connection without starting a cable.");
        mixer["apo"]!["onDevice"]=false;
        state=JsonSerializer.SerializeToElement(mixer);
        RenderLive();
        Require(LiveButton.IsEnabled && LiveText.Text=="Set up mic","Missing setup link for an unregistered mic");
        mixer["apo"]!["onDevice"]=true;
        mixer["apo"]!["detached"]=false;
        mixer["apo"]!["micConnected"]=true;
        mixer["apo"]!["smartActive"]=true;
        mixer["apo"]!["missingPlugins"]=new System.Text.Json.Nodes.JsonArray();
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        Require(MicStatus.Text=="Connected" && ListenText.Text=="Monitor mic" && LiveText.Text=="Edit voice" &&
            MuteButton.IsEnabled && ToneRow.IsVisible && !EngineCard.IsVisible && !Standard.IsVisible &&
            Hint.Text.Contains("Analogue 1 + 2") && !Hint.Text.Contains("CABLE"),"Direct microphone view");
        Require(GateLabel.Text=="Smart Gate" && Gate.Text=="Adaptive" && Gate.ToolTip.ToString()!.Contains("-45 dB"),
            "Direct Smart Gate indicator");
        mixer["apo"]!["smartActive"]=false;
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        Require(GateLabel.Text=="Gate" && Gate.Text=="-45 dB","Inactive cable preference leaked into the direct gate");
        mixer["apo"]!["smartActive"]=true;
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        SaveView("direct");
        CheckLayout("direct-wide",1180,808);
        CheckLayout("direct-matched",1150,782);
        BeginGainEntry();
        GainEntry.Text="-2.25";
        CheckLayout("exact-gain",1180,808);
        Require(GainSlider.Value==-2.25 && GainNote.Text.Contains(ShowGain(-7.25)) && !gainTimer.IsEnabled,
            "Negative gain preview lost the signed change");
        CancelGainChange();
        Require(GainSlider.Value==5 && SavedGain==5,"Preview changed the saved gain");
        CheckLayout("direct-150",1070,742,1.5);
        CheckLayout("direct-125",1024,704,1.25);
        CheckLayout("direct-tall",925,808);
        CheckLayout("direct-flat",1180,650);
        CheckLayout("direct-small",925,650);
        var shared=mixer.DeepClone();
        shared["current"]!["lowcut"]!["freq"]=120;
        shared["current"]!["bass"]!["freq"]=120;
        shared["current"]!["sibilance"]=JsonSerializer.SerializeToNode(new {freq=5500,gain=-2,q=2});
        shared["current"]!["air"]=JsonSerializer.SerializeToNode(new {freq=9800,gain=3,q=.8});
        shared["current"]!["hicut"]=JsonSerializer.SerializeToNode(new {freq=14000,on=true});
        state=JsonSerializer.SerializeToElement(shared);
        RenderMix(); RenderLive();
        CheckLayout("shared-eq",925,650,1.5);
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        Require(GainEntry.Text=="+5" && GainSlider.Value==5 && AutoLevel.IsEnabled,"Lost direct gain or Auto level");
        var alternate=mixer.DeepClone();
        alternate["devices"]![0]!["rate"]=96000;
        alternate["current"]!["denoise"]!["on"]=true;
        alternate["current"]!["route"]="stereo";
        alternate["apo"]!["smartActive"]=false;
        state=JsonSerializer.SerializeToElement(alternate);
        RenderMix(); RenderLive();
        Require(InputName.Text.Contains("Stereo") && Denoise.Text=="Paused" && Denoise.ToolTip.ToString()!.Contains("48 kHz"),
            "Overview misreported stereo routing or suppression at 96 kHz");
        alternate["latency"]=4;
        alternate["guitarLatency"]=9;
        alternate["devices"]![0]!["channels"]=2;
        state=JsonSerializer.SerializeToElement(alternate);
        RenderMix(); RenderLive();
        Require(DirectDelay.Text=="9 ms","Effects delay omitted the slower second channel");
        alternate["devices"]![0]!["channels"]=1;
        state=JsonSerializer.SerializeToElement(alternate);
        RenderMix(); RenderLive();
        Require(DirectDelay.Text=="4 ms","A mono mic inherited an inactive guitar delay");
        alternate["devices"]![0]!["rate"]=0;
        state=JsonSerializer.SerializeToElement(alternate);
        RenderMix(); RenderLive();
        Require(DirectDelay.Text=="-" && InputName.Text.Contains("unknown"),"Unknown sample rate produced a delay estimate");
        alternate["devices"]![0]!["rate"]=48000;
        alternate["devices"]![0]!["channels"]=2;
        alternate["guitarLatency"]=null;
        state=JsonSerializer.SerializeToElement(alternate);
        RenderMix(); RenderLive();
        Require(DirectDelay.Text=="4 ms","A legacy mic-only latency report was lost");
        alternate["bypass"]=true;
        state=JsonSerializer.SerializeToElement(alternate);
        RenderMix(); RenderLive();
        Require(MuteButton.IsEnabled && !GainSlider.IsEnabled && !DenoiseEdit.IsEnabled && !GateEdit.IsEnabled &&
            !CeilingEdit.IsEnabled && !RatioEdit.IsEnabled, "A/B blocked mute or allowed gain or effect edits");
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        UpdateLayout();
        Response.CheckInspection(true);
        SaveView("inspect");
        Response.CheckInspection(false);
        Response.CheckNumericReadout();
        SaveView("readout");
        Response.CheckInspection(false);
        HandleOverviewKey(System.Windows.Input.Key.F1,System.Windows.Input.ModifierKeys.None,false);
        SaveView("shortcuts");
        var reserved=mixer.DeepClone();
        reserved["hotkeys"]=System.Text.Json.Nodes.JsonNode.Parse("""{"tray":true,"ok":true,"mute":"ctrl+p"}""");
        state=JsonSerializer.SerializeToElement(reserved); RenderLive();
        SaveView("shortcuts-global");
        Require(GlobalMuteShortcut.IsVisible && GlobalMuteShortcut.Text=="Ctrl + P" &&
            !PresetShortcut.Text.Contains("Ctrl"),"F1 repeated the global mute shortcut for another action");
        CheckTrayDiagnostics();
        state=JsonSerializer.SerializeToElement(mixer); RenderLive();
        HandleOverviewKey(System.Windows.Input.Key.Escape,System.Windows.Input.ModifierKeys.None,false);
        Require(!Shortcuts.IsVisible && browser==null && !trayCheckTimer.IsEnabled,
            "Closing shortcuts left the tray check running or started the editor");
        var priorVoice=voice;
        foreach(var (sample,text,fix) in new[] {
            ("{\"status\":\"ok\",\"boost\":16,\"short\":1,\"knob\":false,\"speech\":-38,\"peak\":-22}","good level",false),
            ("{\"status\":\"clipping\",\"boost\":null,\"short\":0,\"knob\":true,\"speech\":-9,\"peak\":0}","Overloading",false),
            ("{\"status\":\"quiet\",\"boost\":24,\"short\":19,\"knob\":true,\"dismissed\":true,\"speech\":-52.5,\"peak\":-31.7}","too quiet",false),
            ("{\"status\":\"quiet\",\"boost\":24,\"short\":19,\"knob\":true,\"dismissed\":false,\"speech\":-52.5,\"peak\":-31.7}","too quiet",true) })
        {
            voice=JsonSerializer.Deserialize<JsonElement>(sample); RenderLive();
            Require(VoiceText.Text.Contains(text) && VoiceFix.IsVisible==fix,"Voice level: "+text);
        }
        Require(BoostButton.Content.ToString()=="Set gain to +24 dB","Boost suggestion");
        SaveView("direct-quiet");
        CheckLayout("quiet-small",925,650);
        Require(OverviewScroll.ScrollableHeight<=1,"A quiet voice caused unnecessary scrolling");
        voice=priorVoice; RenderLive();
        Width=930;Height=680;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        SaveView("direct-compact");
        Require(HealthCard.TranslatePoint(new Point(0,HealthCard.ActualHeight),Overview).Y<Overview.ActualHeight-38,
            "Compact dashboard hid direct controls");
        double beforeGain=SavedGain;
        mixer["current"]!["gain"]=19;
        mixer["applied"]!["gain"]=19;
        var originalName=mixer["voicePreset"]!.GetValue<string>();
        mixer["voicePreset"]="An extended custom voice preset name, with underscores __ and extra words";
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        SaveView("long-name");
        RequestMini();
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        SaveView("mini");
        Require(MiniGain.Text=="+19 dB" && MiniStatus.Text=="Mic unmuted" && MiniAction.Text=="Mute mic",
            "Mini did not reflect exact gain or current mic state");
        var exact=mixer.DeepClone();
        exact["current"]!["gain"]=19.25;
        exact["applied"]!["gain"]=19.25;
        ApplySnapshot(JsonSerializer.SerializeToElement(exact));
        SaveView("mini-exact");
        MiniGain.Measure(new Size(double.PositiveInfinity,double.PositiveInfinity));
        Require(MiniGain.Text==ShowGain(19.25)+" dB" && MiniGain.DesiredSize.Width<=((FrameworkElement)MiniGain.Parent).ActualWidth,
            "Mini clipped a two-decimal input gain");
        var draft=mixer.DeepClone();
        draft["dirty"]=true;
        draft["live"]!["protected"]=true;
        draft["current"]!["enabled"]=false;
        draft["current"]!["gain"]=19.75;
        draft["applied"]!["gain"]=3.25;
        ApplySnapshot(JsonSerializer.SerializeToElement(draft));
        SaveView("mini-held");
        Require(MiniStatus.Text=="Mic on  ·  Saved" && MiniGain.Text==ShowGain(3.25)+" dB" &&
            !MiniMore.IsEnabled && MicStatus.Text=="Connected","Protected Mini reported the held draft as audible");
        draft["live"]!["protected"]=false;
        draft["current"]!["enabled"]=true;
        ApplySnapshot(JsonSerializer.SerializeToElement(draft));
        SaveView("mini-draft");
        Require(MiniStatus.Text=="Mic on  ·  Preview" && MiniGain.Text==ShowGain(19.75)+" dB" && !MiniMore.IsEnabled,
            "Mini reported the saved gain during a Studio preview");
        ApplySnapshot(JsonSerializer.SerializeToElement(mixer));
        RestoreFull();
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        Require(GainEntry.Text=="+19" && GainSlider.Value==19 && PresetArrow.IsVisible &&
            PresetArrow.TranslatePoint(new Point(PresetArrow.ActualWidth,0),Dashboard).X<Listen.TranslatePoint(new Point(0,0),Dashboard).X,
            "Preset overran the primary controls or hid the exact gain");
        Width=MinWidth; Height=MinHeight;
        var mutedMixer=mixer.DeepClone();
        mutedMixer["live"]!["desiredMute"]=true;
        mutedMixer["devices"]![0]!["name"]="Microphone array with a very long custom Windows input label on this machine";
        mutedMixer["devices"]![0]!["adapter"]="Studio audio interface with multiple recording inputs and a long manufacturer name";
        ApplySnapshot(JsonSerializer.SerializeToElement(mutedMixer));
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        SaveView("minimum-muted");
        CheckLayout("muted-wide",1180,808);
        Require(MuteText.Text=="Unmute" && MicStatus.Text=="Muted" && !AutoLevel.IsEnabled && !CheckMic.IsEnabled &&
            !VoiceFix.IsVisible && AutoLevel.ToolTip.ToString()!.Contains("Unmute") &&
            GainEntry.TranslatePoint(new Point(GainEntry.ActualWidth,0),Overview).X<Overview.ActualWidth &&
            HealthCard.TranslatePoint(new Point(0,HealthCard.ActualHeight),Overview).Y<Overview.ActualHeight-38,
            "Minimum size hid the muted state or allowed a measurement");
        RequestMini();
        SaveView("mini-muted");
        Require(MiniStatus.Text=="Mic muted" && MiniAction.Text=="Unmute" && MiniDevice.Text==InputLabel(),
            "Missing muted status or selected input in Mini");
        var beforeRecovery=directHealth;
        mutedMixer["directHealth"]=System.Text.Json.Nodes.JsonNode.Parse("""{"status":"recovering"}""");
        ApplySnapshot(JsonSerializer.SerializeToElement(mutedMixer));
        Require(MiniStatus.Text=="Mic reconnecting" && !MiniMute.IsEnabled,
            "Mini offered to unmute a missing input or reported an unconfirmed mute");
        mutedMixer["apo"]!["micConnected"]=false;
        mutedMixer["directHealth"]!["status"]="disconnected";
        ApplySnapshot(JsonSerializer.SerializeToElement(mutedMixer));
        Require(MiniStatus.Text=="Mic offline" && !MiniMute.IsEnabled,"Mini mistook a missing device for detached effects");
        mutedMixer["directHealth"]!["status"]="setup";
        ApplySnapshot(JsonSerializer.SerializeToElement(mutedMixer));
        Require(MiniStatus.Text=="Check mic setup" && !MiniMute.IsEnabled,"Mini mistook missing setup for a missing device");
        directHealth=beforeRecovery;
        RestoreFull();
        Width=930; Height=680;
        mixer["voicePreset"]=originalName;
        mixer["current"]!["gain"]=beforeGain;
        mixer["applied"]!["gain"]=beforeGain;
        state=JsonSerializer.SerializeToElement(mixer);
        live=state.Get("live");
        RenderMix(); RenderLive();
        var priorHealth=directHealth;
        directHealth=JsonSerializer.SerializeToElement(new {status="healthy",interruptions=1,recoveries=1,lastRecoveryMs=430});
        monitor=JsonSerializer.SerializeToElement(new {on=true, running=true, source="mic",fresh=true,ageMs=130,
            status=new {latencyMs=16.8,inputPeak=.23,capturedFrames=96000,captureAgeMs=3,inputClippedFrames=0,micGlitches=0,underruns=0}});
        RenderLive();
        Require(DirectStats.IsVisible && !ToneRow.IsVisible && DirectGaps.Text=="0" && DirectClips.Text=="0" &&
            DirectPeak.Text.Contains("dBFS") && DirectRestarts.Text=="1" && MicLevel.IsVisible && !CheckMic.IsEnabled,"Direct health");
        SaveView("direct-health");
        CheckLayout("health-wide",1180,808);
        CheckLayout("health-small",925,650);
        voice=JsonSerializer.SerializeToElement(new {status="quiet",boost=24,knob=true,speech=-52.5,
            peak=-31.7,@short=19,dismissed=false});
        RenderLive();
        CheckLayout("health-quiet",925,650);
        CheckLayout("health-quiet-wide",1180,650);
        CheckLayout("health-quiet-mid",925,746);
        CheckLayout("health-quiet-large",1180,808);
        voice=priorVoice;
        RenderLive();
        var priorLive=live;
        live=JsonSerializer.SerializeToElement(new {desiredMute=true});
        RenderLive();
        Require(DirectPeak.Text=="-" && DirectGaps.Text=="-" && Hint.Text.Contains("muted") && Listen.IsEnabled,
            "Muted monitoring displayed stale levels or prevented stopping the monitor");
        CheckLayout("muted-monitor",1180,808);
        live=priorLive;
        RenderLive();
        RequestMini();
        SaveView("mini-monitor");
        RenderView("mini-monitor-150",(FrameworkElement)Content,1.5);
        Require(MiniLevel.TranslatePoint(new Point(),MiniView).Y >=
            MiniDevice.TranslatePoint(new Point(0,MiniDevice.ActualHeight),MiniView).Y &&
            MiniLevel.TranslatePoint(new Point(0,MiniLevel.ActualHeight),MiniView).Y <=
            MiniMute.TranslatePoint(new Point(),MiniView).Y,
            "Mini signal meter covered the device label or mute button");
        Require(MiniListenMark.IsVisible && MiniListen.IsEnabled && MiniListen.ToolTip==Listen.ToolTip &&
            MiniLevel.IsVisible && MiniLevel.Lit>0 && MiniLevel.Lit==MicLevel.Lit,
            "Mini monitor did not show the existing listening session");
        monitor=JsonSerializer.SerializeToElement(new {on=true,running=true,source="mic",fresh=true,ageMs=10,
            status=new {inputPeak=.8,capturedFrames=32000,captureAgeMs=1500,inputClippedFrames=0,micGlitches=0}});
        RenderLive();
        Require(!MiniLevel.IsVisible && MiniLevel.Lit==0 && !MicLevel.IsVisible &&
            DirectPeak.Text=="-" && DirectGaps.Text=="-" && Hint.Text.Contains("fresh"),"Stale input looked healthy");
        monitor=JsonSerializer.SerializeToElement(new {on=true,running=true,source="mic",fresh=true,ageMs=10,
            status=new {inputPeak="unknown",capturedFrames=32000,captureAgeMs=4}});
        RenderLive();
        Require(!MiniLevel.IsVisible && DirectPeak.Text=="-","Malformed input was reported as silence");
        RestoreFull();
        monitor=idleMonitor;
        directHealth=JsonSerializer.SerializeToElement(new {status="recovering",lastReason="Waiting for Windows Audio."});
        RenderLive();
        Require(MicStatus.Text=="Reconnecting" && Hint.Text.Contains("Windows Audio"),"Recovery indication");
        directHealth=priorHealth;
        RenderLive();
        Signal_Click(DirectStatsButton,new RoutedEventArgs());
        Signal_Click(DirectStatsButton,new RoutedEventArgs());
        Require(DirectStats.IsVisible && DirectPeak.Text=="-" && DirectClips.Text=="-" && !MicLevel.IsVisible,"Idle signal measurements");
        Signal_Click(ToneTab,new RoutedEventArgs());
        Require(ToneRow.IsVisible && CheckMic.IsEnabled && CompareTake.IsEnabled,"Direct controls failed to return");
        Width=1150; Height=782;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        mixer["apo"]!["detached"]=true;
        mixer["apo"]!["micConnected"]=false;
        state=JsonSerializer.SerializeToElement(mixer);
        var trend=Enumerable.Range(0,60).Select(i=>new double[]{59-i,68+4*Math.Sin(i*.4),12+3*Math.Cos(i*.65),i==35?1:0});
        live=JsonSerializer.SerializeToElement(new{active=true,available=true,running=true,
            status=new {elapsedSec=734, peak=.32, recentCpuPct=12.3,dropouts=0,crackles=0,underruns=0,repeats=0,overBudget=0},
            pulse=new {link="signal",pathMs=68.5,trend},game=new{active=false}});
        RenderLive();
        Require(Status.Text=="Cable signal" && Game.IsEnabled && MuteButton.IsEnabled && EngineCard.IsVisible && LiveText.Text=="Stop cable" && MuteText.Text=="Mute cable","Ready cable");
        Require(Listen.IsEnabled && ListenText.Text=="Monitor cable","Missing cable return");
        SaveView("running");
        CheckLayout("cable-wide",1180,808);
        RequestMini();
        SaveView("mini-cable");
        Require(MiniStatus.Text=="Cable signal" && MiniMute.IsEnabled && !MiniLess.IsEnabled && MiniAction.Text=="Mute cable",
            "Mini cable actions lost the active route");
        RestoreFull();
        Width=930; Height=680;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        SaveView("compact");
        Require(HealthCard.TranslatePoint(new Point(0,HealthCard.ActualHeight),Overview).Y < Overview.ActualHeight-38,
            "Compact window hid session diagnostics.");
        live=JsonSerializer.SerializeToElement(new{active=true,running=true,desiredMute=true,mutePending=true,
            pending=true,status=new{muted=false,peak=.1},pulse=new{link="switching"}});
        RenderLive();
        Require(!MuteButton.IsEnabled && OutputPeak.Text=="—" && Status.Text=="Switching","Unconfirmed mute");
        RequestMini();
        SaveView("mini-switching");
        Require(!MiniMute.IsEnabled && MiniStatus.Text.Contains("Switching") && !MiniStatus.Text.Contains("muted"),
            "Mini confirmed a pending cable mute");
        RestoreFull();
        live=JsonSerializer.SerializeToElement(new{active=true,running=true,available=true,
            status=new{muted=false,peak=.07}, pulse=new{link="signal",alert=new{micGlitches=2}}});
        RenderLive();
        Require(Hint.Text.Contains("buffer") && LiveButton.IsEnabled,"Warning missing or Stop blocked");
        live=JsonSerializer.SerializeToElement(new{active=true,running=true,desiredMute=true,pulse=new {link="stale"},status=new{muted=true,peak=.5,dropouts=1}});
        RenderLive();
        Require(!Game.IsEnabled && !MuteButton.IsEnabled && OutputPeak.Text=="—" && Cpu.Text=="—" && Dropouts.Text=="—",
            "Stale counters or unconfirmed cable mute");
        live=JsonSerializer.SerializeToElement(new{active=true,running=true,desiredMute=true,pulse=new {link="muted"},status=new{muted=true}});
        RenderLive();
        Require(MuteButton.IsEnabled && MuteText.Text=="Unmute","Fresh cable mute did not restore control");
        Require(Elapsed(90061)=="25:01:01","Session timer wrapped after 24 hours");
        Trace.Set(JsonSerializer.Deserialize<JsonElement>("""[["late",0,0,0],[0,10,12,"bad"],[2,12,null,0],[1,12,10,1]]"""));
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        Offline(new IOException("Synthetic failure"));
        Require(!Listen.IsEnabled && !MuteButton.IsEnabled && !LiveButton.IsEnabled && !Game.IsEnabled,"Offline lock");
        RequestMini();
        SaveView("mini-offline");
        Require(MiniRetry.IsVisible && !MiniMute.IsVisible && !MiniMore.IsEnabled && MiniStatus.Text=="Engine offline",
            "Offline Mini controls showed stale audio state");
        await ReadStatus(true);
        Require(!MiniRetry.IsVisible && MiniMute.IsVisible && MiniMute.IsEnabled,"Mini failed to recover after reconnect");
        RestoreFull();
        Console.WriteLine("Native overview rendering, EQ, offline, stale status and reconnect passed.");
        if(Environment.GetCommandLineArgs().Contains("--without-editor")) return;
        await OpenEditor("lab");
        await Until(()=>labOpen);
        Require(await browser!.ExecuteScriptAsync("!!document.querySelector('#vlReference')")=="true","Missing Voice Lab controls");
        await browser.ExecuteScriptAsync("document.querySelector('#vlClose').click()");
        await Until(()=>!labOpen);
        async Task PageReady(string predicate,string failure)
        {
            for(int i=0;i<100;i++)
            {
                if(await browser.ExecuteScriptAsync(predicate)=="true") return;
                await Task.Delay(50);
            }
            throw new InvalidOperationException(failure);
        }
        RequestVoiceCheck();
        await PageReady("!!document.querySelector('.voice-check') && !stream","Tray request failed to open Voice check privately");
        await Until(()=>!loadingEditor);
        RequestMini();
        await Until(()=>target!="mini");
        Require(Editor.IsVisible && !miniMode,"Mini hid an open Voice check");
        await PageReady("!!document.querySelector('.voice-check') && !stream","Mini discarded the active Voice check");
        Home_Click(this,new RoutedEventArgs());
        await Until(()=>target!="overview");
        Require(Editor.IsVisible && !miniMode,"Overview hid an open Voice check");
        await PageReady("!!document.querySelector('.voice-check') && !stream","Overview discarded the active Voice check");
        await browser.ExecuteScriptAsync("document.querySelector('[data-vc=close]').click()");
        await PageReady("!document.querySelector('.voice-check')","Voice check did not close");
        RequestMini();
        await Until(()=>miniMode);
        Require(!Editor.IsVisible,"Idle Studio never yielded to Mini");
        RequestVoiceCheck();
        await PageReady("!!document.querySelector('.voice-check') && !stream && !micOpening","Voice check from Mini activated capture");
        Require(!miniMode && Editor.IsVisible,"Voice check stayed behind Mini");
        await browser.ExecuteScriptAsync("document.querySelector('[data-vc=close]').click()");
        await PageReady("!document.querySelector('.voice-check')","Voice check from Mini did not close");
        Console.WriteLine("Studio protected Voice check during Mini switches and reopened it privately.");
        await OpenEditor("auto-level");
        await PageReady("!!document.querySelector('.level-dialog') && !stream && !micOpening && !bypass",
            "Auto level activated measurement or failed to load");
        await browser.ExecuteScriptAsync("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))");
        await PageReady("!document.querySelector('.level-dialog') && !stream && !micOpening && !bypass",
            "Canceling Auto level did not return to the editor");
        foreach(string band in new[] {"bass","mud","presence","sibilance","air","lowcut","hicut"})
        {
            await OpenEditor("eq-"+band);
            string target=band is "lowcut" or "hicut"?$"document.activeElement===document.querySelector('#{band}Ctl input')":
                $"Studio.selected==='{band}' && document.activeElement?.closest('.band-cell')?.dataset.key==='{band}'";
            await PageReady("!stream && "+target,"Failed to open EQ band "+band);
        }
        foreach(var button in new[]{DenoiseEdit,GateEdit,CeilingEdit,RatioEdit})
        {
            string effect=button.Tag.ToString()![3..];
            Band_Click(button,new RoutedEventArgs());
            await Until(()=>!loadingEditor);
            string selector=effect=="denoise"?"!!document.activeElement?.closest('#noiseModel')":
                $"document.activeElement?.dataset.switch==='{effect}.on'";
            await PageReady("!stream && !micOpening && "+selector,"Failed to focus "+effect);
        }
        Console.WriteLine("Voice check, Auto level, seven EQ and four effect deep links passed without starting capture.");
        async Task StudioKey(string key,bool shift=false)
        {
            string args=$"key:'{key}',ctrlKey:true,shiftKey:{(shift?"true":"false")},bubbles:true,cancelable:true";
            await browser.ExecuteScriptAsync("document.body.dispatchEvent(new KeyboardEvent('keydown',{"+args+"}))");
        }
        await StudioKey("2");
        await Until(()=>target=="studio");
        await StudioKey("3");
        await Until(()=>labOpen);
        await browser.ExecuteScriptAsync("document.querySelector('#vlClose').click()");
        await Until(()=>!labOpen);
        // An unfinished name in a disabled, inaccessible tool must not
        // strand a user in Studio or force them to enable a second input.
        await browser.ExecuteScriptAsync("document.querySelector('#gPresetName').value='Draft'");
        await StudioKey("m",true);
        await Until(()=>miniMode);
        await OpenEditor("studio");
        await browser.ExecuteScriptAsync("document.querySelector('#gPresetName').value=''");
        await StudioKey("1");
        await Until(()=>!miniMode && Overview.IsVisible);
        Console.WriteLine("Embedded Studio shortcuts to Studio, Voice Lab, Mini and Overview passed.");
        await OpenEditor("compare");
        await Until(()=>labOpen);
        Require(await browser.ExecuteScriptAsync("!!document.querySelector('.voice-lab') && !stream")=="true","Saved A/B failed to open privately");
        Home_Click(this,new RoutedEventArgs());
        await Until(()=>target!="overview");
        Require(Editor.IsVisible && labOpen, "Overview silently discarded a Voice Lab comparison");
        await browser.ExecuteScriptAsync("document.querySelector('#vlClose').click()");
        await Until(()=>!labOpen);
        Home_Click(this,new RoutedEventArgs());
        await Until(()=>Overview.Visibility==Visibility.Visible && !labOpen);
        await OpenEditor("diagnostics");
        await Task.Delay(350);
        Require(await browser.ExecuteScriptAsync("document.querySelector('#liveEngine').offsetWidth>0")=="true","Missing Rust diagnostics");
        Home_Click(this,new RoutedEventArgs());
        await Until(()=>Overview.Visibility==Visibility.Visible);
        // A remembered "Block" once disabled Meter, Test and Auto level for good. Only asks for the state, opens no mic.
        var pageProfile=browser!.CoreWebView2.Profile;
        async Task<string> MicState(string origin)
        {
            var saved=await pageProfile.GetNonDefaultPermissionSettingsAsync();
            return saved.FirstOrDefault(p=>p.PermissionKind==CoreWebView2PermissionKind.Microphone && p.PermissionOrigin.TrimEnd('/')==origin)?.PermissionState.ToString() ?? "Default";
        }
        async Task<string> PageSees()
        {
            await browser.ExecuteScriptAsync("window.micState='';navigator.permissions.query({name:'microphone'}).then(p=>window.micState=p.state)");
            for(int i=0;i<40;i++) { string s=await browser.ExecuteScriptAsync("window.micState"); if(s!="\"\"") return s.Trim('"'); await Task.Delay(50); }
            return "";
        }
        string own=api.Origin.GetLeftPart(UriPartial.Authority);
        await pageProfile.SetPermissionStateAsync(CoreWebView2PermissionKind.Microphone,own,CoreWebView2PermissionState.Deny);
        Require(await MicState(own)=="Deny" && await PageSees()=="denied","Could not reproduce a remembered block");
        await AllowOwnMic(browser.CoreWebView2);
        Require(await MicState(own)=="Allow" && await PageSees()=="granted","A remembered block still locks the mic");
        Require(await MicState("https://example.com")=="Default","Another site was allowed");
        Require(await browser.ExecuteScriptAsync("!stream")=="true","The check opened the mic");
        await pageProfile.SetPermissionStateAsync(CoreWebView2PermissionKind.Microphone,own,CoreWebView2PermissionState.Default);
        Console.WriteLine("Remembered microphone block is cleared for the app's own page only.");
        var take=takeSignal??throw new InvalidOperationException("Missing isolated take event");
        Require(!take.WaitOne(0),"Starting Studio advertised a recording");
        await browser.ExecuteScriptAsync("retainAudio('fixture1',true);retainAudio('fixture2',true);retainAudio('fixture1',false)");
        await Until(()=>temporaryAudio && take.WaitOne(0));
        Require(take.WaitOne(0),"Reading the tray warning cleared an active take");
        await browser.ExecuteScriptAsync("retainAudio('fixture2',false)");
        await Until(()=>!temporaryAudio && !take.WaitOne(0));
        await browser.ExecuteScriptAsync("retainAudio('fixture3',true)");
        await Until(()=>temporaryAudio && take.WaitOne(0));
        DisposeEditor();
        Require(!take.WaitOne(0),"Disposing Studio left a stale tray warning");
        Console.WriteLine("Temporary take warnings survive repeated reads and clear on release or editor disposal.");
        Console.WriteLine("Embedded editor, Voice Lab, Diagnostics and native return passed.");
    }
    internal void TestCleanup()
    {
        closing=true; gainTimer.Stop(); pollRequest?.Cancel();
        DisposeEditor();
        api.Dispose();
    }
}

public sealed partial class ResponsePlot
{
    internal void CheckInspection(bool show)
    {
        if(!show) { inspected=-1; cursor=null; InvalidateVisual(); return; }
        var index=markers.FindIndex(m=>m.Editor=="eq-mud");
        if(index<0 || index>=nodes.Length || FindMarker(nodes[index])!=index)
            throw new InvalidOperationException("EQ marker did not select the matching band.");
        Inspect(index);
    }
    internal void CheckCaptionTargets()
    {
        if(captions.Length==0 || captions.Length!=nodes.Length || captions.Length!=markers.Count)
            throw new InvalidOperationException("Missing EQ marker targets.");
        for(int i=0;i<captions.Length;i++)
        {
            var box=captions[i];
            if(box.IsEmpty || FindMarker(new Point(box.X+box.Width/2,box.Y+box.Height/2))!=i)
                throw new InvalidOperationException($"Missing or incorrect EQ caption for {markers[i].Label}.");
        }
    }
    internal void CheckNumericReadout()
    {
        cursor=LeftEdge+(ActualWidth-60)*.53;
        InvalidateVisual();
    }
    // Repaint the same EQ at 256 pointer positions, without sending real input.
    internal void MeasureHover()
    {
        const int samples=256;
        var visual=new DrawingVisual();
        var timer=new Stopwatch();
        long bytes=0;
        for(int i=-20;i<samples;i++)
        {
            if(i==0) { bytes=GC.GetAllocatedBytesForCurrentThread(); timer.Start(); }
            cursor=40+Math.Abs(i)*(ActualWidth-65)/samples;
            using var dc=visual.RenderOpen();
            OnRender(dc);
        }
        timer.Stop();
        cursor=null;
        bytes=GC.GetAllocatedBytesForCurrentThread()-bytes;
        Console.WriteLine($"EQ hover, {samples} draws: {timer.Elapsed.TotalMilliseconds:F2} ms, {bytes/(double)samples:F0} managed bytes per draw.");
    }
}
