//! Single-channel VST2 adapter for Equalizer APO and the desktop renderer.
//! A fourth hop buffers arbitrary host packets. Rust Live feeds exact hops.
mod deep;
#[cfg(feature = "direct-gate")]
mod direct;
#[cfg(feature = "direct-gate")]
#[allow(dead_code)] // the standalone engine also displays the instantaneous threshold
mod gate;
#[cfg(feature = "direct-gate")]
mod guard;

use std::ffi::{c_char, c_void};
type Ptr = *mut c_void;
type Callback = unsafe extern "C" fn(*mut Effect, i32, i32, isize, Ptr, f32) -> isize;
type Process = unsafe extern "C" fn(*mut Effect, *mut *mut f32, *mut *mut f32, i32);
const DELAY: i32 = 4 * 480;

#[repr(C)]
struct Effect {
    magic: i32,
    dispatcher: Callback,
    process: Process,
    set: unsafe extern "C" fn(*mut Effect, i32, f32),
    get: unsafe extern "C" fn(*mut Effect, i32) -> f32,
    programs: i32,
    parameters: i32,
    inputs: i32,
    outputs: i32,
    flags: i32,
    reserved: [isize; 2],
    delay: i32,
    realtime: i32,
    offline: i32,
    ratio: f32,
    object: *mut Adapter,
    user: Ptr,
    id: i32,
    version: i32,
    replacing: Process,
    double: Ptr,
    future: [u8; 56],
}
const _: () = assert!(size_of::<Effect>() == 192);
// Equalizer APO may put its own instance pointer in AEffect.user. Keep
// controls in our allocation, separate from both the host slot and DSP state.
// repr(C) makes the effect pointer also the pointer to its owning instance.
#[repr(C)]
struct Instance {
    effect: Effect,
    #[cfg(feature = "direct-gate")]
    controls: direct::Controls,
}

struct Adapter {
    net: deep::Deep,
    #[cfg(feature = "direct-gate")]
    gate: direct::Detector,
    #[cfg(feature = "direct-gate")]
    guard: guard::InputGuard,
    io: [f32; 480],
    used: usize,
    enabled: bool,
}
impl Adapter {
    fn new() -> Self {
        Self {
            net: deep::Deep::new(),
            #[cfg(feature = "direct-gate")]
            gate: direct::Detector::new(),
            #[cfg(feature = "direct-gate")]
            guard: guard::InputGuard::default(),
            io: [0.; 480],
            used: 0,
            enabled: true,
        }
    }
    fn clear(&mut self) {
        self.net.reset();
        self.io.fill(0.);
        self.used = 0;
        #[cfg(feature = "direct-gate")]
        {
            self.gate = direct::Detector::new();
            self.guard = guard::InputGuard::default();
        }
    }
    fn step(&mut self, x: f32) -> f32 {
        if !self.enabled {
            return if x.is_finite() { x } else { 0. };
        }
        let y = self.io[self.used];
        self.io[self.used] = if cfg!(feature = "direct-gate") {
            x // guard interpolates damaged samples before running DF3
        } else if x.is_finite() {
            x.clamp(-128., 128.)
        } else {
            0.
        };
        self.used += 1;
        if self.used == 480 {
            #[cfg(feature = "direct-gate")]
            self.guard.repair(&mut self.io);
            self.net.process(&mut self.io);
            #[cfg(feature = "direct-gate")]
            self.gate.inner.process(&mut self.io, Some(self.net.snr_db));
            self.used = 0;
        }
        if y.is_finite() { y } else { 0. }
    }
}
#[cfg(feature = "direct-gate")]
use direct::{get, set};
#[cfg(not(feature = "direct-gate"))]
unsafe extern "C" fn set(_: *mut Effect, _: i32, _: f32) {}
#[cfg(not(feature = "direct-gate"))]
unsafe extern "C" fn get(_: *mut Effect, _: i32) -> f32 {
    0.
}
unsafe extern "C" fn dispatch(
    e: *mut Effect,
    op: i32,
    _index: i32,
    val: isize,
    p: Ptr,
    opt: f32,
) -> isize {
    if e.is_null() {
        return 0;
    }
    // SAFETY: the host retains the effect until effClose, with exclusive
    // access for configuration while audio is suspended.
    unsafe {
        match op {
            0 | 11 | 71 => 1,
            1 => {
                drop(Box::from_raw((*e).object));
                drop(Box::from_raw(e.cast::<Instance>()));
                1
            }
            #[cfg(feature = "direct-gate")]
            6..=8 | 26 => direct::describe(e, op, _index, p),
            10 => {
                let state = &mut *(*e).object;
                let enabled = opt == 48000.;
                if enabled != state.enabled {
                    // Never replay audio buffered before a format transition.
                    state.clear();
                    state.enabled = enabled;
                    (*e).delay = if enabled { DELAY } else { 0 };
                }
                1
            }
            12 | 72 => {
                // Hosts can stop and resume processing without a mains cycle.
                // Discard queued speech and recurrent state on either stop.
                if op == 72 || val == 0 {
                    (*(*e).object).clear();
                }
                1
            }
            35 => 1,
            45 | 47 | 48 if !p.is_null() => {
                let name = if op == 47 {
                    c"Mic Control"
                } else if cfg!(feature = "direct-gate") {
                    c"DF3 Smart Gate"
                } else {
                    c"DeepFilterNet3"
                };
                std::ptr::copy_nonoverlapping(
                    name.as_ptr(),
                    p.cast::<c_char>(),
                    name.to_bytes_with_nul().len(),
                );
                1
            }
            49 => 1000,
            58 => 2400,
            _ => 0,
        }
    }
}
unsafe extern "C" fn audio<const ADD: bool>(
    e: *mut Effect,
    ins: *mut *mut f32,
    outs: *mut *mut f32,
    count: i32,
) {
    if e.is_null() || ins.is_null() || outs.is_null() || count <= 0 {
        return;
    }
    // SAFETY: a mono VST host supplies count samples per channel, possibly in-place.
    unsafe {
        let (input, output) = (*ins, *outs);
        if input.is_null() || output.is_null() {
            return;
        }
        let a = &mut *(*e).object;
        #[cfg(feature = "direct-gate")]
        a.gate.configure(&(*e.cast::<Instance>()).controls);
        for i in 0..count as usize {
            let y = a.step(*input.add(i));
            if ADD {
                *output.add(i) += y
            } else {
                *output.add(i) = y
            }
        }
    }
}

#[unsafe(no_mangle)]
extern "C" fn VSTPluginMain(_: Option<Callback>) -> *mut Effect {
    let effect = Effect {
        magic: 0x56737450,
        dispatcher: dispatch,
        process: audio::<true>,
        set,
        get,
        programs: 1,
        #[cfg(feature = "direct-gate")]
        parameters: direct::N as i32,
        #[cfg(not(feature = "direct-gate"))]
        parameters: 0,
        inputs: 1,
        outputs: 1,
        flags: 16,
        reserved: [0; 2],
        delay: DELAY,
        realtime: 0,
        offline: 0,
        ratio: 1.,
        object: Box::into_raw(Box::new(Adapter::new())),
        user: std::ptr::null_mut(),
        id: i32::from_be_bytes(if cfg!(feature = "direct-gate") {
            *b"McG3"
        } else {
            *b"McD3"
        }),
        version: 1000,
        replacing: audio::<false>,
        double: std::ptr::null_mut(),
        future: [0; 56],
    };
    Box::into_raw(Box::new(Instance {
        effect,
        #[cfg(feature = "direct-gate")]
        controls: direct::Controls::default(),
    }))
    .cast::<Effect>()
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stop_or_rate_change_drops_partial_packets_and_hidden_state() {
        let e = VSTPluginMain(None);
        let signal: Vec<_> = (0..480 * 14 + 137)
            .map(|i| 0.14 * (i as f32 * 0.021).sin() + 0.06 * (i as f32 * 0.044).sin())
            .collect();
        // SAFETY: a single test host owns the effect and both channel
        // arrays for every synchronous in-place call through effClose.
        unsafe {
            let dispatch = (*e).dispatcher;
            let render = |data: &mut [f32]| {
                for block in data.chunks_mut(317) {
                    let mut input = block.as_mut_ptr();
                    let mut output = input;
                    ((*e).replacing)(e, &mut input, &mut output, block.len() as i32);
                }
            };
            let mut fresh = signal.clone();
            render(&mut fresh);
            assert!(fresh.iter().any(|v| v.abs() > 1e-5));
            for (stop, start) in [(72, 71), (12, 12)] {
                dispatch(e, stop, 0, 0, std::ptr::null_mut(), 0.);
                dispatch(e, start, 0, 1, std::ptr::null_mut(), 0.);
                let mut actual = signal.clone();
                render(&mut actual);
                assert_eq!(actual, fresh);
            }
            dispatch(e, 10, 0, 0, std::ptr::null_mut(), 44100.);
            assert_eq!((*e).delay, 0);
            let mut bypass = [0.1, f32::INFINITY, -0.2, f32::NAN, f32::NEG_INFINITY];
            render(&mut bypass);
            assert_eq!(bypass, [0.1, 0., -0.2, 0., 0.]);
            dispatch(e, 10, 0, 0, std::ptr::null_mut(), 48000.);
            assert_eq!((*e).delay, 1920);
            let mut actual = signal;
            render(&mut actual);
            assert_eq!(actual, fresh);
            dispatch(e, 1, 0, 0, std::ptr::null_mut(), 0.);
        }
    }

    #[test]
    fn arbitrary_packet_delay_matches_native_hops() {
        let mut a = Adapter::new();
        let mut d = deep::Deep::new();
        #[cfg(feature = "direct-gate")]
        let mut detector = direct::Detector::new();
        let mut prev = [0.; 480];
        for j in 0..55 {
            let mut x = std::array::from_fn(|i| ((480 * j + i) as f32 * 0.031).sin() * 0.1);
            for (&v, &p) in x.iter().zip(&prev) {
                assert_eq!(a.step(v), p)
            }
            d.process(&mut x);
            #[cfg(feature = "direct-gate")]
            detector.inner.process(&mut x, Some(d.snr_db));
            prev = x;
        }
    }
}
