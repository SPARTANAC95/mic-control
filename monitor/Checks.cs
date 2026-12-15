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

    internal static int CheckBuffer()
    {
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
