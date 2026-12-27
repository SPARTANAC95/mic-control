using System.Globalization;
using System.Windows;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace MicControl;

public partial class MainWindow
{
    // A gesture captures the device and revision it began on. No writes
    // happen while dragging, typing, polling or rendering a new snapshot.
    private sealed record GainEdit(string Device, string Revision, double From, double To);
    private readonly DispatcherTimer gainTimer=new(DispatcherPriority.Input) {Interval=TimeSpan.FromMilliseconds(270)};
    private GainEdit? gainDraft, undoGain, typedTarget;
    private bool renderingGain, savingGain, draggingGain, cancelDrag;
    private bool typingGain=>typedTarget!=null;
    private double SavedGain => state.Get("applied").Number("gain");
    private static string ShowGain(double value)=>value.ToString("+0.##;-0.##;0",CultureInfo.CurrentCulture);

    private void SetupQuickGain()
    {
        gainTimer.Tick+=async (_,_)=>{
            if(draggingGain || GainSlider.IsMouseCaptureWithin || (!testMode && IsActive && (Keyboard.IsKeyDown(Key.Up) || Keyboard.IsKeyDown(Key.Down)
                || Keyboard.IsKeyDown(Key.Left) || Keyboard.IsKeyDown(Key.Right)))) return;
            await CommitGainDraft();
        };
        GainSlider.ValueChanged+=(_,e)=>{
            if(renderingGain || cancelDrag) return;
            QueueGain(e.NewValue);
        };
        GainSlider.AddHandler(Thumb.DragStartedEvent,new DragStartedEventHandler((_,_)=>{
            draggingGain=true; cancelDrag=false; gainTimer.Stop();
        }),true);
        GainSlider.AddHandler(Thumb.DragCompletedEvent,new DragCompletedEventHandler(async (_,e)=>{
            draggingGain=false;
            if(e.Canceled || cancelDrag) { CancelGainChange(); if(connected) RenderGain(); }
            else await CommitGainDraft();
            cancelDrag=false;
        }),true);
        GainEntry.PreviewMouseLeftButtonDown+=(_,e)=>{
            if(!GainEntry.IsKeyboardFocused) { e.Handled=true; GainEntry.Focus(); }
        };
        GainEntry.GotKeyboardFocus+=(_,_)=>BeginGainEntry();
        GainEntry.LostKeyboardFocus+=(_,_)=>{ if(typingGain) CancelGainChange(); };
        GainEntry.TextChanged+=(_,_)=>
        {
            if(renderingGain || !typingGain) return;
            // Preview the scale, never the audio. An unfinished value such
            // as a leading minus should not move the saved reference.
            if(!TryReadGain(GainEntry.Text,out double gain))
            {
                SetGainControls(SavedGain,true);
                GainMessage("Enter −12 to +24 dB   ·   Esc to cancel",Paint.Warm);
                return;
            }
            SetGainControls(gain,true);
            GainMessage(gain==SavedGain?"Enter to save   ·   Esc to cancel":
                $"Change {ShowGain(gain-SavedGain)} dB   ·   Enter saves   ·   Esc cancels",Paint.Warm);
        };
        DataObject.AddPastingHandler(GainEntry,(sender,e)=>{
            // Normalize units before MaxLength can cut a longer pasted value.
            if(e.DataObject.GetData(DataFormats.UnicodeText) is not string pasted) return;
            var selection=GainEntry.SelectionStart;
            var insert=CleanGainText(pasted);
            var combined=GainEntry.Text.Remove(selection,GainEntry.SelectionLength).Insert(selection,insert);
            if(insert.Length==0 || combined.Length>GainEntry.MaxLength || !TryReadGain(combined,out _))
            {
                e.CancelCommand();
                GainMessage("Paste a gain from -12 to +24 dB, up to two decimals.",Paint.Warm);
                return;
            }
            if(insert!=pasted) e.DataObject=new DataObject(DataFormats.UnicodeText,insert);
        });
        GainEntry.PreviewKeyDown+=async (_,e)=>{
            if(e.Key==Key.Escape)
            {
                e.Handled=true; CancelGainChange(); GainSlider.Focus();
            }
            else if(e.Key==Key.Enter)
            {
                e.Handled=true;
                if(await CommitGainEntry() && !closing && IsActive && !Editor.IsVisible) GainSlider.Focus();
            }
        };
    }

    private void BeginGainEntry()
    {
        if(renderingGain || savingGain || !GainEntry.IsEnabled) return;
        gainTimer.Stop();
        gainDraft=null;
        typedTarget=new(state.Str("deviceId"),state.Str("revision"),SavedGain,SavedGain);
        GainEntry.SelectAll();
        GainMessage("Enter to save   ·   Esc to cancel");
    }
    private async Task<bool> CommitGainEntry()
    {
        if(typedTarget is not {} target || !SameGainTarget(target))
        {
            CancelGainChange();
            return false;
        }
        if(!TryReadGain(GainEntry.Text,out double value))
        {
            GainMessage("Enter -12 to +24 dB, up to two decimals.",Paint.Warm);
            GainEntry.SelectAll();
            return false;
        }
        if(busy || savingGain)
        {
            GainMessage("Finishing a change. Try Enter again.",Paint.Warm);
            return false;
        }
        typedTarget=null;
        await SaveGain(value);
        return true;
    }

    private static string CleanGainText(string text)
    {
        string trimmed=text.Trim();
        return trimmed.EndsWith("dB",StringComparison.OrdinalIgnoreCase)?trimmed[..^2].TrimEnd():trimmed;
    }

    private static bool TryReadGain(string text,out double value)
    {
        // Accept the decimal key on both dot and comma keyboards, but no
        // thousands separator, exponent, infinity or silent clamping.
        string normalized=text.Trim().Replace('−','-').Replace(',','.');
        int dot=normalized.IndexOf('.');
        return double.TryParse(normalized,
            NumberStyles.AllowDecimalPoint | NumberStyles.AllowLeadingSign,
            CultureInfo.InvariantCulture,out value) && double.IsFinite(value) && value is >=-12 and <=24 &&
            (dot<0 || normalized.Length-dot<=3);
    }

    private string? QuickGainIssue()
    {
        var apo=state.Get("apo");
        if(!connected || closing) return "Waiting for the local engine.";
        if(live.Flag("active")) return "Stop the cable to adjust input gain.";
        if(!apo.Flag("micConnected") || apo.Flag("detached") || state.Str("deviceId")=="")
            return "Connect your mic to adjust gain.";
        if(state.Flag("dirty")) return "Apply or revert Studio edits first.";
        if(Measuring) return "Finish the current measurement first.";
        if(state.Flag("bypass") || !state.Get("applied").Flag("enabled")) return "Enable effects to adjust gain.";
        if(live.Flag("protected")) return "Exit protected mode to adjust gain.";
        if(live.Get("check").Flag("busy")) return "Finish the performance check first.";
        if(directHealth.Str("status") is "recovering" or "disconnected") return "Waiting for the selected microphone.";
        return null;
    }
    private void GainMessage(string text,Brush? color=null)
    {
        GainNote.Text=text;
        GainNote.ToolTip=text;
        GainNote.Foreground=color??Paint.Label;
        UpdateMiniGain();
    }
    private void SetGainControls(double gain,bool enabled)
    {
        renderingGain=true;
        try
        {
            GainSlider.Value=Math.Clamp(gain,-12,24);
            GainSlider.Foreground=gain<0?Paint.LowMids:Paint.Mint;
            GainRuler.Set(GainSlider.Value,SavedGain,enabled);
            if(!typingGain) GainEntry.Text=ShowGain(gain);
            LessGain.IsEnabled=enabled && gain>-12;
            MoreGain.IsEnabled=enabled && gain<24;
        }
        finally { renderingGain=false; }
    }
    private void ResetQuickGain()
    {
        gainTimer.Stop(); gainDraft=undoGain=null;
        if(draggingGain) cancelDrag=true;
        typedTarget=null;
        SetGainControls(0,false);
        GainEntry.Text="—";
        GainRuler.Set(0,0,false);
        GainMessage("Waiting for the local engine.");
        UndoGain.Visibility=Visibility.Collapsed;
    }
    private void CancelGainChange()
    {
        if(gainDraft==null && !typingGain && !draggingGain) return;
        gainTimer.Stop();
        gainDraft=typedTarget=null;
        if(draggingGain) cancelDrag=true;
        if(connected) RenderGain();
    }

    private bool SameGainTarget(GainEdit edit)=>edit.Device==state.Str("deviceId") &&
        edit.Revision==state.Str("revision") && edit.From==SavedGain;

    private void RenderGain()
    {
        string? issue=QuickGainIssue();
        if(undoGain is {} previous && (previous.Device!=state.Str("deviceId") || previous.To!=SavedGain ||
            state.Flag("dirty") || !state.Get("current").Has("gain") || state.Get("current").Number("gain")!=previous.To))
            undoGain=null;
        if(issue!=null || gainDraft is {} draft && !SameGainTarget(draft) ||
            typedTarget is {} input && !SameGainTarget(input))
        {
            gainTimer.Stop();
            gainDraft=typedTarget=null;
            if(draggingGain) cancelDrag=true;
            if(!testMode && IsActive && GainEntry.IsKeyboardFocused) GainSlider.Focus();
        }
        bool allowed=issue==null;
        GainPanel.IsEnabled=true;
        GainEntry.IsEnabled=GainSlider.IsEnabled=allowed;
        GainSlider.ToolTip=issue??"Drag and release to save. Arrows adjust by 0.5 dB. Hold Shift for 0.1 dB.";
        string? autoIssue=issue??(muted?"Unmute to run Auto level.":monitor.Flag("on")?"Stop monitoring before Auto level.":null);
        AutoLevel.IsEnabled=autoIssue==null;
        AutoLevel.ToolTip=autoIssue??"Open the guided microphone check. You decide when to start.";
        UndoGain.Visibility=allowed && undoGain!=null?Visibility.Visible:Visibility.Collapsed;
        UndoGain.ToolTip=undoGain==null?null:$"Restore input gain to {ShowGain(undoGain.From)} dB"+(RegisteredMute()=="ctrl+z"?"":" (Ctrl+Z)");
        double shown=typingGain && TryReadGain(GainEntry.Text,out double typed)?typed:
            gainDraft?.To??(state.Flag("dirty")?AudibleMix.Number("gain",SavedGain):SavedGain);
        SetGainControls(shown,allowed);
        if(!typingGain && gainDraft==null)
        {
            if(issue!=null) GainMessage(issue);
            else if(undoGain!=null) GainMessage($"Saved   ·   Previous gain {ShowGain(undoGain.From)} dB",Paint.Mint);
            else GainMessage(RegisteredMute()=="ctrl+g"?"Drag or type. Saves on release or Enter.":
                "Drag to adjust   ·   Ctrl+G for exact gain");
        }
    }

    private void LessGain_Click(object sender,RoutedEventArgs e)=>StepGainBy(-1,testMode?ModifierKeys.None:Keyboard.Modifiers);
    private void MoreGain_Click(object sender,RoutedEventArgs e)=>StepGainBy(1,testMode?ModifierKeys.None:Keyboard.Modifiers);
    private void StepGainBy(int direction,ModifierKeys modifiers)=>
        StepGain(direction*((modifiers&ModifierKeys.Shift)!=0?.1:.5));

    private bool GainArrow(Key key,ModifierKeys modifiers,bool gainFocused,string registered)
    {
        if(key is not (Key.Left or Key.Right or Key.Up or Key.Down)) return false;
        bool focusedFine=gainFocused && modifiers==ModifierKeys.Shift;
        bool global=key is Key.Up or Key.Down &&
            (modifiers==ModifierKeys.Control || modifiers==(ModifierKeys.Control|ModifierKeys.Shift));
        if(!focusedFine && !global) return false;
        // Shift+arrow selects text in the exact-value field. Leave that
        // selection and any reserved tray shortcuts to their owners.
        if(typingGain && (modifiers&ModifierKeys.Shift)!=0) return false;
        if(registered.Length>0)
        {
            string prefix=focusedFine?"shift+":modifiers==ModifierKeys.Control?"ctrl+":"ctrl+shift+";
            if(registered==prefix+key.ToString().ToLowerInvariant()) return true;
        }
        StepGainBy(key is Key.Up or Key.Right?1:-1,modifiers);
        return true;
    }

    private void StepGain(double amount)
    {
        if(busy || savingGain || closing || !GainSlider.IsEnabled) return;
        double current=gainDraft?.To??SavedGain;
        if(typingGain && !TryReadGain(GainEntry.Text,out current))
        {
            GainMessage("Enter −12 to +24 dB or press Esc.",Paint.Warm);
            return;
        }
        if(typingGain) { typedTarget=null; GainSlider.Focus(); }
        QueueGain(Math.Clamp(Math.Round(current+amount,2,MidpointRounding.AwayFromZero),-12,24));
    }

    private void QueueGain(double value)
    {
        if(!double.IsFinite(value) || busy || savingGain || closing || !GainSlider.IsEnabled || QuickGainIssue()!=null)
            return;
        gainTimer.Stop();
        if(value==SavedGain)
        {
            gainDraft=null; RenderGain(); return;
        }
        gainDraft=new GainEdit(state.Str("deviceId"),state.Str("revision"),SavedGain,value);
        SetGainControls(value,true);
        string change=$"{ShowGain(value-SavedGain)} dB";
        GainMessage(draggingGain?$"Change {change}   ·   Release saves   ·   Esc cancels":
            $"{change} from saved gain   ·   Esc to cancel",Paint.Warm);
        if(!draggingGain) gainTimer.Start();
    }
    private async Task CommitGainDraft()
    {
        gainTimer.Stop();
        if(gainDraft is not {} draft) return;
        gainDraft=null;
        if(!SameGainTarget(draft)) { RenderGain(); return; }
        await SaveGain(draft.To);
    }

    private async void UndoGain_Click(object sender,RoutedEventArgs e)=>await UndoBoost();
    private async Task UndoBoost()
    {
        if(undoGain is not {} edit || edit.Device!=state.Str("deviceId") || edit.To!=SavedGain) return;
        await SaveGain(edit.From,undo:true);
    }
    private async Task SaveGain(double requested, bool undo=false)
    {
        if(savingGain || closing || busy || !connected) return;
        gainDraft=typedTarget=null; gainTimer.Stop();
        if(QuickGainIssue()!=null || !double.IsFinite(requested) || requested is <-12 or >24 || requested==SavedGain)
        {
            RenderGain();
            return;
        }
        var change=new GainEdit(state.Str("deviceId"),state.Str("revision"),SavedGain,requested);
        savingGain=true;
        SetGainControls(requested,false);
        GainMessage("Saving gain…",Paint.Warm);
        try
        {
            await Command("boost",new {gain=requested,expectedRevision=change.Revision,deviceId=change.Device});
            if(connected && !closing && actionError==null && change.Device==state.Str("deviceId") && SavedGain==requested)
                undoGain=undo?null:change;
        }
        finally
        {
            savingGain=false;
            if(!closing && connected) RenderGain();
        }
    }
}
