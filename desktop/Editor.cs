using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace MicControl;

// The overview is always native. Create the existing editor once, on demand,
// and retain the user's in-memory comparisons when returning to the overview.
public partial class MainWindow
{
    private WebView2? browser;
    private TaskCompletionSource? editorReady;
    private readonly EventWaitHandle? takeSignal;
    private bool labOpen, loadingEditor, temporaryAudio;
    private string target="studio";
    private bool checkRequested;

    private void SetTemporaryAudio(bool held)
    {
        if(temporaryAudio==held) return;
        temporaryAudio=held;
        if(held) takeSignal?.Set();
        else takeSignal?.Reset();
    }

    // An explicit tray request only opens the review panel. The user must
    // still press Record in Studio before it starts the microphone.
    internal void RequestVoiceCheck()
    {
        if(closing) return;
        checkRequested=true;
        if(!testMode) Reveal();
        TryVoiceCheck();
    }
    private void TryVoiceCheck()
    {
        if(!checkRequested || closing || busy || connecting || !connected) return;
        checkRequested=false;
        _=OpenEditor("check");
    }

    private static void SetTab(Button button,bool selected)
    {
        button.Tag=selected?"on":null;
        AutomationProperties.SetItemStatus(button,selected?"Selected":"");
    }
    private void SelectTab(string name)
    {
        SetTab(DashboardTab,name=="overview");
        SetTab(StudioTab,name=="studio");
        SetTab(LabTab,name=="lab");
    }

    private void ShowHome()
    {
        Editor.Visibility=Visibility.Collapsed;
        Overview.Visibility=Visibility.Visible;
        SelectTab("overview");
        if(!testMode) _=Refresh(true);
    }

    private void Home_Click(object sender, RoutedEventArgs e)
    {
        RestoreFull();
        target="overview";
        if(browser!=null && editorReady?.Task.IsCompletedSuccessfully==true && Editor.IsVisible)
        {
            try
            {
                if(browser.CoreWebView2 is {} web) { web.PostWebMessageAsString("overview"); return; }
            }
            catch(Exception ex) when(ex is InvalidOperationException or System.Runtime.InteropServices.COMException)
            { /* The renderer may have exited between the click and the post. */ }
            DisposeEditor();
        }
        ShowHome();
    }
    private void Studio_Click(object sender,RoutedEventArgs e) => _=OpenEditor("studio");
    private void Lab_Click(object sender,RoutedEventArgs e) => _=OpenEditor("lab");
    // Only honor navigation requested by the visible editor. Follow the
    // title bar's normal flow so a pending take or modal can veto leaving.
    private void NavigateFromStudio(string message)
    {
        if(closing || wakePending || loadingEditor || !Editor.IsVisible ||
            target is "overview" or "mini" || editorReady?.Task.IsCompletedSuccessfully!=true) return;
        string muteKey=RegisteredMute();
        switch(message)
        {
            case "nav-overview" when muteKey!="ctrl+1": Home_Click(this,new RoutedEventArgs()); break;
            case "nav-studio" when muteKey!="ctrl+2": Studio_Click(this,new RoutedEventArgs()); break;
            case "nav-lab" when muteKey!="ctrl+3": Lab_Click(this,new RoutedEventArgs()); break;
            case "nav-mini" when muteKey!="ctrl+shift+m": RequestMini(); break;
        }
    }
    private void Settings_Click(object sender,RoutedEventArgs e) => _=OpenEditor("settings");
    private void Edit_Click(object sender,RoutedEventArgs e) => _=OpenEditor("mic");
    private void OpenBand(string view)
    {
        if(!connected || busy || closing || Measuring || state.Flag("bypass")) return;
        _=OpenEditor(view);
    }
    private void Band_Click(object sender,RoutedEventArgs e)
    {
        if(sender is Button {Tag:string view}) OpenBand(view);
    }
    private void Compare_Click(object sender,RoutedEventArgs e) => _=OpenEditor("compare");
    private void CheckMic_Click(object sender,RoutedEventArgs e) => _=OpenEditor("check");
    private void AutoLevel_Click(object sender,RoutedEventArgs e)
    {
        if(AutoLevel.IsEnabled && !busy && connected) _=OpenEditor("auto-level");
    }
    private void Diagnostics_Click(object sender,RoutedEventArgs e) => _=OpenEditor("diagnostics");
    private void Browser_Click(object sender,RoutedEventArgs e)
    {
        if(testMode) return;
        try { Process.Start(new ProcessStartInfo(api.Origin.AbsoluteUri){UseShellExecute=true}); }
        catch(Exception ex) {EditorHint.Text=ex.Message;}
    }
    private bool OwnPage(string url) =>
        Uri.TryCreate(url,UriKind.Absolute,out var uri) && uri==api.Origin;

    // A mic app must not lock itself out. The runtime's prompt remembered a single "Block" for good, with no way
    // to undo it in this window. The page only opens the mic when the user starts a meter, test or measurement,
    // and Windows' own microphone privacy switch still applies. No other page is ever allowed.
    private async Task AllowOwnMic(CoreWebView2 web)
    {
        try
        {
            await web.Profile.SetPermissionStateAsync(CoreWebView2PermissionKind.Microphone,
                api.Origin.GetLeftPart(UriPartial.Authority),CoreWebView2PermissionState.Allow);
        }
        catch(Exception ex) when(ex is NotImplementedException or InvalidOperationException or System.Runtime.InteropServices.COMException)
        {
            // An old WebView2 runtime can't change saved answers. New requests are still allowed above.
        }
    }

    private void DisposeEditor()
    {
        var old=browser;
        browser=null;
        editorReady?.TrySetCanceled();
        editorReady=null; labOpen=false; SetTemporaryAudio(false);
        if(old==null) return;
        Editor.Children.Remove(old);
        old.Dispose();
    }

    private void EditorError(string reason)
    {
        DisposeEditor();
        if(closing) return;
        EditorHint.Text=reason;
        OpenBrowser.Visibility=Visibility.Visible;
    }

    private async Task OpenEditor(string view)
    {
        if(closing) return;
        RestoreFull();
        CloseShortcuts();
        CancelGainChange();
        target=view;
        Overview.Visibility=Visibility.Collapsed;
        Editor.Visibility=Visibility.Visible;
        SelectTab((view is "lab" or "compare") || labOpen?"lab":"studio");
        if(loadingEditor) return;
        loadingEditor=true;
        try
        {
            if(browser==null)
            {
                EditorHint.Text="Opening Studio…";
                OpenBrowser.Visibility=Visibility.Collapsed;
                var profile = testMode ? Path.GetFullPath("output/desktop-check/webview") :
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "MicControl","Studio");
                var testOptions=testMode ? new CoreWebView2EnvironmentOptions(
                    "--use-fake-device-for-media-stream --disable-background-networking") : null;
                var env=await CoreWebView2Environment.CreateAsync(null,profile,testOptions);
                if(closing) return;
                var host=browser=new WebView2{ DefaultBackgroundColor=System.Drawing.Color.FromArgb(16,17,19) };
                Editor.Children.Add(host);
                await host.EnsureCoreWebView2Async(env);
                if(closing || host!=browser) return;
                var web=host.CoreWebView2;
                web.Settings.AreDevToolsEnabled=false;
                web.Settings.IsStatusBarEnabled=false;
                web.Settings.AreHostObjectsAllowed=false;
                web.Settings.AreDefaultContextMenusEnabled=false;
                web.Settings.IsPasswordAutosaveEnabled=false;
                web.Settings.IsGeneralAutofillEnabled=false;
                web.NavigationStarting+=(_,e)=>{
                    if(!OwnPage(e.Uri)) { e.Cancel=true; return; }
                    if(editorReady?.Task.IsCompleted==true) editorReady=NewReady();
                };
                web.NewWindowRequested+=(_,e)=>e.Handled=true;
                web.PermissionRequested+=(_,e)=>
                    e.State=!testMode && OwnPage(e.Uri) && e.PermissionKind==CoreWebView2PermissionKind.Microphone
                        ?CoreWebView2PermissionState.Allow:CoreWebView2PermissionState.Deny;
                if(!testMode) await AllowOwnMic(web);
                if(closing || host!=browser) return;
                web.NavigationCompleted+=(_,e)=>{
                    if(!e.IsSuccess && host==browser)
                        editorReady?.TrySetException(new IOException("The local editor did not load. Check the engine and retry."));
                };
                web.ProcessFailed+=(_,e)=>{
                    if(host!=browser || closing) return;
                    if(e.ProcessFailedKind is CoreWebView2ProcessFailedKind.BrowserProcessExited or CoreWebView2ProcessFailedKind.RenderProcessExited)
                        Dispatcher.InvokeAsync(()=>{if(host==browser) EditorError("Studio stopped. Choose Studio to reopen it.");});
                };
                web.WebMessageReceived+=(_,e)=>{
                    if(host!=browser || !OwnPage(e.Source)) return;
                    string msg;
                    try {msg=e.TryGetWebMessageAsString();} catch(ArgumentException){return;}
                    switch(msg)
                    {
                        case "ready":
                            if(editorReady?.TrySetResult()==true) SetTemporaryAudio(false);
                            break;
                        case "take-open": SetTemporaryAudio(true);break;
                        case "take-closed": SetTemporaryAudio(false);break;
                        case "nav-overview" or "nav-studio" or "nav-lab" or "nav-mini":
                            NavigateFromStudio(msg);
                            break;
                        case "overview": if(target=="overview") ShowHome();break;
                        case "mini":
                            if(target=="mini")
                            {
                                target="overview";
                                ShowHome();
                                TryEnterMini(studioApproved:true);
                            }
                            break;
                        case "overview-blocked":
                        case "mini-blocked":
                            if(msg==target+"-blocked") target=labOpen?"lab":"studio";
                            break;
                        case "studio":
                        case "lab": labOpen=msg=="lab"; if(Editor.Visibility==Visibility.Visible) SelectTab(msg);break;
                    }
                };
                editorReady=NewReady();
                web.Navigate(api.Origin.AbsoluteUri);
            }
            await editorReady!.Task.WaitAsync(TimeSpan.FromSeconds(18));
            if(!closing && browser!=null && target!="overview")
            {
                browser.CoreWebView2.PostWebMessageAsString(target);
                if(!testMode) browser.Focus();
            }
        }
        catch(Exception ex)
        {
            if(testMode) throw;
            EditorError("The embedded editor is unavailable. "+ex.Message);
        }
        finally {loadingEditor=false;}
    }
    private static TaskCompletionSource NewReady() => new(TaskCreationOptions.RunContinuationsAsynchronously);
}
