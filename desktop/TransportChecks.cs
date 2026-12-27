using System.Net;
using System.Net.Http;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Input;

namespace MicControl;

public partial class MainWindow
{
    // Reuse a synthetic mixer snapshot, then control the transport in memory.
    // A stalled read is deterministic here, independent of localhost timing.
    private sealed class DelayedEngine(JsonElement initial) : HttpMessageHandler
    {
        internal readonly JsonObject Mixer=JsonNode.Parse(initial.GetRawText())!.AsObject();
        internal int Pings, Reads, Writes, Canceled;
        internal int Boosts;
        internal TaskCompletionSource? HoldGain;
        internal bool? LastMute;
        internal JsonElement QuitBody, MuteBody;
        internal bool Malformed, Reject, Partial;
        private string? hold;
        private TaskCompletionSource? blocked;

        internal Task DelayNext(string path)
        {
            hold=path;
            blocked=NewReady();
            return blocked.Task;
        }

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken token)
        {
            string route=request.RequestUri!.PathAndQuery;
            if(route==hold)
            {
                hold=null;
                blocked!.TrySetResult();
                try { await Task.Delay(Timeout.Infinite,token); }
                finally { if(token.IsCancellationRequested) Canceled++; }
            }
            if(route=="/api/ping?window=1&client=desktop" && request.Method==HttpMethod.Get)
            {
                Pings++;
                if(Malformed) return new(HttpStatusCode.OK) {Content=JsonContent.Create(new {ok=true})};
                return new(HttpStatusCode.OK) {Content=JsonContent.Create(new {
                    ok=true, revision=Mixer["revision"], engine=Mixer["engine"], live=Mixer["live"],
                    directHealth=Mixer["directHealth"], voice=Mixer["voice"], monitor=Mixer["monitor"], tray=Mixer["tray"]
                })};
            }
            if(route=="/api/state" && request.Method==HttpMethod.Get) Reads++;
            else if(route=="/api/quit" && request.Method==HttpMethod.Post)
            {
                QuitBody=await request.Content!.ReadFromJsonAsync<JsonElement>(token);
                Mixer["revision"]="changed-during-confirmation";
                return new(HttpStatusCode.Conflict) {Content=JsonContent.Create(new {error="A measurement is in progress."})};
            }
            else if(route=="/api/boost" && request.Method==HttpMethod.Post)
            {
                Boosts++;
                var body=await request.Content!.ReadFromJsonAsync<JsonElement>(token);
                Require(body.Has("expectedRevision") && body.Has("deviceId"),"Unguarded gain write");
                if(Reject || body.Str("expectedRevision")!=Mixer["revision"]!.GetValue<string>() ||
                    body.Str("deviceId")!=Mixer["deviceId"]!.GetValue<string>())
                    return new(HttpStatusCode.BadRequest) {Content=JsonContent.Create(new {error="Gain changed elsewhere"})};
                Mixer["current"]!["gain"]=body.Number("gain");
                Mixer["applied"]!["gain"]=body.Number("gain");
                Mixer["revision"]="gain-"+Boosts;
                // Freeze an old response before a mute request overtakes it.
                string snapshot=Mixer.ToJsonString();
                if(HoldGain is {} pause) await pause.Task.WaitAsync(token);
                return new(HttpStatusCode.OK) {Content=new StringContent(snapshot,System.Text.Encoding.UTF8,"application/json")};
            }
            else if(route=="/api/mixer" && request.Method==HttpMethod.Post)
            {
                Writes++;
                if(Reject) return new(HttpStatusCode.BadRequest) {Content=JsonContent.Create(new {error="Synthetic refusal"})};
                var body=await request.Content!.ReadFromJsonAsync<JsonElement>(token);
                MuteBody=body;
                bool desired=body.GetProperty("micMute").GetBoolean();
                LastMute=desired;
                Mixer["current"]!["mute"]=desired;
                Mixer["applied"]!["mute"]=desired;
                Mixer["live"]!["desiredMute"]=desired;
                Mixer["revision"]="write-"+Writes;
                if(Partial) return new(HttpStatusCode.OK) {Content=JsonContent.Create(new {ok=true})};
            }
            else throw new InvalidOperationException("Unexpected request "+route);
            return new(HttpStatusCode.OK) {Content=JsonContent.Create(Mixer)};
        }
    }

    private static async Task CheckTransport(JsonElement snapshot)
    {
        var transport=new DelayedEngine(snapshot);
        transport.Mixer["voice"]=JsonSerializer.SerializeToNode(new {status="quiet",boost=24,speech=-50});
        var view=new MainWindow(true,false,transport,miniOnStart:true);
        try
        {
            Require(view.miniMode && !view.Topmost && view.MiniStatus.Text=="Connecting…" && !view.MuteButton.IsEnabled,
                "Cold Mini launch assumed a live microphone");
            await view.Connect(false);
            Require(view.connected && transport.Pings==1 && transport.Reads==1,"Duplicate or missing startup heartbeat");
            view.RestoreFull();
            foreach(var route in new[]{"/api/ping?window=1&client=desktop","/api/state"})
            {
                var started=transport.DelayNext(route);
                var poll=view.Refresh(true);
                await started.WaitAsync(TimeSpan.FromSeconds(2));
                int oldReads=transport.Reads,oldPings=transport.Pings,oldWrites=transport.Writes;
                bool target=!view.muted;
                await view.Command("mixer",new {micMute=target}).WaitAsync(TimeSpan.FromSeconds(2));
                await poll;
                Require(!view.busy && view.connected && view.muted==target && view.MuteButton.IsEnabled &&
                    transport.Reads==oldReads && transport.Pings==oldPings && transport.Writes==oldWrites+1,
                    $"A slow {route} delayed mute or caused an extra request. {view.Hint.Text}");
            }
            Require(transport.Canceled==2 && view.QuietOk.IsEnabled && view.BoostButton.IsEnabled,
                "Mute failed to cancel a read or restore quiet-voice controls");
            transport.Reject=true;
            bool before=view.muted;
            await view.Command("mixer",new {micMute=!before});
            Require(view.connected && view.muted==before && view.Hint.Text.Contains("Synthetic refusal"),
                "Rejected command was lost or changed state");
            transport.Reject=false; transport.Partial=true;
            await view.Command("mixer",new {micMute=!before});
            Require(view.connected && view.muted!=before && transport.Writes==4,"Partial acknowledgement did not refresh");
            transport.Malformed=true;
            await view.Refresh();
            Require(!view.connected && !view.MuteButton.IsEnabled && view.Retry.Visibility==Visibility.Visible,
                "Unknown service left controls active");
            transport.Malformed=false;
            await view.Refresh();
            Require(view.connected && view.MuteButton.IsEnabled,"Recovery after a malformed response failed");
            Console.WriteLine("Delayed ping/state cancellation, single-request mute, rejection, partial response and reconnect passed.");
            await CheckQuickGain(view,transport);
            await CheckMutePress(view,transport);
            view.RequestMini();
            var delayed=transport.DelayNext("/api/ping?window=1&client=desktop");
            var oldPoll=view.Refresh();
            await delayed.WaitAsync(TimeSpan.FromSeconds(2));
            transport.Mixer["revision"]="new-while-minimized";
            transport.Mixer["live"]!["desiredMute"]=false;
            await view.Refresh(true);
            await oldPoll;
            await Until(()=>view.state.Str("revision")=="new-while-minimized" && view.MiniStatus.Text=="Mic unmuted");
            view.RestoreFull();
            var revision=view.state.Str("revision");
            await view.ConfirmedQuit("stale",false);
            Require(transport.QuitBody.ValueKind==JsonValueKind.Undefined && view.connected && !view.busy,
                "A stale quit confirmation was sent to the engine");
            view.SetTemporaryAudio(true);
            await view.ConfirmedQuit(revision,false);
            Require(transport.QuitBody.ValueKind==JsonValueKind.Undefined && view.connected && !view.busy &&
                view.Hint.Text.Contains("recording"),"A newly completed take was silently discarded");
            await view.ConfirmedQuit(revision,false,true);
            Require(transport.QuitBody.Str("expectedRevision")==revision && transport.QuitBody.Flag("fromDesktop") &&
                transport.QuitBody.Flag("discardTake") && transport.QuitBody.Get("discardPreview").ValueKind==JsonValueKind.False &&
                view.temporaryAudio && !view.quitting &&
                view.connected && !view.busy && view.MuteButton.IsEnabled && view.Hint.Text.Contains("measurement") &&
                view.state.Str("revision")=="changed-during-confirmation","Declined quit lost settings or disconnected the app");
            Console.WriteLine("Stale quit protection and conflict recovery passed.");
        }
        finally { view.TestCleanup(); view.Close(); }
    }

    private static async Task CheckMutePress(MainWindow view,DelayedEngine transport)
    {
        foreach(var button in new[]{view.MuteButton,view.MiniMute})
        {
            if(button==view.MiniMute) view.RequestMini();
            var data=transport.Mixer;
            data["live"]!["desiredMute"]=false;
            await view.Refresh(true);
            int writes=transport.Writes;
            view.heldPress=view.CurrentPress(button);
            data["live"]!["desiredMute"]=true;
            await view.Refresh(true);
            view.Mute_Click(button,new RoutedEventArgs());
            Require(view.muted && !view.busy && transport.Writes==writes,"A held mute press unmuted the input");
            var current=view.CurrentPress(button);
            foreach(var held in new[]{current with {Revision="old"},current with {Device="old"},current with {Cable=true}})
            {
                view.heldPress=held;
                view.Mute_Click(button,new RoutedEventArgs());
                Require(view.muted && !view.busy && transport.Writes==writes,"A stale press unmuted a different input");
            }
            view.heldPress=current;
            view.Mute_Click(button,new RoutedEventArgs());
            await Until(()=>!view.busy);
            var sent=transport.MuteBody;
            Require(!view.muted && transport.Writes==writes+1 && sent.Get("expectedCable").ValueKind==JsonValueKind.False &&
                sent.Str("expectedRevision")==current.Revision && sent.Str("deviceId")==current.Device,
                "A confirmed unmute lost its route, revision or device guard");
            view.RestoreFull();
        }
        foreach(var button in new[]{view.Listen,view.MiniListen})
        {
            view.heldPress=view.CurrentPress(button) with {Action=Intent.StopMonitor};
            Require(!view.AcceptPress(button),"Stop monitoring turned into Start monitoring on release");
        }
        view.heldPress=view.CurrentPress(view.LiveButton) with {Action=Intent.StopCable,Cable=true};
        Require(!view.AcceptPress(view.LiveButton),"Stop cable changed targets on release");
        Console.WriteLine("Held controls, stale unmute and changed Stop targets passed in Overview and Mini.");
    }

    private static async Task CheckQuickGain(MainWindow view,DelayedEngine transport)
    {
        var data=transport.Mixer;
        data["current"]!["gain"]=5;
        data["applied"]!["gain"]=5;
        data["live"]!["desiredMute"]=false;
        data["current"]!["mute"]=false;
        data["applied"]!["mute"]=false;
        data["revision"]="first-gain";
        await view.Refresh(true);
        Require(view.GainEntry.Text=="+5" && view.GainSlider.Value==5 && view.GainSlider.IsEnabled &&
            transport.Boosts==0,"Refreshing wrote or lost the configured input gain");
        int beforeHotkey=transport.Writes;
        data["hotkeys"]=JsonSerializer.SerializeToNode(new {mute="ctrl+m",tray=true,ok=true});
        await view.Refresh(true);
        view.HandleOverviewKey(Key.M,ModifierKeys.Control,false);
        Require(transport.Writes==beforeHotkey && !view.busy,"Registered mute shortcut was dispatched twice");
        data["hotkeys"]=JsonSerializer.SerializeToNode(new {mute="ctrl+shift+m",tray=true,ok=true});
        await view.Refresh(true);
        view.HandleOverviewKey(Key.M,ModifierKeys.Control|ModifierKeys.Shift,false);
        Require(!view.miniMode && transport.Writes==beforeHotkey,"Mini intercepted the registered mute shortcut");
        Require(!view.MiniShortcut.Text.Contains("Ctrl") && view.GlobalMuteShortcut.Text=="Ctrl + Shift + M" &&
            !view.MiniButton.ToolTip.ToString()!.Contains("Ctrl"),"Mini advertised the registered mute shortcut");
        data["hotkeys"]=JsonSerializer.SerializeToNode(new {mute="ctrl+p",tray=true});
        await view.Refresh(true);
        Require(!view.PresetShortcut.Text.Contains("Ctrl") && !view.PresetButton.ToolTip.ToString()!.Contains("Ctrl") &&
            view.PresetKey.Visibility==Visibility.Collapsed,"Preset hints used a pending Windows mute shortcut");
        data["hotkeys"]=JsonSerializer.SerializeToNode(new {mute="ctrl+m",tray=true,ok=false});
        await view.Refresh(true);
        Require(view.PresetShortcut.Text=="Ctrl + P" && view.GlobalMuteShortcut.Visibility==Visibility.Collapsed,
            "A failed global shortcut blocked local controls");
        DataObjectPastingEventArgs Paste(string text)
        {
            view.GainEntry.SelectAll();
            var args=new DataObjectPastingEventArgs(new DataObject(DataFormats.UnicodeText,text),
                false,DataFormats.UnicodeText);
            view.GainEntry.RaiseEvent(args);
            return args;
        }
        foreach(var (raw,gain) in new[]{(" +19.25 dB ",19.25),("−2,5dB",-2.5),("24 DB",24)})
        {
            var paste=Paste(raw);
            Require(!paste.CommandCancelled && paste.DataObject.GetData(DataFormats.UnicodeText) is string clean &&
                TryReadGain(clean,out double parsed) && parsed==gain,"Could not paste gain: "+raw);
        }
        foreach(string raw in new[]{"24.01 dB","18 dBFS","1kHz","19 dB dB","2,500 dB","19 dB\n+5 dB"})
            Require(Paste(raw).CommandCancelled,"Unsafe paste accepted: "+raw);
        foreach(var (raw,gain) in new[]{("+19",19d),("-12",-12),("2.25",2.25),("−2,5",-2.5),("24",24)})
            Require(TryReadGain(raw,out double n) && n==gain,"Could not read exact gain: "+raw);
        foreach(string raw in new[]{"NaN","Infinity","2E1","24.01","-12.1","1,2.5","1,250",""})
            Require(!TryReadGain(raw,out _),"Unsafe number accepted: "+raw);
        Require(!view.GainArrow(Key.Left,ModifierKeys.Shift,false,"") &&
            view.GainArrow(Key.Right,ModifierKeys.Shift,true,"shift+right") && view.gainDraft==null,
            "Fine gain keys intercepted another control or a registered shortcut");
        view.GainArrow(Key.Right,ModifierKeys.Shift,true,"");
        Require(view.GainSlider.Value==5.1,"Shift+arrow did not adjust gain by 0.1 dB");
        view.StepGainBy(-1,ModifierKeys.Shift);
        Require(view.gainDraft==null && view.GainSlider.Value==5,"Shift-click did not return to saved gain");
        for(int k=0;k<10;k++) view.HandleOverviewKey(Key.Down,ModifierKeys.Control|ModifierKeys.Shift,k>0);
        Require(view.GainSlider.Value==4 && transport.Boosts==0,"Fine gain repeat drifted or wrote prematurely");
        view.CancelGainChange();
        for(int k=0;k<28;k++) view.HandleOverviewKey(Key.Up,ModifierKeys.Control,k>0);
        Require(view.GainSlider.Value==19 && view.GainEntry.Text=="+19" && transport.Boosts==0,
            "Keyboard repeat sent multiple writes or skipped half dB steps");
        await Until(()=>!view.busy && view.SavedGain==19);
        Require(transport.Boosts==1 && view.UndoGain.Visibility==Visibility.Visible,"Gain gesture sent multiple writes");
        await view.UndoBoost();
        Require(view.SavedGain==5 && transport.Boosts==2 && view.undoGain==null,"Single-action gain undo failed");
        view.draggingGain=true;
        for(int i=0;i<=72;i++) view.GainSlider.Value=i*.5-12;
        Require(transport.Boosts==2 && !view.MoreGain.IsEnabled && !view.gainTimer.IsEnabled,"Drag wrote before release");
        view.draggingGain=false;
        view.HandleOverviewKey(Key.Escape,ModifierKeys.None,false);
        Require(view.GainSlider.Value==5 && !view.gainTimer.IsEnabled && transport.Boosts==2,"Cancel changed gain");

        view.BeginGainEntry();
        view.GainEntry.Text="-";
        Require(!view.GainArrow(Key.Left,ModifierKeys.Shift,true,""),"Shift+arrow in text changed the gain");
        view.StepGain(.5);
        Require(view.typingGain && view.GainSlider.Value==5 && view.gainDraft==null && !view.gainTimer.IsEnabled,
            "An incomplete typed gain allowed an unintended step");
        view.GainEntry.Text="13.25";
        await view.Refresh(true);
        Require(view.GainEntry.Text=="13.25" && view.GainSlider.Value==13.25 &&
            view.GainNote.Text.Contains(ShowGain(8.25)) && !view.gainTimer.IsEnabled && transport.Boosts==2,
            "A poll lost the exact preview, misreported the gain delta or started a write");
        view.busy=true;
        Require(!await view.CommitGainEntry() && view.typingGain && transport.Boosts==2,
            "Another pending command silently lost a typed edit");
        view.busy=false;
        data["revision"]="other-profile";
        await view.Refresh(true);
        Require(!await view.CommitGainEntry() && transport.Boosts==2 && view.GainEntry.Text=="+5",
            "An exact edit crossed a state revision");
        view.StepGain(.5);
        data["deviceId"]="different"; data["revision"]="switched";
        await view.Refresh(true);
        await view.CommitGainDraft();
        Require(transport.Boosts==2 && view.gainDraft==null && view.undoGain==null,"Gain leaked across a device switch");
        data["dirty"]=true;
        await view.Refresh(true);
        view.RequestMini();
        Require(!view.miniMode,"A Mini request hid unsaved Studio edits");
        view.StepGain(.5);
        await view.SaveGain(24);
        Require(!view.GainSlider.IsEnabled && !view.BoostButton.IsEnabled && !view.AutoLevel.IsEnabled &&
            transport.Boosts==2,"A quick action overwrote a Studio draft");
        data["dirty"]=false;
        data["levelMeasuring"]=true;
        await view.Refresh(true);
        view.RequestMini();
        Require(!view.miniMode && !view.GainSlider.IsEnabled && !view.PresetButton.IsEnabled && !view.CheckMic.IsEnabled,
            "An active level measurement allowed unsafe Mini or Overview actions");
        data["levelMeasuring"]=false;
        await view.Refresh(true);
        data["revision"]="external-change";
        await view.SaveGain(8);
        Require(transport.Boosts==3 && view.SavedGain==5 && view.Hint.Text.Contains("elsewhere") && view.undoGain==null,
            "Stale gain rejection was lost or retried");

        transport.Partial=false;
        transport.HoldGain=NewReady();
        int writes=transport.Writes;
        view.RequestMini();
        var gainTask=view.SaveGain(19);
        await Until(()=>transport.Boosts==4);
        await System.Windows.Threading.Dispatcher.Yield();
        Require(view.miniMode && view.busy && view.MiniMute.IsEnabled && !view.MiniMore.IsEnabled &&
            view.MiniGainTitle.Text=="Saving…","Gain write prevented emergency mute");
        view.HandleOverviewKey(Key.M,ModifierKeys.Control,false);
        view.HandleOverviewKey(Key.M,ModifierKeys.Control,true);
        await Until(()=>transport.Writes==writes+1,2);
        Require(transport.LastMute==true && !gainTask.IsCompleted && !view.MuteButton.IsEnabled,
            "Mute did not bypass the slow gain write");
        transport.HoldGain.SetResult();
        await gainTask.WaitAsync(TimeSpan.FromSeconds(2));
        Require(view.connected && view.muted && view.SavedGain==19 && view.GainEntry.Text=="+19" &&
            transport.Writes==writes+1 && !view.AutoLevel.IsEnabled && view.AutoLevel.ToolTip.ToString()!.Contains("Unmute") &&
            view.MiniStatus.Text=="Mic muted","A stale acknowledgement unmuted the mic or allowed calibration");
        view.RestoreFull();
        data["deviceId"]="another"; data["revision"]="switched-again";
        await view.Refresh(true);
        await view.UndoBoost();
        Require(view.undoGain==null && transport.Boosts==4,"Undo leaked to a different input");
        view.RequestMini();
        transport.HoldGain=NewReady();
        var delayedSave=view.SaveGain(18.5);
        await Until(()=>transport.Boosts==5);
        view.HandleOverviewKey(Key.Escape,ModifierKeys.None,false);
        Require(!view.miniMode && view.savingGain && !delayedSave.IsCompleted,
            "Restoring Overview interrupted a pending gain write");
        transport.HoldGain.SetResult();
        await delayedSave.WaitAsync(TimeSpan.FromSeconds(2));
        Require(view.SavedGain==18.5 && view.muted && !view.busy,"Mini dismissal lost a pending write");
        Console.WriteLine("Gain typing, repeat coalescing, drag cancellation, undo, preview protection, device switches and priority mute passed.");
    }
}
