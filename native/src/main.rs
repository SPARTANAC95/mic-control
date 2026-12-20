//! Audio endpoints open only for an explicit, pinned live session or silent
//! clock check. EOF on the live control pipe ends the session.
mod adaptive;
mod deep;
mod diagnostics;
mod dsp;
mod focus;
mod gate;
mod interpolate;
mod perf;
mod stream;
mod transport;
mod vst;
use dsp::{LATENCY, Spec};
use serde::{Deserialize, Serialize};
use std::{
    cell::Cell,
    io::{self, BufRead, Read, Write},
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    thread,
    time::{Duration, Instant},
};
use stream::{Handoff, Slot, Stream};
const HEADER: u64 = 256 * 1024;

fn plugins() -> Result<PathBuf, String> {
    let exe = std::env::current_exe().map_err(|_| "Cannot locate engine")?;
    Ok(exe
        .ancestors()
        .nth(3)
        .ok_or("Invalid engine folder")?
        .join("plugins"))
}
fn line(input: &mut impl BufRead) -> Result<String, String> {
    let mut text = String::new();
    let n = input
        .take(HEADER)
        .read_line(&mut text)
        .map_err(|_| "Control channel lost")?;
    if n == 0 || !text.ends_with('\n') {
        return Err("Incomplete control message".into());
    }
    Ok(text)
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase", deny_unknown_fields)]
enum Command {
    Start {
        input: String,
        output: String,
        volume: Option<f32>,
        route: String,
        muted: bool,
        serial: u64,
        graph: Spec,
    },
    Update {
        serial: u64,
        graph: Spec,
    },
    Mute {
        muted: bool,
        #[serde(default)]
        revision: u32,
    },
    Volume {
        volume: f32,
    },
    Stop,
    Ping,
}
#[derive(Serialize, Clone, Copy)]
#[serde(rename_all = "camelCase")]
struct Status {
    #[serde(flatten)]
    stats: transport::Stats,
    serial: u64,
    gate_db: Option<f32>,
    latency_ms: f64,
    muted: bool,
    dsp_invalid: u64,
    dsp_clipped: u64,
    #[serde(flatten)]
    perf: perf::Snapshot,
    assembly_ms: f64,
}
#[derive(Default)]
struct Signals {
    stop: AtomicBool,
    muted: AtomicU64,
    volume: std::sync::atomic::AtomicU32,
    bus: Arc<Handoff>,
    beat: AtomicBool,
    // Only command parsing and plugin preparation touch this mutex.
    // Rapid edits always replace the last unprepared request.
    pending: Mutex<Option<(u64, Spec)>>,
    status: Slot<Status>,
}
fn render(dir: &Path) -> Result<(), String> {
    let mut input = io::stdin().lock();
    let spec: Spec =
        serde_json::from_str(&line(&mut input)?).map_err(|_| "Invalid preview configuration")?;
    let mut src = Vec::new();
    let max = 22 * 48_000 * 4;
    input
        .take(max + 1)
        .read_to_end(&mut src)
        .map_err(|_| "Could not read preview")?;
    if src.is_empty() || src.len() as u64 > max || src.len() % 4 != 0 {
        return Err("Invalid preview length".into());
    }
    let mut data = Vec::with_capacity(src.len() / 4 + LATENCY);
    for s in src.chunks_exact(4) {
        let v = f32::from_le_bytes([s[0], s[1], s[2], s[3]]);
        if !v.is_finite() || v.abs() > 8. {
            return Err("Invalid input".into());
        }
        data.push(v);
    }
    let mut engine = Stream::new(spec.build(dir, 1)?, Arc::default());
    data.resize(data.len() + dsp::FLUSH, 0.);
    let mut rendered = Vec::with_capacity(data.len());
    for packet in data.chunks(317) {
        engine.process(packet, |out| rendered.extend_from_slice(out));
    }
    if engine.invalid != 0 {
        return Err("A plugin produced invalid samples".into());
    }
    for (bytes, v) in src.chunks_exact_mut(4).zip(&rendered[LATENCY..]) {
        bytes.copy_from_slice(&v.to_le_bytes());
    }
    io::stdout()
        .lock()
        .write_all(&src)
        .map_err(|_| "Preview output closed".into())
}

// Monitoring volume is applied after the entire graph, never to the mic,
// gate detector, limiter or live cable. Slew changes across one 10 ms frame.
fn listen_frame(frame: &dsp::Frame, level: &mut f32, target: f32) -> dsp::Frame {
    let mut out = [0.; dsp::BLOCK];
    let step = (target - *level) / dsp::BLOCK as f32;
    for (i, (x, y)) in frame.iter().zip(&mut out).enumerate() {
        *y = (x * (*level + step * (i + 1) as f32)).clamp(-1., 1.);
    }
    *level = target;
    out
}

#[test]
fn headphone_volume_never_changes_the_graph() {
    let original = [0.5; dsp::BLOCK];
    let mut level = 0.;
    let faded = listen_frame(&original, &mut level, 1.);
    assert!(faded[0] < 0.002 && faded[479] == 0.5);
    assert_eq!(listen_frame(&original, &mut level, 1.), original);
    assert_eq!(listen_frame(&original, &mut level, 0.)[479], 0.);
    assert_eq!(listen_frame(&original, &mut level, 0.), [0.; dsp::BLOCK]);
}

fn run(simulate: bool, listen: bool, dir: &Path) -> Result<(), String> {
    let input = io::stdin();
    let first = line(&mut input.lock())?;
    let Command::Start {
        input: source,
        output,
        volume,
        route,
        muted,
        serial,
        graph,
    } = serde_json::from_str(&first).map_err(|_| "Invalid start request")?
    else {
        return Err("Start the engine first".into());
    };
    let shared = Arc::new(Signals::default());
    match (listen, volume) {
        (true, Some(v)) if (0.0..=1.5).contains(&v) => {
            shared.volume.store(v.to_bits(), Ordering::Release)
        }
        (false, None) => (),
        _ => return Err("Invalid monitor volume.".into()),
    }
    shared.muted.store(u64::from(muted), Ordering::Release);
    let control = shared.clone();
    // Immediate mute and fail-closed shutdown, even when building a new graph.
    thread::spawn(move || {
        let mut input = input.lock();
        while let Ok(s) = line(&mut input) {
            let Ok(cmd) = serde_json::from_str::<Command>(&s) else {
                break;
            };
            match cmd {
                Command::Stop | Command::Start { .. } => break,
                Command::Mute { muted, revision } => control.muted.store(
                    (u64::from(revision) << 1) | u64::from(muted),
                    Ordering::Release,
                ),
                Command::Update { serial, graph } => {
                    if let Ok(mut pending) = control.pending.lock() {
                        *pending = Some((serial, graph));
                    } else {
                        break;
                    }
                }
                Command::Volume { volume } => {
                    if !listen || !(0.0..=1.5).contains(&volume) {
                        break;
                    }
                    control.volume.store(volume.to_bits(), Ordering::Release);
                }
                Command::Ping => {}
            }
            control.beat.store(true, Ordering::Release);
        }
        control.stop.store(true, Ordering::Release);
    });
    let mut engine = Stream::new(graph.build(dir, serial)?, shared.bus.clone());
    if shared.stop.load(Ordering::Acquire) {
        return Ok(());
    }
    let audio = shared.clone();
    let worker = thread::spawn(move || {
        let latest = Cell::new(engine.status());
        let perf = std::cell::RefCell::new(perf::Meter::new());
        let pending = Cell::new(0);
        let mut level = 0.;
        let mut process = |samples: &[f32], emit: &mut dyn FnMut(&dsp::Frame)| {
            let mut start = Instant::now();
            engine.process(samples, |out| {
                if listen {
                    let target = f32::from_bits(audio.volume.load(Ordering::Acquire));
                    emit(&listen_frame(out, &mut level, target));
                } else {
                    emit(out);
                }
                perf.borrow_mut().record(start.elapsed());
                start = Instant::now();
            });
            pending.set(engine.pending());
            latest.set(engine.status());
        };
        let final_status = Cell::new(None);
        let report = |stats: transport::Stats| {
            let (serial, gate_db, dsp_invalid, dsp_clipped) = latest.get();
            let status = Status {
                stats,
                serial,
                perf: perf.borrow_mut().snapshot(),
                assembly_ms: pending.get() as f64 / 48.,
                gate_db,
                dsp_invalid,
                dsp_clipped,
                latency_ms: LATENCY as f64 / 48.,
                muted: stats.mute_applied,
            };
            if audio.stop.load(Ordering::Acquire) {
                final_status.set(Some(status));
            } else {
                let _ = audio.status.put(status);
            }
        };
        let result = if simulate {
            let mut tick = 0;
            let mut prev = 0;
            while !audio.stop.load(Ordering::Acquire) {
                let mut block = [0_f32; 480];
                for x in &mut block {
                    *x = 0.01 * (tick as f32 * 0.017).sin();
                    tick = (tick + 1) % 48000;
                }
                process(&block, &mut |_| {});
                let state = audio.muted.load(Ordering::Acquire);
                if tick % 4800 == 0 || state != prev {
                    prev = state;
                    report(transport::Stats {
                        mute_applied: state & 1 != 0,
                        mute_revision: (state >> 1) as u32,
                        ..Default::default()
                    });
                }
                thread::sleep(Duration::from_millis(10));
            }
            let state = audio.muted.load(Ordering::Acquire);
            report(transport::Stats {
                mute_applied: state & 1 != 0,
                mute_revision: (state >> 1) as u32,
                ..Default::default()
            });
            Ok(())
        } else {
            transport::run::<false>(
                &source,
                if listen {
                    transport::Output::Headphones(&output)
                } else {
                    transport::Output::Cable(&output)
                },
                &route,
                &audio.stop,
                &audio.muted,
                process,
                report,
            )
        };
        // Unload VST instances on their owning control thread after the streams close.
        (result, engine, final_status.get())
    });
    let mut rejected: Option<(u64, String)> = None;
    let mut heartbeat = Instant::now();
    let mut issue = None;
    while !worker.is_finished() && !shared.stop.load(Ordering::Acquire) {
        if heartbeat.elapsed() > Duration::from_secs(8) {
            issue = Some("Mic Control heartbeat stopped".to_string());
            break;
        }
        if let Some(status) = shared.status.take() {
            let mut message = serde_json::to_value(status).unwrap_or_default();
            if let Some((serial, reason)) = &rejected {
                message["rejected"] = (*serial).into();
                message["reason"] = reason.as_str().into();
            }
            if writeln!(io::stdout().lock(), "{message}").is_err() {
                break;
            }
        }
        drop(shared.bus.old.take());
        thread::sleep(Duration::from_millis(15));
        if shared.beat.swap(false, Ordering::AcqRel) {
            heartbeat = Instant::now();
        }
        if shared.bus.next.empty() {
            let queued = shared.pending.lock().ok().and_then(|mut g| g.take());
            if let Some((serial, graph)) = queued {
                match graph.build(dir, serial) {
                    Ok(graph) => {
                        rejected = None;
                        let _ = shared.bus.next.put(graph);
                    }
                    // Keep the last working sound if a draft cannot be loaded.
                    // The next edit can replace it. Mute/stop remain independent.
                    Err(e) => rejected = Some((serial, e)),
                }
            }
        }
    }
    shared.stop.store(true, Ordering::Release);
    let (outcome, engine, last) = worker.join().map_err(|_| "The audio worker stopped")?;
    if let Some(status) = last.or_else(|| shared.status.take()) {
        let mut message = serde_json::to_value(status).unwrap_or_default();
        message["ended"] = true.into();
        let _ = writeln!(io::stdout().lock(), "{message}");
    }
    drop(engine);
    if let Some(e) = issue {
        return Err(e);
    }
    outcome
}
fn main() {
    let cmd = std::env::args().nth(1);
    let result = plugins().and_then(|dir| match cmd.as_deref() {
        Some("--render") => render(&dir),
        Some("--bench") => perf::benchmark(&dir, false, false),
        Some("--soak") => perf::benchmark(&dir, false, true),
        Some("--check-io") => perf::benchmark(&dir, true, false),
        Some("--probe") => transport::probe(
            &std::env::args().nth(2).unwrap_or_default(),
            &std::env::args().nth(3).unwrap_or_default(),
        ),
        Some("--live") => run(false, false, &dir),
        Some("--listen") => run(false, true, &dir),
        Some("--simulate-listen") => run(true, true, &dir),
        Some("--simulate") => run(true, false, &dir),
        Some("--version") => {
            println!("Mic Control Rust Live 1.9");
            Ok(())
        }
        _ => Err("Choose a valid Mic Control mode".into()),
    });
    if let Err(e) = result {
        eprintln!("{e}");
        std::process::exit(1)
    }
}
