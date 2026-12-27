using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;

namespace MicControl;

public partial class MainWindow
{
    // All writes here go to the isolated test mixer. Exercise the actual UI
    // bindings, not just the Overview handlers that Mini shares with it.
    private async Task CheckMiniActions()
    {
        if(!testMode) throw new InvalidOperationException();
        static void Click(Button button)
        {
            Require(button.IsEnabled && button.IsVisible,"Button unavailable: "+button.Name);
            button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent,button));
        }
        void Escape()
        {
            var args=new KeyEventArgs(Keyboard.PrimaryDevice,PresentationSource.FromVisual(this),Environment.TickCount,Key.Escape)
                { RoutedEvent=Keyboard.PreviewKeyDownEvent };
            MiniMore.RaiseEvent(args);
            Require(args.Handled,"Mini did not receive the routed Escape key");
        }
        const ModifierKeys shortcut=ModifierKeys.Control|ModifierKeys.Shift;
        var size=new Size(Width,Height);
        var minimum=new Size(MinWidth,MinHeight);
        bool wasMuted=muted;
        double gain=SavedGain;
        BeginGainEntry();
        GainEntry.Text="11.75";
        RequestMini();
        Require(typingGain && GainEntry.Text=="11.75" && !miniMode,"Mini discarded an edit in progress");
        Click(TrayMenu);
        Require(typingGain && GainEntry.Text=="11.75" && gainDraft==null,
            "Opening the tray from the title discarded a pending gain");
        CancelGainChange();
        Click(MiniButton);
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        RequestMini(); // repeated tray signals should keep Mini open
        Require(miniMode && !Topmost && !Overview.IsVisible && !TopBar.IsVisible && MiniView.IsVisible &&
            ResizeMode==ResizeMode.NoResize && Math.Abs(ActualWidth-MiniWidth)<1 && Math.Abs(ActualHeight-MiniHeight)<1 &&
            !string.IsNullOrWhiteSpace(MiniDevice.Text) && MiniAction.Text==MuteText.Text &&
            !string.IsNullOrEmpty(AutomationProperties.GetName(MiniMute)) &&
            browser==null,$"Incorrect initial Mini state {ActualWidth} × {ActualHeight}, {MiniAction.Text}");
        Click(MiniMute);
        await Until(()=>!busy && muted!=wasMuted);
        Require(MiniStatus.Text==(muted?"Mic muted":"Mic unmuted"),"Mini misreported a mic mute");
        Click(MiniMute);
        await Until(()=>!busy && muted==wasMuted);
        Click(MiniMore);
        Require(gainDraft!=null && MiniGainTitle.Text=="Adjusting","Mini gain edit had no feedback");
        Escape();
        Require(miniMode && gainDraft==null && SavedGain==gain,"Esc failed to cancel only the pending step");
        Click(MiniMore);
        await Until(()=>!busy && SavedGain==gain+.5);
        Require(MiniGain.Text==ShowGain(SavedGain)+" dB" && MiniGainTitle.Text=="Input gain","Mini lost a gain change: "+MiniGain.Text);
        HandleOverviewKey(Key.Z,ModifierKeys.Control,false);
        await Until(()=>!busy && SavedGain==gain);
        Click(MiniPin);
        Require(Topmost,"Pin did not stick");
        SaveView("mini-pinned");
        tray=true; // simulate a real tray attachment without starting another process
        Click(MiniClose);
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        Require(wakePending && !IsVisible && !Topmost && !closing,"Hiding Mini did not release the pin");
        // A second client changed the mic while our window was asleep.
        await api.Request("mixer",new {micMute=!wasMuted});
        RequestMini();
        Require(!wakePending || !MiniControls.IsEnabled && MiniStatus.Text=="Refreshing…",
            "A stale mute action was available while waking Mini");
        await Until(()=>!wakePending && !busy && IsVisible && muted!=wasMuted);
        Require(miniMode && !Topmost && MiniStatus.Text==(muted?"Mic muted":"Mic unmuted"),
            "Mini activation restored stale labels or pin state");
        Click(MiniMute);
        await Until(()=>!busy && muted==wasMuted);
        Click(MiniPin);
        Reveal();
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        Require(!miniMode && !Topmost && Overview.IsVisible && TopBar.IsVisible && !MiniView.IsVisible &&
            new Size(Width,Height)==size && new Size(MinWidth,MinHeight)==minimum && ResizeMode==ResizeMode.CanResize &&
            browser==null,"Full tray reveal lost the original size or kept the pin");
        HandleOverviewKey(Key.M,shortcut,false);
        HandleOverviewKey(Key.M,shortcut,true);
        Require(miniMode,"Shortcut repeat changed Mini twice");
        Escape();
        Require(!miniMode,"Esc did not restore Overview");
        RequestMini();
        Click(MiniExact);
        Require(!miniMode && GainEntry.IsEnabled && !busy && SavedGain==gain,
            "Selecting the Mini gain readout did not return to exact entry");
        var area=new Rect(-1920,0,1920,1040);
        Require(ClampLocation(new Point(500,1200),MiniWidth,MiniHeight,area)==new Point(-MiniWidth,1040-MiniHeight) &&
            ClampLocation(new Point(-2100,-520),MiniWidth,MiniHeight,area)==area.Location,"Mini escaped the desktop");
        Console.WriteLine("Mini mute, gain, undo, pin, tray hide, fresh wake, edit protection, keyboard, bounds and full reveal passed.");
    }
}
