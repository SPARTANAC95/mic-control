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
        int w=(int)Math.Ceiling(view.ActualWidth), h=(int)Math.Ceiling(view.ActualHeight);
        var image=new RenderTargetBitmap(w,h,96,96,PixelFormats.Pbgra32);
        var background=new DrawingVisual();
        using(var dc=background.RenderOpen())
        {
            dc.DrawRectangle(Background,null,new Rect(0,0,w,h));
            dc.DrawRectangle(new VisualBrush(view),null,new Rect(0,0,w,h));
        }
        image.Render(background);
        var png=new PngBitmapEncoder();
        png.Frames.Add(BitmapFrame.Create(image));
        using var file=File.Create("output/desktop-check/"+name+".png");
        png.Save(file);
    }
    private static async Task Until(Func<bool> test)
    {
        for(int i=0;i<120;i++) { if(test()) return; await Task.Delay(50); }
        throw new TimeoutException("Editor did not acknowledge navigation.");
    }

    // Only the local, synthetic --port 47827 fixture is used for this test.
    // Never connect to the real engine, issue live commands or grant permissions.
    internal async Task SmokeTest()
    {
        if(!testMode) throw new InvalidOperationException();
        Directory.CreateDirectory("output/desktop-check");
        ShowActivated=false; ShowInTaskbar=false; Left=-24000; Top=-24000;
        Width=1150; Height=782;
        Show();
        await api.Connect(false);
        await ReadStatus(true);
        Require(connected && !live.Flag("active"),"Expected the isolated idle mixer.");
        var echo=await api.Request("desktop-check",new {action="begin",micMute=true});
        Require(echo.Get("received").Flag("micMute") && echo.Get("received").Str("action")=="begin",
            "The local service did not receive the complete native control payload.");
        // This endpoint exists only on the isolated fixture. Exercise the
        // real JSON routes against its temporary mixer and never start audio.
        bool startingMute=muted, startingProfile=live.Flag("adaptive");
        await Command("detach",new {});
        Require(LiveButton.IsEnabled && LiveText.Text=="Connect mic","Missing one-click reconnect");
        Live_Click(this,new RoutedEventArgs());
        await Until(()=>!busy);
        Require(state.Get("apo").Flag("micConnected") && !live.Flag("active") && LiveText.Text=="Edit voice","Reconnect required a cable");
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
        menu.IsOpen=true;
        await Task.Delay(300);
        Require(menu.Items.OfType<System.Windows.Controls.MenuItem>().Count()==state.List("voicePresets").Count() &&
            menu.Items.OfType<System.Windows.Controls.MenuItem>().Count(i=>i.IsChecked)==1,"Preset menu");
        var shot=new RenderTargetBitmap((int)Math.Ceiling(menu.ActualWidth),(int)Math.Ceiling(menu.ActualHeight),96,96,PixelFormats.Pbgra32);
        shot.Render(menu);
        var menuPng=new PngBitmapEncoder(); menuPng.Frames.Add(BitmapFrame.Create(shot));
        using(var stream=File.Create("output/desktop-check/preset-menu.png")) menuPng.Save(stream);
        menu.IsOpen=false;
        await Command("presets/use",new {name="Flat",builtin=true});
        await Command("boost",new {gain=startingBoost});
        await Command("live",new {adaptive=!startingProfile});
        Require(live.Flag("adaptive")!=startingProfile,"Native profile change failed in the fixture.");
        await Command("live",new {adaptive=startingProfile});
        Require(muted==startingMute && live.Flag("adaptive")==startingProfile && !live.Flag("active"),
            "Original state was not restored after the native commands.");
        Console.WriteLine("Synthetic mute, unmute and profile switching passed.");
        Require(!OwnPage("http://example.com/") && !OwnPage("http://127.0.0.1:47820/"),"Unexpected navigation allowed");
        var template=state.List("presets").Single(p=>p.Str("name")=="Podcast Deep").Get("settings");
        Require(state.Preset(template)=="Podcast Deep","Preset identity");
        Response.Configure(template);
        Require(Response.Response(380)<-2 && Response.Response(3800)>1 && Response.Response(35)<-15,"Filter response");
        Require(!live.Get("game").Flag("active") && !Game.IsEnabled, "Idle game control");
        Require(browser==null,"Started the editor on the overview");
        var mixer=System.Text.Json.Nodes.JsonNode.Parse(state.GetRawText())!.AsObject();
        mixer["current"]=System.Text.Json.Nodes.JsonNode.Parse(template.GetRawText());
        mixer["current"]!["gain"]=5;
        mixer["current"]!["gate"]!["thresh"]=-45;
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
        var self=Process.GetCurrentProcess();
        bool benchmark=Environment.GetCommandLineArgs().Contains("--measure-idle");
        if(benchmark) {
            await Task.Delay(3500);
            await ReadStatus(false);
            await Task.Delay(2000);
        }
        self.Refresh();
        long before=self.WorkingSet64;
        var first=self.TotalProcessorTime;
        var timer=Stopwatch.StartNew();
        for(int k=0;k<(benchmark?10:2);k++) { await Task.Delay(benchmark?2400:500); await ReadStatus(false); }
        self.Refresh();
        Console.WriteLine($"Idle desktop only, editor unopened: {before/1048576.0:F1} MiB resident, {self.PrivateMemorySize64/1048576.0:F1} MiB private, {(self.TotalProcessorTime-first).TotalSeconds/timer.Elapsed.TotalSeconds*100:F2}% of one core in {timer.Elapsed.TotalSeconds:F1} s.");
        state=JsonSerializer.SerializeToElement(mixer);
        live=state.Get("live");
        RenderMix(); RenderLive();
        SaveView("idle");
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
        Require(GateLabel.Text=="Smart Gate" && Gate.Text=="-45 dB","Direct Smart Gate indicator");
        mixer["apo"]!["smartActive"]=false;
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        Require(GateLabel.Text=="Gate","Inactive cable preference leaked into the direct gate");
        mixer["apo"]!["smartActive"]=true;
        state=JsonSerializer.SerializeToElement(mixer);
        RenderMix(); RenderLive();
        SaveView("direct");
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
        Require(BoostButton.Content.ToString()=="Set boost to +24 dB","Boost suggestion");
        SaveView("direct-quiet");
        voice=priorVoice; RenderLive();
        Width=930;Height=680;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        SaveView("direct-compact");
        var priorHealth=directHealth;
        directHealth=JsonSerializer.SerializeToElement(new {status="healthy",interruptions=1,recoveries=1,lastRecoveryMs=430});
        monitor=JsonSerializer.SerializeToElement(new {on=true, running=true, source="mic",fresh=true,ageMs=130,
            status=new {latencyMs=16.8,inputPeak=.23,capturedFrames=96000,captureAgeMs=3,inputClippedFrames=0,micGlitches=0,underruns=0}});
        RenderLive();
        Require(DirectStats.IsVisible && !ToneRow.IsVisible && DirectGaps.Text=="0" && DirectClips.Text=="0" &&
            DirectPeak.Text.Contains("dBFS") && DirectRestarts.Text=="1" && MicLevel.IsVisible && !CheckMic.IsEnabled,"Direct health");
        SaveView("direct-health");
        monitor=JsonSerializer.SerializeToElement(new {on=true,running=true,source="mic",fresh=true,ageMs=10,
            status=new {inputPeak=.8,capturedFrames=32000,captureAgeMs=1500,inputClippedFrames=0,micGlitches=0}});
        RenderLive();
        Require(DirectPeak.Text=="-" && DirectGaps.Text=="-" && Hint.Text.Contains("fresh"),"Stale input looked healthy");
        monitor=idleMonitor;
        directHealth=JsonSerializer.SerializeToElement(new {status="recovering",lastReason="Waiting for Windows Audio."});
        RenderLive();
        Require(MicStatus.Text=="Reconnecting" && Hint.Text.Contains("Windows Audio"),"Recovery indication");
        directHealth=priorHealth;
        RenderLive();
        Signal_Click(this,new RoutedEventArgs());
        Require(DirectStats.IsVisible && DirectPeak.Text=="-" && DirectClips.Text=="-" && !MicLevel.IsVisible,"Idle signal measurements");
        Signal_Click(this,new RoutedEventArgs());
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
        Width=930; Height=680;
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        SaveView("compact");
        Require(HealthCard.TranslatePoint(new Point(0,HealthCard.ActualHeight),Overview).Y < Overview.ActualHeight-38,
            "Compact window hid session diagnostics.");
        live=JsonSerializer.SerializeToElement(new{active=true,running=true,desiredMute=true,mutePending=true,
            pending=true,status=new{muted=false,peak=.1},pulse=new{link="switching"}});
        RenderLive();
        Require(!MuteButton.IsEnabled && OutputPeak.Text=="—" && Status.Text=="Switching","Unconfirmed mute");
        live=JsonSerializer.SerializeToElement(new{active=true,running=true,available=true,
            status=new{muted=false,peak=.07}, pulse=new{link="signal",alert=new{micGlitches=2}}});
        RenderLive();
        Require(Hint.Text.Contains("buffer") && LiveButton.IsEnabled,"Warning missing or Stop blocked");
        live=JsonSerializer.SerializeToElement(new{active=true,running=true,pulse=new {link="stale"},status=new{peak=.5}});
        RenderLive();
        Require(!Game.IsEnabled && OutputPeak.Text=="—" && Cpu.Text=="—","Stale counters");
        Offline(new IOException("Synthetic failure"));
        Require(!Listen.IsEnabled && !MuteButton.IsEnabled && !LiveButton.IsEnabled && !Game.IsEnabled,"Offline lock");
        await ReadStatus(true);
        Console.WriteLine("Native overview rendering, EQ, offline, stale status and reconnect passed.");
        if(Environment.GetCommandLineArgs().Contains("--without-editor")) return;
        await OpenEditor("lab");
        await Until(()=>labOpen);
        Require(await browser!.ExecuteScriptAsync("!!document.querySelector('#vlReference')")=="true","Missing Voice Lab controls");
        await browser.ExecuteScriptAsync("document.querySelector('#vlClose').click()");
        await Until(()=>!labOpen);
        await OpenEditor("check");
        await Task.Delay(400);
        Require(await browser.ExecuteScriptAsync("!!document.querySelector('.voice-check') && !stream")=="true","Mic check opened hardware or failed to load");
        await browser.ExecuteScriptAsync("document.querySelector('[data-vc=close]').click()");
        await OpenEditor("compare");
        await Until(()=>labOpen);
        Require(await browser.ExecuteScriptAsync("!!document.querySelector('.voice-lab') && !stream")=="true","Saved A/B failed to open privately");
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
        Console.WriteLine("Embedded editor, Voice Lab, Diagnostics and native return passed.");
    }
    internal void TestCleanup()
    {
        closing=true;
        DisposeEditor();
        api.Dispose();
    }
}