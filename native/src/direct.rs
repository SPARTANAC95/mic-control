//! Smart Gate reads the same DF3 hop as the denoiser. No second FIFO or network.
use super::{Effect, Ptr, gate::SmartGate};
use std::sync::atomic::{AtomicU32, Ordering::Relaxed};

pub(super) const N: usize = 5;
// Name (at most seven bytes), minimum, maximum, fallback. See chain.smart_gate_params.
const PARAM: [(&str, f32, f32, f32); N] = [
    ("Thresh", -80., -10., -45.),
    ("Range", 6., 60., 25.),
    ("Attack", 0.1, 20., 1.),
    ("Hold", 0., 500., 100.),
    ("Release", 20., 1000., 200.),
];

// The host can set parameters independently of processing. Only the audio
// thread owns the detector. Suspending the VST clears audio but retains controls.
pub(super) struct Controls([AtomicU32; N]);

impl Default for Controls {
    fn default() -> Self {
        Self(std::array::from_fn(|i| {
            let (_, lo, hi, value) = PARAM[i];
            AtomicU32::new(((value - lo) / (hi - lo)).to_bits())
        }))
    }
}
fn physical(index: usize, value: f32) -> f32 {
    let (_, lo, hi, _) = PARAM[index];
    ((lo + value * (hi - lo)) * 100.).round() * 0.01
}

pub(super) struct Detector {
    values: [u32; N],
    pub(super) inner: SmartGate,
}

impl Detector {
    fn new_gate(values: [u32; N]) -> SmartGate {
        let [thresh, range, attack, hold, release] =
            std::array::from_fn(|i| physical(i, f32::from_bits(values[i])));
        SmartGate::new(thresh, range, attack, hold, release).with_soft_tails(true)
    }
    pub(super) fn new() -> Self {
        let values = Controls::default().0.map(|v| v.into_inner());
        Self {
            values,
            inner: Self::new_gate(values),
        }
    }
    pub(super) fn configure(&mut self, controls: &Controls) {
        let values = std::array::from_fn(|i| controls.0[i].load(Relaxed));
        if self.values != values {
            self.inner = Self::new_gate(values);
            self.values = values;
        }
    }
}

// SAFETY: the host owns a live effect until effClose. These callbacks never
// borrow the mutable processing state or access pointers after returning.
pub(super) unsafe extern "C" fn set(e: *mut Effect, i: i32, v: f32) {
    if !e.is_null() && (i as usize) < N && v.is_finite() {
        let c = unsafe { &(*e.cast::<super::Instance>()).controls };
        c.0[i as usize].store(v.clamp(0., 1.).to_bits(), Relaxed);
    }
}
pub(super) unsafe extern "C" fn get(e: *mut Effect, i: i32) -> f32 {
    if e.is_null() || i as usize >= N {
        return 0.;
    }
    let c = unsafe { &(*e.cast::<super::Instance>()).controls };
    f32::from_bits(c.0[i as usize].load(Relaxed))
}
pub(super) unsafe fn describe(e: *mut Effect, op: i32, i: i32, ptr: Ptr) -> isize {
    let Some(&(name, ..)) = PARAM.get(i as usize) else {
        return 0;
    };
    if op == 26 {
        return 1;
    }
    if ptr.is_null() {
        return 0;
    }
    let display;
    let text = match op {
        6 => {
            if i < 2 {
                "dB"
            } else {
                "ms"
            }
        }
        7 => {
            display = format!("{:.2}", physical(i as usize, unsafe { get(e, i) }));
            &display
        }
        8 => name,
        _ => return 0,
    };
    let n = text.len().min(7);
    // VST2 parameter text has eight bytes including the terminator.
    unsafe {
        std::ptr::copy_nonoverlapping(text.as_ptr(), ptr.cast::<u8>(), n);
        *ptr.cast::<u8>().add(n) = 0;
    }
    1
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn controls_survive_suspend_and_bad_values() {
        let e = super::super::VSTPluginMain(None);
        unsafe {
            assert_eq!((*e).parameters, N as i32);
            assert!((*e).user.is_null());
            let mut host = [0xacab0001_u32; N];
            (*e).user = host.as_mut_ptr().cast();
            for (i, &(name, lo, hi, def)) in PARAM.iter().enumerate() {
                let mut text = [0_u8; 9];
                text[8] = 99;
                let idx = i as i32;
                assert_eq!(describe(e, 8, idx, text.as_mut_ptr().cast()), 1);
                assert_eq!(text[8], 99);
                assert_eq!(&text[..name.len()], name.as_bytes());
                assert!((physical(i, get(e, idx)) - def).abs() < 0.001);
                set(e, idx, -4.);
                assert!((physical(i, get(e, idx)) - lo).abs() < 0.001);
                set(e, idx, 2.);
                set(e, idx, f32::NAN);
                assert!((physical(i, get(e, idx)) - hi).abs() < 0.001);
                set(e, idx, 0.25);
            }
            set(e, -1, 1.);
            set(e, 5, 1.);
            assert_eq!(get(e, 5), 0.);
            let dispatch = (*e).dispatcher;
            dispatch(e, 12, 0, 0, std::ptr::null_mut(), 0.);
            dispatch(e, 12, 0, 1, std::ptr::null_mut(), 0.);
            assert_eq!(get(e, 0), 0.25);
            let mut input = [0.0_f32; 481];
            let mut ptr = input.as_mut_ptr();
            ((*e).replacing)(e, &mut ptr, &mut ptr, 481);
            let g = &(*(*e).object).gate.inner;
            assert!(g.threshold() <= -62.5);
            assert_eq!((*e).user, host.as_mut_ptr().cast());
            dispatch(e, 1, 0, 0, std::ptr::null_mut(), 0.);
            assert_eq!(host, [0xacab0001; N]);
        }
    }
}
