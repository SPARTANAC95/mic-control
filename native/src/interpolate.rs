//! Fractional-delay interpolation between asynchronous Windows devices.
//! The 24-tap Blackman-windowed sinc is prepared before either device starts.
//! It uses samples already in the ring. No extra buffering, locking or
//! coefficient generation on the audio thread.
const HALF: usize = 12;
const BACK: usize = HALF - 1;
const TAPS: usize = 2 * HALF;
const PHASES: usize = 256;
pub struct Interpolator {
    kernel: Box<[[f32; TAPS]]>,
    history: usize,
}

impl Interpolator {
    pub fn new() -> Self {
        use std::f64::consts::PI;
        let mut kernel = vec![[0.; TAPS]; PHASES + 1].into_boxed_slice();
        for (phase, row) in kernel.iter_mut().enumerate() {
            let fraction = phase as f64 / PHASES as f64;
            let mut sum = 0.;
            for (i, c) in row.iter_mut().enumerate() {
                let x = PI * (i as f64 - BACK as f64 - fraction);
                let a = x / HALF as f64;
                let window = 0.42 + 0.5 * a.cos() + 0.08 * (2. * a).cos();
                let sinc = if x == 0. { 1. } else { x.sin() / x };
                *c = (sinc * window) as f32;
                sum += *c;
            }
            for c in row {
                *c /= sum;
            }
        }
        Self { kernel, history: 0 }
    }

    pub fn reset(&mut self) {
        self.history = 0;
    }

    pub fn advanced(&mut self, n: usize) {
        self.history = (self.history + n).min(BACK);
    }

    #[inline]
    pub fn sample(&self, ring: &[f32], head: usize, len: usize, phase: f64) -> f32 {
        debug_assert!(len >= 2 && (0.0..1.0).contains(&phase));
        debug_assert!(ring.len().is_power_of_two());
        let mask = ring.len() - 1;
        let base = ring[head];
        if phase == 0. {
            return base;
        }
        // At a discontinuity use only known contiguous samples. Never read
        // pre-mute history, or delay a deadline waiting for future input.
        if self.history < BACK || len <= HALF || ring.len() - len < BACK {
            return base + (ring[(head + 1) & mask] - base) * phase as f32;
        }
        let position = phase * PHASES as f64;
        let i = position as usize;
        let mix = (position - i as f64) as f32;
        let (a, b) = (&self.kernel[i], &self.kernel[i + 1]);
        let first = head + ring.len() - BACK;
        let mut delta = 0.;
        for j in 0..TAPS {
            let weight = a[j] + (b[j] - a[j]) * mix;
            delta += (ring[(first + j) & mask] - base) * weight;
        }
        base + delta
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accuracy_across_phases_and_ring_wrap() {
        let mut f = Interpolator::new();
        f.advanced(BACK);
        for hz in [120, 1000, 6000, 12000, 16000, 18000] {
            let omega = std::f64::consts::TAU * hz as f64 / 48000.;
            let mut old = 0f64;
            let mut new = 0f64;
            let mut power = 0f64;
            for head in 0..64 {
                let mut x = [0.; 64];
                for j in 0..TAPS {
                    x[(head + 64 + j - BACK) % 64] = ((head + j) as f64 * omega).sin() as f32;
                }
                for k in 0..191 {
                    let t = k as f64 / 191.;
                    let goal = (((head + BACK) as f64 + t) * omega).sin();
                    let linear = x[head] + (x[(head + 1) % 64] - x[head]) * t as f32;
                    let y = f.sample(&x, head, 24, t);
                    old += (linear as f64 - goal).powi(2);
                    new += (y as f64 - goal).powi(2);
                    power += goal * goal;
                }
            }
            println!(
                "{hz} Hz relative error, linear {:.2} dB, sinc {:.2} dB",
                10. * (old / power).log10(),
                10. * (new / power).log10()
            );
            assert!(
                new < old && new < power * 1e-6,
                "{hz} Hz error {}",
                new / power
            );
        }
    }

    #[test]
    fn invalidated_history_and_nearly_empty_queue_are_never_read() {
        let mut f = Interpolator::new();
        let mut x = [f32::NAN; 64];
        x[63] = 0.25;
        x[0] = 0.5;
        f.advanced(48);
        assert_eq!(f.sample(&x, 63, 2, 0.5), 0.375);
        f.reset();
        assert_eq!(f.sample(&x, 63, 24, 0.5), 0.375);
        f.advanced(10);
        assert_eq!(f.sample(&x, 63, 24, 0.5), 0.375);
    }
}
