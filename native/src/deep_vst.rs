//! Single-channel VST2 adapter for Equalizer APO and the desktop renderer.
//! A fourth hop buffers arbitrary host packets. Rust Live feeds exact hops.
mod deep;
use std::ffi::{c_char, c_void};
type Ptr = *mut c_void;
type Callback = unsafe extern "C" fn(*mut Effect, i32, i32, isize, Ptr, f32) -> isize;
type Process = unsafe extern "C" fn(*mut Effect, *mut *mut f32, *mut *mut f32, i32);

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
struct Adapter {
    net: deep::Deep,
    io: [f32; 480],
    used: usize,
    enabled: bool,
}
impl Adapter {
    fn new() -> Self {
        Self {
            net: deep::Deep::new(),
            io: [0.; 480],
            used: 0,
            enabled: true,
        }
    }
    fn step(&mut self, x: f32) -> f32 {
        if !self.enabled {
            return x;
        }
        let y = self.io[self.used];
        self.io[self.used] = if x.is_finite() {
            x.clamp(-128., 128.)
        } else {
            0.
        };
        self.used += 1;
        if self.used == 480 {
            self.net.process(&mut self.io);
            self.used = 0;
        }
        if y.is_finite() { y } else { 0. }
    }
}
unsafe extern "C" fn set(_: *mut Effect, _: i32, _: f32) {}
unsafe extern "C" fn get(_: *mut Effect, _: i32) -> f32 {
    0.
}
unsafe extern "C" fn dispatch(
    e: *mut Effect,
    op: i32,
    _: i32,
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
            0 | 11 | 71 | 72 => 1,
            1 => {
                drop(Box::from_raw((*e).object));
                drop(Box::from_raw(e));
                1
            }
            10 => {
                (*(*e).object).enabled = opt == 48000.;
                1
            }
            12 => {
                if val == 0 {
                    let state = &mut *(*e).object;
                    let active = state.enabled;
                    *state = Adapter::new();
                    state.enabled = active;
                }
                1
            }
            35 => 1,
            45 | 47 | 48 if !p.is_null() => {
                let name = if op == 47 {
                    c"Mic Control"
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
    Box::into_raw(Box::new(Effect {
        magic: 0x56737450,
        dispatcher: dispatch,
        process: audio::<true>,
        set,
        get,
        programs: 1,
        parameters: 0,
        inputs: 1,
        outputs: 1,
        flags: 16,
        reserved: [0; 2],
        delay: 1920,
        realtime: 0,
        offline: 0,
        ratio: 1.,
        object: Box::into_raw(Box::new(Adapter::new())),
        user: std::ptr::null_mut(),
        id: i32::from_be_bytes(*b"McD3"),
        version: 1000,
        replacing: audio::<false>,
        double: std::ptr::null_mut(),
        future: [0; 56],
    }))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn arbitrary_packet_delay_matches_native_hops() {
        let mut a = Adapter::new();
        let mut d = deep::Deep::new();
        let mut prev = [0.; 480];
        for j in 0..55 {
            let mut x = std::array::from_fn(|i| ((480 * j + i) as f32 * 0.031).sin() * 0.1);
            for (&v, &p) in x.iter().zip(&prev) {
                assert_eq!(a.step(v), p)
            }
            d.process(&mut x);
            prev = x;
        }
    }
}
