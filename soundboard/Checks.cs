using NAudio.Wave;
using NAudio.CoreAudioApi;
using NAudio.Wave.SampleProviders;

namespace MicSoundboard;
static class Checks
{
    static void Assert(bool ok, string message) { if (!ok) throw new Exception(message); }
    public static int Run()
    {
        try
        {
            var samples = Enumerable.Range(0, 48000).Select(i => .4f * MathF.Sin(i * 2 * MathF.PI * 440 / 48000)).ToArray();
            var clip = new Clip("test", "", .2, .3, true, 0, new Fx());
            var src = new ClipSource(samples, clip);
            var b = new float[48000];
            Assert(src.Read(b, 0, b.Length) == b.Length && !src.Ended, "Trimmed loop must continue past EOF");
            Assert(b.Skip(40000).Any(x => Math.Abs(x) > .1f), "Loop must produce audio");
            src.Settings = clip with { loop = false };
            for (int i = 0; i < 4; i++) src.Read(b, 0, b.Length);
            Assert(src.Ended, "Disabling loop must finish the clip and tail");
            var dryClip = clip with { start = 0, end = 1, loop = false };
            var dry = new ClipSource(samples, dryClip);
            var through = new Effects(dry, new Fx(volume: 1));
            Assert(through.Read(b, 0, b.Length) == b.Length && dry.Ended, "Dry clips must finish without a silent tail");
            Assert(b.AsSpan(144, b.Length - 288).SequenceEqual(samples.AsSpan(144, b.Length - 288)), "Neutral processing must preserve the samples");
            var wet = new ClipSource(samples, dryClip with { fx = new Fx(echo: .5f) });
            Assert(wet.Read(b, 0, b.Length) == b.Length && !wet.Ended, "Echo must retain its tail");
            var impulse = new float[48000];
            impulse[1000] = .5f;
            var tailCheck = new Effects(new ClipSource(impulse, dryClip), new Fx(volume: 1));
            tailCheck.Read(b, 0, 12000);
            tailCheck.Settings = new Fx(volume: 1, echo: 1);
            tailCheck.Read(b, 0, 12000);
            Assert(b.Take(12000).All(x => x == 0), "Activating echo must not reveal earlier dry speech");
            var pitchSource = new ClipSource(samples, clip with { start = 0, end = 1 });
            var fx = new Effects(pitchSource, new Fx(volume: 1));
            fx.Read(b, 0, b.Length);
            int baseCrossings = Crossings(b);
            fx.Settings = new Fx(volume: 1, pitch: 12);
            fx.Read(b, 0, b.Length);
            Assert(Crossings(b) > baseCrossings * 1.8, "Live pitch must raise frequency without changing loop duration");
            fx.Settings = new Fx(volume: 1, pitch: -12, robot: 1, echo: 1, reverb: 1, drive: 1, telephone: true);
            fx.Read(b, 0, b.Length);
            Assert(b.All(x => float.IsFinite(x) && Math.Abs(x) <= .951), "Extreme FX must remain finite and limited");
            fx.Settings = new Fx(volume: 0);
            fx.Read(b, 0, b.Length);
            Assert(b.All(x => x == 0), "Live volume zero must mute immediately");
            CheckBuffers(samples, dryClip);
            CheckRecordingCheckpoint();
            CheckScopedStops();
            Console.WriteLine("PASS: dry sample identity, effect tails, trim, looping, live loop off, pitch frequency, extreme FX, live mute"); return 0;
        }
        catch (Exception e) { Console.Error.WriteLine(e); return 1; }
    }
    static void CheckBuffers(float[] samples, Clip clip)
    {
        var signal = new float[96000];
        signal[1000] = .5f;
        var result = new float[signal.Length];
        var src = new ClipSource(signal, clip with { end = 2 });
        var echo = new Effects(src, new Fx(volume: 1, echo: 1));
        echo.Read(result, 0, result.Length);
        float repeat = .5f;
        for (int i = 1000; i < result.Length; i += 12000)
        {
            Assert(Math.Abs(result[i] - repeat) < 1e-6f, "Echo timing and decay across ring wraps");
            if (i != 1000) repeat *= .38f;  // the first repeat plays at full echo level
        }
        var room = new Effects(new ClipSource(signal, clip with { end = 2 }), new Fx(volume: 1, reverb: 1));
        room.Read(result, 0, result.Length);
        foreach (int delay in new[] { 1487, 2137, 3163, 4079 })
            Assert(result[1000 + delay] == .125f, "Room reflection at the correct delay");

        // A fast toggle between callbacks must clear buffered speech as well.
        var setting = new Fx(volume: 1, echo: 1, reverb: 1);
        var isolated = new Effects(new ClipSource(signal, clip), setting);
        isolated.Read(result, 0, 1800);
        isolated.Settings = setting with { volume = 0 };
        isolated.Settings = setting;
        isolated.Read(result, 1800, 44000);
        Assert(result.Skip(1800).Take(44000).All(x => x == 0), "Muted delay history must not return");

        var dry = new Fx(volume: 1);
        var source = new ClipSource(samples, clip with { loop = true });
        long start = GC.GetAllocatedBytesForCurrentThread();
        var neutral = new Effects(source, dry);
        long bytes = GC.GetAllocatedBytesForCurrentThread() - start;
        Assert(bytes < 4096, "Dry playback allocated an effects buffer");
        neutral.Read(result, 0, 256);
        start = GC.GetAllocatedBytesForCurrentThread();
        for (int i = 0; i < 512; i++) neutral.Read(result, 0, 256);
        long callbacks = GC.GetAllocatedBytesForCurrentThread() - start;
        Assert(callbacks == 0, "Steady dry callbacks allocated managed memory");
        Console.WriteLine($"PASS: ring timing, immediate mute, dry FX construction {bytes} B, 512 reads {callbacks} B");
    }

    static void CheckScopedStops()
    {
        foreach (var (preview, monitor) in new[] { (true, false), (false, false), (true, true) })
        {
            Assert(Engine.MatchesStop("", preview, monitor), "Stop all must reach every output");
            Assert(Engine.MatchesStop("preview", preview, monitor) == (preview && !monitor),
                "Stop preview must leave chat and its headphone copy alone");
            Assert(Engine.MatchesStop("chat", preview, monitor) == (!preview || monitor),
                "Stop sending must also end its headphone copy without interrupting a preview");
        }
        using var engine = new Engine();
        using var stale = System.Text.Json.JsonDocument.Parse("""{"op":"play","id":"test","preview":false,"expectedRoute":"old"}""");
        try
        {
            engine.Command(stale.RootElement);
            throw new Exception("A stale chat output was accepted");
        }
        catch (InvalidOperationException e) when (e.Message.Contains("Chat output changed")) { }
        Console.WriteLine("PASS: separate preview, chat and monitor stops, stale destination rejection");
    }

    static void CheckRecordingCheckpoint()
    {
        using var memory = new MemoryStream();
        using var file = new WaveFileWriter(memory, WaveFormat.CreateIeeeFloatWaveFormat(48000, 2));
        var second = new byte[48000 * 8];
        for (int i = 1; i <= 2; i++)
        {
            file.Write(second, 0, second.Length);
            file.Flush();
            using var snapshot = new WaveFileReader(new MemoryStream(memory.ToArray()));
            Assert(snapshot.Length == i * second.Length, "An interrupted WAV must retain the last checkpoint");
        }
        Console.WriteLine("PASS: incomplete WAV remains readable after each checkpoint");
    }
    static int Crossings(float[] b) => Enumerable.Range(24001, b.Length - 24001).Count(i => b[i - 1] < 0 && b[i] >= 0);
    // Synthetic signal through the installed AudioRelay endpoints only. Never captures a real mic.
    public static int VirtualDevices()
    {
        using var en = new MMDeviceEnumerator();
        using var output = en.EnumerateAudioEndPoints(DataFlow.Render, DeviceState.Active).First(d => d.FriendlyName.Contains("AudioRelay"));
        using var input = en.EnumerateAudioEndPoints(DataFlow.Capture, DeviceState.Active).First(d => d.FriendlyName.Contains("AudioRelay"));
        using var capture = new WasapiCapture(input);
        using var loopback = new WasapiLoopbackCapture(output);
        float peak = 0, loopPeak = 0; long bytes = 0, loopBytes = 0;
        capture.DataAvailable += (_, e) => { bytes += e.BytesRecorded; peak = Math.Max(peak, Peak(e, capture.WaveFormat)); };
        loopback.DataAvailable += (_, e) => { loopBytes += e.BytesRecorded; loopPeak = Math.Max(loopPeak, Peak(e, loopback.WaveFormat)); };
        using var player = new WasapiOut(output, AudioClientShareMode.Shared, true, 40);
        player.Init(new SignalGenerator(48000,2) { Frequency=440, Gain=.06, Type=SignalGeneratorType.Sin });
        capture.StartRecording();loopback.StartRecording();player.Play();Thread.Sleep(2200);
        player.Stop();capture.StopRecording();loopback.StopRecording();
        Console.WriteLine($"AudioRelay synthetic test: virtual mic peak={peak:F5}, bytes={bytes}; output loopback peak={loopPeak:F5}, bytes={loopBytes}");
        return peak > .001 && loopPeak > .001 ? 0 : 2;
    }
    static float Peak(WaveInEventArgs e, WaveFormat format)
    {
        float peak=0;
        if(format.BitsPerSample==32) for(int i=0;i+4<=e.BytesRecorded;i+=4) peak=Math.Max(peak,Math.Abs(BitConverter.ToSingle(e.Buffer,i)));
        else if(format.BitsPerSample==16) for(int i=0;i+2<=e.BytesRecorded;i+=2) peak=Math.Max(peak,Math.Abs(BitConverter.ToInt16(e.Buffer,i)/32768f));
        return peak;
    }
}
