//! Fixed-latency streaming and single-slot handoff. Never destroy a running
//! effect or wait for the UI on the capture thread.
use crate::dsp::{BLOCK, Frame, Graph};
use std::{
    cell::UnsafeCell,
    mem::MaybeUninit,
    sync::{
        Arc,
        atomic::{AtomicU8, Ordering},
    },
};

pub struct Slot<T> {
    state: AtomicU8,
    value: UnsafeCell<MaybeUninit<T>>,
}
// SAFETY: an empty or full slot must be reserved via CAS before exclusive
// access. Release publishes either a complete value or an empty slot.
unsafe impl<T: Send> Sync for Slot<T> {}
impl<T> Default for Slot<T> {
    fn default() -> Self {
        Self {
            state: AtomicU8::new(0),
            value: UnsafeCell::new(MaybeUninit::uninit()),
        }
    }
}
impl<T> Slot<T> {
    pub fn empty(&self) -> bool {
        self.state.load(Ordering::Acquire) == 0
    }
    pub fn put(&self, t: T) -> Result<(), T> {
        if self
            .state
            .compare_exchange(0, 1, Ordering::Acquire, Ordering::Relaxed)
            .is_err()
        {
            return Err(t);
        }
        unsafe {
            (*self.value.get()).write(t);
        }
        self.state.store(2, Ordering::Release);
        Ok(())
    }
    pub fn take(&self) -> Option<T> {
        if self
            .state
            .compare_exchange(2, 1, Ordering::Acquire, Ordering::Relaxed)
            .is_err()
        {
            return None;
        }
        let t = unsafe { (*self.value.get()).assume_init_read() };
        self.state.store(0, Ordering::Release);
        Some(t)
    }
}
impl<T> Drop for Slot<T> {
    fn drop(&mut self) {
        drop(self.take());
    }
}

#[derive(Default)]
pub struct Handoff {
    pub next: Slot<Box<Graph>>,
    pub old: Slot<Box<Graph>>,
}
pub struct Stream {
    active: Box<Graph>,
    next: Option<Box<Graph>>,
    frame: Frame,
    ready: Frame,
    used: usize,
    age: usize,
    bus: Arc<Handoff>,
    pub invalid: u64,
    pub clipped: u64,
}
const PRIME: usize = 12 * BLOCK;
const FADE: usize = 3 * BLOCK;
impl Stream {
    pub fn new(active: Box<Graph>, bus: Arc<Handoff>) -> Self {
        Self {
            active,
            next: None,
            frame: [0.; BLOCK],
            ready: [0.; BLOCK],
            used: 0,
            age: 0,
            bus,
            invalid: 0,
            clipped: 0,
        }
    }
    pub fn status(&self) -> (u64, Option<f32>, u64, u64) {
        (
            self.active.id,
            self.active.threshold,
            self.invalid,
            self.clipped,
        )
    }
    fn block(&mut self) {
        if self.next.is_none() && self.bus.old.empty() {
            self.next = self.bus.next.take();
            self.age = 0;
        }
        self.ready = self.frame;
        let count = self.active.invalid;
        self.active.process(&mut self.ready);
        self.invalid += self.active.invalid - count;
        if let Some(incoming) = &mut self.next {
            incoming.process(&mut self.frame);
            if self.age >= PRIME {
                for i in 0..BLOCK {
                    let u = ((self.age - PRIME + i + 1) as f32 / FADE as f32).min(1.);
                    let weight = u * u * (3. - 2. * u);
                    self.ready[i] += (self.frame[i] - self.ready[i]) * weight;
                }
            }
            self.age += BLOCK;
            if self.age >= PRIME + FADE {
                std::mem::swap(&mut self.active, incoming);
                // Only this producer can fill old, and we reserved an empty
                // slot before starting the fade. Consumer may only empty it.
                if let Some(done) = self.next.take() {
                    let _ = self.bus.old.put(done);
                }
            }
        }
        for x in &mut self.ready {
            if !x.is_finite() {
                self.invalid += 1;
                *x = 0.;
            }
            if x.abs() > 1.0 {
                self.clipped += 1;
                *x = x.clamp(-1., 1.);
            }
        }
    }
    pub fn process(&mut self, mut samples: &mut [f32]) {
        while !samples.is_empty() {
            let n = (BLOCK - self.used).min(samples.len());
            let range = self.used..self.used + n;
            self.frame[range.clone()].copy_from_slice(&samples[..n]);
            samples[..n].copy_from_slice(&self.ready[range]);
            samples = &mut samples[n..];
            self.used += n;
            if self.used == BLOCK {
                self.block();
                self.used = 0;
            }
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::dsp::{LATENCY, Spec};
    use std::path::Path;
    fn plain(gain: f64, id: u64) -> Box<Graph> {
        Spec {
            gain,
            stages: vec![],
        }
        .build(Path::new("."), id)
        .unwrap()
    }
    #[test]
    fn packet_boundaries_and_swap() {
        let bus = Arc::new(Handoff::default());
        let mut s = Stream::new(plain(1., 1), bus.clone());
        let mut x = [0.4; 20_000];
        for packet in x[..4071].chunks_mut(137) {
            s.process(packet)
        }
        assert!(x[..LATENCY].iter().all(|x| *x == 0.));
        assert!(x[LATENCY..4071].iter().all(|x| *x == 0.4));
        assert!(bus.next.put(plain(0.25, 2)).is_ok());
        for packet in x[4071..].chunks_mut(227) {
            s.process(packet)
        }
        assert!(x[4071..].windows(2).all(|w| (w[1] - w[0]).abs() < 0.001));
        assert_eq!(s.status().0, 2);
        assert_eq!(bus.old.take().unwrap().id, 1);
        assert!((x[19999] - 0.1).abs() < 1e-6);
    }
    #[test]
    fn recovers_from_invalid_input() {
        let mut s = Stream::new(plain(1., 0), Arc::default());
        let mut x = [1.1; 4096];
        x[5] = f32::NAN;
        s.process(&mut x);
        assert!(x.iter().all(|v| v.is_finite() && v.abs() <= 1.));
        assert_eq!(s.invalid, 1);
        assert!(s.clipped > 0);
    }
}
