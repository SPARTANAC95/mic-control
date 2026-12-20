//! Constant-space timing counters on the audio thread. The CPU test is offline.
//! The opt-in device test uses WASAPI clocks and submits silence only.
use crate::{
    diagnostics::Detector,
    dsp::{BLOCK, FLUSH, Frame, LATENCY, Spec},
    stream::Stream,
};
use serde::Serialize;
use std::{
    hint::black_box,
    io::{self, Read},
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    thread,
    time::{Duration, Instant},
};
use windows::Win32::{
    Foundation::FILETIME,
    System::Threading::{GetCurrentThread, GetThreadTimes},
};

const STEP: Duration = Duration::from_millis(10);
const BINS: usize = 402; // 50 us resolution, overflow bin at 20 ms

fn cpu_time() -> Option<f64> {
    let mut a = FILETIME::default();
    let mut b = a;
    let mut kernel = a;
    let mut user = a;
    // SAFETY: the pseudo handle identifies the current thread. The four
    // distinct FILETIME outputs live for the duration of this call.
    unsafe { GetThreadTimes(GetCurrentThread(), &mut a, &mut b, &mut kernel, &mut user) }.ok()?;
    let ticks = |v: FILETIME| (u64::from(v.dwHighDateTime) << 32) | u64::from(v.dwLowDateTime);
    Some((ticks(kernel) + ticks(user)) as f64 * 1e-7)
}

#[derive(Default, Clone, Copy, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Snapshot {
    blocks: u64,
    mean_ms: f64,
    p99_ms: f64,
    max_ms: f64,
    over_budget: u64,
    audio_cpu_pct: Option<f64>,
    recent_cpu_pct: Option<f64>,
    peak_cpu_pct: Option<f64>,
    elapsed_sec: f64,
}

pub struct Meter {
    buckets: [u64; BINS],
    start: Instant,
    cpu: Option<f64>,
    window: Option<(f64, f64)>,
    recent: Option<f64>,
    peak: Option<f64>,
    blocks: u64,
    total: f64,
    max: f64,
    over: u64,
}
impl Meter {
    pub fn new() -> Self {
        Self {
            buckets: [0; BINS],
            start: Instant::now(),
            cpu: cpu_time(),
            window: None,
            recent: None,
            peak: None,
            blocks: 0,
            total: 0.,
            max: 0.,
            over: 0,
        }
    }
    pub fn record(&mut self, d: Duration) {
        let bin = d.as_micros().min(20_050) as usize / 50;
        self.buckets[bin] += 1;
        self.blocks += 1;
        let ms = d.as_secs_f64() * 1000.;
        self.total += ms;
        self.max = self.max.max(ms);
        self.over += u64::from(d > STEP);
    }
    // Sample on the audio thread using the same clock as the session mean.
    // Windows CPU accounting is coarse, so avoid per-packet percentages.
    fn update_cpu(&mut self, sec: f64, now: f64) {
        let Some(first) = self.cpu else { return };
        let (start, before) = self.window.unwrap_or((0., first));
        let span = sec - start;
        if span >= 2. {
            let pct = ((now - before) * 100. / span).clamp(0., 100.);
            self.window = Some((sec, now));
            self.recent = Some(pct);
            self.peak = Some(pct.max(self.peak.unwrap_or_default()));
        }
    }

    pub fn snapshot(&mut self) -> Snapshot {
        let sec = self.start.elapsed().as_secs_f64();
        let mut remaining = (self.blocks * 99).div_ceil(100);
        let mut p99 = 0.;
        for (i, n) in self.buckets.iter().enumerate() {
            if remaining <= *n {
                p99 = if i == BINS - 1 {
                    self.max
                } else {
                    self.max.min((i + 1) as f64 * 0.05)
                };
                break;
            }
            remaining -= *n;
        }
        let cpu = if sec >= 1. {
            let reading = cpu_time();
            if let Some(now) = reading {
                self.update_cpu(sec, now);
            }
            reading
                .zip(self.cpu)
                .map(|(now, then)| ((now - then) * 100. / sec).clamp(0., 100.))
        } else {
            None
        };
        Snapshot {
            blocks: self.blocks,
            mean_ms: self.total / self.blocks.max(1) as f64,
            p99_ms: p99,
            max_ms: self.max,
            over_budget: self.over,
            audio_cpu_pct: cpu,
            recent_cpu_pct: self.recent,
            peak_cpu_pct: self.peak,
            elapsed_sec: sec,
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Run {
    #[serde(flatten)]
    perf: Snapshot,
    missed_deadlines: u64,
    worst_late_ms: f64,
    worst_start_ms: f64,
    late_starts: u64,
    scheduling_misses: u64,
    pro_audio: bool,
    clipped: u64,
    invalid: u64,
    repeats: u64,
    crackles: u64,
    dropouts: u64,
    peak: f32,
    rms: f64,
    #[serde(skip)]
    fingerprint: u64,
}

// Steady sharing with the OS scheduler and a repeatable burst of computation.
// A load worker always has its own hard stop even if the parent fails.
fn load(done: Arc<AtomicBool>, limit: Duration, seed: u64) {
    let t = Instant::now();
    let mut v = seed;
    let mut cache = vec![0u64; 32768];
    while !done.load(Ordering::Relaxed) && t.elapsed() < limit {
        for _ in 0..8192 {
            v ^= v << 13;
            v ^= v >> 7;
            v ^= v << 17;
            cache[(v as usize >> 16) & 32767] ^= v;
        }
        black_box(&cache);
        if t.elapsed().as_millis() % 160 >= 135 {
            thread::sleep(Duration::from_millis(1));
        }
    }
}

fn phase(
    dir: &Path,
    config: &str,
    dry: &[f32],
    seconds: usize,
    workers: usize,
) -> Result<Run, String> {
    let spec: Spec = serde_json::from_str(config).map_err(|_| "Invalid test chain")?;
    let mut stream = Stream::new(spec.build(dir, 1)?, Arc::default());
    let mut detector = Detector::default();
    let mut energy = 0_f64;
    let mut peak = 0_f32;
    let mut worst_start_ms = 0.0_f64;
    let mut late_starts = 0;
    let mut scheduling_misses = 0;
    let mut misses = 0;
    let mut worst = 0_f64;
    let mut fingerprint = 0_u64;
    let done = Arc::new(AtomicBool::new(false));
    let mut threads = Vec::new();
    for i in 0..workers {
        let done = done.clone();
        threads.push(
            thread::Builder::new()
                .spawn(move || load(done, Duration::from_secs(seconds as u64 + 2), i as u64 + 1))
                .map_err(|_| "Could not start a load worker")?,
        );
    }
    // Exclude plugin opening and the initial zero padding from timing.
    for _ in 0..(FLUSH.div_ceil(BLOCK) + 20) {
        stream.process(&[0.; BLOCK], |_| {});
    }
    let n = seconds * 100;
    let mut block: Frame = [0.; BLOCK];
    let (priority, pro_audio) = crate::transport::audio_priority();
    let meter_start = Instant::now();
    let mut meter = Meter::new();
    let mut offset = 0;
    for tick in 0..n {
        let target = meter_start + STEP * tick as u32;
        if let Some(wait) = target.checked_duration_since(Instant::now()) {
            thread::sleep(wait);
        }
        for sample in &mut block {
            *sample = dry[offset];
            offset = (offset + 1) % dry.len();
        }
        let start = Instant::now();
        stream.process(&block, |out| {
            for &s in out {
                detector.observe(s);
                peak = peak.max(s.abs());
                energy += f64::from(s).powi(2);
                fingerprint = fingerprint.rotate_left(7) ^ u64::from(s.to_bits());
            }
        });
        let end = Instant::now();
        let work = end.duration_since(start);
        meter.record(work);
        let start_delay = start.saturating_duration_since(target);
        worst_start_ms = worst_start_ms.max(start_delay.as_secs_f64() * 1000.);
        late_starts += u64::from(start_delay >= STEP);
        let late = end.saturating_duration_since(target + STEP);
        if !late.is_zero() {
            scheduling_misses += u64::from(work <= STEP);
            misses += 1;
            worst = worst.max(late.as_secs_f64() * 1000.);
        }
    }
    let perf = meter.snapshot();
    drop(priority);
    done.store(true, Ordering::Relaxed);
    for worker in threads {
        worker.join().map_err(|_| "Load worker failed")?;
    }
    let counts = detector.counts();
    Ok(Run {
        perf,
        missed_deadlines: misses,
        worst_late_ms: worst,
        worst_start_ms,
        late_starts,
        scheduling_misses,
        pro_audio,
        clipped: stream.clipped,
        invalid: stream.invalid,
        repeats: counts.repeats,
        crackles: counts.crackles,
        dropouts: counts.dropouts,
        peak,
        rms: (energy / (n * BLOCK) as f64).sqrt(),
        fingerprint,
    })
}

// The diagnostic path never passes microphone data to DSP. It runs the
// selected chain on an in-memory fixture, paced by the actual WASAPI clients.
// Return counters only. Even a failed run leaves endpoint settings unchanged.
fn device_pass(
    dir: &Path,
    cfg: &str,
    dry: &[f32],
    seconds: usize,
    workers: usize,
) -> Result<serde_json::Value, String> {
    let mic = std::env::args().nth(3).ok_or("Select a microphone")?;
    let cable = std::env::args().nth(4).ok_or("Select the virtual cable")?;
    let spec: Spec = serde_json::from_str(cfg).map_err(|_| "Invalid timing test chain")?;
    let mut stream = Stream::new(spec.build(dir, 1)?, Arc::default());
    let done = Arc::new(AtomicBool::new(false));
    let mut threads = Vec::new();
    for i in 0..workers {
        let done = done.clone();
        threads.push(
            thread::Builder::new()
                .spawn(move || load(done, Duration::from_secs(seconds as u64 + 3), i as u64 + 1))
                .map_err(|_| "Cannot start load workers")?,
        );
    }
    // Like the live path, keep plug-in initialization/destruction on the control
    // thread and open WASAPI in an independent multithreaded COM apartment.
    let measured = thread::scope(|scope| {
        scope
            .spawn(|| {
                let mut timing = Meter::new();
                let mut latest = crate::transport::Stats::default();
                let mut cursor = 0;
                let mut began = None;
                let mut packets = [0.; 2048];
                let result = crate::transport::run::<true>(
                    &mic,
                    crate::transport::Output::Cable(&cable),
                    "in1",
                    &done,
                    &AtomicU64::new(0),
                    |empty, emit| {
                        debug_assert!(empty.iter().all(|s| *s == 0.));
                        let chunk = &mut packets[..empty.len()];
                        for sample in &mut *chunk {
                            *sample = dry[cursor];
                            cursor = (cursor + 1) % dry.len();
                        }
                        let mut start = Instant::now();
                        stream.process(chunk, |frame| {
                            emit(frame);
                            timing.record(start.elapsed());
                            start = Instant::now();
                        });
                    },
                    |stats| {
                        latest = stats;
                        if began.get_or_insert_with(Instant::now).elapsed()
                            >= Duration::from_secs(seconds as u64)
                        {
                            done.store(true, Ordering::Release);
                        }
                    },
                );
                (result, timing.snapshot(), latest)
            })
            .join()
    });
    done.store(true, Ordering::Release);
    for t in threads {
        t.join().map_err(|_| "A load worker failed")?;
    }
    let (result, perf, latest) = measured.map_err(|_| "Audio timing worker failed")?;
    result?;
    if perf.blocks == 0 {
        return Err("No device clock events".into());
    }
    Ok(
        serde_json::json!({"stats":latest,"perf":perf,"clipped":stream.clipped,"invalid":stream.invalid}),
    )
}

pub fn benchmark(dir: &Path, devices: bool, soak: bool) -> Result<(), String> {
    // Long tests are offline only. Never extend the physical device test.
    let max_seconds = if soak && !devices { 1800 } else { 60 };
    let seconds = std::env::args()
        .nth(2)
        .unwrap_or_else(|| "8".into())
        .parse::<usize>()
        .ok()
        .filter(|n| (2..=max_seconds).contains(n))
        .ok_or_else(|| format!("Choose 2 to {max_seconds} seconds per pass"))?;
    let logical = thread::available_parallelism().map_or(1, usize::from);
    let workers = (logical * 2 / 3).clamp(1, 16);
    let mut input = io::stdin().lock();
    let cfg = crate::line(&mut input)?;
    let mut bytes = Vec::new();
    let max = 22 * 48000 * 4;
    input
        .take(max + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "Invalid test input")?;
    if bytes.len() as u64 > max || bytes.len() % 4 != 0 {
        return Err("Invalid test length".into());
    }
    let dry: Vec<f32> = if bytes.is_empty() {
        // Harmonic voiced signal with a changing fundamental and pauses.
        let mut theta = 0.0_f32;
        (0..192000)
            .map(|i| {
                let t = i as f32 / 48000.;
                theta += std::f32::consts::TAU * (121. + 22. * (3.4 * t).sin()) / 48000.;
                let env = (t * 11.).sin().abs() * [0.03, 0.005, 0.067, 0.016][i / 48000];
                env * (theta.sin()
                    + 0.45 * (theta * 2.).sin()
                    + 0.25 * (theta * 3.).sin()
                    + 0.12 * (theta * 7.).sin())
            })
            .collect()
    } else {
        bytes
            .chunks_exact(4)
            .map(|v| f32::from_le_bytes([v[0], v[1], v[2], v[3]]))
            .collect()
    };
    if dry.len() < 19200 || dry.iter().any(|v| !v.is_finite() || v.abs() > 8.) {
        return Err("Invalid reference audio".into());
    }
    if devices {
        let baseline = device_pass(dir, &cfg, &dry, seconds, 0)?;
        let loaded = device_pass(dir, &cfg, &dry, seconds, workers)?;
        println!(
            "{}",
            serde_json::json!({"baseline":baseline,"loaded":loaded,
            "secondsPerPass":seconds,"dspMs":LATENCY as f64/48.,"loadWorkers":workers,
            "silent":true,"source":if bytes.is_empty(){"generated"}else{"reference"}})
        );
        return Ok(());
    }
    if soak {
        // Bound long-running load to four logical CPUs, even on large systems.
        let workers = workers.min(4);
        let loaded = phase(dir, &cfg, &dry, seconds, workers)?;
        println!(
            "{}",
            serde_json::json!({"loaded":loaded,"loadWorkers":workers,"logicalCpus":logical,
            "seconds":seconds,"dspMs":LATENCY as f64/48.,
            "source":if bytes.is_empty(){"generated"}else{"reference"}})
        );
        return Ok(());
    }
    let baseline = phase(dir, &cfg, &dry, seconds, 0)?;
    let loaded = phase(dir, &cfg, &dry, seconds, workers)?;
    println!(
        "{}",
        serde_json::json!({"baseline":baseline,"loaded":loaded,"loadWorkers":workers,"logicalCpus":logical,
        "secondsPerPass":seconds,"dspMs":LATENCY as f64/48.,"sameOutput":baseline.fingerprint==loaded.fingerprint,
        "source":if bytes.is_empty(){"generated"}else{"reference"}})
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn short_cpu_spikes_are_visible_after_the_session_average_falls() {
        let mut meter = Meter::new();
        meter.cpu = Some(1.);
        meter.update_cpu(0.25, 1.05);
        assert_eq!(meter.recent, None);
        meter.update_cpu(2., 1.5);
        meter.update_cpu(4., 1.625);
        assert_eq!(meter.recent, Some(6.25));
        assert_eq!(meter.peak, Some(25.));
    }

    #[test]
    fn deadline_counters_and_histogram() {
        let mut m = Meter::new();
        assert_eq!(m.snapshot().blocks, 0);
        for _ in 0..98 {
            m.record(Duration::from_micros(1090))
        }
        m.record(STEP);
        m.record(Duration::from_millis(22));
        let s = m.snapshot();
        assert_eq!((s.blocks, s.over_budget, s.max_ms), (100, 1, 22.));
        assert!((10.0..10.1).contains(&s.p99_ms));
        assert!(s.mean_ms < 1.5);
    }
}
