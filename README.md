# Mic Control

Windows microphone processing with a native **Overview**, **Studio** editor and **Voice Lab**. This example uses a simulated microphone.

![Native Mic Control Overview using synthetic data](docs/Studio.png)

## Install on Windows

For **Windows 10/11 x64** (Intel or AMD). A built-in mic, headset or USB microphone is enough. No guitar, virtual cable, Git or developer tools required. The bundled audio plugins are not native ARM64 or 32-bit builds.

1. [Download the Windows ZIP](https://github.com/SPARTANAC95/mic-control/releases/latest/download/MicControl-Windows-x64.zip) and **Extract All** into a new, writable folder. Keep the whole folder together. The [source archive](https://github.com/SPARTANAC95/mic-control/archive/refs/heads/main.zip) also includes the app.
2. Double-click **`setup.bat`**. Allow the Windows installation prompts. Setup finds or installs 64-bit Python 3.11+ with `pythonw`, .NET Desktop (9 or 10), WebView2 and [Equalizer APO](https://sourceforge.net/projects/equalizerapo/). It downloads all 14 third-party effects, checks their hashes and adds Desktop and Start menu shortcuts.
3. In Equalizer APO **Device Selector → Capture devices**, tick your microphone. Leave playback devices unchecked unless you want Sound modes. Finish setup before you **restart Windows**. Your device selection is never made automatically.
4. Open **Mic Control → Studio → Settings**. Check that the selected mic matches your input in Discord, OBS or your game. The first launch favors an input configured for Equalizer APO. Under **Microphone**, try **Auto level**, choose a preset and click **Apply**.

**Privacy and defaults:** Fresh installs start with factory presets only, Input 1, no calibration, saved recordings, hotkeys or active virtual cable. Your adjustments and recordings stay on your PC. The support summary omits logs, file paths, names and recorded audio. Never share your installed folder as a download: local settings, backups and media can be inside it. Share the release ZIP instead.

### Studio → Settings → Optional tools

- **Guitar input** immediately mixes voice on Input 1 and guitar on Input 2 and shows the tuner, presets and mute button. Stop the virtual cable and select a two-channel recording format in Windows (48 kHz recommended). Turning it off returns to Input 1 alone.
- **Soundboard** shows the clip library and enables any saved hotkeys. Turning it off stops playback and chat routing. Save or discard a pending recording first.
- **Sound modes** shows playback processing, its player and tray menu. Pick a mode to start. Switching the tool off returns to unprocessed output.

All three are off by default. Turning off a tool keeps its presets or clips. Upgrades respect previously active guitar routes and playback modes.

### Setup troubleshooting

Quit the app from the tray and run `setup.bat` again to repair missing or damaged downloads. Setup reports which effects failed. For a check without installing anything use `setup.bat -Check`. Without WinGet, setup uses publisher-signed runtime installers. The Equalizer APO installer is pinned by SHA-256. If the embedded editor is unavailable, use `Mic-Control-Browser.bat`.

Use `setup.bat -Full` to also request FFmpeg via WinGet for player imports. `-Core` limits third-party effects to voice processing and Sound modes. `-NoInstall -SkipPlugins` skips all downloads for offline PCs with prerequisites installed. `-NoShortcuts` leaves shortcuts alone. The optional virtual cable driver must be installed separately if you want chat routing.

**Updating:** Quit Mic Control from the tray, back up your settings, extract the new files over the existing app folder and rerun setup. Keep your settings, backups, recordings and soundboard folders in place. Restart the app after installing additional plugins.

## Windows app

Open **MicControl.exe** in the project folder. Keep it next to `server.py`. The dashboard is a native .NET 9 WPF window. It starts or reuses the local Python controller. Opening the window keeps the selected microphone and saved preset. The optional virtual cable starts only on request.

- **Overview** shows your Windows microphone, voice settings and EQ. Hover over a point to match its label to the control below, or tab through the voice settings. Select a band or value to edit it in Studio. The curve excludes the preamp and dynamic effects.
- Click or right-click **Mic Control** at the top left for the tray menu. In Mini, use the waveform icon. Both open the same Windows menu as the notification area icon. Press **Esc** to dismiss it.
- To check a missed right-click, press **F1** in Overview and select **Check tray**. During the 20-second countdown, right-click Mic Control beside the clock or under **Show hidden icons**. Press **Esc** to close the menu. The result only counts clicks on that icon. It measures the time between the tray receiving your click and Windows confirming the menu is ready. If a quit prompt comes forward instead, close it and try again.
- **Mini** puts mute, monitoring and gain in a small movable window. Open it from the tray, the title bar or **Ctrl + Shift + M**. The pin keeps Mini above other windows until you unpin it or return to Overview. Finish a recording or an unsaved edit before switching views.
- Press **Ctrl + G** to type gain in dB. You can enter hundredths, such as `+4.25`. **Ctrl + ↑ / ↓** changes gain by 0.5 dB. Overview saves a completed adjustment and offers Undo. In Studio, review your edits and choose **Apply** to keep them.
- **Ctrl + 1**, **Ctrl + 2** and **Ctrl + 3** open Overview, Studio and Voice Lab. Press **F1** for keyboard help. A registered global mute shortcut takes priority over a matching local shortcut.
- For direct use, select the same input in Discord and games that you see under **Microphone**, for example **Analogue 1 + 2 (Focusrite USB Audio)**. **Connect mic** restores the saved effects through Equalizer APO. **Monitor mic** lets you listen to the Windows input. **Edit voice** opens the microphone editor.
- **Studio** → **Settings** → **Virtual cable** contains the optional Rust Live virtual cable, its Standard and Adaptive profiles, and diagnostics. While the cable is active, Overview shows its signal, estimated delay, audio thread CPU and session counters. **Mute cable** affects only this feed. **Stop cable** ends it. To restore direct processing, choose **Connect mic** and use the physical input in your apps.
- **Voice check** opens a six-second test. Press **Record 6 seconds** to capture the selected Windows input. Inspect peak, full-scale samples, duration and the waveform, then play **Local mic** or **Voice chat**. The second version simulates Opus compression. Only a recording from the listener can confirm what Discord delivered.
- **Saved A/B** opens your saved reference recording with matched levels. Choose headphones and press Play. Use **A** for your saved sound and **B** for the current direct mix at the same point in the take. Opening the comparison keeps the mic closed. If output names are hidden, use **Choose headphones**. In browsers without an output picker, **Allow brief mic access** reveals the device names and immediately releases the mic without recording.
- **Signal health** opens automatically with **Monitor mic**. It shows Windows input peak, clipped frames, gaps and recovered connections. Levels are measured before headphone volume. Effects and monitor delays are separate estimates. A dash indicates missing or stale data. The controller checks the selected device and Windows Audio after interruptions and respects an intentional disconnect.
- **Studio** loads the full editor on demand using the Windows WebView2 runtime. **Voice Lab** opens the comparison tools inside that editor. Browser-specific favorites and tabs may differ. Presets and audio settings are shared. Use **Mic-Control-Browser.bat** for the standalone browser fallback.
- Closing the window keeps the tray running when available. **Quit** stops Rust Live and monitoring. Equalizer APO keeps any connected, applied Windows processing. Choose **Disconnect and quit** from the tray to remove that too.

Build with `.\desktop\build.ps1 -Check` using the .NET 9 SDK. Add `-Offline` if the WebView2 NuGet package is cached. The Windows x64 app host targets .NET 9 and can use the .NET 10 Desktop runtime if 9 is missing. It still needs Python and the adjacent project files. The embedded editor needs the WebView2 runtime.

Run `python tools/desktop_smoke.py` against the isolated synthetic service on port 47828. Use `python tools/desktop_smoke.py MicControl.exe --measure-idle` for a longer idle sample or replace `--measure-idle` with `--measure-plot` to measure EQ drawing and allocations.

## Studio

Open **Home** to see microphone status, EQ, gain and active effects. Star a voice preset to pin it to Favorites. Select the **Compare** icon on a row to check the EQ curves, gain, gate and dynamics without changing your sound. Press **/** to search, **↓** to focus a result and **→** to compare. Use the arrow buttons to browse the comparison. Selecting a preset name previews it or loads a draft in Protected mode. **Apply** saves the sound. **Revert** returns to the saved settings.

- **Ctrl + K** finds controls by name or everyday terms such as “too quiet”. **Ctrl + P** puts presets first. Arrow keys move through matches and Enter opens the result.
- Drag the input dial up or down, or focus it and use the arrow keys. Hold **Shift** for 0.1 dB steps. Press **Esc** during a drag to cancel it. Click the center number to enter hundredths of a dB. The bright arc starts at zero. Select the amber value below the dial to restore just the saved gain and keep your other edits. The guitar dial works the same way.
- While **A/B original** is active, a wheel or EQ drag leaves the original signal alone until you release a changed value. **Esc**, losing focus or dragging back to the starting point keeps the original signal. In normal preview mode changes are audible as you drag.
- In Overview or Mini, hold **Shift** with the gain buttons to adjust by 0.1 dB. Use **Ctrl + Shift + ↑ / ↓** for the same fine step. Numeric fields in Studio accept dB, Hz or kHz as appropriate.
- **Review** shows differences from the saved sound. Restore individual controls or use **Ctrl + Z** to undo a gesture. If another window changes the mix or selected microphone, Studio pauses automatic previews. Check the input and choose **Use latest** or **Preview mine**. Protected mode calls this **Use my draft**.
- Select the delay readout for processing time by effect. Parallel voice and guitar paths use the longer time. These estimates exclude audio hardware, headphone transmission and network delay.
- Open **Help** for the input to select in a call. Press **/** to search by symptom. Follow a link to the relevant controls, or use **F1** to open the keyboard reference.

Tabs share one audio session. Closing a tab leaves the sound and pending edits in place. Use **Alt + Left/Right** for navigation, **Ctrl + K** or **Ctrl + P** to find tools and presets, and **F9** to hide the sidebar in a wide window. Tabs and favorites are stored in the local window profile.

Pro-level processing for your microphone (and a guitar on Input 2) that works in **every app**:
Discord, OBS, games, browsers. It runs inside Windows' own audio engine through
[Equalizer APO](https://sourceforge.net/projects/equalizerapo/), so apps get the finished sound,
even while this window is closed.

- Noise gate, AI noise suppression (DeepFilterNet3 or RNNoise), EQ with named bands, warmth (analog-style saturation),
  de-esser, compressor and a true-peak limiter
- Effects rack: reverbs (Valhalla Supermassive, Dragonfly), voice FX (Graillon), drive (TSE 808)
- Guitar on Input 2 with its own chain, mute and presets
- **Auto level** offers a measured gain and gate adjustment for review
- Presets that are measured to be equally loud, live preview with Apply / Revert, undo and redo,
  A/B against the untouched mic
- A local WASAPI monitor with a live delay estimate, automatic recovery and dropout reporting
- A tray menu with mute, monitor, presets, Mini and quick access to Voice check
- **Mute from anywhere**: a global shortcut (you pick it) mutes the mic in any app or game, with a small
  on-screen label so you know it worked
- Crash guard: a plugin that crashes Windows audio gets switched off automatically
- Backup and restore of your sound and presets; a damaged settings file is replaced by the last good copy
- **Sound modes** for what you *hear* (Movie, Night, Game, Competitive, Voice, Music): no more riding
  the volume between quiet dialogue and loud explosions, in every app

### Voice Lab

Open **Microphone → Voice Lab** or search for it with **Ctrl+K**. Use headphones and mute yourself in any call first. The panel opens without recording.

1. Choose the original reading or **English**. Click **Record 20 seconds**. The prompts follow the recording clock through three seconds of room sound, seven seconds of normal speech, six quieter seconds and four louder seconds. You can also use your own words. **Finish early** becomes available after six seconds. You can also use **Open audio file** with an existing dry recording. Uncheck the room tone option for a speech-only clip.
2. Click **Play** and switch between the original, your current settings, Studio Classic, a chosen preset and the mono 32 kbps Opus simulation. Playback starts after room tone. Scrub back to hear the room. **Match levels** measures the same words on each track and limits playback gain for headroom. **Blind test** shuffles two selected versions. Press A or B and then reveal the names.
3. Read the measured level, room noise and warnings. Tick changes individually. **Listen to suggestions** renders a separate version. **Save preset** keeps the checked settings under a new name without changing the active sound. **Preview on live mic** sends the checked changes to the microphone. Use **Apply** to keep them.
4. If you have a personal voice reference, choose **Open saved take**. **Saved sound** plays the previous render. On the Windows mic, use **Compare A/B** for a direct preview including Smart Gate. Select **Standard** or **Adaptive** for the optional Rust Live mix. With Smart gate enabled and Equalizer APO disconnected, Voice Lab selects Rust Live for previews even while the engine is stopped. The saved take opens without starting the mic or changing any settings.
5. Under the waveform, choose **Quiet** or **Loud** when the saved take has enough contrast. Press **Play**, enable **Loop** and switch between **Saved** and the comparison track at the same point. Selecting another sound updates the comparison. **Restart** returns to the selected section. Dragging outside it restores normal playback.
6. Amber marks indicate possible level dips. Select a dip in the menu to hear it in context. The check looks for at least 120 ms of audible saved material attenuated by 12 dB or more after accounting for the typical level change. It can flag deliberate processing too. An exact match means all samples in the two local renders agree. Blind tests hide this information.
7. Choose **Save selected WAV** for the whole processed track at 48 kHz, 24-bit mono. Seeking, looping and matching playback levels leave the export unchanged. Reveal blind-test names before exporting. **Save original WAV** exports the dry 32-bit float take for future use.

When connected, recording temporarily bypasses Mic Control effects for **all apps**. Mute Guitar first if it is in the mix. A short-lived measurement token restores the previous A/B state after recording, cancellation or timeout. If Mic Control is already disconnected, Voice Lab records the Windows input directly and leaves it disconnected. Existing hardware processing and other Windows filters can still affect a take.

Closing Voice Lab clears its working copies. Any previously enrolled reference remains on this PC. File imports use the first 20 seconds. The local preview uses the installed voice effects with mono input. Missing or paused plugins are reported. Discord's echo cancellation, gain, suppression, transmission quality and remote playback are outside this comparison. Speech detection is level based. It can mistake other sustained sound for speech. Recommendations depend on the take and do not track the mic in the background.

**Settings → Headphones → Delay and output mode** reports estimated delay, buffer state, measured levels, clipping and dropouts during monitoring. Capture-to-submit time excludes output hardware and wireless latency. The monitor uses short volume ramps on start, recovery and volume changes.

### Mono and stereo microphone inputs

Windows can expose Analogue 1 + 2 as one channel. In that format the voice chain uses channel 1 (center) and Windows supplies the same processed voice to Monitor and shared-mode applications. Input 2 alone stays silent if unavailable. For separate guitar processing, select a two-channel format at 48 kHz. The microphone preset is unchanged when the number of channels changes.

### Smart Gate on the Windows microphone

With the microphone connected, go to **Studio** → **Mic** → **Noise suppression**. Select **DeepFilterNet3**, enable **Noise gate** and apply the mix. **Smart Gate** switches the Windows input between the original fixed gate and a detector that uses the filter's speech estimate. It can lower the opening threshold by up to 12 dB and ease quiet syllables through between words. Setting the reduction to **Mute** keeps full silence when closed.

The switch is saved immediately, independently of presets. On first upgrade it inherits a previous Smart Gate or Adaptive choice. Later changes to the virtual cable profile do not change this switch. It does not enable automatic gain changes, cable routing or the rest of the Adaptive profile. The same direct filter is used for local Windows voice previews. Its input protection repairs isolated impulses with smooth matching edges and handles invalid samples within the noise filter’s existing 10 ms block.

The direct gate requires 48 kHz. The original gate handles other rates, other noise filters and a missing or paused combined plugin when ReaGate is available. Guitar has its own gate. Turning off **Noise gate** bypasses both microphone gates.

### Level watch

While another app uses the microphone, Mic Control follows the peak meter Windows keeps for that input. It is one number before the effects: the microphone is not opened and no audio is read or stored. After about 20 seconds of talking it knows how much boost your voice needs.

- **Your voice is too quiet**: Studio and one tray notification tell you when the boost is at least 10 dB too low, with a button that sets it. If the mic is too quiet even for the app's +24 dB, it says to use the gain knob on your interface. **It's fine** hides the warning until your voice gets clearly quieter. Quiet input is where the start of a sentence goes missing in calls. **Overview** and the **Input gain** card always show the current reading.
- **Your mic is overloading**: the signal clips before Mic Control. Only the gain knob on the interface can fix that.
- **Windows changed your microphone's format**: for example from two channels to one, which can change your level. Run Auto level again.
- Saved presets restore their own boost. If that is at least 6 dB below the current one, Studio offers to keep yours.

### Voice level history

**Input gain → History** or **Settings → Voice level history** shows how loud your raw mic has been over the last six months, before boost and effects. A point is added about twice an hour while you talk, and for every Auto level. The text above the chart says what changed and the likely reason: when your voice and the room noise drop together, the signal was turned down (the gain knob, or a changed format in Windows, which is marked in the chart). When only the voice drops, you moved away from the mic. Only these numbers are stored, in `voice-history.json` next to your settings. No audio is recorded.

### Switch presets quickly

Click the preset name on **Overview**, or right-click the tray icon and choose **Voice preset**. The preset is live and saved at once. Your mute, input and guitar stay as they are, and so does your boost if the preset would lower it by 6 dB or more. Finish or revert unsaved Studio edits first.

### Check your voice

**Studio Classic** recalls a calibrated voice sound including +4 dB gain and a –39 dB gate. **Classic · No AI** removes RNNoise from that same chain. Both leave mic mute, input routing and guitar settings alone. Click **Apply** to keep a preview.

**Voice check** records six seconds only after you press Record. Local mic plays the Windows input as mono PCM. Voice chat plays a parallel mono Opus encode targeting 32 kbps. Both use your chosen test output. Closing the panel discards both recordings. Discord filters and network effects are outside this comparison. Try **User Settings → Voice & Video → Mic Test → Let’s Check** in Discord.

**Quit and keep saved sound** stops the controller and restores your saved processing in Windows. **Disconnect and quit** removes processing while the app is closed. Opening Mic Control again turns it back on. **Settings → Microphone → Disconnect** stays off until **Reconnect**. Disconnect also removes software mute. Mute in the call or on the device before disconnecting.

### Editing

Press **Ctrl+K** to find a preset, effect or page. On wide windows the active instrument's presets stay in the sidebar. On smaller windows open **Presets** above the controls.

The highlighted name follows the last matching preset you chose, even if several presets sound identical. A muted grey highlight means that processing for the selected input is off or unavailable. Check the bottom bar for the connection state. **Retry preview** resends an edit if the audio engine could not confirm it. The selection alone cannot confirm what another app recorded.

- Drag a numbered EQ point to change its frequency and gain. The line shows the combined filter response. A short stem shows where a band's gain differs from that response. Turn on **Fine-tune**, then select the band name to adjust its frequency and Q. **Reset** zeros the five gains, and **Ctrl+Z** undoes the reset.
- **Alt+A** and **Alt+B** capture the current mic sound in empty slots or recall a saved slot. Add **Shift** to overwrite it. Mute, routing, the effects switch and the guitar stay put. Slots live in this window only. Use **Apply** to keep the settings or save a named preset.
- **Spectrum** opens the same input as **Meter**. **Freeze** holds the graph while the input meter continues. The two bars show RMS levels. Click the peak readout to clear the 1.5-second hold and the overload count. These are sample peaks. The graph uses a separate scale for the live spectrum and the filter response.
- On **Guitar**, start the tuner and pluck one string at a time. It listens to the processed mix, so stay quiet and turn off pitch effects. Leaving the page stops tuning. A meter already running stays on.

## Optional virtual cable for Discord (Rust Live)

Rust Live is an optional Windows x64 engine. It runs the selected mic through the installed voice effects and sends mono audio to VB-Audio **CABLE Input**. Discord receives **CABLE Output**. Normal startup keeps your existing engine and saved mix. Rust Live never starts automatically on launch. **Settings → Virtual cable** shows the selected microphone, its processing path and which input to choose in Discord. This is guidance. Mic Control cannot see Discord’s current selection.

1. To audition it first, open **Voice Lab**, check **Compare Rust Live profiles** and load a dry recording. This processes the take locally without changing the live route. The Opus track approximates voice chat.
2. Mute yourself in the call. Choose a 48 kHz microphone in Settings and use input 1, input 2 or a mono mix. With Guitar enabled, mute Guitar to use input 1. Turn off Monitor and any Soundboard mic feed. Clips alone can still play.
3. Apply or revert pending edits. In **Settings → Microphone** choose **Disconnect**. This removes Mic Control processing and mute from the physical input and disables Sound modes. Other applications can hear the physical mic.
4. In **Settings → Virtual cable** select **Start cable**. Wait for a running status. In Discord select **CABLE Output** as the input device and use Mic Test before unmuting. The cable playback endpoint must be the standard VB-Audio CABLE Input at 48 kHz, mono or stereo.
5. **Mute cable** and the tray shortcut mute only this voice feed. The raw microphone and independent audio such as Soundboard clips stay available. Closing to the tray leaves the session running. **Stop cable** or Quit ends it. To return to the original setup, mute the call, stop Rust Live, choose **Reconnect** and select the physical mic in Discord again.

**Mic → Noise suppression** selects one filter at a time. **DeepFilterNet3** is the default model for new settings and the **Podcast Deep** preset. **Off** bypasses suppression. **RNNoise** exposes Light, Medium and Strong voice thresholds. Existing saved sounds using RNNoise retain it. Both filters require 48 kHz. The model is part of the voice preset and does not change your microphone gain or gate threshold.

**Voice profile** in Settings applies only to Rust Live. **Standard** is the default and keeps your existing processing. **Adaptive** repairs short clicks and damped switch-like impulses, softens sustained breath-like sounds and keeps your saved EQ. With DeepFilterNet3 it eases the gate for sustained quiet syllables in a quiet room. A fully closed hard gate stays strict. The compressor and optional Distance assist retract excess gain before sudden peaks within the current block. These changes add no buffering. With noise suppression on, it adjusts filtering to the room. With Noise gate on, it uses Smart gate to keep quiet words audible. With compression on, it gently raises soft speech and trims loud callouts before the limiter. Bypassing effects bypasses all of this. Returning to Standard restores your previous gate choice. The profile is saved separately from presets. Protected mode locks profile changes during a live session.

**Distance assist** is an optional Adaptive control for changes in speaking level when you lean away or move closer. It requires Compressor. Start by speaking at your normal distance. It learns a reference from the first 1.2 seconds of qualifying speech, adjusts up to 4.5 dB before compression and learns again after eight seconds without qualifying speech. It estimates voice level and cannot measure physical distance. New processing chains start with a fresh reference. Standard ignores the switch.

**Neural Focus** is an optional switch under Adaptive. Turn on effects and RNNoise on the Mic page first. DeepFilterNet3 runs independently and suspends Focus. Focus works alongside RNNoise to reduce residual noise and preserve softer speech. It uses existing audio buffers and runs locally. Its model was trained on synthetic sounds. It may still soften quiet syllables or leave keyboard taps audible. The switch starts off and is remembered separately from presets. Standard ignores it. Switching off noise suppression pauses Focus.

Select **Compare** beside Neural Focus to try it without enabling it. Import a dry take with a few seconds of room noise, normal speech and a quiet line. **Blind test** selects Adaptive and Neural Focus when both are available. Listen for the ends of quiet words before deciding.

Use **Compare in Voice Lab** to audition Rust profiles on the same take without switching the live sound. Enable effects first. **Match levels** is on by default and **Blind test** preselects the pair. The voice chat simulation follows the selected Rust profile at the time you opened the lab. To test a different profile with Opus, switch profiles and reopen the lab.

**Smart gate** uses the saved threshold as a ceiling. It can open up to 12 dB lower during quiet speech. Podcast Deep starts at −45 dB. The cable has a separate Smart Gate preference shared by presets. With DeepFilterNet3 it reads the model's local signal-to-noise estimate every 10 ms. It keeps sensitivity across short pauses and checks uncertain sounds for persistence before opening. The first part of a soft sound can still fade in slowly in a noisy room. Leave Smart gate off for the existing ReaGate sound. **Protected mode** holds edits until Apply and pauses automatic reloads on either engine. Mute remains available. Both switches are optional and saved independently of presets.

The DSP uses 480-sample blocks and aligns effects to 1,890 samples for smooth switching. The fixed processing delay is 39.375 ms at 48 kHz. The stream submits each completed block immediately. Partial packets can leave up to 479 samples waiting for the next packet. The device queues, virtual cable and Discord add latency. With two 10 ms device periods, a stable bridge can gradually lower its queue target from 22.5 to 20.5 ms after ten clean seconds. Low playback headroom, a queue fault or a discontinuity restores the full safety margin. Only matched 10 ms devices can gradually reclaim the 2 ms after 60 clean seconds. Muted time does not count. Changes warm up for 120 ms and crossfade over 30 ms. Racks exceeding the alignment budget need fewer lookahead effects. Only supported installed plugin builds are accepted.

**Cable signal** indicates a recent write to CABLE Input containing a peak at or above −60 dBFS. **Cable quiet** means Windows accepted writes without a recent signal at that level. These confirm the local output only. A background noise can trigger the indicator, and Discord may use a different input or suppress the sound. A missing report clears confirmation after one second. Status updates every 400 ms while the window is visible. The local delay estimate combines DSP, partial block and queued frames, excluding microphone hardware, the network and Discord. Audio CPU shows one thread as a percentage of one core over a roughly two-second interval.

**Voice health** charts 30 seconds of local delay and audio CPU using half-second peaks. Amber marks low playback headroom. Red marks a signal or processing warning. A gap in the line indicates missing measurements. Stale reports hide the chart. Each worker starts a fresh trace. No samples or volume history are retained.

The Windows playback queue can reserve up to 10 ms of additional audio after repeated late callbacks with low padding, or immediately after starvation, subject to driver capacity. After 12 stable seconds the extra target falls by 1 ms per second. This is separate from the existing internal clock correction. An audio stall longer than one second ends the old stream before it can replay buffered speech. After a long watchdog pause, both device IDs are checked again before recovery. A changed route or exhausted retry budget stops the session.

For a match, start Rust Live and select **Start game check** in Settings. Minimize the window, play normally and choose **Finish game check** afterwards. No extra load or recording is involved. The check counts warnings and cable activity from native reports during the interval, including a recovery, even in the tray. It keeps the last result in memory until a new game check, a new Rust Live session or Quit. Stopping the engine ends the check. Peak CPU reflects sampled two-second windows, so the first window may partly precede the check. Click **Copy session report** to include the check in the counters you copy.

**Signal check** counts microphone gaps, underruns and overruns. It flags short silences, repeated audio, crackle bursts and clipping in the processed signal. These are estimates. Intentional silence or sustained notes can trigger warnings. **Last session** keeps counters in memory after you stop Rust Live. **Recent events** shows the last 12 warning reports in local time, including device interruptions and engine restarts. **Copy session report** copies counts, timings and recent warnings when you press it. It leaves out audio, path names, device names and logs. Starting a new session or quitting clears the in-app history. A copied report remains in the system clipboard until you replace or clear it.

Rust Live numbers mute requests and confirms them from the audio thread. A rapid off/on cycle flushes pending voice even if the audio thread sees both actions together. Previously submitted audio can still play through the device buffer. The cable switch affects only Rust Live’s voice feed. Mute the call itself when privacy matters.

The device clocks can run at slightly different rates. Rust Live uses a 24-tap windowed sinc interpolator to correct the timing with audio already in the queue. It uses two adjacent samples at stream boundaries where full interpolation would require unavailable data. The rate correction readout shows the adjustment applied by the engine in parts per million.

The engine adjusts queue depth for jitter and corrects device clock drift. It waits up to 15 seconds for the same disconnected endpoints, requires fresh writes to confirm recovery, and limits repeated process retries. A stalled renderer is detected even if status reports continue. A failed mute confirmation, rejected edit interrupted by device loss or uncertain shutdown prevents automatic reopening. A different device ID requires a manual start.

### Preview and performance

In **Settings → Virtual cable**, mute your call in Discord, keep the cable feed running and choose **Discord input preview → Record 8 s**. Grant microphone permission for this site in Chrome or Edge if needed. The preview accepts a single named VB-Audio CABLE Output and includes any soundboard clips sent there. Choose your headphones and press **Play**. The take stays in browser memory and is discarded when you leave Settings or hide the page. This is the local input before Discord applies its own processing. Remote call quality also depends on the network and receiving device.

### Compare received audio

1. With permission, record the same spoken passage on your local cable and the listener's device. Keep other voices and music out. Use clips of 2 to 20 seconds each, up to 12 MB. WAV works well.
2. Open **Settings → Virtual cable → Compare received audio**. Load the local clip, or use **Use for comparison** after an eight-second cable preview. Add the listener's recording. Importing files does not require a live session or open your microphone.
3. Choose physical headphones and press **Play**. Switch between **Local** and **Received** at the same position. Playback attenuates the louder clip to match typical speech. The reported change is before matching.
4. Check any highlighted dips by ear. Use **Listen to** to choose a gap. Play **Local** and **Received** to hear the same passage with up to 650 ms on either side. Select **Full comparison** to replay both tracks from the start. The app aligns energy patterns in 20 ms steps, rejects ambiguous matches and marks sustained drops of at least 80 ms. File offsets do not measure network delay. Gain, filters, codecs and recording conditions can all affect the difference. The app cannot confirm the origin of an uploaded clip or attribute a dip to packet loss.
5. Closing the panel, leaving Settings or hiding the page clears both clips. Audio is processed in the local page and never sent to a server.

### Performance checks

The paced CPU test requests the same Windows audio scheduling class as the live stream. It separates late finishes with work under the block budget from processing times over 10 ms. Missed deadlines in this offline test do not by themselves establish audible dropouts.

With Rust Live and Monitor stopped, open **Performance tests**. Apply or revert edits first. The four built-in tests use generated audio.

- **Run 30-minute test** processes 180,000 consecutive blocks of generated audio with up to four load threads. Cancel in Diagnostics. This test leaves the microphone and cable closed. A missed deadline is a timing warning, not proof of an audible dropout.
- **Run 2-minute test** uses 60 seconds at normal CPU load and another 60 with up to 16 load threads. This is an offline CPU benchmark. Run it outside a match.
- **Run CPU stress test** runs the DSP on a 10 ms schedule for eight seconds, then repeats under load. This test leaves devices closed.
- **Test device timing** uses the selected mic and CABLE Input clocks for two eight-second passes. It discards incoming audio without reading the samples and outputs silence. The final queue is a snapshot of buffered time. A late write can occur without a dropout when the buffer has enough audio left.
- **Compare renderers** times the offline Voice Lab and Rust renderers using the original gate. This excludes the live Equalizer APO capture chain and Discord.

For a repeatable local comparison with your own dry mono 48 kHz float32 or PCM16 WAV, run `python tools/compare_engines.py --wav dry.wav --settings settings.json --runs 5 --stress 17` from the app folder. The optional stress duration is per pass. The report contains metrics only.

## Auto level and presets

**Auto level** listens to 3 seconds of your room and 6 seconds of your voice with the effects off. It then
suggests gain targeting -22 dBFS, with 3 dB of headroom for the measured peak and a +24 dB boost limit. The gate recommendation considers the measured room and speech levels. A stronger noise filter is optional and stays unchecked by default.
The measurement and recommendation can differ from your applied gain. Click Preview settings to listen and Apply to keep your edits. Measure again if you change the interface gain or your distance.

The built-in presets (Podcast Deep, Broadcast Clear, Radio Host, Gaming Chat, Meeting, Natural) are tuned
for a voice at that level and measured, through Equalizer APO's own engine, to come out at the same
loudness (-17 LUFS within 0.2 LU on speech with a quiet and a shouted passage; `python tools/balance.py`).
The built-in presets normally keep your input gain and gate threshold. A saved preset or a fixed-level comparison preset can include different levels. Use Compare to see the actual values before previewing. Live mute and Guitar input switches stay as set.

## Tips

- Leave the Windows recording level at 100% and turn off "automatically adjust microphone" in Discord.
- Distance to the mic changes everything: a dynamic mic at 30 cm sounds thin, at 5-10 cm full and deep.
- **Settings → Headphones** selects the playback device and listening volume. Disable Direct Monitor on the interface if you hear an extra dry copy.
  - **Preview mix** runs your Rust profile locally when Windows processing is disconnected and Rust Live is off. Only the selected headphones receive the mix. The physical mic remains raw. Stop the preview before starting Rust Live.
  - **Monitor cable** listens to the actual CABLE Output recording endpoint during Rust Live, before Discord processing. Other audio sent to the cable is included. Stopping Rust Live stops this monitor.
  - Both Rust monitoring options require explicit 48 kHz headphones and stop on a route change. They never fall back to speakers or the raw mic.
  - **Monitor mic** plays the Windows input when Equalizer APO is connected. This mode supports the Windows default output and can follow changes to that default.
- **Meter** starts/stops the live input meter and EQ spectrum. **Test** records five seconds, plays them
  back on the selected output and reports the level. With a specific output selected, the test
  stops if the browser cannot identify that output. Choose **Follow Windows default** to follow
  the system output. Known cable and loopback outputs are blocked for monitoring and test playback. Pick explicit headphones for a fixed route. If a browser hides the device names, it may follow a recognized Windows default or ask you to choose a verifiable output. Test and Auto level release the microphone unless Meter was already on.
- Edits are live previews. **Apply** (Ctrl+S) saves them; **Revert** restores your last applied sound.
  **Ctrl+Z / Ctrl+Y** undo and redo an edit, **Ctrl+M** mutes, **Ctrl+B** is A/B. Double-click resets a control.
- **Settings → Mute from anywhere** sets a shortcut that works in every app (needs the tray icon).
- **Settings → Backup** saves the applied sound and presets to a file. When restoring, review the mix, new presets and matching names separately. Imported presets save immediately. Existing names are protected by default. Choose **Replace** only if you want to overwrite those presets. **Revert** affects the previewed mix only.
- Use **Update** to replace a saved sound or **Rename** to give it a new name. The confirmation after **Update** or **Delete** offers **Undo**. A newly saved preset needs an unused name.
  In a narrow window, open **Presets** at the top of Mic or Guitar to see your sounds.
- **Settings → Microphone → Disconnect** is the off-switch: it takes Mic Control out of Equalizer APO's
  config (your own lines stay), so every app gets the untouched mic until you click **Reconnect**.

## Built to be left alone

- Starting the app writes nothing to Equalizer APO's folder when nothing changed, so opening it (or it
  starting with Windows) never interrupts your sound.
- Changed settings are flushed to disk before replacing `settings.json`. A failed backup is retried automatically.
  If the primary file is damaged, Mic Control checks `settings.backup.json` and then the last intact daily copy.
  **Settings → Backup → Daily copies** opens two weeks of copies you can also restore manually.
  Automatic recovery starts with both mixer channels muted, even when the backup was saved unmuted.
  Review the recovered mix before unmuting. If several inputs match, choose one in Settings.
  Windows processing must be connected for software mute to apply. Mute yourself in your call before
  switching inputs. The previous input loses its Mic Control mute when processing moves to a different mic.
- If two windows edit the same mix, Studio checks which preview is active before Apply. Review the
  conflict before retrying. Mute and the guitar switches keep their current positions.
- A mic that comes back under a new Windows id (driver reinstall, another USB port) is followed by name.
- Only one engine runs at a time; a second start just brings the window back. If the engine can't start
  (for example its port is taken), it says so in a message box and in `mic-control.log`.
- The start-with-Windows entry repairs itself when the app folder moved or Python was updated.
- Right-clicking the tray icon opens a native Windows menu using the latest available state. The menu runs separately from status updates and shortcut handling. If its window stops responding, the controller can restart the tray process while keeping the audio engine running. Closing Studio with temporary takes or quitting from the tray with a take in the desktop editor asks before discarding it.
- A tray icon that can't run (missing .NET Desktop Runtime) is tried five times, then left alone and
  reported in the window, instead of putting up a dialog every minute.
- Timers that pace retries use the monotonic clock: changing the PC's clock can't stall anything.
- Updating the app while it runs is safe: the engine waits until its files have been unchanged for 5 seconds,
  then starts the new code in a throwaway process on a copy of your settings (`server.py --selfcheck`).
  If the check fails, the running version keeps going and the window says why. Automatic updates wait
  for unsaved edits, recordings, active chat routes, Player work and live previews to finish.

## Sound modes

Like a TV's sound modes, for your headphones and speakers, in every app (browsers, Discord, players,
games). Pick one on the **Sound modes** page, from the status bar, or from the tray's *Sound mode* menu.
They only change jumps in loudness, never the tone, and stay on with the window closed.

| Mode | For | Measured (through Equalizer APO's own engine) |
|---|---|---|
| Off | The original sound | Untouched |
| Movie | Films and series | Rogue One / Nocturne: loudest moments 12-14.5 dB -> 4.7-6.7 dB above the scene; voices move 0.5-0.6 dB (1.1 in a whisper-quiet scene) |
| Night | Late, low volume | Same scenes: loudest moments -> 3.7-5.5 dB; loudness range up to 17.6 -> 5.6 LU |
| Game | GTA, open worlds | GTA V / CS2 / RUST / FiveM captures: quiet sounds 4-9 dB closer to the loud ones, punch kept |
| Competitive | Shooters | Same captures: footsteps and quiet sounds 9-15 dB closer to gunfire |
| Voice | Discord, calls, streams | Quiet speech 14 dB closer; gap between speakers 16 dB -> 5 dB |
| Music | Music | 11 songs (1970s-2026): pumping 0.2-0.4 dB, crest factor kept or higher, tone within 0.4 dB |

How they work: a slow leveler (Cockos ReaComp: 1 s RMS window, detector high-passed at 200 Hz, 500 ms
attack, 3 s release, no delay) first brings quiet and loud sources to a common dialogue level, so a Blu-ray
mix and a streaming mix both come out right, without reacting to single words. TDR Kotelnikov then only
compresses what is far above dialogue (the "null band" idea behind Dolby's night mode) and carries the
makeup gain, and LoudMax ends every mode with a -1 dBTP ceiling. 5 ms of delay (Voice 9 ms), about 4% of
one CPU core (Voice 8%).

Checked on 22 real recordings (132 renders: worst true peak -1.0 dBTP, no NaN, no dropouts), 84 hostile
inputs inside Equalizer APO (full-scale square, +6 dBFS overs, impulses, DC, 44.1/48/96 kHz, mono, 5.1:
0 problems), steady pink noise (every audible 1/3 octave within 0.15 dB in every mode, so no EQ), and 120
live mode switches on a real output while audio played (Windows audio never crashed, no memory growth).

**Setup:** in Equalizer APO's *Device Selector*, tick your headphones/speakers under **Playback
devices**, OK, restart the PC once. Leave the output you use for Monitor unticked. Stereo outputs only:
a surround output (a TV over HDMI set to 5.1) is skipped and plays untouched.

### Sound Modes Player

Open **Compare in the player** from Sound modes. Press `1` through `7` to select a version, then `A` to compare the last two at the same time position. The player keeps a bounded set of decoded versions. Loading a new version can take a moment. The current version continues playing while it loads.

Drag across the loudness graph or use `I` and `O` to mark a passage. Press `R` to loop it. **Match loudness** is on by default. The player limits positive gain to 12 dB and the measured peak headroom. The level display indicates when a full match is unavailable. **Blind test** hides the names. The graph shows short-term loudness for the original and selected version. Live processing pauses during playback so effects are applied only once.

Use **Rename** to label a clip without changing its source. You can cancel an import or retry
a failed load. When two players are open, live processing resumes after the last one stops.
Existing audio stays in place until its replacement finishes rendering. Updates use the saved original FLAC even if the source file has been replaced. The player checks format, duration, decode status and frame count. New imports also keep a checksum of the decoded cut for recovery if the original FLAC goes missing. Older clips without a checksum can only verify the timing and decode in that case. A stalled render times out so the next clip can run.

Clips are cut with ffmpeg (downmixed to stereo, Dolby's own night mode off) and rendered in a child process
through the same plugin DLLs and settings Equalizer APO uses; they're kept in `player/` (not in git).

The modes load their own renamed plugin copies (`config\MicControl\sound\SoundModes-*.dll`), so if one
ever crashes Windows audio, the crash guard switches the sound mode off and never touches your mic.

## Soundboard

Choose **Edit** on a pad to adjust the waveform selection. Drag a handle or use the arrow keys to move it in 10 ms steps. Hold Shift for 1 ms steps. **Trim silence** suggests the audible region, and **Undo trim** recovers the previous selection. These edits leave the source audio intact. Numeric controls remain available when a waveform cannot be decoded.


The large pads start in **Listen here** mode (private preview). Switch to **Send to chat**
after enabling **Voice-chat setup**. Click a pad again to stop; **Escape** or the red
**Stop all** button stops every clip and cancels queued pad triggers.

Turn on **Hear sent sounds** and choose your headphones under **Hear through** to hear
each clip while sending it to Discord or your game. This also works with global hotkeys.
The headphone copy follows the clip's effects and loop setting. Pressing Send again,
Stop, or disabling chat output stops both copies. Your microphone is not played back.
Enabling this option or changing headphones takes effect on the next sound; disabling
it stops headphone copies immediately without stopping chat playback. The choice is saved.
If headphones disconnect, sending continues and the app reports the playback problem.

- **Reaction pack** adds six original synthesized sounds: Air horn, Fail slide, Censor beep,
  Level up, Crickets and Suspense. Adding it again does not duplicate existing pack sounds.
- Drop several audio files onto the board or choose **Add sounds**. A bad file does not stop
  the rest of the batch; failures are listed by filename.
- Search, star favorites, or use **Random** to play from the currently visible sounds.
- With the soundboard open, **1–9** play the visible pads in the selected mode. Typing in
  fields does not trigger sounds. Global Ctrl+Alt shortcuts always send to chat.
- Clip edits show **Saving / Saved / Not saved**. Failed recording saves can be retried;
  **Discard capture** releases an unusable capture while retaining its original file.

Open **Soundboard** in the sidebar. Import WAV, MP3, M4A, AAC, FLAC, AIFF or WMA
(supported Windows codecs, maximum 25 MB / 2 minutes per file), or **Record audio** from
the output where you hear people. **Stop & save clip** adds the recording to the board.
Capture includes everything playing on that output; it does not separate individual voices.
Recording stops at two minutes; press **Stop & save clip** to keep it. A silent output may
produce no usable samples. Original imported and captured files stay in `soundboard-data/`.
If the app closes before you save, reopen Soundboard to save or discard the pending file.
The helper updates the WAV header once a second so an interrupted recording can retain a playable portion.
Restarting never resumes recording. An interrupted file may still be incomplete or unreadable.

- Select **Edit** on a pad to rename, trim, enable **Loop**, or assign Ctrl+Alt+1–9.
- **Preview** plays on your listening device. **Send** plays into the configured voice-chat output.
- A second press toggles that pad off; **Stop all sounds** or Ctrl+Alt+0 stops clips immediately.
- Pitch (without speed changes), robot, echo, reverb, distortion, telephone filtering and volume
  change live during playback, including loops. Effects are saved per clip; original audio is retained.
- **Also apply these live effects to my outgoing mic** affects the microphone in the virtual mix.
  Selecting another clip or restarting the output resets this additional mic effect rack.
- Enable **Global hotkeys** for shortcuts outside the window. Mic Control must remain running
  (the tray is fine). Voice-chat output must be enabled for hotkeys to send clips.

For voice chat, choose a virtual playback endpoint. A fresh connection defaults to **Connect clips only**. To send voice too, select **Include my microphone** and **Connect mic + clips**. Only the processed input chosen in Settings is available. Disconnect the route before changing that input. If Mic Control detects a lost processing connection, it tries to disconnect the outgoing mic. Mute in your call if you need immediate silence. Muting the mic leaves sent clips audible.
Use **Disconnect chat** to release the soundboard route and stop sending the live microphone through it. Switch your call back to the physical input if you want to keep talking.
Disconnect chat before disconnecting Windows processing. When processing is disconnected, you can still use clips-only output.

Select the matching virtual **recording** endpoint in Discord/FiveM/your game. For example,
VB-CABLE playback is **CABLE Input**, and the input selected in Discord is **CABLE Output**.
The physical microphone keeps its existing Equalizer APO processing. Routing is off after a restart
and never changes Windows defaults automatically. Capture can run while your microphone stays live:
choose your listening headphones as the capture source, separate from the outgoing virtual cable.
Use headphones for preview.

The native helper uses NAudio 2.2.1 (MIT; license in `soundboard/lib/NAudio-LICENSE.txt`).
Build offline with `dotnet publish soundboard/Soundboard.csproj -c Release -o soundboard/bin`.
Run DSP checks with `soundboard/bin/MicSoundboard.exe --selftest`, and library/API checks with
`python -m unittest discover -s tools -p test_soundboard.py -v`.

## Plugins

The plugins are free, but most may **not** be redistributed, so they aren't in this repo.
`setup.bat` downloads the full rack via `tools/get_plugins.py`. Use `setup.bat -Core` for a smaller installation.
New plugin downloads must match the tested SHA-256. Plugin installers are unpacked, not run.

| Plugin | Maker | Used for |
|---|---|---|
| DeepFilterNet3 | Hendrik Schröter (MIT) | 48 kHz speech enhancement |
| RNNoise 1.21 | werman (GPL-3) | AI noise suppression |
| TDR Nova / Kotelnikov / VOS SlickEQ | Tokyo Dawn Labs | de-esser, compressor, warmth |
| LoudMax 1.47 | Thomas Mundt | limiter |
| ReaGate / ReaComp (ReaPlugs 2.36) | Cockos | noise gate, guitar sustain |
| Valhalla Supermassive | Valhalla DSP | reverb / delay |
| Dragonfly Hall / Plate / Room / Early | Michael Willis (GPL-3) | reverbs |
| Graillon 3 Free | Auburn Sounds | voice FX |
| TSE 808 | TSE Audio | guitar drive |

All plugins belong to their makers and are used under their own licenses.
Fonts: Lexend, SIL Open Font License (`fonts/OFL.txt`).

## Offline checks

To compare Smart Gate builds, add `--baseline path/to/the/previous/MicDeepGate3.dll` to the stress test below. Use a trusted build. The test compares every output sample and reports processing time per block. A generated signal keeps the test independent of personal recordings.

Run `python tools/direct_stress.py --reference .voice-reference --seconds 40 --workers 6` to compare a 40-second sequence of 10 ms blocks with and without CPU load. Omit `--reference .voice-reference` for a generated signal. This measures plugin execution and checks sample equality under load. It excludes Windows EQ, drivers, headphone playback and network delivery. The test runs offline as fast as the processor allows.

### Personal voice reference

With DeepFilterNet3 and Smart gate enabled, `python tools/test_voice_reference.py --enroll dry.wav settings.json` creates a private `.voice-reference` directory. Use a 48 kHz mono take of 2 to 20 seconds with pauses, normal and quiet speech. It stores dry and processed float samples plus a frozen mix on this PC, excluded from Git. Move the directory aside to disable or replace the check. No device is opened.

Run `python tools/compare_protection.py` to check the enrolled take at −15 and −18 dB input and to measure four synthetic click patterns. Supply `--baseline PATH` to compare a second known build. The test renders the same speech with and without added transients and reports the residual energy in dB relative to clean speech. More negative values mean less change. The test does not measure a physical keyboard or a Discord call.

Run `python tools/test_voice_reference.py` to compare an engine against that reference. The Windows test suite and `native/build.ps1` run the check automatically on this PC. The build tests the candidate before replacing the installed worker. A failing comparison leaves the installed worker intact. Results use 50 ms RMS windows above −50 dBFS with the same gate disabled as a control. A drop over 6 dB at normal or reduced input (−6 dB), clipping, invalid samples or relative waveform error above −35 dB against the saved render fails the check. These measurements flag regressions. They cannot establish intelligibility or predict a real call.

### Test suite

Run `python -m unittest discover -s tools -p "test*.py"` for the full Windows regression suite.
For browser checks, install Playwright for Node.js with Chromium, then run the following from
the repository root.

```console
node tools/run_ui_checks.js
node tools/player_smoke.js
node tools/soundboard_state_smoke.js
```

The first command starts an isolated server on port 47827 with temporary settings, simulated
devices and muted Chromium. It checks all six pages at 13 window sizes, exercises the mic
and soundboard, and saves screenshots under `output/ui-checks/output/`. It expects the supplied
native helpers and the plugins installed by `setup.bat`. The two standalone suites mock the API. The mixer checks include a synthetic input, a complete Auto level cycle, tuner and meter ownership, snapshot recall, duplicated mic and guitar presets, selection after reload, interrupted edits, a failed preview and an unavailable engine.

For additional offline diagnostics run the following from the repository root.

```console
node tools/test_voice_analysis.js
node tools/test_call_check.js
python tools/test_voice_render.py --benchmark
node tools/test_meter.js
node tools/test_meter_browser.js
node tools/test_tuner.js
node tools/test_tuner_ui.js
python tools/test_engine_performance.py --benchmark
python tools/test_player.py --benchmark
python tools/test_player.py --render-test
monitor/bin/MicMonitor.exe --selftest
monitor/bin/MicMonitor.exe --benchmark
soundboard/bin/MicSoundboard.exe --selftest
tray/bin/MicTray.exe --selftest
python tools/tray_smoke.py tray/bin/MicTray.exe --check-recovery
tray/bin/MicTray.exe --menu-status
```

The tray check creates a private Windows desktop and exercises real popup menus with simulated status updates. It tests right-click bursts, switching between the title and the tray callback, focus loss, submenus, keyboard selection and dismissal. The optional recovery checks deliberately stall the test tray and verify that it exits for replacement. They leave the live icon and Windows desktop alone.

To diagnose a missed click on the installed app, read the JSON from **--menu-status** with stdout redirected before and after a right-click. This command only reads the running tray's session counters. **explorer** tracks notification area right-clicks. **desktop** tracks the title and Mini buttons. Compare the same process ID. **inputs** counts presses, **requests** counts popup sessions after combining rapid clicks, **shown** counts the first Windows idle message in each menu, and **closed** counts returned sessions. **lastMs** measures from receipt in the tray to that first idle message. A dismissal before idle may increment only **closed**. The counters reset on tray exit and contain no audio or user settings.

The render check needs FFmpeg and installed plugins. Benchmarks exercise individual components with simulated devices or generated audio. Measure end-to-end latency separately on the target interface.

## For developers

- `live_engine.py` supervises `native/bin/MicLive.exe`. The Rust process owns WASAPI, buffering and DSP. Its control pipes carry settings and diagnostic counters. The live path keeps all audio inside the native worker. The separate `--render` mode accepts an offline take. `--simulate` exercises stream updates with a generated tone and no devices.
- Rebuild with `.\native\build.ps1` on a Windows x64 MSVC Rust toolchain with edition 2024 support. Add `-Offline` when Cargo dependencies are cached and `-WithPlugins` for all installed VST integration tests. Run `python tools/test_native_live.py` for the server, recovery and native process tests.

- `voice-lab.js`, `voice-capture.js` and `voice-worker.js` manage the reference, audio-thread capture and worker-based analysis and Opus encoding. `voice-analysis.js` is dependency-free.
- `native/build.ps1` builds Rust Live and the mono VST2 adapters `plugins/MicDeepFilter3.dll` and `plugins/MicDeepGate3.dll`. The latter uses the same 480-sample frames for DeepFilterNet3 and Smart Gate. Both versions take 30 ms plus 10 ms for arbitrary host packet sizes. They use identical weights and require no network or external inference runtime. For a model rebuild see `tools/pack_df3.py`, the [upstream DeepFilterNet project](https://github.com/Rikorose/DeepFilterNet) and `native/DeepFilterNet-LICENSE-MIT.txt`.
- Rust Live embeds `native/src/focus.bin` at build time. Normal builds use the checked-in weights. For model development only, `python tools/train_focus.py` generates synthetic examples with NumPy and replaces the weights. Rebuild Rust Live and run the audio checks before using a new model.
- `voice_render.py` runs the installed VSTs in an isolated, timeout-bounded child process. The standard system route uses Equalizer APO. Rust Live has its own VST host. The optional Windows x64 Rust library `voice/bin/VoiceCore.dll` accelerates gain and EQ in offline comparisons. Without it the renderer uses Python. Rebuild with `.\voice\build.ps1` using the x64 Windows MSVC Rust toolchain with edition 2024 support. No external crates are needed.

- `server.py`: the engine (local web server on port 47820, writes Equalizer APO's config, runs the monitor and tray)
- `chain.py`: settings and the Equalizer APO config it generates
- `index.html`, `studio.js` and `studio.css` contain the mixer and editing controls. `workspace.js` and `workspace.css` handle Home, preset comparison and tabs. `guide.js` and `guide.css` handle shortcuts, setup navigation, restore review and Help.
- `meter-engine.js` and `meter-worklet.js` measure the input in 20 ms windows. `tuner-worker.js` runs pitch detection off the UI thread.
- `monitor/`, `tray/`: the native monitor and tray icon (.NET 9; `dotnet publish -c Release -o bin`)
- `tools/selftest.py`, `tools/stresstest.py`: tests through Equalizer APO's own engine (`Benchmark.exe`).
  The config under test only reaches the Benchmark device (`tools/apobench.py`): your mic keeps its
  processing while they run, the Sound modes pause, and `config.txt` is restored afterwards.
- `tools/balance.py`: measures every built-in preset on speech through the real engine (`--fit` prints
  the makeup that puts each one on target, `--check` fails when one drifts more than 1 LU).
- `python -m unittest discover -s tools -p test_regressions.py -v`: regression checks for settings recovery
  and backup, effect IDs, persistence, routing state, API validation, the single-instance lock and the
  watchdog. These use temporary folders and do not touch the live microphone.
- Only one engine runs per port (a named mutex plus an exclusive socket). `settings.backup.json` is the
  last successfully backed-up settings file and is used automatically when `settings.json` is damaged.
- For an isolated UI test, set `MICCONTROL_HOME` and `MICCONTROL_APO_CONFIG` to temporary folders, then run `python server.py --no-window --no-tray --port 47827`.
- With that server open in a Playwright CLI session: `playwright-cli run-code --filename tools/ui_smoke.js` checks layouts, saving, failed/delayed requests, tray state and keyboard access. `tools/audio_smoke.js` checks the meter and recording with synthetic audio, including missing-device and playback errors.
- Soundboard UI checks: `tools/soundboard_smoke.js` and `tools/soundboard_easy_smoke.js` run
  against isolated port 47827. The latter uses `output/soundboard-tone.wav` (valid audio),
  `output/soundboard-broken.wav` (invalid audio) and `output/soundboard-wrong.txt` (unsupported format).
  `tools/soundboard_audio_check.py` verifies synthetic playback, live pitch, capture and stop
  through the installed VB-CABLE / AudioRelay devices without recording a physical mic.
