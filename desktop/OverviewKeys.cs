using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace MicControl;

public partial class MainWindow
{
    private static readonly Brush ActionFill=Paint.Brush("#292D33");
    private static readonly Geometry ActiveMic=MicGeometry("M5,10 V4 A3,3 0 0 1 11,4 V10 A3,3 0 0 1 5,10 Z M2,9 V10 A6,6 0 0 0 14,10 V9 M8,16 V19");
    private static readonly Geometry MutedMic=MicGeometry("M5,4 A3,3 0 0 1 11,4 V9 M5,9 V10 A3,3 0 0 0 9,13 M2,9 V10 A6,6 0 0 0 12,14 M14,10 V9 M8,16 V19 M0,2 L16,18");
    private static Geometry MicGeometry(string data) { var icon=Geometry.Parse(data); icon.Freeze(); return icon; }

    // A WPF button raises Click on release. A tray hotkey or a second
    // window can change both the label and its target while it is held.
    private enum Intent { Mute,Unmute,Monitor,StopMonitor,StopCable,ConnectMic,EditVoice,Setup }
    private sealed record Press(Button Button,Intent Action,bool Cable,string Revision,string Device);
    private Press? heldPress;
    private Intent LiveAction => live.Flag("active")?Intent.StopCable:
        state.Get("apo").Flag("detached") && CanConnectMic()?Intent.ConnectMic:
        state.Get("apo").Flag("micConnected")?Intent.EditVoice:Intent.Setup;
    private Press CurrentPress(Button button)
    {
        var action=button==LiveButton?LiveAction:button==Listen || button==MiniListen?
            (monitor.Flag("on")?Intent.StopMonitor:Intent.Monitor):(muted?Intent.Unmute:Intent.Mute);
        return new(button,action,live.Flag("active"),state.Str("revision"),state.Str("deviceId"));
    }
    private void WatchPress(Button button)
    {
        void ClearAfterInput()
        {
            // Capture is released before Click. Clear a canceled press
            // after routing the current input, never a newer press.
            var held=heldPress;
            if(held?.Button!=button) return;
            Dispatcher.InvokeAsync(()=>{if(ReferenceEquals(held,heldPress)) heldPress=null;},DispatcherPriority.Input);
        }
        button.PreviewMouseLeftButtonDown+=(_,_)=>heldPress=CurrentPress(button);
        button.LostMouseCapture+=(_,_)=>ClearAfterInput();
        button.PreviewKeyDown+=(_,e)=>{
            if(e.Key is not (Key.Space or Key.Enter)) return;
            if(e.IsRepeat || button.IsMouseCaptured) { e.Handled=true; return; }
            heldPress=CurrentPress(button);
        };
        button.PreviewKeyUp+=(_,e)=>{if(e.Key is Key.Space or Key.Enter) ClearAfterInput();};
        button.LostKeyboardFocus+=(_,_)=>{if(!button.IsMouseCaptured) ClearAfterInput();};
    }
    private bool AcceptPress(object sender)
    {
        if(sender is not Button button || heldPress is not {} held || held.Button!=button) return true;
        heldPress=null;
        var current=CurrentPress(button);
        // Allow an explicit emergency mute through a concurrent gain edit.
        // A stale release must never become Unmute, Monitor or Connect.
        if(held==current || held.Action==Intent.Mute && current.Action==Intent.Mute) return true;
        if(!busy)
        {
            ShowActionError("Audio settings changed while you held the button. Check the current state and try again.");
            RenderLive();
        }
        return false;
    }

    private void Shortcuts_Click(object sender,RoutedEventArgs e)
    {
        if(Shortcuts.Visibility==Visibility.Visible) { CloseShortcuts(); return; }
        CancelGainChange();
        Shortcuts.Visibility=Visibility.Visible;
        ShowTraySummary();
        if(!testMode) ShortcutsClose.Focus();
    }
    private void CloseShortcuts()
    {
        if(Shortcuts.Visibility!=Visibility.Visible) return;
        StopTrayCheck();
        Shortcuts.Visibility=Visibility.Collapsed;
        if(!testMode && WindowState!=WindowState.Minimized) ShortcutsButton.Focus();
    }

    private void Keys(object sender, KeyEventArgs e)
    {
        // The editor owns its key events while it has focus. Its page can
        // tell when the user is recording a hotkey or composing text.
        if(Editor.IsVisible && browser?.IsKeyboardFocusWithin==true) return;
        if(HandleOverviewKey(e.Key, testMode?ModifierKeys.None:Keyboard.Modifiers, e.IsRepeat)) e.Handled=true;
    }
    private string RegisteredMute()
    {
        var hotkeys=state.Get("hotkeys");
        return hotkeys.Flag("tray") && hotkeys.Get("ok").ValueKind!=System.Text.Json.JsonValueKind.False
            ?hotkeys.Str("mute"):"";
    }
    private string? shortcutShown;
    private void DisplayKeyHints()
    {
        string key=RegisteredMute();
        MuteKey.Visibility=wide && connected && (live.Flag("active") || state.Get("apo").Flag("micConnected"))
            ?Visibility.Visible:Visibility.Collapsed;
        PresetKey.Visibility=wide && PresetButton.IsEnabled && key!="ctrl+p"?Visibility.Visible:Visibility.Collapsed;
        if(shortcutShown==key) return;
        shortcutShown=key;
        // When Windows owns a key, show the corresponding clickable action
        // instead of inviting the user to accidentally toggle their mic.
        void Shortcut(UIElement control,string combo,TextBlock? label=null,string alternative="",string? title=null)
        {
            bool reserved=key==combo.ToLowerInvariant();
            AutomationProperties.SetAcceleratorKey(control,reserved?"":combo);
            if(label!=null)
            {
                label.Text=reserved?alternative:combo.Replace("+"," + ");
                label.Foreground=reserved?Paint.Label:Paint.Mint;
            }
            if(title!=null && control is Button button) button.ToolTip=reserved?title:$"{title} ({combo})";
        }
        Shortcut(MiniButton,"Ctrl+Shift+M",MiniShortcut,"Use the Mini button","Mini controls");
        Shortcut(PresetButton,"Ctrl+P",PresetShortcut,"Select the preset name");
        Shortcut(GainEntry,"Ctrl+G",GainShortcut,"Select the dB value");
        Shortcut(MiniExact,"Ctrl+G");
        Shortcut(UndoGain,"Ctrl+Z",UndoShortcut,"Use the Undo button");
        Shortcut(DashboardTab,"Ctrl+1",title:"Overview");
        Shortcut(StudioTab,"Ctrl+2",title:"Full mixer and settings");
        Shortcut(LabTab,"Ctrl+3",title:"Compare and calibrate");
        bool reservedPage=key is "ctrl+1" or "ctrl+2" or "ctrl+3";
        PageShortcuts.Text=reservedPage?"Use the tabs above":"Ctrl + 1 / 2 / 3";
        PageShortcuts.Foreground=reservedPage?Paint.Label:Paint.Mint;
        GlobalMuteLabel.Visibility=GlobalMuteShortcut.Visibility=key.Length>0?Visibility.Visible:Visibility.Collapsed;
        GlobalMuteShortcut.Text=System.Globalization.CultureInfo.InvariantCulture.TextInfo.ToTitleCase(key).Replace("+"," + ");
    }
    private bool HandleOverviewKey(Key key,ModifierKeys modifiers,bool repeat)
    {
        if(closing) return false;
        string registered=RegisteredMute();
        if(key==Key.M && modifiers==(ModifierKeys.Control | ModifierKeys.Shift))
        {
            if(repeat || registered=="ctrl+shift+m") return true;
            if(miniMode) RestoreFull();
            else RequestMini();
            return true;
        }
        if(Editor.IsVisible) return false;
        if(modifiers==ModifierKeys.None)
        {
            if(key==Key.F1)
            {
                if(!repeat) { RestoreFull(); Shortcuts_Click(this,new RoutedEventArgs()); }
                return true;
            }
            if(key==Key.Escape)
            {
                if(repeat) return true;
                if(Shortcuts.Visibility==Visibility.Visible) CloseShortcuts();
                else if(gainDraft!=null || draggingGain) CancelGainChange();
                else if(miniMode) RestoreFull();
                else return false;
                return true;
            }
            return false;
        }
        if(wakePending) return false;
        if(!Shortcuts.IsVisible && GainArrow(key,modifiers,GainSlider.IsKeyboardFocusWithin ||
            LessGain.IsKeyboardFocused || MoreGain.IsKeyboardFocused || MiniLess.IsKeyboardFocused ||
            MiniMore.IsKeyboardFocused || MiniExact.IsKeyboardFocused,registered)) return true;
        if(modifiers!=ModifierKeys.Control) return false;
        // A tray-registered shortcut is global. Do not dispatch a second
        // local action, including while registration is being confirmed.
        if(registered.Length>0)
        {
            string? combo=key switch {
                Key.M=>"ctrl+m", Key.P=>"ctrl+p", Key.G=>"ctrl+g", Key.Z=>"ctrl+z",
                Key.D1=>"ctrl+1", Key.D2=>"ctrl+2", Key.D3=>"ctrl+3", _=>null };
            if(registered==combo) return true;
        }
        if(key==Key.M)
        {
            if(!repeat && MuteButton.IsEnabled) Mute_Click(this,new RoutedEventArgs());
            return true;
        }
        if(Shortcuts.Visibility==Visibility.Visible) return false;
        if(key==Key.Z && GainEntry.IsKeyboardFocused) return false;
        if(repeat) return false;
        var args=new RoutedEventArgs();
        switch(key)
        {
            case Key.D1 or Key.NumPad1: Home_Click(this,args); break;
            case Key.D2 or Key.NumPad2: Studio_Click(this,args); break;
            case Key.D3 or Key.NumPad3: Lab_Click(this,args); break;
            case Key.P:
                if(PresetButton.IsEnabled)
                {
                    RestoreFull();
                    if(!testMode) Dispatcher.InvokeAsync(()=>Preset_Click(this,args),DispatcherPriority.Input);
                }
                break;
            case Key.G: FocusExactGain(); break;
            case Key.Z:
                if(gainDraft!=null) CancelGainChange();
                else if(UndoGain.IsEnabled && UndoGain.Visibility==Visibility.Visible) _=UndoBoost();
                break;
            default: return false;
        }
        return true;
    }

    private void FocusExactGain()
    {
        if(!GainEntry.IsEnabled || gainDraft!=null || savingGain || busy || closing) return;
        RestoreFull();
        if(!testMode) { GainEntry.Focus(); GainEntry.SelectAll(); }
    }

    // A native menu keeps preset switching independent of WebView startup.
    // Draw the actual EQ and preserve underscores in users' preset names.
    private ContextMenu PresetMenu()
    {
        var menu=new ContextMenu {Style=(Style)FindResource("presetMenu"),PlacementTarget=PresetButton,
            Placement=PlacementMode.Bottom,FontFamily=FontFamily};
        var settings=state.List("presets").ToLookup(p=>(p.Str("name"),p.Flag("builtin")));
        string active=state.Str("voicePreset");
        string expectedRevision=state.Str("revision"),deviceId=state.Str("deviceId");
        var items=new List<MenuItem>();
        Separator? divider=null;
        foreach(var preset in state.List("voicePresets"))
        {
            string name=preset.Str("name");
            bool builtin=preset.Flag("builtin");
            if(!builtin && divider==null && items.Count>0)
            {
                divider=new Separator {Style=(Style)FindResource("presetLine")};
                menu.Items.Add(divider);
            }
            var header=new DockPanel();
            var sound=settings[(name,builtin)].FirstOrDefault().Get("settings");
            if(sound.ValueKind==System.Text.Json.JsonValueKind.Object)
            {
                var plot=new ResponsePlot {Preview=true,Width=67,Height=24,IsHitTestVisible=false,Margin=new Thickness(8,0,0,0)};
                plot.Configure(sound);
                DockPanel.SetDock(plot,Dock.Right);
                header.Children.Add(plot);
            }
            header.Children.Add(new TextBlock {Text=name,Foreground=name==active?Paint.Mint:Brushes.White,FontFamily=FontFamily,
                VerticalAlignment=VerticalAlignment.Center,TextTrimming=TextTrimming.CharacterEllipsis});
            var item=new MenuItem {Style=(Style)FindResource("presetItem"),IsChecked=name==active,Tag=(name,builtin),
                Header=header,ToolTip=builtin?name+" · Keeps mic boost":name+" · Saved preset"};
            AutomationProperties.SetName(item,name+(builtin?", built in":", saved"));
            item.Click+=async (_,_)=>{
                if(PresetButton.IsEnabled && !busy) await Command("presets/use",new {name,builtin,expectedRevision,deviceId});
            };
            menu.Items.Add(item);
            items.Add(item);
        }
        // Apply the template inside the synthetic fixture as well. Tests can
        // filter and inspect this menu without showing a system popup.
        menu.ApplyTemplate();
        var query=(TextBox)menu.Template.FindName("PresetSearch",menu);
        var hint=(TextBlock)menu.Template.FindName("FilterHint",menu);
        query.TextChanged+=(_,_)=>{
            string filter=query.Text.Trim();
            bool factory=false,user=false;
            foreach(var item in items)
            {
                var (name,builtin)=((string,bool))item.Tag;
                bool show=name.Contains(filter,StringComparison.CurrentCultureIgnoreCase);
                item.Visibility=show?Visibility.Visible:Visibility.Collapsed;
                if(show) {factory|=builtin; user|=!builtin;}
            }
            if(divider!=null) divider.Visibility=factory && user?Visibility.Visible:Visibility.Collapsed;
            int count=items.Count(i=>i.Visibility==Visibility.Visible);
            hint.Text=count==0?"No matches. Try another name.":filter.Length==0?"Selecting a preset applies and saves it.":
                count==1?"Press Enter to apply and save.":$"{count} matches. Use ↑ or ↓ to choose a preset.";
        };
        menu.Opened+=(_,_)=>Dispatcher.InvokeAsync(()=>{
            if(menu.IsOpen) query.Focus();
        },DispatcherPriority.Input);
        menu.PreviewKeyDown+=(_,e)=>{
            if(e.Key==Key.M && Keyboard.Modifiers==ModifierKeys.Control)
            {
                e.Handled=true;
                menu.IsOpen=false;
                HandleOverviewKey(Key.M,ModifierKeys.Control,e.IsRepeat);
            }
            else if(e.Key==Key.Escape)
            {
                e.Handled=true;
                if(query.Text.Length>0) { query.Clear(); query.Focus(); }
                else menu.IsOpen=false;
            }
            else if(query.IsKeyboardFocused && e.Key is Key.Down or Key.Up or Key.Enter)
            {
                e.Handled=true;
                var visible=items.Where(i=>i.Visibility==Visibility.Visible);
                var first=e.Key==Key.Up?visible.LastOrDefault():visible.FirstOrDefault();
                if(first==null) return;
                if(e.Key==Key.Enter)
                {
                    if(e.IsRepeat) return;
                    // An empty or ambiguous search isn't consent to apply
                    // the first result. Enter once to review, again to use.
                    var match=visible.FirstOrDefault(i=>((ValueTuple<string,bool>)i.Tag).Item1
                        .Equals(query.Text.Trim(),StringComparison.CurrentCultureIgnoreCase));
                    if(match!=null) first=match;
                    else if(query.Text.Trim().Length==0 || visible.Skip(1).Any())
                    {
                        (visible.FirstOrDefault(i=>i.IsChecked)??first).Focus();
                        return;
                    }
                    menu.IsOpen=false;
                    first.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent,first));
                }
                else first.Focus();
            }
        };
        return menu;
    }
}
