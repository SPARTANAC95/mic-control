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
    pub fn pending(&self) -> usize {
        self.used
    }

    pub fn process(&mut self, mut input: &[f32], mut emit: impl FnMut(&Frame)) {
        while !input.is_empty() {
            let n = (BLOCK - self.used).min(input.len());
            self.frame[self.used..self.used + n].copy_from_slice(&input[..n]);
            input = &input[n..];
            self.used += n;
            if self.used == BLOCK {
                self.block();
                self.used = 0;
                emit(&self.ready);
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
        let input = [0.4; 20_000];
        let mut x = Vec::new();
        for packet in input[..4071].chunks(137) {
            s.process(packet, |out| x.extend_from_slice(out));
        }
        assert_eq!(x.len() + s.pending(), 4071);
        assert!(x[..LATENCY].iter().all(|x| *x == 0.));
        assert!(x[LATENCY..].iter().all(|x| *x == 0.4));
        assert!(bus.next.put(plain(0.25, 2)).is_ok());
        for packet in input[4071..].chunks(227) {
            s.process(packet, |out| x.extend_from_slice(out));
        }
        assert!(x[4071..].windows(2).all(|w| (w[1] - w[0]).abs() < 0.001));
        assert_eq!(s.status().0, 2);
        assert_eq!(bus.old.take().unwrap().id, 1);
        assert_eq!(x.len() + s.pending(), input.len());
        assert!((x[x.len() - 1] - 0.1).abs() < 1e-6);
    }
    #[test]
    fn no_extra_block_at_any_packet_size() {
        for packet in [1, 48, 128, 317, 479, 480, 512, 960, 2048] {
            let input: Vec<_> = (0..10007).map(|i| (i % 97) as f32 / 100.).collect();
            let mut s = Stream::new(plain(1., 1), Arc::default());
            let mut output = Vec::new();
            let mut submitted = 0;
            for chunk in input.chunks(packet) {
                s.process(chunk, |out| output.extend_from_slice(out));
                submitted += chunk.len();
                assert_eq!(output.len(), submitted / BLOCK * BLOCK);
                assert_eq!(s.pending(), submitted % BLOCK);
            }
            s.process(&[0.; LATENCY + BLOCK], |out| output.extend_from_slice(out));
            assert_eq!(&output[LATENCY..LATENCY + input.len()], input.as_slice());
            assert!(output[..LATENCY].iter().all(|v| *v == 0.));
        }
    }
    #[test]
    fn recovers_from_invalid_input() {
        let mut s = Stream::new(plain(1., 0), Arc::default());
        let mut x = [1.1; 4096];
        x[5] = f32::NAN;
        let mut output = Vec::new();
        s.process(&x, |out| output.extend_from_slice(out));
        assert!(output.iter().all(|v| v.is_finite() && v.abs() <= 1.));
        assert_eq!(s.invalid, 1);
        assert!(s.clipped > 0);
    }

    #[test]
    fn finite_overflow_cannot_poison_eq_or_recurrent_filter() {
        use crate::dsp::StageSpec;
        let chain = || {
            Spec {
                gain: 16.,
                stages: vec![
                    StageSpec::Filter {
                        design: "HPQ".into(),
                        hz: 75.,
                        q: 0.71,
                        db: 0.,
                    },
                    StageSpec::DeepFilter,
                ],
            }
            .build(Path::new("."), 1)
            .unwrap()
        };
        let mut reference = Stream::new(chain(), Arc::default());
        let mut faulty = Stream::new(chain(), Arc::default());
        for hop in 0..24 {
            let mut clean = std::array::from_fn::<_, BLOCK, _>(|i| {
                0.011 * ((hop * BLOCK + i) as f32 * 0.021).sin()
            });
            let mut damaged = clean;
            if hop == 6 {
                clean[10..14].fill(0.);
                damaged[10..14].copy_from_slice(&[f32::MAX, -f32::MAX, 1e24, f32::NAN]);
            }
            let mut expected = [0.; BLOCK];
            reference.process(&clean, |x| expected = *x);
            faulty.process(&damaged, |x| assert!(x == &expected, "Fault at hop {hop}"));
        }
        assert_eq!(faulty.invalid, 4);
    }
}
