// These commands exercise the production buffer directly. No device lookup, audio stream or MMCSS.
using System;
using System.Diagnostics;
using System.Globalization;

namespace MicMonitor;

sealed partial class Monitor
{
    static Monitor Synthetic(int sampleRate, int channels, int packet)
    {
        var m = new Monitor(null, null, false, 1) { rate = sampleRate, outCh = channels, capPacket = packet };
        m.InitializeBuffer();
        return m;
    }

    static void Require(bool ok, string message)
    {
        if (!ok) throw new InvalidOperationException(message);
    }

    // Distinct exactly representable values on every channel and across ring boundaries.
    static float Sample(long frame, int channel) => ((frame * 13 + channel * 7) % 65521 - 32760) / 32768f;

    static float[] Input(long start, int frames, int channels)
    {
        var data = new float[frames * channels];
        for (int f = 0; f < frames; ++f)
            for (int c = 0; c < channels; ++c)
                data[f * channels + c] = Sample(start + f, c);
        return data;
    }

    static void CheckPackets(int channels)
    {
        var m = Synthetic(48000, channels, 96);
        var dst = new float[1024 * channels];
        Require(m.Pull(dst, 96, 0) == 0, "empty start");
        var random = new Random(31017);
        long read = 0, write = 0;
        // Deliberately use different packet sizes and offsets so both sides wrap independently.
        for (int i = 0; i < 400; ++i)
        {
            int frames = random.Next(80, 540);
            m.Push(Input(write, frames, channels), frames);
            write += frames;
            int want = (int)(write - read) - random.Next(0, 64);
            Array.Fill(dst, float.NaN);
            // Test pure FIFO order here. The next test explicitly drives adaptive corrections.
            m.windowFrames = 0;
            Require(m.Pull(dst, want, 0) == want, "short pull");
            for (int f = 0; f < want; ++f)
                for (int c = 0; c < channels; ++c)
                    Require(dst[f * channels + c] == Sample(read + f, c), "channel ordering or wrap");
            Require(float.IsNaN(dst[want * channels]), "overwrite past requested block");
            read += want;
        }
    }

    static void CheckSplice(int delta)
    {
        var m = Synthetic(48000, 2, 96);
        long old = m.ringFrames - 30;
        m.readPos = m.writePos = old - 100;
        m.Push(Input(m.writePos, 600, 2), 600);
        var dst = new float[512];
        Require(m.Pull(dst, 100, 0) == 100, "start before splice");
        m.minFill = m.margin + delta;
        m.Adapt();
        Require(m.pending == delta, "clock drift correction");
        // The fade crosses the ring boundary and spans three device pulls.
        int pos = 0;
        foreach (int size in new[] { 19, 21, 91 })
        {
            Require(m.Pull(dst, size, 0) == size, "short crossfade");
            for (int f = 0; f < size; ++f, ++pos)
            {
                float g = Math.Max(0, XF - pos) / (float)XF;
                for (int c = 0; c < 2; ++c)
                {
                    float expected = Sample(old + delta + pos, c) * (1 - g) + Sample(old + pos, c) * g;
                    Require(dst[f * 2 + c] == expected, "crossfade continuity");
                }
            }
        }
        Require(m.readPos == old + delta + pos && m.fadeLeft == 0, "incorrect splice length");
        Require(m.trimmed - m.stretched == delta, "incorrect splice counters");
    }

    static void CheckStall()
    {
        var m = Synthetic(192000, 2, 480);
        int limit = m.rate / 10;
        var dst = new float[2 * limit];
        m.Push(Input(0, limit, 2), limit);
        Require(m.Pull(dst, limit, 0) == limit, "short high-rate queue");
        Require(dst.AsSpan().SequenceEqual(Input(0, limit, 2)), "192 kHz overwrote unread frames");

        m.pending = 70;
        int huge = m.ringFrames * 2 + 123;
        int keep = m.margin + m.capPacket;
        m.Push(Input(limit, huge, 2), huge);
        Require(m.trimmed == huge - keep && m.pending == 0, "stale adjustment after stall");
        Require(m.Pull(dst, keep, 0) == keep, "short resync");
        Require(dst.AsSpan(0, keep * 2).SequenceEqual(Input(limit + huge - keep, keep, 2)), "stale audio after stall");
    }

#if !ORIGINAL_MONITOR
    static void CheckAdaptive()
    {
        var m = Synthetic(48000, 2, 96);
        var src = new float[192]; var dst = new float[192];
        Array.Fill(src, .375f);
        m.Push(src, 96);
        void Window(int first, int second)
        {
            int prior = m.margin;
            for (int i = 0; i < 250; i++)
            {
                int lag = i == 80 ? first : i == 155 ? second : 0;
                m.QueueCapture(src, 96, 0, (ulong)m.writePos, 0, 2 + lag);
                Require(m.Pull(dst, 96, 0) == 96, "adaptive trim caused dropout");
                for (int c = 0; c < dst.Length; ++c)
                    Require(dst[c] == .375f, "volume gap during adaptive splice");
            }
            Require(Math.Abs(prior - m.margin) <= m.minMargin && m.margin >= m.minMargin &&
                m.margin <= m.maxMargin && m.targetMargin <= m.maxMargin, "adaptive bounds");
        }
        Window(23, 0);
        Require(m.margin == 96 && m.targetMargin == 96, "single late packet inflated target");
        Window(7, 5);
        Require(m.margin == 144 && m.targetMargin == 288, "did not react to recurring jitter");
        using (var doc = System.Text.Json.JsonDocument.Parse(m.Status(0, 0)))
        {
            var status = doc.RootElement;
            Require(status.GetProperty("pressure").GetString() == "guarding" &&
                status.GetProperty("targetMs").GetDouble() == 6 &&
                status.GetProperty("cushionMs").GetDouble() == 3 &&
                status.GetProperty("jitterMs").GetDouble() == 23,
                "jitter/target telemetry");
        }
        for (int i = 0; i < 15; i++) Window(47, 50);
        Require(m.margin == 576 && m.writePos - m.readPos == m.margin &&
            m.underruns == 0 && m.suspectedClicks == 0, "bounded automatic cushion growth");
        for (int i = 0; i < 9; i++) Window(0, 0);
        Require(m.margin == 576, "reduced cushion too soon");
        Window(0, 0);
        Require(m.margin == 528, "did not relax after five clean seconds");
        for (int i = 0; i < 120; i++) Window(0, 0);
        Require(m.margin == m.minMargin && m.writePos - m.readPos == m.margin && m.underruns == 0,
            "did not return to low latency");
        using (var doc = System.Text.Json.JsonDocument.Parse(m.Status(0, 0)))
            Require(doc.RootElement.GetProperty("pressure").GetString() == "stable", "stuck in guarding");
        Require(m.Pull(dst, 96, 0) == 48 && m.underruns == 1 && m.margin == 192, "emergency cushion");
        using (var doc = System.Text.Json.JsonDocument.Parse(m.Status(0, 0)))
            Require(doc.RootElement.GetProperty("pressure").GetString() == "recovering" &&
                doc.RootElement.GetProperty("jitterMs").GetDouble() == 0, "recovery status or stale jitter");
        var tiny = Synthetic(48000, 2, 48);
        for (int i = 0; i <= 500; i++)
        {
            tiny.Push(src, 48);
            Require(tiny.Pull(dst, 48, 0) == 48, "short 1 ms output");
        }
        Require(tiny.stretched == 96 && tiny.writePos - tiny.readPos == 96 && tiny.fadeLeft == 0,
            "short period prevented cushion growth");
        tiny.Push(src, 48);
        tiny.pending = 96;
        Require(tiny.Pull(dst, 48, 0) == 48 && tiny.trimmed == 96 && tiny.fadeLeft == 0,
            "short period prevented trim");
        for (int c = 0; c < 96; ++c)
            Require(Math.Abs(dst[c] - .375f) < 1e-6f, "short period gain jump");
        Console.WriteLine("PASS: proactive jitter response, bounded splices, calm recovery and pressure telemetry");
    }

    static void CheckDetection()
    {
        foreach (int hz in new[] { 44100, 48000, 96000, 192000 })
        {
            var m = Synthetic(hz, 2, 96);
            var block = new float[192];
            // The edge ends in a different packet. A stereo click counts only once.
            block[^1] = .54f; block[^2] = -.63f;
            m.QueueCapture(block, 96, 0, 0, 0);
            Require(m.suspectedClicks == 0, "early click classification");
            Array.Clear(block);
            block[20] = 1; block[21] = -1; // same burst, full scale in both channels
            block[38] = 32767 / 32768f;
            m.QueueCapture(block, 96, 0, 96, 0);
            Require(m.suspectedClicks == 1 && m.inputClippedFrames == 2 && m.clippedFrames == 0,
                "missed split impulse or double-counted stereo event");
            Require(block[20] == 1 && block[21] == -1, "detector altered audio");
            Array.Clear(block);
            for (int i = 0; i < 24; i++) m.InspectCapture(block, 96);
            block[40] = -.5f; block[42] = -.48f;
            m.InspectCapture(block, 96);
            Require(m.suspectedClicks == 2, "missed second impulse");
            using (var doc = System.Text.Json.JsonDocument.Parse(m.Status(0, 0)))
                Require(doc.RootElement.GetProperty("suspectedClicks").GetInt32() == 2 &&
                    doc.RootElement.GetProperty("inputClippedFrames").GetInt32() == 2, "input status counters");

            var tones = Synthetic(hz, 2, 96);
            for (int i = 0; i < 300; i++)
            {
                for (int f = 0; f < 96; f++)
                {
                    double t = Math.Tau * (i * 96 + f) / hz;
                    block[2 * f] = (float)(.4 * Math.Sin(145 * t) + .26 * Math.Sin(437 * t));
                    block[2 * f + 1] = (float)(.85 * Math.Sin(6100 * t));
                }
                tones.InspectCapture(block, 96);
            }
            Require(tones.suspectedClicks == 0 && tones.inputClippedFrames == 0, "sine mistaken for impulse");
            Array.Clear(block);
            var gap = Synthetic(hz, 2, 96);
            block[^1] = .7f;
            gap.QueueCapture(block, 96, 0, 0, 0);
            Array.Clear(block);
            gap.QueueCapture(block, 96, 1, 192, 0);
            Require(gap.suspectedClicks == 0 && gap.micGlitches == 1, "gap also flagged as an impulse");
            long bytes = GC.GetAllocatedBytesForCurrentThread();
            for (int i = 0; i < 1000; i++) gap.InspectCapture(block, 96);
            Require(GC.GetAllocatedBytesForCurrentThread() == bytes, "allocated in realtime input detector");
        }
        Console.WriteLine("PASS: isolated impulses, packet boundaries, input clipping, tones, gaps, allocation-free detection");
    }

    static void CheckDirectHealth()
    {
        var m = Synthetic(48000, 2, 48);
        var src = new float[96]; var dst = new float[96];
        Array.Fill(src, .125f);
        using (var doc = System.Text.Json.JsonDocument.Parse(m.Status(0, 0)))
            Require(doc.RootElement.GetProperty("captureAgeMs").ValueKind == System.Text.Json.JsonValueKind.Null,
                "reported samples before capture");
        m.QueueCapture(src, 48, 0, 1000, 100);
        m.QueueCapture(src, 48, 0, 1000, 100);  // same position, timestamp and samples
        Require(m.writePos == 48 && m.duplicatePackets == 1, "stale packet replayed");
        m.QueueCapture(src, 48, 0, 1048, 10100); // repeated signal, progressing time
        Require(m.writePos == 96 && m.duplicatePackets == 1, "discarded valid periodic signal");
        int got = m.Pull(dst, 48, 0);
        m.PrepareOutput(dst, got, 48, 0);
        using (var doc = System.Text.Json.JsonDocument.Parse(m.Status(0, 0)))
        {
            var s = doc.RootElement;
            Require(s.GetProperty("capturedFrames").GetInt32() == 96 &&
                s.GetProperty("captureAgeMs").GetInt32() >= 0 && s.GetProperty("inputPeak").GetDouble() == .125 &&
                s.GetProperty("inputRms").GetDouble() == .125 && s.GetProperty("peak").GetDouble() == 0 &&
                s.GetProperty("repeatedPackets").GetInt32() == 2 && s.GetProperty("duplicatePackets").GetInt32() == 1,
                "input meter must precede monitor gain and count real frames");
        }
        Array.Clear(src);
        m.QueueCapture(src, 48, 2, 1096, 20100);
        m.QueueCapture(src, 48, 2, 1144, 30100);
        using (var doc = System.Text.Json.JsonDocument.Parse(m.Status(0, 0)))
        {
            var s = doc.RootElement;
            Require(s.GetProperty("inputPeak").GetDouble() == 0 && s.GetProperty("inputRms").GetDouble() == 0 &&
                s.GetProperty("repeatedPackets").GetInt32() == 2 && s.GetProperty("capturedFrames").GetInt32() == 192,
                "silence marked as repeat, stale level, or lost frames");
        }
        m.QueueCapture(src, 12, 0, 23, 40100); // new clock epoch
        Require(m.micGlitches == 1 && m.resyncs == 1 && m.writePos - m.readPos == 12 &&
            m.Pull(dst, 48, 0) == 0 && m.underruns == 0, "partial packet from a reset clock was rendered");
        m.QueueCapture(src, 36, 0, 35, 42600);
        Require(m.Pull(dst, 48, 0) == 48 && m.silencedFrames == 48, "reset did not resume on a full render period");
        Console.WriteLine("PASS: capture freshness, input meters, unchanged silence, duplicate packet rejection and clock reset");
    }

    static void CheckShortRelease()
    {
        foreach (int hz in new[] { 44100, 48000, 96000, 192000 })
        {
            var m = Synthetic(hz, 2, 48);
            m.gain = m.gainGoal = 1;
            var block = new float[96];
            Array.Fill(block, .75f);
            m.PrepareOutput(block, 47, 48, 1);
            Require(block[94] > .73 && block[94] < .75, "one-frame starvation caused a hard cut");
            float previous = block[94];
            for (int n = 1; n <= m.releaseFrames; n++)
            {
                m.PrepareOutput(block, 0, 1, 1);
                Require(block[0] == block[1] && block[0] <= previous && previous - block[0] < .01f,
                    "decay discontinuity at a callback boundary");
                previous = block[0];
            }
            Require(previous == 0, "decay did not clear");
            Array.Fill(block, .75f);
            m.gain = m.gainGoal = 1;
            m.PrepareOutput(block, 48, 48, 1);
            m.restartGain = true;
            block[0] = block[1] = -.75f;
            m.PrepareOutput(block, 1, 1, 1);
            Require(block[0] > .73 && block[0] < .75 && block[0] == block[1], "resync cut short");
        }
        Console.WriteLine("PASS: gradual starvation release and restart across 1-frame callbacks at 44.1-192 kHz");
    }

    static void CheckDrift()
    {
        // Replay the actual capture, buffer and output path with 2 ms packets
        // and independently varying input clocks, both directions. Every fifth
        // second deliberately split a send to delay part of its payload.
        foreach (int direction in new[] { -1, 1 })
        {
            var m = Synthetic(48000, 2, 96);
            m.priming = true;
            var src = new float[4 * 96]; var dst = new float[2 * 96];
            Array.Fill(src, .125f);
            int min = int.MaxValue, max = 0;
            for (int n = 0; n < 30000; n++)
            {
                int frames = 96 + (n % 50 == 40 ? direction : 0); // +/-208 ppm
                if (n % 2500 == 90) frames -= 12;
                if (n % 2500 == 91) frames += 12;
                m.QueueCapture(src, frames, 0, (ulong)m.writePos, 0, frames / 48.0);
                int got = m.Pull(dst, 96, 0);
                m.PrepareOutput(dst, got, 96, 1);
                if (n > 5)
                {
                    Require(got == 96 && Math.Abs(dst[0] - .125f) < 1e-6f, "drift produced a dropout");
                    int fill = (int)(m.writePos - m.readPos);
                    min = Math.Min(min, fill); max = Math.Max(max, fill);
                }
            }
            Require(m.underruns == 0 && m.resyncs == 0 && m.silencedFrames == 0 &&
                min > 0 && max < 180 && (m.trimmed - m.stretched) * direction > 350, "unbounded clock drift");
            long allocated = GC.GetAllocatedBytesForCurrentThread();
            for (int n = 0; n < 1000; n++)
            {
                m.QueueCapture(src, 96, 0, (ulong)m.writePos, 0);
                m.PrepareOutput(dst, m.Pull(dst, 96, 0), 96, 1);
            }
            Require(GC.GetAllocatedBytesForCurrentThread() == allocated, "allocation on the continuous monitor path");
        }
        Console.WriteLine("PASS: 120 s simulated jitter and +/-208 ppm clock skew, zero dropouts or callback allocations");
    }

    static unsafe void CheckSignal()
    {
        foreach (int sampleRate in new[] { 44100, 48000, 96000, 192000 })
        {
            var m = Synthetic(sampleRate, 2, 96);
            int span = (int)Math.Round(sampleRate * .008);
            var output = new float[span * 2];
            float last = 0;
            foreach (float target in new[] { 1f, .37f, 0f, .8f })
            {
                float start = last;
                int remaining = span;
                while (remaining > 0)
                {
                    int block = Math.Min(remaining, 73);
                    Array.Fill(output, 1f);
                    m.PrepareOutput(output, block, block, target);
                    for (int f = 0; f < block; f++)
                    {
                        float current = output[2 * f];
                        Require(current == output[2 * f + 1], "gain split stereo image");
                        Require((target > start ? current >= last : current <= last) &&
                            Math.Abs(current - last) <= 1.51f / span, "gain jumped or reversed");
                        last = current;
                    }
                    remaining -= block;
                }
                Require(last == target && m.gainLeft == 0, "volume ramp missed exact duration or endpoint");
            }
            Array.Fill(output, 1f);
            m.PrepareOutput(output, 31, 31, 0);
            float before = output[60];
            Array.Fill(output, 1f);
            m.PrepareOutput(output, 1, 1, 1);
            Require(Math.Abs(output[0] - before) < .0001, "retarget jumped");
            m.PrepareOutput(output, 0, span, 1);
            Require(output[0] > 0 && output[0] < before && output[^1] == 0, "abrupt starvation or stale tail");
            Array.Fill(output, 1f);
            m.PrepareOutput(output, span, span, 1);
            Require(output[0] < .001 && output[^1] == 1, "missing recovery ramp");
        }

        var mono = Synthetic(48000, 2, 48);
        mono.measuredCh = 1;
        var values = new[] { .25f, -.25f, float.MaxValue, .25f };
        var stereo = new float[8];
        fixed (float* ptr = values)
            mono.ReadCapture(stereo, (IntPtr)ptr, 4, 1, true, 32, false);
        mono.QueueCapture(stereo, 4, 0, 0, 0);
        Require(stereo.AsSpan().SequenceEqual(new[] { .25f, .25f, -.25f, -.25f, 0f, 0f, .25f, .25f }) &&
            mono.invalidFrames == 1, "mono conversion and corrupt data filtering");
        using (var doc = System.Text.Json.JsonDocument.Parse(mono.Status(0, 0)))
            Require(Math.Abs(doc.RootElement.GetProperty("inputRms").GetDouble() - Math.Sqrt(3.0 / 64)) < .000001,
                "mono input energy changed on stereo playback");

        var meter = Synthetic(48000, 2, 48);
        var raw = new[] { float.PositiveInfinity, float.NaN, -.25f, float.NegativeInfinity, .5f, .75f };
        var converted = new float[6];
        fixed (float* ptr = raw)
            meter.ReadCapture(converted, (IntPtr)ptr, 3, 2, true, 32, false);
        Require(converted.AsSpan().SequenceEqual(new float[] { 0, 0, -.25f, 0, .5f, .75f }) &&
            meter.invalidFrames == 2, "invalid frames must count once and preserve good channels");
        meter.ReadCapture(converted, IntPtr.Zero, 3, 2, true, 32, true);
        Require(converted.AsSpan().SequenceEqual(new float[6]), "silence flag ignored");

        meter.gain = meter.gainGoal = 1;
        var blockOut = new float[] { 2f, -1.5f, .5f, -.5f };
        meter.PrepareOutput(blockOut, 2, 2, 1);
        Require(blockOut[0] == 1 && blockOut[1] == -1, "clip protection");
        using (var doc = System.Text.Json.JsonDocument.Parse(meter.Status(0, 0)))
        {
            var status = doc.RootElement;
            Require(status.GetProperty("clippedFrames").GetInt32() == 1 &&
                status.GetProperty("invalidFrames").GetInt32() == 2 &&
                status.GetProperty("peak").GetDouble() == 2 &&
                Math.Abs(status.GetProperty("rms").GetDouble() - Math.Sqrt(.625)) < .000001 &&
                status.GetProperty("transferMs").ValueKind == System.Text.Json.JsonValueKind.Null, "meter statistics");
        }
        using (var doc = System.Text.Json.JsonDocument.Parse(meter.Status(0, 0)))
        {
            var status = doc.RootElement;
            Require(status.GetProperty("clippedFrames").GetInt32() == 1 &&
                status.GetProperty("peak").GetDouble() == 0 && status.GetProperty("rms").GetDouble() == 0,
                "cumulative and interval meter reset");
        }
        var packet = new float[96];
        Array.Fill(packet, .5f);
        meter.QueueCapture(packet, 48, 1, 0, 0); // startup flag, no predecessor
        meter.QueueCapture(packet, 48, 1, 96, 0);
        Require(meter.micGlitches == 1 && meter.micMissing == 48 && meter.resyncs == 1 &&
            meter.writePos - meter.readPos == 48, "discontinuity counted twice or stale samples retained");
        meter.QueueCapture(packet, 48, 4, 1000000, 1);
        Require(meter.micMissing == 48 && meter.anchorMs == 0, "invalid timestamp counted as missing audio");
        ulong qpc = (ulong)(Stopwatch.GetTimestamp() * (10000000.0 / Stopwatch.Frequency)) - 50000;
        meter.QueueCapture(packet, 48, 0, 144, qpc);
        var dst = new float[96];
        int got = meter.Pull(dst, 48, 0);
        meter.PrepareOutput(dst, got, 48, 1);
        Require(dst[0] > .48 && dst[1] < -.48 && dst[^1] < .03, "hard resync cut or missing ramp");
        using (var doc = System.Text.Json.JsonDocument.Parse(meter.Status(0, 0)))
        {
            var status = doc.RootElement;
            Require(status.GetProperty("queueMs").GetDouble() == 2 &&
                status.GetProperty("transferMs").GetDouble() >= 6.99, "timestamp anchor or queue delay");
        }
        var noPos = Synthetic(48000, 2, 48);
        for (int i = 0; i < 10; i++) noPos.QueueCapture(packet, 48, 0, 0, 0);
        Require(noPos.resyncs == 0 && noPos.Pull(new float[960], 480, 0) == 480,
            "absent position data caused perpetual rebuffering");
        Console.WriteLine("PASS: 8 ms ramps, retarget, dropout decay, resync, finite samples, clipping, RMS, timestamp and status");
    }
#endif

    internal static int CheckBuffer()
    {
#if !ORIGINAL_MONITOR
        CheckSignal();
        CheckAdaptive();
        CheckDetection();
        CheckDirectHealth();
        CheckShortRelease();
        CheckDrift();
#endif
        foreach (int channels in new[] { 1, 2, 6, 8 }) CheckPackets(channels);
        CheckSplice(72);
        CheckSplice(-80);
        CheckStall();

        var m = Synthetic(48000, 2, 96);
        var dst = new float[256];
        m.Push(Input(0, 96, 2), 96);
        m.pending = -80;  // no history exists before this first block
        Require(m.Pull(dst, 96, 0) == 96 && m.readPos == 96, "replayed nonexistent history");
        m.framesOut = 48001;
        int before = m.margin;
        Require(m.Pull(dst, 48, 0) == 0 && m.underruns == 1 && !m.playing && m.margin > before, "underrun");
        m.Push(Input(96, 24, 2), 24);
        Require(m.Pull(dst, 48, 0) == 0, "restarted too early");
        m.Push(Input(120, 72, 2), 72);
        Require(m.Pull(dst, 96, 0) == 0 && !m.playing, "restarted without a safety cushion");
        m.Push(Input(192, m.margin, 2), m.margin);
        Require(m.Pull(dst, 96, 0) == 96 && m.playing, "did not resume");
        Require(dst.AsSpan(0, 192).SequenceEqual(Input(96, 96, 2)), "lost samples after underrun");
        m = Synthetic(48000, 1, 96);
        dst = new float[480];
        for (int i = 0; i < 5; i++)
        {
            m.Push(Input(i * 96, 96, 1), 96);
            Require(m.Pull(dst, 480, 0) == (i == 4 ? 480 : 0), "partial first render block");
        }
        Require(m.underruns == 0 && dst.AsSpan().SequenceEqual(Input(0, 480, 1)), "mixed periods lost samples");
        m.Push(Input(480, 480, 1), 480);
        m.pending = 72;
        Require(m.Pull(dst, 480, 0) == 480 && m.trimmed == 0, "stale trim forced a dropout");
        Console.WriteLine("PASS: mixed periods, safe trims, 1/2/6/8 channels, wraps, drift, split crossfades, 192 kHz, stalls, underrun and recovery");
        return 0;
    }

    // Single-threaded and allocation-free inside the measured loop. This measures buffer work only,
    // not device latency, scheduling delays or the cost of plugins running inside the Windows mixer.
    internal static int Benchmark()
    {
        foreach (int packet in new[] { 48, 128, 480 })
        {
            var m = Synthetic(48000, 2, packet);
            var src = Input(0, packet, 2);
            var dst = new float[src.Length];
            // Leave the target cushion queued to measure normal steady-state transfer.
            m.margin = m.minMargin;  // reached after sustained glitch-free playback
#if !ORIGINAL_MONITOR
            m.targetMargin = m.margin;
#endif
            m.Push(Input(0, m.margin, 2), m.margin);
            int iterations = 4_800_000 / packet;
            var runs = new double[9];
            long bytes = 0;
            for (int r = -2; r < runs.Length; r++)
            {
                long alloc = GC.GetAllocatedBytesForCurrentThread();
                long t = Stopwatch.GetTimestamp();
                for (int i = 0; i < iterations; ++i)
                {
                    m.Push(src, packet);
                    if (m.Pull(dst, packet, 0) != packet) throw new Exception("short transfer");
                    m.framesOut += packet;
                }
                long ticks = Stopwatch.GetTimestamp() - t;
                if (r >= 0)
                {
                    bytes += GC.GetAllocatedBytesForCurrentThread() - alloc;
                    runs[r] = ticks * 1e9 / Stopwatch.Frequency / iterations;
                }
            }
            Array.Sort(runs);
            Require(m.trimmed == 0 && m.stretched == 0 && m.underruns == 0, "benchmark left steady state");
            Console.WriteLine(string.Format(CultureInfo.InvariantCulture,
                "48000 Hz stereo, {0} frames: {1:F1} ns/push+pull median, {2} B allocated across 9 x {3} pairs",
                packet, runs[runs.Length / 2], bytes, iterations));
        }
        return 0;
    }
}
