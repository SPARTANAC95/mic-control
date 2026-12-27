using System.IO;
using System.Windows;

namespace MicControl;

internal static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        bool test = args.Contains("--desktop-test");
        bool voiceCheck = !test && args.Contains("--check-voice");
        bool mini = !test && !voiceCheck && args.Contains("--mini");
        try
        {
            var app = new Application { ShutdownMode=ShutdownMode.OnExplicitShutdown };
            using var check = new EventWaitHandle(false, EventResetMode.AutoReset,
                test ? null : @"Local\MicControl.Desktop.Check.47820");
            using var compact = new EventWaitHandle(false, EventResetMode.AutoReset,
                test ? null : @"Local\MicControl.Desktop.Mini.47820");
            using var signal = new EventWaitHandle(false, EventResetMode.AutoReset,
                test ? null : @"Local\MicControl.Desktop.Show.47820", out bool first);
            if (!first && !test) {(voiceCheck ? check : mini ? compact : signal).Set(); return 0;}
            // Read-only preflight for the tray. No audio, sample or file data
            // crosses the process boundary. Tests never open a live event.
            using var take = new EventWaitHandle(false, EventResetMode.ManualReset,
                test ? null : @"Local\MicControl.Desktop.Take.47820");
            take.Reset();
            var window = new MainWindow(test, args.Contains("--attached"), checkOnStart:voiceCheck, miniOnStart:mini,
                takeSignal:take);
            using var quit=new EventWaitHandle(false,EventResetMode.AutoReset,
                test ? null : @"Local\MicControl.Desktop.Quit.47820");
            var quitWait=ThreadPool.RegisterWaitForSingleObject(quit,
                (_,_)=>app.Dispatcher.InvokeAsync(window.ServiceQuit),null,Timeout.Infinite,false);
            var wait = ThreadPool.RegisterWaitForSingleObject(signal,
                (_,_)=>app.Dispatcher.InvokeAsync(window.Reveal),null,Timeout.Infinite,false);
            var checkWait = ThreadPool.RegisterWaitForSingleObject(check,
                (_,_)=>app.Dispatcher.InvokeAsync(window.RequestVoiceCheck),null,Timeout.Infinite,false);
            var miniWait = ThreadPool.RegisterWaitForSingleObject(compact,
                (_,_)=>app.Dispatcher.InvokeAsync(window.RequestMini),null,Timeout.Infinite,false);
            try
            {
                app.MainWindow=window;
                if (test)
                {
                    app.Startup += async (_,_)=> {
                        int result=0;
                        try { await window.SmokeTest(); }
                        catch(Exception e) { Console.Error.WriteLine(e); result=1; }
                        finally { window.TestCleanup(); app.Shutdown(result); }
                    };
                    return app.Run();
                }
                return app.Run(window);
            }
            finally { wait.Unregister(null);quitWait.Unregister(null);checkWait.Unregister(null);miniWait.Unregister(null); }
        }
        catch (Exception ex)
        {
            if(test) Console.Error.WriteLine(ex);
            else MessageBox.Show($"Could not open the desktop window.\n\n{ex.Message}\n\nOpen Mic-Control-Browser.bat for the Studio fallback.",
                "Mic Control",MessageBoxButton.OK,MessageBoxImage.Warning);
            return 1;
        }
    }
}
