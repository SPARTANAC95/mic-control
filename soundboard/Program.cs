using System.Runtime.InteropServices;
using System.Text.Json;
using NAudio.CoreAudioApi;
using NAudio.Wave;
using NAudio.Wave.SampleProviders;

namespace MicSoundboard;

// A line-delimited JSON protocol owned by server.py. Closing stdin stops all audio.
static class Program
{
    static int Main(string[] args)
    {
        if (args.Contains("--selftest")) return Checks.Run();
        if (args.Contains("--virtual-device-test")) return Checks.VirtualDevices();
        using var engine = new Engine();
        string? line;
        while ((line = Console.ReadLine()) != null)
        {
            string? id = null;
            try
            {
                using var doc = JsonDocument.Parse(line);
                var j = doc.RootElement;
                id = j.GetProperty("request").GetString();
                var result = engine.Command(j);
                Console.WriteLine(JsonSerializer.Serialize(new { request = id, result }));
            }
            catch (Exception e) { Console.WriteLine(JsonSerializer.Serialize(new { request = id, error = e.Message })); }
        }
        return 0;
    }
}

record Fx(float volume = .7f, float pitch = 0, float robot = 0, float echo = 0,
          float reverb = 0, float drive = 0, bool telephone = false);
record Clip(string id, string path, double start, double end, bool loop, int hotkey, Fx fx);

sealed class ClipSource : ISampleProvider
{
    readonly float[] samples;
    public volatile Clip Settings;
    double position;
    int tail;
    public volatile bool Ended;
    public WaveFormat WaveFormat { get; } = WaveFormat.CreateIeeeFloatWaveFormat(48000, 1);
    public ClipSource(float[] samples, Clip settings) { this.samples = samples; Settings = settings; position = settings.start * 48000; }
    public int Read(float[] buffer, int offset, int count)
    {
        if (Ended) return 0;
        var c = Settings;
        int first = Math.Clamp((int)(c.start * 48000), 0, samples.Length - 1);
        int end = Math.Clamp((int)(c.end * 48000), first + 1, samples.Length);
        // Only delayed effects need a long tail. A dry clip must be retriggerable immediately.
        int tailFrames = c.fx.echo > 0 || c.fx.reverb > 0 ? 96000 : c.fx.pitch != 0 ? 1024 : 0;
        int written = 0;
        for (; written < count; written++)
        {
            if (position < first) position = first;
            if (position >= end)
            {
                if (c.loop) { position = first; tail = 0; }
                else if (++tail > tailFrames) { Ended = true; break; }
                else { buffer[offset + written] = 0; continue; }
            }
            int p = (int)position++;
            // 3 ms fades at trim boundaries prevent clicks on repeated voice snippets.
            float fade = Math.Min(1f, Math.Min((p - first) / 144f, (end - 1 - p) / 144f));
            buffer[offset + written] = samples[p] * Math.Max(0, fade);
        }
        if (!c.loop && position >= end && tail >= tailFrames) Ended = true;
        return written;
    }
}

sealed class Effects : ISampleProvider
{
    readonly ISampleProvider source;
    sealed record State(Fx Fx, SmbPitchShiftingSampleProvider? Pitch, float Factor, float[]? Delay, float[]? Room);
    volatile State state;
    public Fx Settings
    {
        get => state.Fx;
        set { if (state.Fx != value) state = BuildState(value, state); }
    }
    // Allocate only enabled effects on the command thread. Power-of-two rings
    // cover the maximum delays of 12000 and 4079 frames without large objects.
    // Switching off or muting drops the history, even across rapid edits.
    const int DelaySize = 16384, RoomSize = 4096;
    State BuildState(Fx fx, State? previous = null) => new(fx,
        fx.pitch == 0 || fx.volume <= 0 ? null : previous?.Pitch ?? new SmbPitchShiftingSampleProvider(source, 1024, 4, 1),
        fx.pitch == 0 ? 1 : MathF.Pow(2, fx.pitch / 12),
        fx.echo > 0 && fx.volume > 0 ? previous?.Delay ?? new float[DelaySize] : null,
        fx.reverb > 0 && fx.volume > 0 ? previous?.Room ?? new float[RoomSize] : null);
    int cursor;
    double phase;
    float low, high, last, gain;
    public WaveFormat WaveFormat => source.WaveFormat;
    public Effects(ISampleProvider source, Fx fx) { this.source = source; state = BuildState(fx); gain = fx.volume; }
    public int Read(float[] buffer, int offset, int count)
    {
        var current = state;
        var fx = current.Fx;
        var pitch = current.Pitch;
        if (pitch != null) pitch.PitchFactor = current.Factor;
        int read = (pitch ?? source).Read(buffer, offset, count);
        if (fx.volume <= 0)
        {
            // Keep consuming the live feed. Never store muted speech in pitch,
            // telephone or delay history to be played after a later unmute.
            Array.Clear(buffer, offset, read);
            gain = high = low = last = 0;
            return read;
        }
        var delay = current.Delay;
        var room = current.Room;
        for (int i = offset; i < offset + read; i++)
        {
            float x = float.IsFinite(buffer[i]) ? buffer[i] : 0;
            // Telephone band: approximately 300 Hz high-pass and 3 kHz low-pass.
            high = .9622f * (high + x - last); last = x;
            low += .325f * (high - low);
            if (fx.telephone) x = low * 1.5f;
            if (fx.robot != 0)
            {
                x *= 1 - fx.robot + fx.robot * (float)Math.Sin(phase);
                phase += 2 * Math.PI * 55 / 48000;
                if (phase >= 2 * Math.PI) phase -= 2 * Math.PI;
            }
            if (fx.drive != 0)
                x = x * (1 - fx.drive) + MathF.Tanh(x * (1 + fx.drive * 12)) * fx.drive;
            float echo = 0, reverb = 0;
            if (delay != null)
            {
                echo = delay[(cursor - 12000) & (DelaySize - 1)];
                delay[cursor] = Math.Clamp(x + echo * .38f, -2, 2);
            }
            if (room != null)
            {
                reverb = (room[(cursor - 1487) & (RoomSize - 1)] + room[(cursor - 2137) & (RoomSize - 1)]
                    + room[(cursor - 3163) & (RoomSize - 1)] + room[(cursor - 4079) & (RoomSize - 1)]) * .25f;
                room[cursor & (RoomSize - 1)] = Math.Clamp(x + reverb * .65f, -2, 2);
            }
            gain += (fx.volume - gain) * .002f;
            buffer[i] = Math.Clamp((x + echo * fx.echo + reverb * fx.reverb) * gain, -.95f, .95f);
            cursor = (cursor + 1) & (DelaySize - 1);
        }
        if (Math.Abs(high) < 1e-25f) high = 0;
        if (Math.Abs(low) < 1e-25f) low = 0;
        return read;
    }
}

sealed class Limited : ISampleProvider
{
    readonly ISampleProvider source;
    public Limited(ISampleProvider source) { this.source = source; }
    public WaveFormat WaveFormat => source.WaveFormat;
    public int Read(float[] b, int o, int n) { int r = source.Read(b, o, n); for (int i = o; i < o + r; i++) b[i] = float.IsFinite(b[i]) ? Math.Clamp(b[i], -.95f, .95f) : 0; return r; }
}

sealed class Bus : IDisposable
{
    public readonly MixingSampleProvider Mixer = new(WaveFormat.CreateIeeeFloatWaveFormat(48000, 1)) { ReadFully = true };
    readonly WasapiOut output;
    readonly MMDevice device;
    public volatile string? Error;
    public Bus(MMDevice device)
    {
        this.device = device;
        output = new WasapiOut(device, AudioClientShareMode.Shared, true, 40);
        output.PlaybackStopped += (_, e) => { if (e.Exception != null) Error = e.Exception.Message; };
        try { output.Init(new SampleToWaveProvider(new MonoToStereoSampleProvider(new Limited(Mixer)))); output.Play(); }
        catch { output.Dispose(); device.Dispose(); throw; }
    }
    public void Dispose() { try { output.Dispose(); } finally { device.Dispose(); } }
}

sealed class Engine : IDisposable
{
    readonly object gate = new();
    readonly Dictionary<string, Clip> clips = new();
    readonly Dictionary<string, float[]> decoded = new();
    readonly Queue<string> decodeOrder = new();
    int cachedSamples;
    readonly List<(string id, bool preview, ClipSource source, Effects fx, Bus bus, bool monitor)> voices = new();
    Bus? route, preview;
    WasapiCapture? mic, recording;
    MMDevice? micDevice, recordDevice;
    WaveFileWriter? writer;
    readonly object recordGate = new();
    Effects? micFx;
    long recordAt, lastCheckpoint;
    double RecordSeconds => (Environment.TickCount64 - recordAt) / 1000.0;
    volatile string? micError, recordError;
    string? error;
    string? routeId;
    string? previewId;
    long previewIdleSince;
    readonly Thread keys;
    readonly AutoResetEvent keysWake = new(false);
    volatile bool quit;
    bool hotkeys;
    bool listen;
    string listenOutput = "";
    string? listenError;
    readonly bool[] down = new bool[11];
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);

    public Engine() { keys = new Thread(Keys) { IsBackground = true }; keys.Start(); }
    static string Str(JsonElement j, string key, string fallback = "") => j.TryGetProperty(key, out var v) ? v.GetString() ?? fallback : fallback;
    static bool Bool(JsonElement j, string key) => j.TryGetProperty(key, out var v) && v.GetBoolean();
    static MMDevice Device(string id, DataFlow flow)
    {
        using var en = new MMDeviceEnumerator();
        return id == "default" || id == "" ? en.GetDefaultAudioEndpoint(flow, Role.Multimedia) : en.GetDevice(id);
    }
    static object Devices()
    {
        using var en = new MMDeviceEnumerator();
        return new { outputs = List(DataFlow.Render), inputs = List(DataFlow.Capture) };
        object[] List(DataFlow flow) => en.EnumerateAudioEndPoints(flow, DeviceState.Active).Select(d => {
            using (d) return (object)new { id = d.ID, name = d.FriendlyName };
        }).ToArray();
    }
    internal static ISampleProvider Mono(ISampleProvider source)
    {
        if (source.WaveFormat.Channels == 2) source = new StereoToMonoSampleProvider(source) { LeftVolume = .5f, RightVolume = .5f };
        if (source.WaveFormat.Channels != 1) throw new InvalidOperationException("Use a mono or stereo audio device/file.");
        return source.WaveFormat.SampleRate == 48000 ? source : new WdlResamplingSampleProvider(source, 48000);
    }
    internal static float[] Decode(string path) => ReadAudio(path, true, out _);
    internal static double Probe(string path)
    {
        ReadAudio(path, false, out int frames);
        return frames / 48000.0;
    }
    static float[] ReadAudio(string path, bool retain, out int frames)
    {
        using var reader = new AudioFileReader(path);
        double duration = reader.TotalTime.TotalSeconds;
        if (duration > 120) throw new InvalidOperationException("Clips may be up to 2 minutes. Trim long files before importing.");
        var mono = Mono(reader);
        // Validate the entire stream on import, without buffering two minutes
        // of PCM just to report the duration. Decode once on first playback.
        var all = retain ? new float[Math.Clamp((int)Math.Round(duration * 48000), 480, 48000 * 120)] : Array.Empty<float>();
        var block = new float[8192]; int got;
        frames = 0;
        while ((got = mono.Read(block, 0, block.Length)) > 0)
        {
            if (frames + got > 48000 * 120) throw new InvalidOperationException("Clip exceeds 2 minutes.");
            if (retain)
            {
                if (frames + got > all.Length) Array.Resize(ref all, Math.Min(48000 * 120, Math.Max(frames + got, all.Length * 2)));
                for (int i = 0; i < got; i++) all[frames+i] = float.IsFinite(block[i]) ? block[i] : 0;
            }
            frames += got;
        }
        if (frames < 480) throw new InvalidOperationException("This file contains no usable audio.");
        if (retain && all.Length != frames) Array.Resize(ref all, frames);
        return all;
    }
    public object Command(JsonElement j)
    {
        lock (gate)
        {
            var op = Str(j, "op");
            if (op is "configure" or "route" or "play" or "record-start") keysWake.Set();
            switch (op)
            {
                case "devices": return Devices();
                case "probe": return new { duration = Probe(Str(j, "path")) };
                case "configure":
                    clips.Clear();
                    foreach (var c in JsonSerializer.Deserialize<Clip[]>(j.GetProperty("clips"))!) clips[c.id] = c;
                    bool enableKeys = Bool(j, "hotkeys");
                    if (!hotkeys && enableKeys) Array.Fill(down, true); // require a fresh key press
                    hotkeys = enableKeys;
                    bool nextListen = Bool(j, "listen");
                    string nextOutput = Str(j, "listenOutput");
                    if (listen != nextListen || listenOutput != nextOutput)
                    {
                        // Turning monitoring off never interrupts the outgoing clip or microphone.
                        foreach (var v in voices.Where(v => v.monitor).ToArray()) { v.bus.Mixer.RemoveMixerInput(v.fx); voices.Remove(v); }
                        listenError = null;
                    }
                    listen = nextListen; listenOutput = nextOutput;
                    foreach (var v in voices.ToArray())
                    {
                        if (!clips.TryGetValue(v.id, out var c)) { v.bus.Mixer.RemoveMixerInput(v.fx); voices.Remove(v); }
                        else { v.source.Settings = c; v.fx.Settings = c.fx; }
                    }
                    break;
                case "route":
                    StopRoute();
                    if (Bool(j, "on"))
                    {
                        var id = Str(j, "output");
                        if (id == "" || id == "default") throw new InvalidOperationException("Choose the virtual cable playback endpoint explicitly.");
                        route = new Bus(Device(id, DataFlow.Render)); routeId = id;
                        try
                        {
                            if (Bool(j, "mic"))
                            {
                                string input = Str(j, "input");
                                if (input == "" || input == "default") throw new InvalidOperationException("Choose your physical microphone.");
                                micDevice = Device(input, DataFlow.Capture);
                                var capture = mic = new WasapiCapture(micDevice);
                                var buffer = new BufferedWaveProvider(mic.WaveFormat) { BufferDuration = TimeSpan.FromMilliseconds(200), DiscardOnBufferOverflow = true, ReadFully = true };
                                micFx = new Effects(Mono(buffer.ToSampleProvider()), new Fx(volume: 1));
                                route.Mixer.AddMixerInput(micFx);
                                mic.DataAvailable += (_, e) => { if (buffer.BufferedDuration.TotalMilliseconds > 120) buffer.ClearBuffer(); buffer.AddSamples(e.Buffer, 0, e.BytesRecorded); };
                                mic.RecordingStopped += (_, e) =>
                                {
                                    if (e.Exception != null && ReferenceEquals(mic, capture))
                                        micError = "Microphone disconnected: " + e.Exception.Message;
                                };
                                mic.StartRecording();
                            }
                        }
                        catch { StopRoute(); throw; }
                    }
                    break;
                case "micfx":
                    if (micFx != null) micFx.Settings = JsonSerializer.Deserialize<Fx>(j.GetProperty("fx"))!;
                    break;
                case "play":
                    // Another window can switch cables after a user presses
                    // Send. Check the destination under the routing lock.
                    var expected = Str(j, "expectedRoute");
                    bool local = Bool(j, "preview");
                    if (!local && expected.Length > 0 && expected != routeId)
                        throw new InvalidOperationException("Chat output changed. Check the selected cable and send again.");
                    Play(Str(j, "id"), local, Str(j, "output", "default"));
                    error = null; break;
                case "stop": StopVoices(Str(j, "id"), Str(j, "target")); error = null; break;
                case "record-start": StartRecording(Str(j, "output"), Str(j, "path")); break;
                case "record-stop": StopRecording(); break;
                case "status": break;
                default: throw new InvalidOperationException("Unknown soundboard command.");
            }
            voices.RemoveAll(v => v.source.Ended);
            return new { route = route != null && route.Error == null, routeOutput = routeId, mic = mic != null,
                recording = recording != null, recordSeconds = recording == null ? 0 : RecordSeconds,
                playing = voices.Where(v => !v.monitor).Select(v => new { id = v.id, preview = v.preview }).ToArray(),
                listening = voices.Where(v => v.monitor).Select(v => v.id).ToArray(),
                listenError, error = error ?? route?.Error ?? preview?.Error };
        }
    }
    void Play(string id, bool local, string output = "default")
    {
        if (!clips.TryGetValue(id, out var c)) throw new InvalidOperationException("Clip is missing.");
        var existing = voices.Where(v => v.id == id && v.preview == local && !v.monitor && !v.source.Ended).ToArray();
        if (existing.Length > 0)
        {
            foreach (var v in voices.Where(v => v.id == id && (v.preview == local || (!local && v.monitor))).ToArray())
            { v.bus.Mixer.RemoveMixerInput(v.fx); voices.Remove(v); }
            return;
        }
        voices.RemoveAll(v => v.source.Ended);
        // A headphone copy is part of its sent clip, not a second sound slot.
        if (local && voices.Any(v => v.id == id && v.monitor)) return;
        if (voices.Count(v => !v.monitor) >= 8) throw new InvalidOperationException("Stop a sound first (maximum 8 simultaneous clips).");
        if (!local && (route == null || route.Error != null)) throw new InvalidOperationException("Enable Send to voice chat and choose a virtual cable first. Preview works without a cable.");
        // Decode once for instant repeat triggers. Bound the cache to 32 MB.
        if (!decoded.TryGetValue(c.path, out var samples))
        {
            samples = Decode(c.path);
            while (cachedSamples + samples.Length > 8_000_000 && decodeOrder.Count > 0)
            {
                string old = decodeOrder.Dequeue();
                cachedSamples -= decoded[old].Length; decoded.Remove(old);
            }
            decoded[c.path] = samples; decodeOrder.Enqueue(c.path); cachedSamples += samples.Length;
        }
        Bus? headphoneBus = null;
        if (local) headphoneBus = PreviewBus(output);
        else if (listen)
        {
            listenError = null;
            try { headphoneBus = PreviewBus(listenOutput); }
            catch (Exception e) { listenError = "Sent to chat, but headphones are unavailable: " + e.Message; }
            // Avoid doubling a clip that was already being previewed.
            if (headphoneBus != null)
                foreach (var v in voices.Where(v => v.id == id && v.preview).ToArray())
                { v.bus.Mixer.RemoveMixerInput(v.fx); voices.Remove(v); }
        }
        var bus = local ? headphoneBus! : route!;
        var src = new ClipSource(samples, c); var fx = new Effects(src, c.fx);
        // Independent playback cursors: two output devices must never consume the same source.
        ClipSource? heardSource = !local && headphoneBus != null ? new ClipSource(samples, c) : null;
        Effects? heardFx = heardSource != null ? new Effects(heardSource, c.fx) : null;
        bus.Mixer.AddMixerInput(fx); voices.Add((id, local, src, fx, bus, false));
        if (heardSource != null && heardFx != null)
        {
            headphoneBus!.Mixer.AddMixerInput(heardFx);
            voices.Add((id, true, heardSource, heardFx, headphoneBus, true));
        }
    }
    Bus PreviewBus(string output)
    {
            var device = Device(output, DataFlow.Render);
            if (new[] { "cable", "virtual", "voicemeeter" }.Any(s => device.FriendlyName.Contains(s, StringComparison.OrdinalIgnoreCase)))
            { device.Dispose(); throw new InvalidOperationException("Choose headphones or speakers for private Preview, not a virtual cable."); }
            if (preview != null && (previewId != device.ID || preview.Error != null))
            {
                foreach (var v in voices.Where(v => v.preview).ToArray()) { v.bus.Mixer.RemoveMixerInput(v.fx); voices.Remove(v); }
                preview.Dispose(); preview = null;
            }
            if (preview == null) { previewId = device.ID; preview = new Bus(device); }
            else device.Dispose();
        previewIdleSince = 0;
        return preview!;
    }
    // A local monitor is a copy of a sent sound, never a separate preview.
    // Legacy callers supplied preview=false even for Stop all. Only an
    // explicit target is allowed to narrow a stop to a single output.
    internal static bool MatchesStop(string target, bool preview, bool monitor) => target switch
    {
        "" => true,
        "preview" => preview && !monitor,
        "chat" => !preview || monitor,
        _ => throw new ArgumentException("Unknown stop target.")
    };
    void StopVoices(string id = "", string target = "")
    {
        if (target != "" && id == "") throw new ArgumentException("Choose a clip to stop.");
        foreach (var v in voices.Where(v => (id == "" || v.id == id) && MatchesStop(target, v.preview, v.monitor)).ToArray())
        { v.bus.Mixer.RemoveMixerInput(v.fx); voices.Remove(v); }
        if (!voices.Any(v => v.preview)) { preview?.Dispose(); preview = null; }
        listenError = null;
    }
    void StopRoute()
    {
        foreach (var v in voices.Where(v => !v.preview || v.monitor).ToArray()) { v.bus.Mixer.RemoveMixerInput(v.fx); voices.Remove(v); }
        var capture = mic; var device = micDevice; var bus = route;
        mic = null; micFx = null; micDevice = null; micError = null;
        route = null; routeId = null; error = null; listenError = null;
        try { capture?.Dispose(); }
        finally
        {
            try { device?.Dispose(); }
            finally { bus?.Dispose(); }
        }
    }
    void StartRecording(string output, string path)
    {
        if (recording != null) throw new InvalidOperationException("Finish the current recording first.");
        recordDevice = Device(output, DataFlow.Render);
        if (route != null && recordDevice.ID == routeId)
        { recordDevice.Dispose(); recordDevice = null; throw new InvalidOperationException("Record from the headphones where you hear people, not your outgoing virtual cable."); }
        try
        {
            var capture = recording = new WasapiLoopbackCapture(recordDevice);
            writer = new WaveFileWriter(path, recording.WaveFormat);
            lastCheckpoint = recordAt = Environment.TickCount64;
            recording.DataAvailable += (_, e) => { lock (recordGate) { if (ReferenceEquals(recording, capture) && writer != null && RecordSeconds < 120) writer.Write(e.Buffer, 0, e.BytesRecorded); } };
            recording.RecordingStopped += (_, e) =>
            {
                if (e.Exception != null && ReferenceEquals(recording, capture))
                    recordError = "Recording stopped: " + e.Exception.Message;
            };
            recording.StartRecording();
        }
        catch { StopRecording(); throw; }
    }
    void StopRecording()
    {
        var capture = recording;
        var device = recordDevice;
        try { capture?.Dispose(); }
        finally
        {
            recording = null; recordDevice = null; recordError = null;
            try
            {
                lock (recordGate)
                {
                    var file = writer; writer = null;
                    file?.Dispose();
                }
            }
            finally { device?.Dispose(); }
        }
    }
    void Keys()
    {
        int delay = Timeout.Infinite;
        while (!quit)
        {
            keysWake.WaitOne(delay);
            lock (gate)
            {
                if (quit) break; // no hotkey can reopen a bus after Dispose
                try
                {
                    if (recording != null && (recordError != null || RecordSeconds >= 120))
                    {
                        if (recordError != null) error = recordError;
                        StopRecording();
                    }
                    else if (recording != null && Environment.TickCount64 - lastCheckpoint >= 1000)
                    {
                        // Publish the WAV lengths periodically on the housekeeping
                        // thread so a helper crash leaves a readable prefix.
                        lastCheckpoint = Environment.TickCount64;
                        try { lock (recordGate) writer?.Flush(); }
                        catch (IOException e) { recordError = "Could not save recording: " + e.Message; }
                    }
                    if (route != null && (micError ?? route.Error) is string reason)
                    {
                        StopRoute();
                        error = reason;
                    }
                    voices.RemoveAll(v => v.source.Ended);
                    // Let the last queued output drain before releasing the device.
                    bool idle = preview != null && !voices.Any(v => v.preview);
                    if (!idle) previewIdleSince = 0;
                    else if (previewIdleSince == 0) previewIdleSince = Environment.TickCount64;
                    if (preview != null && (preview.Error != null || (idle && Environment.TickCount64 - previewIdleSince >= 250)))
                    {
                        if (preview.Error != null) error = preview.Error;
                        voices.RemoveAll(v => v.preview);
                        var ended = preview; preview = null; ended.Dispose();
                    }
                }
                catch (Exception e) { error = e.Message; }
                // An idle library with no active audio or shortcuts needs no polling.
                delay = hotkeys || route != null || recording != null || preview != null ? 25 : Timeout.Infinite;
                if (!hotkeys) continue;
                bool modifier = (GetAsyncKeyState(0x11) & 0x8000) != 0 && (GetAsyncKeyState(0x12) & 0x8000) != 0;
                for (int n = 0; n <= 9; n++)
                {
                    bool pressed = modifier && ((GetAsyncKeyState(0x30 + n) & 0x8000) != 0 || (GetAsyncKeyState(0x60 + n) & 0x8000) != 0);
                    if (pressed && !down[n])
                    {
                        try { if (n == 0) StopVoices(); else { var c = clips.Values.FirstOrDefault(c => c.hotkey == n); if (c != null) Play(c.id, false); } error = null; }
                        catch (Exception e) { error = e.Message; }
                    }
                    down[n] = pressed;
                }
            }
        }
    }
    public void Dispose()
    {
        quit = true;
        keysWake.Set();
        lock (gate)
        {
            try { StopRecording(); }
            finally { try { StopVoices(); } finally { StopRoute(); } }
        }
        if (keys.Join(1000)) keysWake.Dispose();
    }
}
