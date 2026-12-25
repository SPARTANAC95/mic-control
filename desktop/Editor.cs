using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;
using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Controls;

namespace MicControl;

// The overview is always native. Create the existing editor once, on demand,
// and retain the user's in-memory comparisons when returning to the overview.
public partial class MainWindow
{
    private WebView2? browser;
    private TaskCompletionSource? editorReady;
    private bool labOpen, loadingEditor;
    private string target="studio";

    private void SelectTab(string name)
    {
        DashboardTab.Tag=name=="overview"?"on":null;
        StudioTab.Tag=name=="studio"?"on":null;
        LabTab.Tag=name=="lab"?"on":null;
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
        target="overview";
        if(browser?.CoreWebView2!=null && editorReady?.Task.IsCompletedSuccessfully==true && Editor.IsVisible)
        {
            try { browser.CoreWebView2.PostWebMessageAsString("overview"); }
            catch(InvalidOperationException) { DisposeEditor(); ShowHome(); }
        }
        else ShowHome();
    }
    private void Studio_Click(object sender,RoutedEventArgs e) => _=OpenEditor("studio");
    private void Lab_Click(object sender,RoutedEventArgs e) => _=OpenEditor("lab");
    private void Settings_Click(object sender,RoutedEventArgs e) => _=OpenEditor("settings");
    private void Edit_Click(object sender,RoutedEventArgs e) => _=OpenEditor("mic");
    private void Compare_Click(object sender,RoutedEventArgs e) => _=OpenEditor("compare");
    private void CheckMic_Click(object sender,RoutedEventArgs e) => _=OpenEditor("check");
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
        editorReady=null; labOpen=false;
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
                var env=await CoreWebView2Environment.CreateAsync(null,profile);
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
                        case "ready": editorReady?.TrySetResult();break;
                        case "overview": if(target=="overview") ShowHome();break;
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
                browser.Focus();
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