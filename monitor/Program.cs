// MicMonitor: lowest-latency "hear yourself" for Mic Control.
//
// Captures the mic endpoint in shared mode (includes active Equalizer APO effects,
// before any extra processing by the chat app) and plays it to an output endpoint. A capture thread and a render thread, each woken by Windows
// when its device needs data, share an adaptive jitter buffer: it grows a small cushion for repeated late
// packets, relaxes when things are calm, and trims or stretches with short crossfades, so two
// devices with different clocks never drift into extra delay. The output gets exactly one period at a time.
// Both threads run as "Pro Audio" (MMCSS). The output can run in exclusive mode at the hardware's minimum
// period (skips the Windows mixer).
//
//   MicMonitor --capture <endpoint id> [--render <endpoint id>|default] [--volume 0..1.5] [--exclusive]
//   MicMonitor --probe <render endpoint id>|default      -> periods the output supports (JSON)
//   MicMonitor --list                                    -> active outputs with their default roles (JSON)
//   MicMonitor --selftest | --benchmark                  -> offline buffer checks; no audio devices
// stdin: "v <volume>" changes the volume, "q" quits.  stdout: one JSON status line per second.

using System;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace MicMonitor;

static class Program
{
    static volatile float volume = 1f;
    static volatile bool quit;
    static readonly CultureInfo IC = CultureInfo.InvariantCulture;

    static int Main(string[] args)
    {
        try
        {
            if (Array.IndexOf(args, "--selftest") >= 0) return Monitor.CheckBuffer();
            if (Array.IndexOf(args, "--benchmark") >= 0) return Monitor.Benchmark();
            if (Arg(args, "--probe") is string probe) { Console.WriteLine(Probe(probe)); return 0; }
            if (Array.IndexOf(args, "--list") >= 0) { Console.WriteLine(Audio.ListOutputs()); return 0; }
            string capId = Arg(args, "--capture"), renId = Arg(args, "--render");
            if (float.TryParse(Arg(args, "--volume"), NumberStyles.Float, IC, out var v) && float.IsFinite(v)) volume = Math.Clamp(v, 0f, 1.5f);
            if (capId == null) { Console.WriteLine("{\"error\":\"--capture is required\"}"); return 2; }
            new Thread(ReadCommands) { IsBackground = true }.Start();
            bool exclusive = Array.IndexOf(args, "--exclusive") >= 0;
            for (int scale = 1; ; )
            {
                int rc = new Monitor(capId, renId, exclusive, scale).Run();
                if (rc != Monitor.TooFast || Quit) return rc;
                // the device accepted a buffer smaller than it really services: try 2x, 4x, then the shared mixer
                if (scale < 4) scale *= 2; else { exclusive = false; scale = 1; }
            }
        }
        catch (Exception e) { Console.WriteLine("{\"error\":" + Json(e.Message) + "}"); return 1; }
    }

    internal static string Arg(string[] a, string name) { int i = Array.IndexOf(a, name); return i >= 0 && i + 1 < a.Length ? a[i + 1] : null; }
    internal static string Json(string s) => System.Text.Json.JsonSerializer.Serialize(s);
    internal static float Volume => volume;
    internal static bool Quit => quit;
    internal static void Stop() => quit = true;

    static void ReadCommands()
    {
        string line;
        while ((line = Console.ReadLine()) != null)
        {
            if (line == "q") break;
            if (line.StartsWith("v ") && float.TryParse(line[2..], NumberStyles.Float, IC, out var v) && float.IsFinite(v)) volume = Math.Clamp(v, 0f, 1.5f);
        }
        quit = true;  // "q", or the parent went away
    }

    static string Probe(string id)
    {
        var dev = Audio.Device(id, render: true);
        var c = Audio.Activate(dev);
        Audio.Check(c.GetMixFormat(out var fmt), "format");
        var f = Marshal.PtrToStructure<WaveFormatEx>(fmt);
        c.GetDevicePeriod(out long defP, out long minP);
        int sharedMin = -1;
        if (c.GetSharedModeEnginePeriod(fmt, out _, out _, out uint mn, out _) == 0) sharedMin = (int)mn;
        bool excl = Audio.ExclusiveFormat(c, f.nSamplesPerSec, f.nChannels) != IntPtr.Zero;
        return string.Format(IC, "{{\"rate\":{0},\"channels\":{1},\"sharedPeriodMs\":{2:0.00},\"sharedMinMs\":{3:0.00},\"exclusive\":{4},\"exclusiveMinMs\":{5:0.00}}}",
            f.nSamplesPerSec, f.nChannels, defP / 10000.0, sharedMin > 0 ? sharedMin * 1000.0 / f.nSamplesPerSec : defP / 10000.0,
            excl ? "true" : "false", minP / 10000.0);
    }
}

sealed partial class Monitor
{
    readonly string capId, renId;
    readonly bool exclusive;
    readonly int scale;
    public const int TooFast = 3;  // Run() result: exclusive buffer too small for this device's real cadence
    volatile bool stop;
    float[] ring;                  // interleaved output-channel samples
    int ringFrames, outCh, measuredCh, rate;
    long writePos, readPos;        // in frames; capture thread writes, render thread reads
    readonly object ringLock = new();
    int capPacket, renPeriod;
    string mode = "shared", fatal;
    volatile bool tooFast;

    // jitter buffer: aim for `margin` frames left over at the low point of each half-second window
    const int XF = 64;             // crossfade length for trims/stretches (1.3 ms)
    int margin, targetMargin, minMargin, maxMargin;
    int longestLag, secondLag;     // two highest capture timing errors in the current window, in frames
    long lastUnderruns, lastResyncs, lastMicGlitches;
    long minFill = long.MaxValue, windowFrames, calmFrames, framesOut;
    bool playing, rebuffering, priming;
    int nudges, nudgeEvery, untilNudge;
    int fadeLeft, fadeSpan; long fadeOld; // frames fading out from the old continuation
    long pending;                  // splice decided by Adapt, done at the next pull (+ skip ahead, - replay)
    long trimmed, stretched, underruns, late;
    // mic-side health: packets Windows flagged as broken, frames missing from the stream, longest wait for a packet
    long micGlitches, micMissing; ulong nextPos; double micMaxWait;
    double jitterMs;
    long suspectedClicks, inputClippedFrames, repeatedPackets, duplicatePackets, silencedFrames;
    // Measurements of the incoming Windows signal, independent of headphone gain.
    readonly object captureLock = new();
    int previousPacket;
    ulong previousQpc;
    long captureAt, renderAt, inputFrames;
    float inputPeak;
    double inputSquares;
    int clickCooldown;
    ImpulseWatch[] impulseWatches;
    double padSum, lowSum; long padCount, lowCount;
    // Capture and render use separate clocks. This anchor belongs to the ring, never to the wall clock.
    long anchorFrame, firstValidFrame, resyncs, invalidFrames;
    double anchorMs, firstReadMs;
    bool restartPending, restartGain;
    // Only the render thread changes the envelope, including during a control retarget.
    float gain, gainStart, gainGoal;
    int gainLeft, rampFrames, releaseFrames;
    float[] lastOutputFrame, decayFrame;
    int decayLeft;
    bool starving;
    readonly object meterLock = new();
    float peak;
    double squareSum, transferSum;
    long sampleCount, clippedFrames, transferCount;

    public Monitor(string capId, string renId, bool exclusive, int scale)
    { this.capId = capId; this.renId = renId; this.exclusive = exclusive; this.scale = scale; }

    bool Running => !Program.Quit && !stop;

    public int Run()
    {
        var cap = Audio.Activate(Audio.Device(capId, render: false));
        var ren = Audio.Activate(Audio.Device(renId, render: true));
        Audio.Check(cap.GetMixFormat(out var capFmtPtr), "mic format");
        var capFmt = Marshal.PtrToStructure<WaveFormatEx>(capFmtPtr);
        rate = (int)capFmt.nSamplesPerSec;
        int inCh = capFmt.nChannels;
        bool inFloat = Audio.IsFloat(capFmtPtr);
        int inBits = capFmt.wBitsPerSample;
        Audio.ValidateFormat(capFmt, inFloat);

        // ---- capture: shared (so the effects apply), smallest period Windows offers
        using var capEvt = new AutoResetEvent(false);
        capPacket = Audio.InitShared(cap, capFmtPtr, convert: false, headroomHns: 1_000_000);  // 100 ms headroom
        Audio.Check(cap.SetEventHandle(capEvt.SafeWaitHandle.DangerousGetHandle()), "mic event");

        // ---- render: exclusive at the hardware minimum if asked and possible, else shared
        using var renEvt = new AutoResetEvent(false);
        IntPtr renFmtPtr;
        if (exclusive && (renFmtPtr = Audio.InitExclusive(ref ren, renId, (uint)rate, scale, out renPeriod)) != IntPtr.Zero)
            mode = "exclusive";
        else
        {
            Audio.Check(ren.GetMixFormat(out var mix), "output format");
            var mf = Marshal.PtrToStructure<WaveFormatEx>(mix);
            bool convert = mf.nSamplesPerSec != rate;  // different rate: render in the mic's format, Windows converts
            renFmtPtr = convert ? capFmtPtr : mix;
            renPeriod = Audio.InitShared(ren, renFmtPtr, convert);
        }
        Audio.Check(ren.SetEventHandle(renEvt.SafeWaitHandle.DangerousGetHandle()), "output event");
        var rf = Marshal.PtrToStructure<WaveFormatEx>(renFmtPtr);
        outCh = rf.nChannels;
        bool renFloat = Audio.IsFloat(renFmtPtr); int renBits = rf.wBitsPerSample;
        Audio.ValidateFormat(rf, renFloat);
        Audio.Check(ren.GetBufferSize(out uint renBuf), "output buffer");

        Audio.Check(cap.GetBufferSize(out uint capBuf), "mic buffer size");
        // Reserve the entire capture capacity up front, including a backlog after a late wake.
        var tmp = new float[checked((int)Math.Max(capBuf, (uint)capPacket) * outCh)];
        InitializeBuffer();
        measuredCh = Math.Min(inCh, outCh);
        // On low-period capture devices, establish the same small cushion used
        // in steady state before unmuting. Do not delay slow devices a whole packet.
        priming = capPacket <= margin;

        var capGuid = typeof(IAudioCaptureClient).GUID; var renGuid = typeof(IAudioRenderClient).GUID;
        Audio.Check(cap.GetService(ref capGuid, out var cs), "mic service");
        Audio.Check(ren.GetService(ref renGuid, out var rs), "output service");
        var capSvc = (IAudioCaptureClient)cs; var renSvc = (IAudioRenderClient)rs;

        bool debug = Environment.GetEnvironmentVariable("MICMONITOR_DEBUG") == "1";
        long debugLate = 0;
        double debugFraction = -1;
        // These driver limits are fixed for the duration of an initialized stream.
        cap.GetStreamLatency(out long cl); ren.GetStreamLatency(out long rl);
        // render thread: on each device event top the output up to exactly one period
        var renThread = new Thread(() =>
        {
            try
            {
                using var mm = new ProAudio();
                var buf = new float[renBuf * outCh];
                long lastWake = 0, windowStart = Stopwatch.GetTimestamp(), lateInWindow = 0, windowOut = 0;
                double tickMs = 1000.0 / Stopwatch.Frequency, periodMs = renPeriod * 1000.0 / rate;
                Audio.Check(ren.Start(), "start output");
                long lastOutput = Environment.TickCount64;
                while (Running)
                {
                    if (!renEvt.WaitOne(200))
                    {
                        if (Environment.TickCount64 - lastOutput >= 3000)
                            throw new TimeoutException("Output stopped responding.");
                        continue;
                    }
                    long now = Stopwatch.GetTimestamp();
                    if (lastWake != 0 && framesOut > rate / 4 && (now - lastWake) * tickMs > periodMs * 1.8) { late++; lateInWindow++; }
                    lastWake = now;
                    if (framesOut <= rate / 4) { windowStart = now; windowOut = 0; }
                    else if ((now - windowStart) * tickMs >= 1500)
                    {
                        // an exclusive device must take audio at the real rate; if it services our buffer less
                        // often than it claims (it is glitching), step up to a bigger buffer
                        double expected = rate * (now - windowStart) * tickMs / 1000;
                        if (debug)
                        {
                            Volatile.Write(ref debugLate, lateInWindow);
                            Volatile.Write(ref debugFraction, windowOut / expected);
                        }
                        if (mode == "exclusive" && (windowOut < expected * 0.95 || lateInWindow >= 8)) { tooFast = true; stop = true; break; }
                        windowStart = now; lateInWindow = 0; windowOut = 0;
                    }
                    uint pad = 0, want;
                    if (mode == "exclusive") want = renBuf;
                    else
                    {
                        Audio.Check(ren.GetCurrentPadding(out pad), "output padding");
                        if (pad >= renPeriod || pad >= renBuf)
                        {
                            if (Environment.TickCount64 - lastOutput >= 3000)
                                throw new TimeoutException("Output stopped accepting frames.");
                            continue;
                        }
                        want = Math.Min((uint)renPeriod - pad, renBuf - pad);
                    }
                    int got = Pull(buf, (int)want, pad);
                    PrepareOutput(buf, got, (int)want, Program.Volume);
                    Audio.Check(renSvc.GetBuffer(want, out IntPtr p), "output buffer");
                    for (int i = 0; i < want * outCh; i++) Audio.Write(p, i, buf[i], renFloat, renBits);
                    Audio.Check(renSvc.ReleaseBuffer(want, 0), "submit output");
                    framesOut += want; windowOut += want;
                    lastOutput = Environment.TickCount64;
                    Volatile.Write(ref renderAt, lastOutput);
                }
                ren.Stop();
            }
            catch (Exception e) { fatal = e.Message; stop = true; }
        }) { IsBackground = true, Priority = ThreadPriority.Highest };

        // capture (this thread): push packets into the ring
        using var mmCap = new ProAudio();
        if (mode == "exclusive")  // exclusive output needs a full first buffer before Start
        {
            Audio.Check(renSvc.GetBuffer(renBuf, out _), "prime output");
            Audio.Check(renSvc.ReleaseBuffer(renBuf, 2 /*silent*/), "submit silence");
        }
        // Neither device thread should ever block on JSON formatting or the parent's pipe.
        // Stop reporting if a driver call stalls so the parent can still detect a hung helper.
        using var reportDone = new ManualResetEvent(false);
        long started = Environment.TickCount64;
        var reporter = new Thread(() =>
        {
            try
            {
                while (Running && !reportDone.WaitOne(1000))
                {
                    long now = Environment.TickCount64;
                    if (now - Math.Max(started, Volatile.Read(ref captureAt)) >= 3000 ||
                        now - Math.Max(started, Volatile.Read(ref renderAt)) >= 3000) break;
                    double fraction = debug ? Interlocked.Exchange(ref debugFraction, -1) : -1;
                    if (fraction >= 0)
                        Console.WriteLine($"{{\"debug\":\"period {renPeriod * 1000.0 / rate:0.00} ms, took {fraction:P1} of real time, late {Volatile.Read(ref debugLate)}\"}}");
                    Console.WriteLine(Status(cl, rl));
                }
            }
            catch (Exception e) { fatal = e.Message; stop = true; }
        }) { IsBackground = true, Name = "Monitor reports" };
        Audio.Check(cap.Start(), "start mic");
        renThread.Start();
        reporter.Start();
        long lastPacket = 0;
        try
        {
            while (Running)
            {
                if (capEvt.WaitOne(200))
                {
                    while (Running)
                    {
                        Audio.Check(capSvc.GetNextPacketSize(out uint packet), "mic packet");
                        if (packet == 0) break;
                        Audio.Check(capSvc.GetBuffer(out IntPtr data, out uint n, out uint flags, out ulong pos, out ulong qpc), "mic buffer");
                        long nowTick = Stopwatch.GetTimestamp();
                        double waitMs = lastPacket == 0 ? 0 : (nowTick - lastPacket) * 1000.0 / Stopwatch.Frequency;
                        lastPacket = nowTick;
                        if (n > capBuf)
                        {
                            capSvc.ReleaseBuffer(n);
                            throw new InvalidOperationException("The microphone exceeded its negotiated buffer.");
                        }
                        ReadCapture(tmp, data, (int)n, inCh, inFloat, inBits, (flags & 2) != 0);
                        Audio.Check(capSvc.ReleaseBuffer(n), "release mic");
                        QueueCapture(tmp, (int)n, flags, pos, qpc, waitMs);
                        if (Environment.TickCount64 - Math.Max(started, captureAt) >= 3000)
                            throw new TimeoutException("Microphone stopped delivering new samples.");
                    }
                }
                // Device removal can silence the event handle without delivering an HRESULT.
                // Return an error so the existing parent watchdog can reopen the stream.
                if (Running && Environment.TickCount64 - Math.Max(started, captureAt) >= 3000)
                    throw new TimeoutException("Microphone stopped responding.");
            }
        }
        catch (Exception e) { fatal ??= e.Message; stop = true; }
        stop = true;
        reportDone.Set();
        cap.Stop();
        if (!reporter.Join(500)) throw new TimeoutException("Monitor reporting did not stop.");
        if (!renThread.Join(1000)) throw new TimeoutException("Output did not stop.");
        foreach (var o in new object[] { capSvc, renSvc, cap, ren }) try { Marshal.FinalReleaseComObject(o); } catch { }
        if (tooFast && fatal == null) return TooFast;
        if (fatal != null) { Console.WriteLine("{\"error\":" + Program.Json(fatal) + "}"); return 1; }
        return 0;
    }

    void ReadCapture(float[] dst, IntPtr data, int frames, int channels, bool floating, int bits, bool silent)
    {
        if (silent) { Array.Clear(dst, 0, frames * outCh); return; }
        int invalidCount = 0;
        int unique = Math.Min(channels, outCh);
        for (int f = 0; f < frames; f++)
        {
            bool invalid = false;
            int start = f * outCh;
            for (int c = 0; c < unique; c++)
            {
                float value = Audio.Read(data, f * channels + c, floating, bits);
                // Leave ordinary headroom intact. A corrupt float must not poison a whole splice or JSON report.
                if (!float.IsFinite(value) || Math.Abs(value) > 128f) { invalid = true; value = 0; }
                dst[start + c] = value;
            }
            // A mono Focusrite feed needs a single conversion, even on stereo headphones.
            for (int c = unique; c < outCh; c++) dst[start + c] = dst[start + unique - 1];
            if (invalid) invalidCount++;
        }
        if (invalidCount > 0) Interlocked.Add(ref invalidFrames, invalidCount);
    }

    void QueueCapture(float[] src, int frames, uint flags, ulong pos, ulong qpc, double waitMs = 0)
    {
        if (frames <= 0) return;
        // Some drivers omit positions entirely. Never discard audio based on a
        // repeated zero, a timestamp error, or a periodic waveform alone.
        bool trusted = (flags & 4) == 0;
        bool silent = (flags & 2) != 0;
        bool repeated = frames == previousPacket && SameAsLastPacket(src, frames);
        bool duplicate = repeated && trusted && qpc != 0 && qpc == previousQpc &&
            pos != 0 && nextPos > pos && nextPos - pos == (uint)frames;
        bool gap = trusted && nextPos != 0 && pos > nextPos;
        bool rewind = trusted && pos != 0 && pos < nextPos;
        bool reset = writePos > 0 && ((flags & 1) != 0 || gap || rewind);
        double lagMs = !reset && writePos >= rate / 10
            ? Math.Max(0, waitMs - frames * 1000.0 / rate) : 0;
        lock (captureLock)
        {
            micMaxWait = Math.Max(micMaxWait, waitMs);
            if (repeated && !silent && HasSignal(src, frames * outCh)) repeatedPackets++;
            if (duplicate)
            {
                duplicatePackets++;
                return;
            }
            if (reset) micGlitches++;
            if (gap && pos - nextPos <= (ulong)(long.MaxValue - micMissing))
                micMissing += (long)(pos - nextPos);
            nextPos = trusted && pos <= ulong.MaxValue - (uint)frames ? pos + (uint)frames : 0;
            previousQpc = trusted ? qpc : 0;
            previousPacket = frames;
            if (reset || silent) Array.Clear(impulseWatches);
            if (!silent) InspectCapture(src, frames);
            else clickCooldown = Math.Max(0, clickCooldown - frames);
            inputFrames += frames;
            jitterMs = Math.Max(jitterMs, lagMs);
            Volatile.Write(ref captureAt, Environment.TickCount64);
        }
        int lag = (int)Math.Min(maxMargin, Math.Round(lagMs * rate / 1000.0));
        Push(src, frames, trusted ? qpc : 0, reset, lag);
    }

    // This is called by the only writer before advancing writePos. The renderer
    // never writes to ring. Span comparison avoids copying or saving audio.
    bool SameAsLastPacket(float[] src, int frames)
    {
        if (frames > ringFrames || frames > writePos) return false;
        int first = (int)((writePos - frames) % ringFrames) * outCh;
        int samples = frames * outCh;
        int count = Math.Min(samples, ring.Length - first);
        return ring.AsSpan(first, count).SequenceEqual(src.AsSpan(0, count)) &&
            ring.AsSpan(0, samples - count).SequenceEqual(src.AsSpan(count, samples - count));
    }

    static bool HasSignal(float[] src, int samples)
    {
        for (int i = 0; i < samples; i++)
            if (Math.Abs(src[i]) >= .0001f) return true;
        return false;
    }

    // Evidence of a short impulse, not proof of a device failure. Look for a sharp edge
    // out of quiet local slopes, a fast opposite step, and a return to the same baseline.
    // This history survives packet splits. The detector never edits a sample.
    struct ImpulseWatch
    {
        float last, step1, step2, meanStep, baseline, edge;
        int seen, state;

        public bool Observe(float value, int width, float smoothing)
        {
            float delta = value - last, step = Math.Abs(delta);
            bool hit = false;
            if (state > 0)
            {
                if (Math.Abs(value - baseline) < Math.Abs(edge) * .2f &&
                    Math.Abs(delta + edge) < Math.Abs(edge) * .35f) state = -2;
                else state--;
            }
            else if (state < 0)
            {
                if (step > Math.Abs(edge) * .2f) state = 0;
                else if (++state == 0) hit = true;
            }
            else if (seen >= 3 && step > .1f && step > 8 * meanStep &&
                     Math.Max(step1, step2) < step * .2f)
            {
                state = width; baseline = last; edge = delta;
            }
            if (seen < 3) seen++;
            meanStep += (step - meanStep) * smoothing;
            last = value; step2 = step1; step1 = step;
            return hit;
        }
    }

    void InspectCapture(float[] src, int frames)
    {
        int width = Math.Max(1, rate / 8000);  // up to 125 microseconds
        float smoothing = Math.Min(1f, 500f / rate);
        for (int f = 0; f < frames; f++)
        {
            bool clipped = false, click = false;
            // Do not run the detector twice for a mono input duplicated to both headphones.
            for (int c = 0; c < measuredCh; c++)
            {
                float value = src[f * outCh + c];
                inputPeak = Math.Max(inputPeak, Math.Abs(value));
                inputSquares += (double)value * value;
                // Include both rails of signed 16-bit input (+32767 / 32768 and -1).
                if (Math.Abs(value) >= .99996f) clipped = true;
                click |= impulseWatches[c].Observe(value, width, smoothing);
            }
            if (clipped) inputClippedFrames++;
            if (clickCooldown > 0) clickCooldown--;
            if (click && clickCooldown == 0)
            {
                suspectedClicks++;
                clickCooldown = Math.Max(1, rate / 100);   // one event per burst, across channels
            }
        }
    }

    // Process on the render side so already queued audio responds to volume changes. Keep one
    // gain per frame across every channel. Smoothstep has zero slope at both ends and reaches
    // the exact target after 8 ms, independent of device period, sample rate or packet splitting.
    void PrepareOutput(float[] dst, int got, int frames, float target)
    {
        if (!float.IsFinite(target)) target = 0;
        target = Math.Clamp(target, 0, 1.5f);
        if (restartGain)
        {
            BeginDecay(lastOutputFrame);
            gain = gainGoal = 0; gainLeft = 0; restartGain = false;
        }
        if (got > 0) starving = false;
        if (target != gainGoal)
        {
            gainStart = gain;
            gainGoal = target;
            gainLeft = rampFrames;
        }

        double energy = 0;
        long clips = 0;
        float max = 0;
        for (int f = 0; f < frames; f++)
        {
            if (f < got && gainLeft > 0)
            {
                float t = 1f - --gainLeft / (float)rampFrames;
                gain = gainLeft == 0 ? gainGoal : gainStart + (gainGoal - gainStart) * (t * t * (3 - 2 * t));
            }
            // A one-frame shortage at the end of a packet must not shorten
            // the release to one frame. Carry it through subsequent callbacks.
            if (f == got && !starving)
            {
                BeginDecay(f == 0 ? lastOutputFrame.AsSpan() : dst.AsSpan((f - 1) * outCh, outCh));
                starving = true;
            }
            float tail = decayLeft > 0 ? --decayLeft / (float)releaseFrames : 0;
            bool clipped = false;
            for (int c = 0; c < outCh; c++)
            {
                int index = f * outCh + c;
                float value = f < got ? dst[index] * gain : 0;
                if (tail > 0) value += decayFrame[c] * tail;
                if (!float.IsFinite(value)) value = 0;
                float magnitude = Math.Abs(value);
                if (magnitude > max) max = magnitude;
                if (magnitude > 1f) { clipped = true; value = Math.Clamp(value, -1f, 1f); }
                dst[index] = value;
                energy += (double)value * value;
            }
            if (clipped) clips++;
        }
        if (got < frames) { gain = gainGoal = 0; gainLeft = 0; }
        if (frames > 0) dst.AsSpan((frames - 1) * outCh, outCh).CopyTo(lastOutputFrame);

        // QPC is in 100 ns units in the capture packet, Stopwatch ticks at the renderer.
        // Excludes endpoint buffering, DAC and acoustics. Omit missing/implausible timestamps.
        double transfer = firstReadMs > 0 && got > 0
            ? Stopwatch.GetTimestamp() * (1000.0 / Stopwatch.Frequency) - firstReadMs : -1;
        lock (meterLock)
        {
            peak = Math.Max(peak, max);
            squareSum += energy;
            sampleCount += frames * outCh;
            clippedFrames += clips;
            if (transfer >= 0 && transfer <= 1000) { transferSum += transfer; transferCount++; }
        }
    }

    void BeginDecay(ReadOnlySpan<float> source)
    {
        source.CopyTo(decayFrame);
        decayLeft = releaseFrames;
    }

    void InitializeBuffer()
    {
        rampFrames = Math.Max(1, (rate * 8 + 500) / 1000);
        releaseFrames = Math.Max(1, rate * 2 / 1000);
        lastOutputFrame = new float[outCh];
        decayFrame = new float[outCh];
        measuredCh = outCh;
        impulseWatches = new ImpulseWatch[outCh];
        minMargin = Math.Max(1, (rate + 999) / 1000);
        maxMargin = Math.Max(minMargin, rate * 12 / 1000);
        margin = targetMargin = Math.Max(minMargin, rate * 2 / 1000);
        // Keep all unread audio through the 100 ms limit, even at 192 kHz. Reserve space for
        // an active crossfade and its previous stream when skipping or replaying a short region.
        ringFrames = Math.Max(Math.Max(16384, capPacket * 16), rate / 10 + maxMargin + XF);
        ring = new float[ringFrames * outCh];
    }

    void Push(float[] src, int frames, ulong qpc = 0, bool gap = false, int lag = 0)
    {
        lock (ringLock)
        {
            if (gap) Resync(writePos);
            if (lag > longestLag) { secondLag = longestLag; longestLag = lag; }
            else if (lag > secondLag) secondLag = lag;
            anchorFrame = writePos;
            anchorMs = qpc / 10000.0;
            // Interleaved channels are contiguous. One block copy, or two across the wrap point.
            // For an oversized packet only its newest ring capacity can ever be read.
            int count = Math.Min(frames, ringFrames);
            int skip = frames - count;
            int start = (int)((writePos + skip) % ringFrames);
            int first = Math.Min(count, ringFrames - start);
            src.AsSpan(skip * outCh, first * outCh).CopyTo(ring.AsSpan(start * outCh));
            if (first < count)
                src.AsSpan((skip + first) * outCh, (count - first) * outCh).CopyTo(ring);
            writePos += frames;

            if (writePos - readPos > rate / 10)
            {
                int keep = Math.Min(rate / 10, margin + capPacket);
                Resync(writePos - keep);
            }
        }
    }

    void Resync(long nextRead)
    {
        trimmed += nextRead - readPos;
        readPos = firstValidFrame = nextRead;
        fadeLeft = nudges = 0; pending = 0;
        minFill = long.MaxValue;
        calmFrames = windowFrames = 0;
        longestLag = secondLag = 0;
        // A discontinuity can arrive as a small packet. Do not play a
        // fraction of a render period and immediately trigger an underrun.
        playing = false;
        restartPending = true;
        resyncs++;
    }

    int Pull(float[] dst, int frames, uint pad)
    {
        lock (ringLock)
        {
            long avail = writePos - readPos;
            if (!playing)
            {
                // A 2 ms capture may feed a 10 ms render. Never consume a partial first block.
                // After a dropout actually refill the adaptive cushion before restarting.
                int required = Math.Max(capPacket / 2, frames + (rebuffering || priming ? margin : 0));
                if (avail < Math.Min(required, rate / 10))
                {
                    if (rebuffering || restartPending) silencedFrames += frames;
                    return 0;
                }
                playing = true;
                rebuffering = priming = false;
            }
            if (nudges != 0 && (untilNudge -= frames) <= 0 && fadeLeft == 0 && pending == 0)
            {
                int direction = Math.Sign(nudges);
                pending = direction;
                nudges -= direction;
                untilNudge += nudgeEvery;
            }
            if (pending != 0 && fadeLeft == 0)
            {
                // A 1 ms stream can have only 48 frames here, even with perfect timing.
                // Fade within both valid continuations instead of rejecting every splice.
                long overlap = Math.Min(XF, avail - Math.Max(0, pending));
                if (overlap > 0 && (pending > 0 ? avail >= pending + frames
                                    : readPos + pending >= firstValidFrame && avail - pending < ringFrames))
                {
                    fadeOld = readPos; readPos += pending; fadeLeft = fadeSpan = (int)overlap;
                    if (pending > 0) trimmed += pending; else stretched -= pending;
                    avail = writePos - readPos;
                }
                pending = 0;
            }
            restartGain = restartPending;
            restartPending = false;
            firstReadMs = anchorMs > 0 ? anchorMs + (readPos - anchorFrame) * (1000.0 / rate) : 0;
            int n = (int)Math.Min(frames, avail);
            // Only the splice needs per-frame math. Carry any unfinished fade into the next pull.
            int blend = Math.Min(n, fadeLeft);
            for (int f = 0; f < blend; f++)
            {
                int at = (int)(readPos % ringFrames) * outCh, o = f * outCh;
                float g = fadeLeft / (float)fadeSpan;
                int old = (int)(fadeOld % ringFrames) * outCh;
                for (int c = 0; c < outCh; c++) dst[o + c] = ring[at + c] * (1 - g) + ring[old + c] * g;
                fadeLeft--; fadeOld++; readPos++;
            }
            if (blend < n)
            {
                int start = (int)(readPos % ringFrames);
                int count = n - blend;
                int first = Math.Min(count, ringFrames - start);
                ring.AsSpan(start * outCh, first * outCh).CopyTo(dst.AsSpan(blend * outCh));
                if (first < count)
                    ring.AsSpan(0, (count - first) * outCh).CopyTo(dst.AsSpan((blend + first) * outCh));
                readPos += count;
            }
            if (n < frames)
            {
                underruns++;
                silencedFrames += frames - n;
                margin = Math.Min(maxMargin, margin + rate * 3 / 1000);
                targetMargin = Math.Max(targetMargin, margin);
                longestLag = secondLag = 0;
                playing = false; rebuffering = true;
                firstValidFrame = readPos;
                fadeLeft = nudges = 0; pending = 0;
                minFill = long.MaxValue;
                calmFrames = windowFrames = 0;
                return n;
            }
            long fill = writePos - readPos;
            if (fill < minFill) minFill = fill;
            padSum += pad + frames; padCount++;
            windowFrames += frames;
            if (windowFrames >= rate / 2) Adapt();
            return n;
        }
    }

    // Every half second, guard against recurring scheduling delays before a dropout.
    // A single delayed packet never inflates the target. Move at most 1 ms per window
    // and remove 1 ms per five quiet seconds, always within the 1–12 ms bounds.
    void Adapt()
    {
        int step = minMargin;
        int needed = secondLag > step / 2 ? Math.Min(maxMargin, step + secondLag) : minMargin;
        if (needed >= targetMargin) { targetMargin = needed; calmFrames = 0; }
        else if ((calmFrames += windowFrames) >= rate * 5L)
        {
            targetMargin = Math.Max(needed, targetMargin - step);
            calmFrames = 0;
        }
        margin += Math.Clamp(targetMargin - margin, -step, step);
        longestLag = secondLag = 0;
        if (playing && minFill != long.MaxValue)
        {
            lowSum += minFill; lowCount++;
            // Never replay more than 2 ms. Trim a large backlog in one splice to
            // avoid carrying extra latency for seconds after an output stall.
            long error = minFill - margin;
            pending = Math.Abs(error) > step / 2 ? Math.Max(error, -2 * step) : 0;
            // For the normal small difference between device clocks, avoid
            // waiting for a half-ms jump. Spread single-frame phase corrections
            // over the next window using the same short, bounded crossfades.
            nudges = pending == 0 && Math.Abs(error) > 1 ? (int)error : 0;
            if (nudges != 0)
            {
                nudgeEvery = Math.Max(XF, rate / 2 / Math.Abs(nudges));
                untilNudge = nudgeEvery / 2;
            }
        }
        minFill = long.MaxValue; windowFrames = 0;
    }

    string Status(long cl, long rl)
    {
        long glitches, missing, clicks, inputClips, repeats, duplicates, captureStamp;
        double inputLevel, inputRms, wait, jitter;
        lock (captureLock)
        {
            captureStamp = captureAt;
            glitches = micGlitches; missing = micMissing; clicks = suspectedClicks;
            inputClips = inputClippedFrames; repeats = repeatedPackets; duplicates = duplicatePackets;
            inputLevel = inputPeak; wait = micMaxWait; jitter = jitterMs;
            inputRms = inputFrames == 0 ? 0 : Math.Sqrt(inputSquares / (inputFrames * measuredCh));
            inputPeak = 0; inputFrames = 0;
            inputSquares = micMaxWait = jitterMs = 0;
        }
        double low, pad; long tr, st, un, resets, queued, captured, silenced; bool refilling;
        int current, target;
        double peakLevel, rms; long clips;
        double averageTransfer;
        lock (meterLock)
        {
            peakLevel = peak; clips = clippedFrames;
            rms = sampleCount > 0 ? Math.Sqrt(squareSum / sampleCount) : 0;
            averageTransfer = transferCount > 0 ? transferSum / transferCount : -1;
            peak = 0; squareSum = transferSum = 0;
            sampleCount = transferCount = 0;
        }
        lock (ringLock)
        {
            resets = resyncs; queued = writePos - readPos; refilling = rebuffering;
            current = margin; target = targetMargin;
            captured = writePos; silenced = silencedFrames;
            low = lowCount > 0 ? lowSum / lowCount : margin; pad = padCount > 0 ? padSum / padCount : renPeriod;
            // Both latency terms should describe this interval, even after hours of monitoring.
            lowSum = padSum = 0; lowCount = padCount = 0; tr = trimmed; st = stretched; un = underruns;
        }
        double ms(double fr) => fr * 1000.0 / rate;
        // Every sample waits one mic packet plus the buffer's low point (the first sample of a packet waits
        // for the whole packet, the last one for the packets queued ahead of it), then the output queue:
        // exclusive = the hardware buffer; shared = our queue + one pass of the Windows mixer.
        double output = mode == "exclusive" ? ms(renPeriod) : ms(pad) + ms(renPeriod);
        double drivers = (cl + rl) / 10000.0;
        double total = ms(capPacket) + ms(low) + output + drivers;
        string pressure = refilling || un != lastUnderruns || resets != lastResyncs || glitches != lastMicGlitches
            ? "recovering" : target > rate * 2 / 1000 ? "guarding" : "stable";
        lastUnderruns = un; lastResyncs = resets; lastMicGlitches = glitches;
        string captureAge = captureStamp == 0 ? "null" :
            Math.Max(0, Environment.TickCount64 - captureStamp).ToString(CultureInfo.InvariantCulture);
        string transfer = averageTransfer < 0 ? "null" : averageTransfer.ToString("0.00", CultureInfo.InvariantCulture);
        string result = string.Format(CultureInfo.InvariantCulture,
            "{{\"mode\":\"{0}\",\"rate\":{1},\"micPeriodMs\":{2:0.00},\"outputPeriodMs\":{3:0.00},\"bufferMs\":{4:0.00},\"outputMs\":{5:0.00},\"driverMs\":{6:0.0},\"latencyMs\":{7:0.0},\"cushionMs\":{8:0.0},\"trimmedMs\":{9:0},\"stretchedMs\":{10:0},\"underruns\":{11},\"late\":{12},\"peak\":{13:0.000},\"micGlitches\":{14},\"micMissingMs\":{15:0.0},\"micMaxWaitMs\":{16:0.0},\"mmcss\":\"{17}/{18}\"," +
            "\"rms\":{19:0.000000},\"clippedFrames\":{20},\"invalidFrames\":{21},\"queueMs\":{22:0.00},\"rebuffering\":{23},\"resyncs\":{24},\"transferMs\":{25}," +
            "\"suspectedClicks\":{26},\"inputClippedFrames\":{27},\"jitterMs\":{28:0.00},\"targetMs\":{29:0.00},\"pressure\":\"{30}\"," +
            "\"inputPeak\":{31:0.000000},\"inputRms\":{32:0.000000},\"capturedFrames\":{33},\"captureAgeMs\":{34}," +
            "\"repeatedPackets\":{35},\"duplicatePackets\":{36},\"silencedFrames\":{37}}}",
            mode, rate, ms(capPacket), ms(renPeriod), ms(low), output, drivers, total, ms(current),
            ms(tr), ms(st), un, Interlocked.Read(ref late), peakLevel, glitches, ms(missing), wait, ProAudio.Granted, ProAudio.Granted + ProAudio.Refused,
            rms, clips, Interlocked.Read(ref invalidFrames), ms(queued), refilling ? "true" : "false", resets, transfer,
            clicks, inputClips, jitter, ms(target), pressure, inputLevel, inputRms, captured,
            captureAge, repeats, duplicates, silenced);
        return result;
    }
}

sealed class ProAudio : IDisposable
{
    readonly IntPtr h;
    public static int Granted, Refused;  // reported in the status: did Windows give our threads audio priority?
    public ProAudio()
    {
        uint i = 0; h = AvSetMmThreadCharacteristicsW("Pro Audio", ref i);
        if (h != IntPtr.Zero) { AvSetMmThreadPriority(h, 2); Interlocked.Increment(ref Granted); }
        else Interlocked.Increment(ref Refused);
    }
    public void Dispose() { if (h != IntPtr.Zero) AvRevertMmThreadCharacteristics(h); }
    [DllImport("avrt.dll", CharSet = CharSet.Unicode)] static extern IntPtr AvSetMmThreadCharacteristicsW(string task, ref uint index);
    [DllImport("avrt.dll")] static extern bool AvSetMmThreadPriority(IntPtr h, int priority);
    [DllImport("avrt.dll")] static extern bool AvRevertMmThreadCharacteristics(IntPtr h);
}

static class Audio
{
    const uint EVENT = 0x00040000, AUTOCONVERT = 0x80000000, SRC_DEFAULT = 0x08000000;
    const int BUFFER_NOT_ALIGNED = unchecked((int)0x88890019);

    public static void Check(int hr, string what) { if (hr != 0) throw new Exception($"{what} failed (0x{hr:X8})"); }

    public static IMMDevice Device(string id, bool render)
    {
        var en = (IMMDeviceEnumerator)new MMDeviceEnumerator();
        IMMDevice d;
        if (render && (string.IsNullOrEmpty(id) || id == "default")) Check(en.GetDefaultAudioEndpoint(0, 1, out d), "default output");
        else Check(en.GetDevice(id, out d), render ? "output device" : "mic device");
        return d;
    }

    public static string ListOutputs()
    {
        var en = (IMMDeviceEnumerator)new MMDeviceEnumerator();
        string Default(int role) { if (en.GetDefaultAudioEndpoint(0, role, out var d) != 0) return ""; d.GetId(out var id); return id; }
        string media = Default(1), comms = Default(2);
        Check(en.EnumAudioEndpoints(0, 1 /*active*/, out var list), "list outputs");
        list.GetCount(out uint count);
        var nameKey = new PropertyKey { fmtid = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0"), pid = 14 };
        var sb = new StringBuilder("[");
        for (uint i = 0; i < count; i++)
        {
            if (list.Item(i, out var d) != 0) continue;
            d.GetId(out var id);
            string name = id;
            if (d.OpenPropertyStore(0, out var props) == 0 && props.GetValue(ref nameKey, out var v) == 0)
            {
                if (v.vt == 31 && v.p != IntPtr.Zero) name = Marshal.PtrToStringUni(v.p);
                PropVariantClear(ref v);
            }
            if (sb.Length > 1) sb.Append(',');
            sb.Append("{\"id\":").Append(Program.Json(id)).Append(",\"name\":").Append(Program.Json(name))
              .Append(",\"default\":").Append(id == media ? "true" : "false")
              .Append(",\"comms\":").Append(id == comms ? "true" : "false").Append('}');
        }
        return sb.Append(']').ToString();
    }

    [DllImport("ole32.dll")] static extern int PropVariantClear(ref PropVariant v);

    public static IAudioClient3 Activate(IMMDevice d)
    {
        var iid = typeof(IAudioClient3).GUID;
        Check(d.Activate(ref iid, 1, IntPtr.Zero, out var o), "activate");
        return (IAudioClient3)o;
    }

    // Shared stream at the smallest period the device allows (IAudioClient3) when that's actually smaller than
    // the classic engine period; otherwise the classic stream, with `headroomHns` of buffer. Headroom adds no
    // delay (data is taken on every event), it only gives the reader time if the PC is busy: a game at full
    // load can hold a thread back past a minimal buffer, and Windows then drops audio.
    public static int InitShared(IAudioClient3 c, IntPtr fmt, bool convert, long headroomHns = 0)
    {
        if (!convert && c.GetSharedModeEnginePeriod(fmt, out uint def, out _, out uint min, out _) == 0 && min < def
            && c.InitializeSharedAudioStream(EVENT, min, fmt, IntPtr.Zero) == 0)
            return (int)min;
        Check(c.Initialize(0, EVENT | (convert ? AUTOCONVERT | SRC_DEFAULT : 0), headroomHns, 0, fmt, IntPtr.Zero), "stream");
        c.GetDevicePeriod(out long p, out _);
        var f = Marshal.PtrToStructure<WaveFormatEx>(fmt);
        return (int)Math.Round(p * f.nSamplesPerSec / 1e7);
    }

    // Exclusive output at the hardware minimum period. Returns the format used, or Zero if not possible.
    public static IntPtr InitExclusive(ref IAudioClient3 c, string id, uint rate, int scale, out int periodFrames)
    {
        periodFrames = 0;
        c.GetMixFormat(out var mix);
        var mf = Marshal.PtrToStructure<WaveFormatEx>(mix);
        IntPtr fmt = ExclusiveFormat(c, rate, mf.nChannels);
        if (fmt == IntPtr.Zero) return IntPtr.Zero;
        c.GetDevicePeriod(out long defP, out long minP);
        minP = Math.Min(minP * scale, Math.Max(defP, minP));
        int hr = c.Initialize(1 /*exclusive*/, EVENT, minP, minP, fmt, IntPtr.Zero);
        if (hr == BUFFER_NOT_ALIGNED)  // the driver wants a slightly different size: use the one it offers
        {
            c.GetBufferSize(out uint frames);
            minP = (long)Math.Round(1e7 * frames / rate);
            c = Activate(Device(id, render: true));
            hr = c.Initialize(1, EVENT, minP, minP, fmt, IntPtr.Zero);
        }
        if (hr != 0) { c = Activate(Device(id, render: true)); return IntPtr.Zero; }
        c.GetBufferSize(out uint buf);
        periodFrames = (int)buf;
        return fmt;
    }

    public static IntPtr ExclusiveFormat(IAudioClient3 c, uint rate, int channels)
    {
        // float32, int32 (24 valid), packed 24, int16 - the first one the driver accepts exclusively
        foreach (var (bits, valid, isFloat) in new[] { (32, 32, true), (32, 24, false), (24, 24, false), (16, 16, false) })
        {
            IntPtr p = Marshal.AllocHGlobal(40);
            var w = new WaveFormatExtensible
            {
                wFormatTag = 0xFFFE, nChannels = (ushort)channels, nSamplesPerSec = rate, wBitsPerSample = (ushort)bits,
                nBlockAlign = (ushort)(channels * bits / 8), cbSize = 22, wValidBitsPerSample = (ushort)valid,
                dwChannelMask = channels == 2 ? 3u : 0u,
                SubFormat = isFloat ? new Guid("00000003-0000-0010-8000-00aa00389b71") : new Guid("00000001-0000-0010-8000-00aa00389b71"),
            };
            w.nAvgBytesPerSec = rate * w.nBlockAlign;
            Marshal.StructureToPtr(w, p, false);
            if (c.IsFormatSupported(1, p, out _) == 0) return p;
            Marshal.FreeHGlobal(p);
        }
        return IntPtr.Zero;
    }

    public static bool IsFloat(IntPtr fmt)
    {
        var f = Marshal.PtrToStructure<WaveFormatEx>(fmt);
        if (f.wFormatTag == 3) return true;
        return f.wFormatTag == 0xFFFE && Marshal.PtrToStructure<Guid>(fmt + 24) == new Guid("00000003-0000-0010-8000-00aa00389b71");
    }

    public static void ValidateFormat(WaveFormatEx format, bool isFloat)
    {
        // Reject unsupported layouts before unsafe reads/writes assume packed PCM.
        int bits = format.wBitsPerSample;
        if (format.nChannels == 0 || format.nSamplesPerSec == 0 ||
            (isFloat ? bits != 32 : bits is not (16 or 24 or 32)) ||
            format.nBlockAlign != format.nChannels * bits / 8)
            throw new NotSupportedException("Use packed 16/24/32-bit PCM or 32-bit float audio.");
    }

    public static unsafe float Read(IntPtr p, int i, bool isFloat, int bits)
    {
        if (isFloat) return ((float*)p)[i];
        if (bits == 16) return ((short*)p)[i] / 32768f;
        if (bits == 32) return ((int*)p)[i] / 2147483648f;
        byte* b = (byte*)p + i * 3; return ((b[0] << 8 | b[1] << 16 | b[2] << 24) >> 8) / 8388608f;
    }

    public static unsafe void Write(IntPtr p, int i, float s, bool isFloat, int bits)
    {
        if (!float.IsFinite(s)) s = 0f;
        else if (s > 1f) s = 1f; else if (s < -1f) s = -1f;
        if (isFloat) ((float*)p)[i] = s;
        else if (bits == 16) ((short*)p)[i] = (short)(s * 32767);
        else if (bits == 32) ((int*)p)[i] = (int)(s * 2147483647.0);
        else { int v = (int)(s * 8388607); byte* b = (byte*)p + i * 3; b[0] = (byte)v; b[1] = (byte)(v >> 8); b[2] = (byte)(v >> 16); }
    }
}

[StructLayout(LayoutKind.Sequential, Pack = 2)]
struct WaveFormatEx { public ushort wFormatTag, nChannels; public uint nSamplesPerSec, nAvgBytesPerSec; public ushort nBlockAlign, wBitsPerSample, cbSize; }

[StructLayout(LayoutKind.Sequential, Pack = 2)]
struct WaveFormatExtensible
{
    public ushort wFormatTag, nChannels; public uint nSamplesPerSec, nAvgBytesPerSec; public ushort nBlockAlign, wBitsPerSample, cbSize;
    public ushort wValidBitsPerSample; public uint dwChannelMask; public Guid SubFormat;
}

[StructLayout(LayoutKind.Sequential)] struct PropertyKey { public Guid fmtid; public int pid; }
[StructLayout(LayoutKind.Sequential)] struct PropVariant { public ushort vt, r1, r2, r3; public IntPtr p, p2; }

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator { }

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator
{
    [PreserveSig] int EnumAudioEndpoints(int dataFlow, int stateMask, out IMMDeviceCollection devices);
    [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
    [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IMMDevice device);
}

[ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceCollection
{
    [PreserveSig] int GetCount(out uint count);
    [PreserveSig] int Item(uint index, out IMMDevice device);
}

[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice
{
    [PreserveSig] int Activate(ref Guid iid, int clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object iface);
    [PreserveSig] int OpenPropertyStore(int access, out IPropertyStore props);
    [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    [PreserveSig] int GetState(out int state);
}

[ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyStore
{
    [PreserveSig] int GetCount(out uint count);
    [PreserveSig] int GetAt(uint index, out PropertyKey key);
    [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
}

[ComImport, Guid("7ED4EE07-8E67-4CD4-8C1A-2B7A5987AD42"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioClient3
{
    [PreserveSig] int Initialize(int shareMode, uint streamFlags, long bufferDuration, long periodicity, IntPtr format, IntPtr sessionGuid);
    [PreserveSig] int GetBufferSize(out uint frames);
    [PreserveSig] int GetStreamLatency(out long latency);
    [PreserveSig] int GetCurrentPadding(out uint frames);
    [PreserveSig] int IsFormatSupported(int shareMode, IntPtr format, out IntPtr closest);
    [PreserveSig] int GetMixFormat(out IntPtr format);
    [PreserveSig] int GetDevicePeriod(out long defaultPeriod, out long minimumPeriod);
    [PreserveSig] int Start();
    [PreserveSig] int Stop();
    [PreserveSig] int Reset();
    [PreserveSig] int SetEventHandle(IntPtr handle);
    [PreserveSig] int GetService(ref Guid iid, [MarshalAs(UnmanagedType.IUnknown)] out object service);
    [PreserveSig] int IsOffloadCapable(int category, out int capable);
    [PreserveSig] int SetClientProperties(IntPtr props);
    [PreserveSig] int GetBufferSizeLimits(IntPtr format, int eventDriven, out long min, out long max);
    [PreserveSig] int GetSharedModeEnginePeriod(IntPtr format, out uint defaultPeriod, out uint fundamentalPeriod, out uint minPeriod, out uint maxPeriod);
    [PreserveSig] int GetCurrentSharedModeEnginePeriod(out IntPtr format, out uint currentPeriod);
    [PreserveSig] int InitializeSharedAudioStream(uint streamFlags, uint periodInFrames, IntPtr format, IntPtr sessionGuid);
}

[ComImport, Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioCaptureClient
{
    [PreserveSig] int GetBuffer(out IntPtr data, out uint frames, out uint flags, out ulong devicePosition, out ulong qpcPosition);
    [PreserveSig] int ReleaseBuffer(uint frames);
    [PreserveSig] int GetNextPacketSize(out uint frames);
}

[ComImport, Guid("F294ACFC-3146-4483-A7BF-ADDCA7C260E2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioRenderClient
{
    [PreserveSig] int GetBuffer(uint frames, out IntPtr data);
    [PreserveSig] int ReleaseBuffer(uint frames, uint flags);
}
