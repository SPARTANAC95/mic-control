//! Endpoint-pinned, shared mode WASAPI bridge. One MMCSS thread owns both clients,
//! the DSP and the queue. No cross-thread audio locks, per-packet allocation, or
//! device fallbacks. The control thread owns the two stop/mute flags.
use std::{
    ptr, slice,
    sync::atomic::{AtomicBool, AtomicU64, Ordering},
    time::{Duration, Instant},
};
use windows::{
    Win32::{
        Foundation::{CloseHandle, HANDLE, PROPERTYKEY, WAIT_FAILED, WAIT_TIMEOUT},
        Media::Audio::*,
        System::{
            Com::{
                CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoTaskMemFree,
                CoUninitialize, STGM_READ,
                StructuredStorage::{PropVariantClear, PropVariantToString},
            },
            Threading::{
                AvRevertMmThreadCharacteristics, AvSetMmThreadCharacteristicsW, CreateEventW,
                WaitForMultipleObjects,
            },
        },
    },
    core::{GUID, PCWSTR, w},
};

const RATE: usize = 48_000;
const MS: usize = RATE / 1_000;
const FADE: usize = 4 * MS;
const MAX_PACKET: usize = 2_048;
const CAPACITY: usize = 16_384;
const MAX_PERIOD: usize = 40 * MS;
const STALL: Duration = Duration::from_millis(1_000);

fn ms(frames: usize) -> f32 {
    frames as f32 / MS as f32
}

#[derive(Clone, Copy, Default, Debug, serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Stats {
    // Successful writes only. A packet can carry signal without containing speech.
    pub cable_frames: u64,
    pub signal_packets: u64,
    pub mic_glitches: u64,
    pub underruns: u64,
    pub render_starves: u64,
    pub low_padding: u64,
    pub render_reserve_ms: f32,
    pub max_write_gap_ms: f32,
    pub overruns: u64,
    pub missing_frames: u64,
    pub invalid_frames: u64,
    pub clipped_frames: u64,
    pub resample_clips: u64,
    pub clicks: u64,
    pub dropouts: u64,
    pub repeats: u64,
    pub crackles: u64,
    pub clip_runs: u64,
    pub resyncs: u64,
    pub late: u64,
    pub queue_ms: f32,
    pub target_ms: f32,
    pub buffer_ms: f32,
    pub transfer_ms: f32,
    pub mic_period_ms: f32,
    pub output_period_ms: f32,
    pub peak: f32,
    pub rms: f32,
    pub drift_ppm: f32,
    pub rebuffering: bool,
    #[serde(skip)]
    pub mute_applied: bool,
    pub mute_revision: u32,
    pub pro_audio: bool,
}

#[derive(Clone, Copy)]
enum Route {
    Left,
    Right,
    Mix,
}

impl Route {
    fn parse(name: &str, channels: usize) -> Result<Self, String> {
        match (name, channels) {
            ("in1", 1..) => Ok(Self::Left),
            ("in2", 2..) => Ok(Self::Right),
            ("mix", 2..) => Ok(Self::Mix),
            _ => Err("The selected input does not support this channel route.".into()),
        }
    }

    fn mono(self, frame: &[f32]) -> f32 {
        match self {
            Self::Left => frame[0],
            Self::Right => frame[1],
            Self::Mix => frame[0] * 0.5 + frame[1] * 0.5,
        }
    }
}

// The device keeps playing even when Windows delays our callback. Maintain
// a bounded, separate margin there. The bridge's drift loop moves the queue
// back toward its normal level without jumping over speech to change latency.
#[derive(Default)]
struct Reserve {
    extra: usize,
    warning: Option<Instant>,
    release: Option<Instant>,
}

impl Reserve {
    fn update(
        &mut self,
        now: Instant,
        padding: usize,
        period: usize,
        room: usize,
        late: bool,
    ) -> bool {
        let pressure = late && padding <= period / 2;
        if pressure {
            if padding == 0
                || self
                    .warning
                    .is_some_and(|t| now.duration_since(t) <= Duration::from_secs(2))
            {
                self.extra = (self.extra + 5 * MS).min(room).min(10 * MS);
                self.warning = None;
            } else {
                self.warning = Some(now);
            }
            self.release = Some(now + Duration::from_secs(12));
        } else if self.release.is_some_and(|t| now >= t) {
            self.extra = self.extra.saturating_sub(MS);
            self.release = (self.extra > 0).then_some(now + Duration::from_secs(1));
        }
        pressure
    }
}

// A slow, bounded fractional read head tracks independent hardware clocks.
// Occupancy is measured before the render pull so a full-period capture packet
// doesn't cause a rate jump on every interrupt.
struct Bridge {
    data: Box<[f32]>,
    head: usize,
    len: usize,
    phase: f64,
    interpolation: crate::interpolate::Interpolator,
    correction: f64,
    base: usize,
    trim_allowed: bool,
    trim_hold: usize,
    target: usize,
    stable: usize,
    settling: usize,
    filling: bool,
    muted: bool,
    flush_dsp: usize,
    previous: f32,
    anchor: f32,
    fading: usize,
    older: f32,
    cooldown: usize,
    energy: f64,
    measured: u64,
    stats: Stats,
    detector: crate::diagnostics::Detector,
    timing_only: bool,
}

impl Bridge {
    fn new(input_period: usize, output_period: usize) -> Self {
        // Reserve another quarter input packet above two device periods.
        // Without headroom, repeated one-packet clock slips can exhaust the
        // interpolation lookahead before the drift loop has fully recovered.
        // The DSP emits 480 frames at once, even with smaller device packets.
        let batch = input_period.max(crate::dsp::BLOCK);
        let base = 2 * batch.max(output_period) + batch / 4;
        Self {
            data: vec![0.0; CAPACITY].into_boxed_slice(),
            head: 0,
            len: 0,
            phase: 0.0,
            interpolation: crate::interpolate::Interpolator::new(),
            correction: 0.0,
            base,
            // Only trim on matched 10 ms endpoints. Other packet ratios
            // require the full quarter-period reserve for clock slips.
            trim_allowed: input_period == crate::dsp::BLOCK && output_period == input_period,
            trim_hold: 0,
            target: base,
            stable: 0,
            settling: 0,
            filling: true,
            muted: false,
            flush_dsp: 0,
            previous: 0.0,
            anchor: 0.0,
            fading: FADE,
            older: 0.0,
            cooldown: 0,
            energy: 0.0,
            measured: 0,
            detector: Default::default(),
            timing_only: false,
            stats: Stats {
                mic_period_ms: ms(input_period),
                output_period_ms: ms(output_period),
                ..Stats::default()
            },
        }
    }

    fn ramp(&mut self) {
        self.detector.reset();
        self.anchor = self.previous;
        self.fading = FADE;
        self.phase = 0.0;
        self.interpolation.reset();
        self.correction = 0.0;
    }

    fn clear(&mut self) {
        self.head = 0;
        self.len = 0;
        self.filling = true;
        self.ramp();
    }

    fn mute(&mut self, on: bool) {
        if self.muted != on {
            self.muted = on;
            self.clear();
            // A short mute can be shorter than the DSP lookahead. Discard
            // everything still in flight at the transition before re-priming.
            self.flush_dsp = crate::dsp::FLUSH;
        }
    }

    // State and sequence travel in one atomic word. A rapid mute and unmute
    // may be coalesced by either pipe or callback. In that case invalidate
    // the buffered speech even though the final switch position is identical.
    fn observe_mute(&mut self, state: u64) -> bool {
        let on = state & 1 != 0;
        let revision = (state >> 1) as u32;
        if revision == self.stats.mute_revision && on == self.muted {
            return false;
        }
        self.stats.mute_revision = revision;
        if !on && !self.muted {
            self.mute(true);
        }
        self.mute(on);
        true
    }

    fn restore_margin(&mut self) {
        // Renew the conservative margin on every sign of clock pressure.
        // Count actual rendered frames, so a mute or a stall cannot earn a trim.
        self.trim_hold = 60 * RATE;
        self.stable = 0;
        self.target = self.target.max(self.base);
    }

    fn increase_target(&mut self) {
        self.restore_margin();
        if self.settling == 0 {
            self.target = (self.target + 5 * MS).min(self.base + 35 * MS);
            self.settling = RATE / 2;
        }
        self.stable = 0;
    }

    fn discontinuity(&mut self, missing: u64) {
        self.stats.mic_glitches += 1;
        self.stats.missing_frames = self.stats.missing_frames.saturating_add(missing);
        if !self.muted {
            self.increase_target();
            self.clear();
            self.flush_dsp = crate::dsp::FLUSH;
            self.stats.resyncs += 1;
        }
    }

    fn discard(&mut self, count: usize) {
        self.head = (self.head + count) % CAPACITY;
        self.len -= count;
    }

    fn enqueue(&mut self, samples: &[f32]) {
        if self.muted {
            return;
        }
        let skip = self.flush_dsp.min(samples.len());
        self.flush_dsp -= skip;
        let samples = &samples[skip..];
        // A delayed render thread must not replay seconds-old speech on recovery.
        // Bound catch-up to one block and crossfade the splice into new samples.
        let high = self.target + self.base + 25 * MS;
        if self.len + samples.len() > high {
            self.discard(
                self.len
                    .saturating_sub(self.target.saturating_sub(samples.len())),
            );
            self.restore_margin();
            self.stats.overruns += 1;
            self.stats.resyncs += 1;
            self.ramp();
        }
        for &v in samples {
            let y = if !v.is_finite() {
                self.stats.invalid_frames += 1;
                0.0
            } else {
                if v.abs() >= 1.0 {
                    self.stats.clipped_frames += 1;
                }
                v.clamp(-1.0, 1.0)
            };
            // Inspect exact samples before fractional clock correction masks repeats.
            self.detector.observe(y);
            self.data[(self.head + self.len) % CAPACITY] = y;
            self.len += 1;
        }
    }

    // WASAPI can ask for two periods before the next capture event. A full
    // refill is optional while at least one playback period remains queued.
    // Keep the interpolation neighbour and allow the maximum +0.2% read rate.
    // If even one period cannot be supplied, let next() fade and count the gap.
    fn refill(&self, goal: usize, padding: usize, period: usize) -> usize {
        let room = goal.saturating_sub(padding);
        if self.filling || self.muted {
            return room;
        }
        let safe = self.len.saturating_sub(1) * 1000 / 1002;
        room.min(safe.max(period.saturating_sub(padding)))
    }

    fn tune(&mut self, frames: usize) {
        self.settling = self.settling.saturating_sub(frames);
        if self.muted {
            return;
        }
        if self.filling {
            if self.len < self.target.max(frames + 1) {
                return;
            }
            self.ramp();
            self.filling = false;
        }
        // Grow quickly on gaps, then bleed off one millisecond of extra delay
        // per second after ten clean seconds. No block drops on normal shrink.
        self.trim_hold = self.trim_hold.saturating_sub(frames);
        self.stable += frames;
        if self.stable >= 11 * RATE {
            // A clean, matched pair can give back 2 ms via the drift
            // controller. Keep two whole periods plus interpolation room.
            // After a clock discontinuity allow a fresh trim only after
            // one uninterrupted minute with no further pressure.
            let floor = if self.trim_allowed && self.trim_hold == 0 {
                self.base - 2 * MS
            } else {
                self.base
            };
            self.target = self.target.saturating_sub(MS).max(floor);
            self.stable -= RATE;
        }
        let error = self.len as f64 - self.target as f64;
        let goal = (error / (3.0 * RATE as f64)).clamp(-0.002, 0.002);
        self.correction +=
            (goal - self.correction) * (frames as f64 / (RATE as f64 * 0.4)).min(1.0);
    }

    fn next(&mut self) -> f32 {
        if !self.filling && self.len < 2 {
            self.stats.underruns += 1;
            self.increase_target();
            self.clear();
        }
        let mut y = 0.0;
        if !self.filling {
            y = self
                .interpolation
                .sample(&self.data, self.head, self.len, self.phase);
            if y.abs() > 1.0 {
                self.stats.resample_clips += 1;
                y = y.clamp(-1., 1.);
            }
            self.phase += 1.0 + self.correction;
            let advance = self.phase as usize;
            self.phase -= advance as f64;
            self.interpolation.advanced(advance);
            self.discard(advance);
        }
        if self.fading != 0 {
            y += (self.anchor - y) * (self.fading as f32 / FADE as f32);
            self.fading -= 1;
        }
        // A possible click: a large isolated impulse with similar quiet neighbours.
        // This is a diagnostic, never an excuse to remove speech samples.
        if self.cooldown == 0
            && (self.previous - y).abs() > 0.32
            && (self.older - y).abs() < 0.04
            && y.abs() < 0.12
        {
            self.stats.clicks += 1;
            self.cooldown = 5 * MS;
        }
        self.cooldown = self.cooldown.saturating_sub(1);
        self.older = self.previous;
        self.previous = y;
        self.stats.peak = self.stats.peak.max(y.abs());
        self.energy += f64::from(y) * f64::from(y);
        self.measured += 1;
        y
    }

    fn output(&mut self, buf: &mut [f32], channels: usize) -> bool {
        let mut signal = false;
        self.tune(buf.len() / channels);
        for frame in buf.chunks_exact_mut(channels) {
            let processed = self.next();
            // -60 dBFS. Ignore mute ramps, startup silence and recovery tails.
            signal |= !self.muted && !self.filling && processed.abs() >= 0.001;
            // A timing probe drains the real queue but never copies its test
            // signal to driver memory. ReleaseBuffer also marks it silent.
            frame.fill(if self.timing_only { 0. } else { processed });
        }
        signal
    }

    fn submitted(&mut self, frames: usize, signal: bool) {
        if !self.timing_only {
            self.stats.cable_frames += frames as u64;
            self.stats.signal_packets += u64::from(signal);
        }
    }

    fn status(&mut self, hardware_queue: usize) -> Stats {
        let counts = self.detector.counts();
        self.stats.dropouts = counts.dropouts;
        self.stats.repeats = counts.repeats;
        self.stats.crackles = counts.crackles;
        self.stats.clip_runs = counts.clip_runs;
        self.stats.queue_ms = ms(self.len);
        self.stats.target_ms = ms(self.target);
        self.stats.transfer_ms = ms(self.len + hardware_queue);
        self.stats.drift_ppm = (self.correction * 1e6) as f32;
        self.stats.rms = (self.energy / self.measured.max(1) as f64).sqrt() as f32;
        self.stats.mute_applied = self.muted;
        self.stats.rebuffering = self.filling && !self.muted;
        let result = self.stats;
        self.measured = 0;
        self.energy = 0.0;
        self.stats.peak = 0.0;
        result
    }
}

fn endpoint_id(guid: &str, capture: bool) -> Result<String, String> {
    if guid.len() != 38
        || !guid.bytes().enumerate().all(|(i, c)| match i {
            0 => c == b'{',
            37 => c == b'}',
            9 | 14 | 19 | 24 => c == b'-',
            _ => c.is_ascii_hexdigit(),
        })
    {
        return Err("Select an explicit Windows audio endpoint.".into());
    }
    let flow = if capture { 1 } else { 0 };
    Ok(format!(
        "{{0.0.{flow}.00000000}}.{}",
        guid.to_ascii_lowercase()
    ))
}

fn is_cable(adapter: &str) -> bool {
    // Windows may prefix a reinstalled adapter with "2- ".
    let device = match adapter.split_once('-') {
        Some((n, text)) if !n.is_empty() && n.bytes().all(|x| x.is_ascii_digit()) => {
            text.trim_start()
        }
        _ => adapter,
    };
    device.eq_ignore_ascii_case("VB-Audio Virtual Cable")
}

fn cable_input(name: &str, adapter: &str) -> bool {
    is_cable(adapter) && name.eq_ignore_ascii_case("CABLE Input")
}

// Private monitoring has a separate destination. A normal live session
// and the timing check still require the exact VB-CABLE playback endpoint.
pub enum Output<'a> {
    Cable(&'a str),
    Headphones(&'a str),
}

fn headphones(name: &str, adapter: &str) -> bool {
    let name = name.to_ascii_lowercase();
    let adapter = adapter.to_ascii_lowercase();
    if [
        "virtual",
        "cable",
        "voicemeeter",
        "loopback",
        "stereo mix",
        "sonar",
        "audio relay",
        "vb-audio",
    ]
    .iter()
    .any(|word| name.contains(word) || adapter.contains(word))
    {
        return false;
    }
    matches!(
        name.as_str(),
        "headphones" | "headset" | "earphones" | "earbuds"
    ) || (name == "speakers"
        && matches!(
            adapter.as_str(),
            "chat-audeze maxwell"
                | "game-audeze maxwell"
                | "usb-audeze maxwell game"
                | "usb-audeze maxwell chat"
        ))
}

fn property(device: &IMMDevice, fmtid: u128, pid: u32) -> Result<String, String> {
    let key = PROPERTYKEY {
        fmtid: GUID::from_u128(fmtid),
        pid,
    };
    let mut chars = [0u16; 512];
    // SAFETY: the property store returns an owned PROPVARIANT, cleared exactly
    // once, even for properties that cannot be represented as a UTF-16 string.
    unsafe {
        let store = device.OpenPropertyStore(STGM_READ).map_err(os_error)?;
        let mut value = store.GetValue(&key).map_err(os_error)?;
        let result = PropVariantToString(&value, &mut chars);
        PropVariantClear(&mut value).map_err(os_error)?;
        result.map_err(os_error)?;
    }
    let len = chars.iter().position(|x| *x == 0).unwrap_or(chars.len());
    String::from_utf16(&chars[..len]).map_err(|_| "Invalid device name.".to_owned())
}

fn endpoint(
    enumerator: &IMMDeviceEnumerator,
    guid: &str,
    capture: bool,
    private: bool,
) -> Result<IMMDevice, String> {
    let id: Vec<u16> = endpoint_id(guid, capture)?
        .encode_utf16()
        .chain([0])
        .collect();
    // SAFETY: id is NUL terminated and lives through the entire synchronous call.
    let device = unsafe { enumerator.GetDevice(PCWSTR(id.as_ptr())) }.map_err(|_| {
        if capture {
            "The selected microphone is unavailable."
        } else {
            if private {
                "Selected headphones are unavailable."
            } else {
                "CABLE Input is unavailable."
            }
        }
    })?;
    if unsafe { device.GetState() }.map_err(os_error)? != DEVICE_STATE_ACTIVE {
        return Err("The selected Windows device is disconnected.".into());
    }
    let adapter = property(&device, 0xb3f8fa53_0004_438e_9003_51a46e139bfc, 6)?;
    if capture {
        if is_cable(&adapter) {
            return Err("CABLE Output cannot feed itself.".into());
        }
    } else {
        let name = property(&device, 0xa45c254e_df1c_4efd_8020_67d146a850e0, 2)?;
        if private {
            if !headphones(&name, &adapter) {
                return Err("Choose physical headphones for private monitoring.".into());
            }
        } else if !cable_input(&name, &adapter) {
            return Err("Rust Live requires CABLE Input (VB-Audio Virtual Cable).".into());
        }
    }
    Ok(device)
}

fn os_error(error: windows::core::Error) -> String {
    format!(
        "Windows audio error 0x{:08X}. Check both devices and their 48 kHz formats.",
        error.code().0
    )
}

struct Apartment;
impl Drop for Apartment {
    fn drop(&mut self) {
        unsafe { CoUninitialize() }
    }
}

pub(crate) struct Priority(HANDLE);
impl Drop for Priority {
    fn drop(&mut self) {
        unsafe {
            let _ = AvRevertMmThreadCharacteristics(self.0);
        }
    }
}

// Both the live bridge and its paced CPU test use this scoped priority.
// No process-wide priority change and no busy waiting between callbacks.
pub(crate) fn audio_priority() -> (Option<Priority>, bool) {
    let mut task = 0;
    let pro = unsafe { AvSetMmThreadCharacteristicsW(w!("Pro Audio"), &mut task) }
        .ok()
        .map(Priority);
    if pro.is_some() {
        return (pro, true);
    }
    let mut id = 0;
    let audio = unsafe { AvSetMmThreadCharacteristicsW(w!("Audio"), &mut id) }
        .ok()
        .map(Priority);
    (audio, false)
}

struct Event(HANDLE);
impl Drop for Event {
    fn drop(&mut self) {
        unsafe {
            let _ = CloseHandle(self.0);
        }
    }
}

struct Wave(*mut WAVEFORMATEX);
impl Drop for Wave {
    fn drop(&mut self) {
        unsafe {
            CoTaskMemFree(Some(self.0.cast()));
        }
    }
}

struct Stream {
    client: IAudioClient,
    event: Event,
    channels: usize,
    period: usize,
    size: usize,
}

impl Stream {
    fn inspect(
        device: IMMDevice,
        capture: bool,
    ) -> Result<(IAudioClient, Wave, usize, i64), String> {
        // SAFETY: the COM apartment and the owning mix-format allocation outlive
        // all use here. Only interpret the extensible fields after checking cbSize.
        unsafe {
            let client: IAudioClient = device.Activate(CLSCTX_ALL, None).map_err(os_error)?;
            let wave = Wave(client.GetMixFormat().map_err(os_error)?);
            if wave.0.is_null() {
                return Err("Missing Windows audio format.".into());
            }
            let fmt = *wave.0;
            let channels = fmt.nChannels as usize;
            let float = match fmt.wFormatTag {
                3 => true,
                0xfffe if fmt.cbSize >= 22 => {
                    let subtype = (*wave.0.cast::<WAVEFORMATEXTENSIBLE>()).SubFormat;
                    subtype == GUID::from_u128(0x00000003_0000_0010_8000_00aa00389b71)
                }
                _ => false,
            };
            if !float
                || fmt.wBitsPerSample != 32
                || fmt.nSamplesPerSec != RATE as u32
                || !(1..=8).contains(&channels)
                || (!capture && channels > 2)
                || fmt.nBlockAlign as usize != channels * size_of::<f32>()
            {
                return Err(if capture {
                    "Set the selected microphone to 48 kHz shared mode."
                } else {
                    "Set the selected output to 48 kHz stereo shared mode."
                }
                .into());
            }
            let mut ticks = 0;
            client
                .GetDevicePeriod(Some(&mut ticks), None)
                .map_err(os_error)?;
            if !(1..=400_000).contains(&ticks) {
                return Err("Unsupported audio device period.".into());
            }
            Ok((client, wave, channels, ticks))
        }
    }

    fn open(device: IMMDevice, capture: bool) -> Result<Self, String> {
        let (client, wave, channels, ticks) = Self::inspect(device, capture)?;
        // SAFETY: wave remains owned through Initialize. Stream owns the event handle.
        unsafe {
            let period = ((ticks * RATE as i64 + 9_999_999) / 10_000_000) as usize;
            let event = Event(CreateEventW(None, false, false, None).map_err(os_error)?);
            let flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_NOPERSIST;
            // Request space for one additional render period, but do not
            // fill it by default. The actual driver capacity is authoritative.
            let duration = if capture { 4 * ticks } else { 3 * ticks };
            client
                .Initialize(AUDCLNT_SHAREMODE_SHARED, flags, duration, 0, wave.0, None)
                .map_err(os_error)?;
            client.SetEventHandle(event.0).map_err(os_error)?;
            let size = client.GetBufferSize().map_err(os_error)? as usize;
            if size == 0 || size > RATE / 2 || period > MAX_PERIOD {
                return Err("Unsupported audio buffer.".into());
            }
            Ok(Self {
                client,
                event,
                channels,
                period,
                size,
            })
        }
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        unsafe {
            let _ = self.client.Stop();
        }
    }
}

struct Capture {
    reader: IAudioCaptureClient,
    route: Route,
    samples: Box<[f32]>,
    position: Option<u64>,
    seen_packet: bool,
}

impl Capture {
    fn packet(
        &mut self,
        channels: usize,
        bridge: &mut Bridge,
        silent: bool,
    ) -> Result<usize, String> {
        let mut data = ptr::null_mut();
        let (mut count, mut flags, mut position) = (0, 0, 0);
        // SAFETY: the single reader thread owns the client. Validate count and
        // alignment before borrowing the packet; copy it before ReleaseBuffer.
        unsafe {
            if self.reader.GetNextPacketSize().map_err(os_error)? == 0 {
                return Ok(0);
            }
            self.reader
                .GetBuffer(&mut data, &mut count, &mut flags, Some(&mut position), None)
                .map_err(os_error)?;
            let quiet = silent || flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0;
            if count == 0 {
                return Ok(0);
            }
            if count as usize > self.samples.len()
                || (!quiet && (data.is_null() || !data.cast::<f32>().is_aligned()))
            {
                let _ = self.reader.ReleaseBuffer(count);
                return Err("Invalid Windows capture packet.".into());
            }
            let mono = &mut self.samples[..count as usize];
            if quiet {
                mono.fill(0.0);
            } else {
                let src = slice::from_raw_parts(data.cast::<f32>(), mono.len() * channels);
                for (dst, frame) in mono.iter_mut().zip(src.chunks_exact(channels)) {
                    let x = self.route.mono(frame);
                    if x.is_finite() {
                        *dst = x;
                    } else {
                        *dst = 0.0;
                        bridge.stats.invalid_frames += 1;
                    }
                }
            }
            self.reader.ReleaseBuffer(count).map_err(os_error)?;
        }
        let timed = flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR.0 as u32 == 0;
        let gap = if timed {
            self.position
                .map_or(0, |next| position.saturating_sub(next))
        } else {
            0
        };
        let flagged = flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY.0 as u32 != 0;
        if self.seen_packet && (flagged || gap != 0) {
            bridge.discontinuity(gap);
        }
        self.position = timed.then_some(position.saturating_add(count as u64));
        self.seen_packet = true;
        Ok(count as usize)
    }
}

fn submit(
    writer: &IAudioRenderClient,
    stream: &Stream,
    bridge: &mut Bridge,
    frames: usize,
) -> Result<(), String> {
    if frames == 0 {
        return Ok(());
    }
    // SAFETY: writable span is the exact frame count requested. The stream's
    // format was checked to be packed interleaved f32 at initialization.
    unsafe {
        let data = writer
            .GetBuffer(frames as u32)
            .map_err(os_error)?
            .cast::<f32>();
        if data.is_null() || !data.is_aligned() {
            let _ = writer.ReleaseBuffer(0, 0);
            return Err("Invalid Windows render packet.".into());
        }
        // Initialize driver-owned memory before constructing f32 references.
        data.write_bytes(0, frames * stream.channels);
        let buf = slice::from_raw_parts_mut(data, frames * stream.channels);
        let signal = bridge.output(buf, stream.channels);
        let flags = if bridge.timing_only {
            AUDCLNT_BUFFERFLAGS_SILENT.0 as u32
        } else {
            0
        };
        writer
            .ReleaseBuffer(frames as u32, flags)
            .map_err(os_error)?;
        bridge.submitted(frames, signal);
        Ok(())
    }
}

fn fade_out(
    writer: &IAudioRenderClient,
    stream: &Stream,
    bridge: &mut Bridge,
) -> Result<(), String> {
    bridge.mute(true);
    // Wait for the tail to leave the output client. A failed driver must never
    // keep the transport alive indefinitely after Stop.
    let start = Instant::now();
    let mut remaining = stream.size + FADE;
    while remaining > 0 && start.elapsed() < Duration::from_millis(180) {
        let padding = unsafe { stream.client.GetCurrentPadding() }.map_err(os_error)? as usize;
        let n = stream.size.saturating_sub(padding);
        submit(writer, stream, bridge, n)?;
        remaining = remaining.saturating_sub(n);
        if remaining > 0 {
            unsafe {
                WaitForMultipleObjects(&[stream.event.0], false, 20);
            }
        }
    }
    Ok(())
}

/// Read only endpoint metadata. No Initialize, Start, microphone samples or output.
pub fn probe(input: &str, output: &str) -> Result<(), String> {
    // SAFETY: the enumerator and inspected clients are released before _apt.
    unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) }
        .ok()
        .map_err(os_error)?;
    let _apt = Apartment;
    let devices: IMMDeviceEnumerator =
        unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }.map_err(os_error)?;
    for (id, capture) in [(output, false), (input, true)] {
        let device = endpoint(&devices, id, capture, false)?;
        let (_client, _wave, channels, ticks) = Stream::inspect(device, capture)?;
        println!(
            "{}: 48000 Hz, {} channels, {:.2} ms period",
            if capture { "Microphone" } else { "VB-CABLE" },
            channels,
            ticks as f64 / 10000.
        );
    }
    Ok(())
}

/// Open exactly the two requested endpoints, on a dedicated MTA worker. No
/// callbacks occur before both formats and the requested output identity are verified.
/// process receives 1..=2048 mono samples; report must be non-blocking.
pub fn run<const TIMING_ONLY: bool>(
    input: &str,
    output: Output<'_>,
    route: &str,
    stop: &AtomicBool,
    muted: &AtomicU64,
    mut process: impl FnMut(&[f32], &mut dyn FnMut(&crate::dsp::Frame)),
    mut report: impl FnMut(Stats),
) -> Result<(), String> {
    if stop.load(Ordering::Acquire) {
        return Ok(());
    }
    // SAFETY: all COM objects are created and destroyed on this thread. These
    // guards are declared before the clients and released after their services.
    unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) }
        .ok()
        .map_err(os_error)?;
    let _apt = Apartment;
    let devices: IMMDeviceEnumerator =
        unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }.map_err(os_error)?;
    let out_dev = match output {
        Output::Cable(id) => endpoint(&devices, id, false, false)?,
        Output::Headphones(id) if !TIMING_ONLY => endpoint(&devices, id, false, true)?,
        _ => return Err("The timing check requires VB-CABLE.".into()),
    };
    let mic_dev = endpoint(&devices, input, true, false)?;
    let speaker = Stream::open(out_dev, false)?;
    let microphone = Stream::open(mic_dev, true)?;
    let route = Route::parse(route, microphone.channels)?;
    let mut source = Capture {
        reader: unsafe { microphone.client.GetService() }.map_err(os_error)?,
        route,
        samples: vec![0.0; microphone.size].into_boxed_slice(),
        position: None,
        seen_packet: false,
    };
    let writer: IAudioRenderClient = unsafe { speaker.client.GetService() }.map_err(os_error)?;
    let mut bridge = Bridge::new(microphone.period, speaker.period);
    bridge.timing_only = TIMING_ONLY;
    bridge.stats.buffer_ms = ms(speaker.size);
    bridge.observe_mute(muted.load(Ordering::Acquire));
    let (_priority, pro_audio) = audio_priority();
    bridge.stats.pro_audio = pro_audio;
    if stop.load(Ordering::Acquire) {
        return Ok(());
    }
    let handles = [microphone.event.0, speaker.event.0];
    // Use the driver's small scheduling margin when available. If two
    // callbacks coalesce there will still be samples queued in WASAPI.
    let goal = speaker.size.min(speaker.period * 2 + 2 * MS);
    let mut reserve = Reserve::default();
    submit(&writer, &speaker, &mut bridge, goal)?;
    unsafe {
        microphone.client.Start().map_err(os_error)?;
        speaker.client.Start().map_err(os_error)?;
    }
    let mut last_capture = Instant::now();
    let mut last_render = last_capture;
    let mut last_report = last_capture;
    let mut discard_capture = bridge.muted;
    let period_time = Duration::from_secs_f64(speaker.period as f64 / RATE as f64);
    let mut reported = bridge.stats.mute_revision;
    report(bridge.status(goal));

    while !stop.load(Ordering::Acquire) {
        // SAFETY: both auto-reset event handles remain open until the loop exits.
        let event = unsafe { WaitForMultipleObjects(&handles, false, 25) };
        if event == WAIT_FAILED {
            return Err("Audio device event wait failed.".into());
        }
        if stop.load(Ordering::Acquire) {
            break;
        }
        // A wake after suspension must not drain pre-sleep speech into a
        // freshly resumed call. Let the supervisor reopen both pinned endpoints.
        if last_capture.elapsed() > STALL || last_render.elapsed() > STALL {
            return Err("Audio clock stalled. Reopening the selected devices.".into());
        }
        discard_capture |= bridge.observe_mute(muted.load(Ordering::Acquire));
        if event != WAIT_TIMEOUT {
            // A coalesced event can represent several packets. Drain a bounded
            // batch, yielding regularly to the render deadline and stop flag.
            let mut drained = false;
            for _ in 0..8 {
                let silent = discard_capture || bridge.muted;
                // During a clock test, consume packet lengths and flags only.
                // Capture::packet fills zeros without dereferencing the audio.
                let n = source.packet(microphone.channels, &mut bridge, silent || TIMING_ONLY)?;
                if n == 0 {
                    // Even when a render event woke us up, wait until at least
                    // one actual capture packet was flushed after unmute.
                    if drained && !bridge.muted {
                        discard_capture = false;
                    }
                    break;
                }
                drained = true;
                last_capture = Instant::now();
                for chunk in source.samples[..n].chunks_mut(MAX_PACKET) {
                    if stop.load(Ordering::Acquire) {
                        break;
                    }
                    process(chunk, &mut |out| {
                        discard_capture |= bridge.observe_mute(muted.load(Ordering::Acquire));
                        if !silent && !discard_capture && !stop.load(Ordering::Acquire) {
                            bridge.enqueue(out);
                        }
                    });
                }
                if stop.load(Ordering::Acquire) {
                    break;
                }
            }
        }
        if stop.load(Ordering::Acquire) {
            break;
        }
        let padding = unsafe { speaker.client.GetCurrentPadding() }.map_err(os_error)? as usize;
        discard_capture |= bridge.observe_mute(muted.load(Ordering::Acquire));
        let now = Instant::now();
        let gap = now.duration_since(last_render);
        let late = gap > period_time + period_time / 2;
        if bridge.muted {
            reserve = Reserve::default();
        } else if !bridge.filling && padding < goal + reserve.extra {
            let low = reserve.update(now, padding, speaker.period, speaker.size - goal, late);
            if low {
                bridge.restore_margin();
                bridge.stats.low_padding += 1;
            }
        }
        bridge.stats.render_reserve_ms = ms(reserve.extra);
        let available = bridge.refill(goal + reserve.extra, padding, speaker.period);
        let mut queued = padding;
        if available > 0 {
            bridge.stats.max_write_gap_ms =
                bridge.stats.max_write_gap_ms.max(gap.as_secs_f32() * 1000.);
            if late {
                bridge.stats.late += 1;
                if padding == 0 && !bridge.muted && !bridge.filling {
                    bridge.stats.underruns += 1;
                    bridge.stats.render_starves += 1;
                    bridge.increase_target();
                    // Hardware ran dry, so ramp from silence on recovery.
                    bridge.previous = 0.0;
                    bridge.ramp();
                }
            }
            submit(&writer, &speaker, &mut bridge, available)?;
            queued += available;
            last_render = Instant::now();
        }
        if last_capture.elapsed() > STALL {
            return Err("Microphone stopped delivering audio.".into());
        }
        if last_render.elapsed() > STALL {
            return Err("The selected output stopped accepting audio.".into());
        }
        if reported != bridge.stats.mute_revision
            || last_report.elapsed() >= Duration::from_millis(250)
        {
            reported = bridge.stats.mute_revision;
            report(bridge.status(queued));
            last_report = Instant::now();
        }
    }
    // A stop can arrive between periodic reports. Capture the last counters
    // before the intentional fade, without including shutdown in timing tests.
    if !TIMING_ONLY {
        let queued = unsafe { speaker.client.GetCurrentPadding() }.unwrap_or(0) as usize;
        report(bridge.status(queued));
    }
    unsafe {
        let _ = microphone.client.Stop();
    }
    fade_out(&writer, &speaker, &mut bridge)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn isolated_delay_is_free_and_repeated_pressure_builds_bounded_headroom() {
        let mut r = Reserve::default();
        let t = Instant::now();
        r.update(t, 200, 480, 800, true);
        assert_eq!(r.extra, 0);
        r.update(t + Duration::from_secs(3), 200, 480, 800, true);
        assert_eq!(r.extra, 0);
        for i in 1..=8 {
            r.update(
                t + Duration::from_millis(3000 + i * 60),
                180,
                480,
                800,
                true,
            );
            assert_eq!(r.extra, ((i as usize).div_ceil(2) * 5 * MS).min(10 * MS));
        }
        for i in 4..=14 {
            assert!(!r.update(t + Duration::from_secs(i), 540, 480, 800, false));
            assert_eq!(r.extra, 10 * MS);
        }
        for i in 16..=25 {
            r.update(t + Duration::from_secs(i), 540, 480, 800, false);
            assert_eq!(r.extra, (25 - i) as usize * MS);
        }
    }

    #[test]
    fn render_reserve_never_exceeds_driver_room_or_replays_old_samples() {
        let mut b = Bridge::new(480, 480);
        let mut r = Reserve::default();
        let t = Instant::now();
        for room in [0, 63, 383] {
            r.update(t, 0, 480, room, true);
            assert!(r.extra <= room);
        }
        b.enqueue(&[0.1; 1440]);
        b.output(&mut [0.; 480], 1);
        let n = b.refill(1056 + r.extra, 0, 480);
        assert!(n < b.len && n <= 1440);
        b.output(&mut vec![0.; n], 1);
        assert_eq!(b.stats.underruns, 0);
        b.mute(true);
        b.mute(false);
        assert_eq!(b.len, 0);
        assert!(b.filling);
    }

    #[test]
    fn cable_activity_requires_a_successful_live_write() {
        let mut bridge = Bridge::new(480, 480);
        let mut buf = [0.; 960];
        let quiet = bridge.output(&mut buf, 2);
        assert!(!quiet);
        bridge.submitted(480, quiet);
        bridge.enqueue(&[0.25; 1920]);
        let signal = bridge.output(&mut buf, 2);
        assert!(signal);
        // Filling driver memory does not mean the driver accepted it.
        assert_eq!(bridge.stats.cable_frames, 480);
        assert_eq!(bridge.stats.signal_packets, 0);
        bridge.submitted(480, signal);
        bridge.mute(true);
        assert!(!bridge.output(&mut buf, 2));
        bridge.timing_only = true;
        bridge.submitted(480, true);
        let status = bridge.status(0);
        assert_eq!((status.cable_frames, status.signal_packets), (960, 1));
    }

    #[test]
    fn private_monitor_rejects_speakers_and_virtual_devices() {
        assert!(headphones("HEADPHONES", "Game-Audeze Maxwell"));
        assert!(headphones("Speakers", "Chat-Audeze Maxwell"));
        assert!(!headphones("Speakers", "Focusrite USB Audio"));
        assert!(!headphones("CABLE Input", "VB-Audio Virtual Cable"));
        assert!(!headphones("Headphones", "VB-Audio Virtual Cable"));
        assert!(!headphones("Headphones", "Sonar"));
        assert!(!headphones("default", ""));
    }

    #[test]
    fn only_explicit_cable_endpoints() {
        let guid = "{01234567-89ab-cdef-0123-456789abcdef}";
        assert_eq!(
            endpoint_id(&guid.to_uppercase(), true).unwrap(),
            format!("{{0.0.1.00000000}}.{guid}")
        );
        assert_eq!(
            endpoint_id(guid, false).unwrap(),
            format!("{{0.0.0.00000000}}.{guid}")
        );
        for bad in [
            "",
            "default",
            "CABLE Input",
            "{01234567-89ab-cdef-0123-456789abcdeX}",
        ] {
            assert!(endpoint_id(bad, true).is_err());
        }
        assert!(cable_input("CABLE Input", "VB-Audio Virtual Cable"));
        assert!(cable_input("cable input", "2- VB-Audio Virtual Cable"));
        assert!(!cable_input("Speakers", "VB-Audio Virtual Cable"));
        assert!(!cable_input("CABLE In 16ch", "VB-Audio Virtual Cable"));
        assert!(!cable_input("CABLE Input", "Headphones"));
        assert!(!cable_input("CABLE Input", "VB-Audio Virtual Cable Extra"));
        assert!(Route::parse("in2", 1).is_err());
        assert!(Route::parse("mix", 1).is_err());
        assert!(Route::parse("stereo", 2).is_err());
        let pair = [0.25, 0.75];
        for (name, expected) in [("in1", 0.25), ("in2", 0.75), ("mix", 0.5)] {
            assert_eq!(Route::parse(name, 2).unwrap().mono(&pair), expected);
        }
    }

    #[test]
    fn fast_mute_unmute_invalidates_old_voice_once() {
        let mut b = Bridge::new(480, 480);
        b.enqueue(&[0.7; 1440]);
        b.output(&mut [0.; 480], 1);
        assert_eq!(b.len, 960);
        assert!(b.observe_mute(2 << 1));
        assert!(b.filling && !b.muted);
        assert_eq!(b.len, 0);
        assert_eq!(b.status(0).mute_revision, 2);
        b.enqueue(&[-0.6; crate::dsp::FLUSH]);
        assert_eq!(b.len, 0);
        b.enqueue(&[0.1; 1440]);
        assert!(!b.observe_mute(2 << 1));
        assert_eq!(b.len, 1440);
        assert!(b.observe_mute((3 << 1) | 1));
        assert!(b.status(0).mute_applied);
        assert_eq!(b.len, 0);
        assert!(b.observe_mute(4 << 1));
        assert!(!b.status(0).mute_applied);
    }

    #[test]
    fn fade_underflow_and_mute_flush() {
        let mut b = Bridge::new(480, 480);
        let mut out = [0.; 960];
        b.enqueue(&[0.75; 1080]);
        b.output(&mut out, 2);
        assert_eq!(out[0], 0.);
        assert_eq!(out[900], 0.75);
        assert!(out.chunks_exact(2).all(|f| f[0] == f[1]));
        b.output(&mut out, 2);
        b.output(&mut out, 2);
        assert!(b.filling && b.target > b.base);
        assert_eq!(out[0], 0.75);
        assert_eq!(out[900], 0.);
        assert_eq!(b.stats.underruns, 1);
        assert!(out.windows(2).all(|v| (v[1] - v[0]).abs() < 0.005));
        b.enqueue(&[0.75; 1440]);
        b.output(&mut out, 2);
        assert!(!b.filling);
        b.mute(true);
        b.enqueue(&[-0.88; 480]);
        b.output(&mut out, 2);
        assert_eq!(b.len, 0);
        assert_eq!(out[0], 0.75);
        assert!(out[FADE * 2..].iter().all(|x| *x == 0.));
        // Simulate a rapid unmute, with non-silent DSP lookahead still in flight.
        b.mute(false);
        let mut tail = vec![-0.7; crate::dsp::FLUSH];
        tail.extend([0.25; 1440]);
        for fragment in tail.chunks(317) {
            b.enqueue(fragment);
        }
        assert_eq!(b.len, 1440);
        b.output(&mut out, 2);
        assert!(out.iter().all(|x| *x >= 0.));
        assert_eq!(out[900], 0.25);
    }

    #[test]
    fn bounded_queue_after_render_stall_and_capture_loss() {
        let mut b = Bridge::new(128, 480);
        let mut out = [0.; 480];
        for _ in 0..100 {
            b.enqueue(&[0.5; 480]);
            assert!(b.len <= b.target + b.base + 25 * MS);
        }
        assert!(b.stats.overruns > 0);
        b.output(&mut out, 1);
        b.discontinuity(2400);
        assert_eq!(b.len, 0);
        b.output(&mut out, 1);
        assert!(out[FADE..].iter().all(|s| *s == 0.));
        let stats = b.status(0);
        assert_eq!(stats.mic_glitches, 1);
        assert_eq!(stats.missing_frames, 2400);
        assert!(stats.rebuffering);
        for _ in 0..64 {
            b.discontinuity(0);
            b.output(&mut out, 1);
        }
        assert!(b.target <= b.base + 35 * MS);
        for _ in 0..6000 {
            b.enqueue(&[0.2; 480]);
            b.output(&mut out, 1);
        }
        assert_eq!(b.target, b.base);
        assert!(!b.filling);
        assert!((out[479] - 0.2).abs() < 1e-6);
    }

    #[test]
    fn delay_trims_gradually_only_on_stable_matched_endpoints() {
        for (input, output) in [(480, 480), (240, 480), (480, 240)] {
            let mut b = Bridge::new(input, output);
            let mut out = [0.; 480];
            for t in 0..3000 {
                b.enqueue(&[0.25; 480]);
                b.output(&mut out, 1);
                if t < 1100 {
                    assert_eq!(b.target, b.base);
                }
            }
            let trim = if input == output { 2 * MS } else { 0 };
            assert_eq!(b.target, b.base - trim);
            assert!((b.len + 480).abs_diff(b.target) < 5);
            assert_eq!(
                (b.stats.underruns, b.stats.overruns, b.stats.resyncs),
                (0, 0, 0)
            );
            b.restore_margin();
            for _ in 0..3000 {
                b.enqueue(&[0.25; 480]);
                b.output(&mut out, 1);
            }
            assert_eq!(b.target, b.base);
            assert!((b.len + 480).abs_diff(b.target) < 5);
        }
    }

    #[test]
    fn a_clean_minute_after_pressure_can_reclaim_the_low_latency_margin() {
        for (input, output) in [(480, 480), (240, 480), (480, 240)] {
            let mut b = Bridge::new(input, output);
            let mut out = [0.; 480];
            b.restore_margin();
            for i in 0..12_000 {
                if i == 4800 {
                    // A second warning restarts the full qualification window.
                    b.restore_margin();
                }
                b.enqueue(&[0.2; 480]);
                b.output(&mut out, 1);
                if i < 10_799 {
                    assert_eq!(b.target, b.base);
                }
            }
            let reduction = if input == output { 2 * MS } else { 0 };
            assert_eq!(b.target, b.base - reduction);
            assert!((b.len + 480).abs_diff(b.target) < 8);
            assert_eq!(
                (b.stats.underruns, b.stats.overruns, b.stats.resyncs),
                (0, 0, 0)
            );
            b.restore_margin();
            b.mute(true);
            for _ in 0..6500 {
                b.output(&mut out, 1);
            }
            assert_eq!(b.trim_hold, 60 * RATE);
        }
    }

    #[test]
    fn coalesced_callbacks_can_defer_partial_refill_without_skipping_samples() {
        let mut b = Bridge::new(480, 480);
        b.enqueue(&[0.25; 1440]);
        b.output(&mut [0.; 480], 1);
        b.correction = 0.002;
        b.phase = 0.99;
        let first = b.refill(1056, 96, 480);
        assert!((384..960).contains(&first));
        b.output(&mut vec![0.; first], 1);
        assert_eq!(b.stats.underruns, 0);
        assert!(b.len > 0);
        b.enqueue(&[0.25; 480]);
        let rest = b.refill(1056, 96 + first, 480);
        assert_eq!(first + rest, 960);
        b.output(&mut vec![0.; rest], 1);
        assert_eq!(b.stats.underruns, 0);
        // Genuine capture loss must still produce a ramp and a warning.
        let next = b.refill(1056, 0, 480);
        assert_eq!(next, 480);
        b.output(&mut vec![0.; next], 1);
        assert_eq!(b.stats.underruns, 1);
        assert_eq!(b.refill(1056, 0, 480), 1056);
    }

    #[test]
    fn timing_probe_never_writes_audible_data() {
        let mut b = Bridge::new(480, 480);
        b.timing_only = true;
        let mut output = [1.; 960];
        b.enqueue(&[0.83; 1440]);
        b.output(&mut output, 2);
        assert!(b.stats.peak > 0.8);
        assert!(output.iter().all(|v| *v == 0.));
        b.mute(true);
        b.output(&mut output, 2);
        assert!(output.iter().all(|v| *v == 0.));
    }

    #[test]
    fn levels_clicks_and_bad_samples() {
        let mut b = Bridge::new(480, 480);
        let mut src = [0.0; 1080];
        src[202] = 0.8;
        src[251] = f32::NAN;
        src[252] = f32::INFINITY;
        src[426] = 1.2;
        b.enqueue(&src);
        let mut out = [0.; 480];
        b.output(&mut out, 1);
        assert!(out.iter().all(|x| x.is_finite() && x.abs() <= 1.));
        let stats = b.status(480);
        assert_eq!(stats.clipped_frames, 1);
        assert_eq!(stats.invalid_frames, 2);
        assert_eq!(stats.clicks, 1);
        assert_eq!(stats.peak, 1.);
        assert!((stats.rms - (1.64_f32 / 480.).sqrt()).abs() < 1e-5);
        let again = b.status(0);
        assert_eq!(again.peak, 0.);
        assert_eq!(again.rms, 0.);
        assert_eq!(again.clicks, 1);
    }

    #[test]
    fn dsp_packetization_handles_independent_device_periods() {
        for (input, output) in [
            (48, 48),
            (128, 256),
            (480, 480),
            (441, 480),
            (960, 128),
            (128, 960),
        ] {
            let mut b = Bridge::new(input, output);
            let mut packet = vec![0.; output];
            let mut received = 0;
            let mut pending = 0;
            for _ in 0..(RATE * 10 / output) {
                received += output;
                while received >= input {
                    received -= input;
                    pending += input;
                    while pending >= 480 {
                        pending -= 480;
                        b.enqueue(&[0.1; 480]);
                    }
                }
                b.output(&mut packet, 1);
            }
            assert_eq!(b.stats.underruns, 0, "{input}/{output}");
            assert_eq!(b.stats.overruns, 0);
            assert!(!b.filling);
        }
    }

    #[test]
    #[ignore = "long session simulation, run in the release suite"]
    fn long_session_callback_jitter() {
        // 30 simulated minutes total. Delay individual capture or render
        // events, coalesce writes and reverse clock skew halfway through.
        for drift in [0.00035, -0.0007, 0.00008] {
            let mut b = Bridge::new(480, 480);
            let mut pending = 0.0;
            let goal = 1056;
            let mut queued = goal;
            let mut out = [0.; 1056];
            for tick in 0..60000 {
                pending += 480. * (1. + if tick < 30000 { drift } else { -drift });
                if tick % 187 != 179 {
                    while pending >= 480. {
                        b.enqueue(&[0.23; 480]);
                        pending -= 480.;
                    }
                }
                assert!(queued >= 480, "Starved at {tick}, drift {drift}");
                queued -= 480;
                if tick % 277 != 193 {
                    let n = b.refill(goal, queued, 480);
                    if n > 0 {
                        b.output(&mut out[..n], 1);
                        queued += n;
                    }
                }
            }
            assert_eq!(b.stats.underruns, 0, "drift {drift}");
            assert_eq!(b.stats.overruns, 0);
            assert!(b.len < b.base + 960);
        }
    }

    #[test]
    fn fractional_drift_and_different_periods() {
        for (capture, render, ppm) in [
            (480, 480, 800.0),
            (480, 480, -800.0),
            (128, 480, 420.0),
            (480, 128, -420.0),
            (128, 256, 0.0),
        ] {
            let mut b = Bridge::new(capture, render);
            let src = vec![0.5; capture];
            let mut out = vec![0.; render];
            let mut pending = 0.0;
            // Whole packets arrive one callback earlier/later every few seconds.
            // Compare the mean correction over multiple beat periods.
            let count = 90 * RATE / render;
            let warmup = 15 * RATE / render;
            let mut total = 0.0;
            for tick in 0..(count + warmup) {
                pending += render as f64 * (1.0 + ppm / 1e6);
                while pending >= capture as f64 {
                    b.enqueue(&src);
                    pending -= capture as f64;
                }
                b.output(&mut out, 1);
                if tick >= warmup {
                    total += b.correction;
                }
            }
            assert_eq!(b.stats.underruns, 0, "{capture} {render} {ppm}");
            assert_eq!(b.stats.overruns, 0);
            assert!(b.len < b.base + capture);
            assert!(out.iter().all(|s| (*s - 0.5).abs() < 1e-5));
            let actual = total * 1e6 / count as f64;
            assert!(
                (actual - ppm).abs() < 200.,
                "{capture} {render} {ppm} actual {actual}"
            );
        }
    }
}
