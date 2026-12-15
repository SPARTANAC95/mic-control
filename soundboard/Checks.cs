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
            Assert(b.Skip(24000).All(x => Math.Abs(x) < .0001), "Live volume zero must mute");
            Console.WriteLine("PASS: dry sample identity, effect tails, trim, looping, live loop off, pitch frequency, extreme FX, live mute"); return 0;
        }
        catch (Exception e) { Console.Error.WriteLine(e); return 1; }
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
