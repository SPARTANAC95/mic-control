using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace MicControl;

internal static class Fields
{
    internal static JsonElement Get(this JsonElement o, string name) =>
        o.ValueKind == JsonValueKind.Object && o.TryGetProperty(name, out var v) ? v : default;
    internal static bool Flag(this JsonElement o, string name) => o.Get(name).ValueKind == JsonValueKind.True;
    internal static string Str(this JsonElement o, string name, string fallback = "") =>
        o.Get(name) is { ValueKind:JsonValueKind.String } value ? value.GetString() ?? fallback : fallback;
    internal static double Number(this JsonElement o, string name, double fallback = 0) =>
        o.Get(name) is { ValueKind:JsonValueKind.Number } value && value.TryGetDouble(out var x) && double.IsFinite(x) ? x : fallback;
    internal static IEnumerable<JsonElement> List(this JsonElement o, string name) =>
        o.Get(name) is { ValueKind:JsonValueKind.Array } a ? a.EnumerateArray() : [];
    internal static bool Has(this JsonElement o,string name) => o.Get(name).ValueKind is not (JsonValueKind.Undefined or JsonValueKind.Null);

    private static JsonNode Tone(JsonElement source, bool keepLevel)
    {
        JsonObject tone = JsonNode.Parse(source.GetRawText())!.AsObject();
        foreach (var key in new[]{"route","enabled","mute","guitar","version"}) tone.Remove(key);
        if (keepLevel)
        {
            tone.Remove("gain");
            if(tone["gate"] is JsonObject gate) gate.Remove("thresh");
        }
        return tone;
    }

    // Match Studio's built-ins without treating the user's calibrated gain,
    // gate threshold, guitar routing or current mute as a different preset.
    internal static string Preset(this JsonElement state, JsonElement mix)
    {
        var fixedTone = Tone(mix, false);
        var calibrated = Tone(mix, true);
        foreach(var preset in state.List("presets").OrderBy(p=>p.Flag("builtin")))
        {
            bool keepLevel = preset.Flag("builtin");
            if (preset.Get("settings").ValueKind == JsonValueKind.Object &&
                JsonNode.DeepEquals(keepLevel ? calibrated : fixedTone, Tone(preset.Get("settings"),keepLevel)))
                return preset.Str("name","Custom sound");
        }
        // A saved sound that was switched to with the current boost kept is still that sound.
        foreach(var preset in state.List("presets").Where(p=>!p.Flag("builtin")))
            if(preset.Get("settings").ValueKind == JsonValueKind.Object && JsonNode.DeepEquals(calibrated,Tone(preset.Get("settings"),true)))
                return preset.Str("name","Custom sound");
        return "Custom sound";
    }
}

// All controls go through the existing local service. Never open a device or
// change audio settings just because the dashboard has loaded or reconnected.
internal sealed class ControlClient : IDisposable
{
    private readonly HttpClient client;
    private readonly bool testing;
    internal Uri Origin => client.BaseAddress!;
    internal ControlClient(bool testing)
    {
        this.testing = testing;
        client = new HttpClient(new HttpClientHandler {UseProxy=false,AllowAutoRedirect=false,UseCookies=false})
        {
            BaseAddress = new Uri(testing ? "http://127.0.0.1:47827/" : "http://127.0.0.1:47820/"),
            Timeout = TimeSpan.FromSeconds(4), MaxResponseContentBufferSize=4*1024*1024
        };
        client.DefaultRequestHeaders.Add("X-Mic-Control", "1");
    }

    internal async Task<JsonElement> Request(string route, object? payload=null)
    {
        // The local service reads Content-Length bytes. PostAsJsonAsync may
        // use chunked encoding, which would silently turn controls into {}.
        using var content = payload == null ? null :
            new StringContent(JsonSerializer.Serialize(payload), System.Text.Encoding.UTF8, "application/json");
        using var response = content == null ? await client.GetAsync("api/"+route)
            : await client.PostAsync("api/"+route, content);
        var data = await response.Content.ReadFromJsonAsync<JsonElement>();
        if(!response.IsSuccessStatusCode) throw new InvalidOperationException(data.Str("error","The engine declined that action."));
        if(data.ValueKind != JsonValueKind.Object)
            throw new InvalidDataException("Could not read the local engine response.");
        return data;
    }

    internal async Task<JsonElement> Ping()
    {
        var p = await Request("ping?window=1");
        if(!p.Flag("ok") || !p.Has("revision") || !p.Has("live") || !p.Has("engine"))
            throw new InvalidDataException("Another service is using the Mic Control port.");
        return p;
    }

    internal async Task Connect(bool allowLaunch)
    {
        try { await Ping(); return; }
        catch(HttpRequestException) { }
        Process? server = null;
        if (allowLaunch && !testing)
        {
            string root=AppContext.BaseDirectory, script=Path.Combine(root,"server.py");
            if (!File.Exists(script)) throw new FileNotFoundException("Keep MicControl.exe in the folder with server.py.");
            // Use the same x64 Python discovery as setup (including py-only installations).
            var info=new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe")) {
                WorkingDirectory=root, UseShellExecute=false, CreateNoWindow=true,
                WindowStyle=ProcessWindowStyle.Hidden
            };
            foreach (var arg in new[]{"-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass","-File",
                                      Path.Combine(root,"tools","windows.ps1"),"-Mode","Engine"})
                info.ArgumentList.Add(arg);
            server = Process.Start(info);
        }
        // A prior window may already be starting the backend. Only attempt to
        // launch on an explicit app open or Reconnect, never on a poll failure.
        try
        {
            for (int attempt=0;attempt<45;attempt++)
            {
                await Task.Delay(280);
                try { await Ping(); return; }
                catch(HttpRequestException) { }
                if (server is {HasExited:true,ExitCode:not 0}) break;
            }
        }
        finally { server?.Dispose(); }
        throw new InvalidOperationException("Could not start Mic Control. Check Python and mic-control.log, then reconnect.");
    }
    public void Dispose() => client.Dispose();
}