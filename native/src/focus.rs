//! Parallel neural mask for Adaptive. Both inputs for the overlap-add window
//! are already in RNNoise's two-block alignment history. No extra I/O delay.
//! Parameters are compiled into the executable. See tools/train_focus.py.
use crate::dsp::{BLOCK, Frame};
use std::f32::consts::PI;

const N: usize = 1024;
const BIN: usize = N / 2 + 1;
const B: usize = 17;
const EDGES: [usize; B + 1] = [
    0, 3, 5, 8, 12, 17, 24, 33, 45, 61, 82, 110, 146, 190, 246, 320, 409, 513,
];
const BYTES: &[u8; 721 * 4] = include_bytes!("focus.bin");

fn ramp(x: f32, a: f32, b: f32) -> f32 {
    let v = ((x - a) / (b - a)).clamp(0., 1.);
    v * v * (3. - 2. * v)
}
fn db(power: f32) -> f32 {
    10. * power.max(1e-12).log10()
}
fn dense<const OUT: usize, const IN: usize>(w: &[f32], x: &[f32; IN]) -> [f32; OUT] {
    std::array::from_fn(|i| {
        let mut v = w[IN * OUT + i];
        for (a, b) in w[i * IN..(i + 1) * IN].iter().zip(x) {
            v += a * b;
        }
        v
    })
}
fn predict(w: &[f32; 721], features: [f32; 16]) -> f32 {
    let x = features.map(|v| v.clamp(-2., 2.));
    let a = dense::<24, 16>(w, &x).map(|v| v.max(0.));
    let b = dense::<12, 24>(&w[408..], &a).map(|v| v.max(0.));
    let score = dense::<1, 12>(&w[708..], &b)[0];
    1. / (1. + (-score).clamp(-20., 20.).exp())
}

#[derive(Clone, Copy, Default)]
struct Complex {
    r: f32,
    i: f32,
}
struct Plan {
    roots: [Complex; N / 2],
    window: [f32; 2 * BLOCK],
    reverse: [usize; N],
}
impl Plan {
    fn new() -> Self {
        Self {
            roots: std::array::from_fn(|k| {
                let (i, r) = (-2. * PI * k as f32 / N as f32).sin_cos();
                Complex { r, i }
            }),
            window: std::array::from_fn(|k| (PI * (k as f32 + 0.5) / (2 * BLOCK) as f32).sin()),
            reverse: std::array::from_fn(|k| k.reverse_bits() >> (usize::BITS - N.ilog2())),
        }
    }
    fn transform(&self, x: &mut [Complex; N], inverse: bool) {
        for (i, &j) in self.reverse.iter().enumerate() {
            if i < j {
                x.swap(i, j);
            }
        }
        let mut half = 1;
        while half < N {
            let stride = N / (half * 2);
            for chunk in x.chunks_exact_mut(2 * half) {
                let (a, b) = chunk.split_at_mut(half);
                for (k, (s, t)) in a.iter_mut().zip(b).enumerate() {
                    let root = self.roots[k * stride];
                    let i = if inverse { -root.i } else { root.i };
                    let r0 = t.r * root.r - t.i * i;
                    let i0 = t.i * root.r + t.r * i;
                    *t = Complex {
                        r: s.r - r0,
                        i: s.i - i0,
                    };
                    s.r += r0;
                    s.i += i0;
                }
            }
            half *= 2;
        }
    }
}

pub struct Focus {
    plan: Plan,
    params: [f32; 721],
    bins: [Complex; N],
    floor: [f32; B],
    previous: [f32; B],
    last_snr: [f32; B],
    noise: [f32; BIN],
    overlap: Frame,
    age: u32,
    activity: f32,
    gain: f32,
    mix: f32,
}
impl Focus {
    pub fn new() -> Self {
        Self {
            plan: Plan::new(),
            params: std::array::from_fn(|j| {
                f32::from_le_bytes(BYTES[j * 4..j * 4 + 4].try_into().unwrap())
            }),
            bins: [Complex::default(); N],
            floor: [0.; B],
            previous: [0.; B],
            last_snr: [0.; B],
            noise: [0.; BIN],
            overlap: [0.; BLOCK],
            age: 0,
            activity: 0.,
            gain: 1.,
            mix: 0.,
        }
    }

    // The two 10 ms halves overlap their neighbours. Keep the original
    // complex phase. The network predicts amplitude masks, never samples.
    fn analyze(&mut self, a: &Frame, b: &Frame) -> [f32; B] {
        for (j, &v) in a.iter().chain(b).enumerate() {
            self.bins[j] = Complex {
                r: v * self.plan.window[j],
                i: 0.,
            };
        }
        self.bins[2 * BLOCK..].fill(Complex::default());
        self.plan.transform(&mut self.bins, false);
        let power: [f32; BIN] = std::array::from_fn(|k| {
            let x = self.bins[k];
            x.r * x.r + x.i * x.i
        });
        let mut levels = [0.; B];
        let mut tonal = [0.; B];
        let mut total = 0.;
        let scale = 2. / (N * BLOCK) as f32;
        for i in 0..B {
            let band = &power[EDGES[i]..EDGES[i + 1]];
            let sum = band.iter().sum::<f32>();
            levels[i] = db(sum * scale);
            tonal[i] = band.iter().copied().fold(0., f32::max) * (band.len() as f32)
                / sum.max(1e-12 / scale);
            total += sum * scale;
        }
        if self.age == 0 {
            self.previous = levels;
            self.floor = levels.map(|v| v.min(-55.));
        }
        let snr: [f32; B] = std::array::from_fn(|k| levels[k] - self.floor[k]);
        if self.age == 0 {
            self.last_snr = snr;
        }
        let delta: [f32; B] = std::array::from_fn(|k| levels[k] - self.previous[k]);
        let mean = |x: &[f32]| x.iter().sum::<f32>() / x.len() as f32;
        let max = |x: &[f32]| x.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        let broadband = db(total);
        let mut mask = [0.; B];
        let mut ratios = [0.; BIN];
        for i in 0..B {
            let l = i.saturating_sub(1);
            let h = (i + 1).min(B - 1);
            mask[i] = predict(
                &self.params,
                [
                    (broadband + 45.) / 22.,
                    (levels[i] - broadband + 16.) / 16.,
                    i as f32 / 8. - 1.,
                    snr[i] / 20.,
                    snr[l] / 20.,
                    snr[h] / 20.,
                    self.last_snr[i] / 20.,
                    delta[i] / 14.,
                    mean(&snr) / 16.,
                    max(&snr[..7]) / 24.,
                    mean(&delta) / 12.,
                    max(&delta) / 24.,
                    (levels[i] - 0.5 * (levels[l] + levels[h])) / 12.,
                    (tonal[i] - 3.) / 5.,
                    mean(&snr[9..]) / 16.,
                    (levels[i] + 60.) / 25.,
                ],
            );
            self.floor[i] = (self.floor[i] + snr[i].clamp(-3., 0.16)).clamp(-95., -46.);
            for k in EDGES[i]..EDGES[i + 1] {
                let p = power[k].max(1e-12);
                let noise = &mut self.noise[k];
                if self.age < 18 {
                    *noise += (p - *noise) / (self.age + 1) as f32;
                } else {
                    let ratio = p / noise.max(1e-12);
                    let mut step = if ratio < 1. { 0.08 } else { 0.028 };
                    if ratio > 4. {
                        step *= 0.11;
                    }
                    if mask[i] > 0.65 {
                        step *= 0.2;
                    }
                    *noise += step * (p.min(6. * *noise + 1e-9) - *noise);
                }
                ratios[k] = (p / noise.max(1e-12)).min(40.);
            }
        }
        self.last_snr = snr;
        self.previous = levels;
        self.age = self.age.saturating_add(1);
        let smooth = |x: &[f32; BIN], k: usize| {
            0.5 * x[k] + 0.25 * (x[k.saturating_sub(1)] + x[(k + 1).min(BIN - 1)])
        };
        let q = std::array::from_fn(|k| ramp(smooth(&ratios, k), 2., 10.));
        for i in 0..B {
            for k in EDGES[i]..EDGES[i + 1] {
                let g = smooth(&q, k) * (0.28 + 0.72 * mask[i]);
                self.bins[k].r *= g;
                self.bins[k].i *= g;
                if k > 0 && k < N / 2 {
                    self.bins[N - k] = Complex {
                        r: self.bins[k].r,
                        i: -self.bins[k].i,
                    };
                }
            }
        }
        mask
    }

    fn synthesize(&mut self) -> Frame {
        self.plan.transform(&mut self.bins, true);
        std::array::from_fn(|k| {
            let out = self.overlap[k] + self.bins[k].r * self.plan.window[k] / N as f32;
            self.overlap[k] = self.bins[k + BLOCK].r * self.plan.window[k + BLOCK] / N as f32;
            out
        })
    }

    pub fn process(&mut self, dry: &Frame, next: &Frame, wet: &mut Frame) {
        let mask = self.analyze(dry, next);
        let detail = self.synthesize();
        let rms = |x: &Frame| db(x.iter().map(|v| v * v).sum::<f32>() / BLOCK as f32);
        let level = rms(wet);
        let kept = level - rms(dry);
        let confidence = mask[..14].iter().sum::<f32>() / 14.;
        self.activity += (ramp(level, -76., -54.) - self.activity) * 0.18;
        // One tap should not qualify as a sustained phrase. Clear, abrupt
        // speech still opens immediately via the model and RNNoise evidence.
        let voice = ramp(self.activity, 0.28, 0.65);
        let noisy = 1. - ramp(kept, -12., -3.);
        let hit = (1. - ramp(confidence, 0.38, 0.65)) * (1. - ramp(kept, -5., -1.));
        let reject = 0.85 * hit * (1. - voice);
        let restore = noisy * voice * ramp(level, -78., -57.) * (1. - ramp(level, -46., -33.));
        let target = (1. - reject) * (1. + 0.84 * restore);
        // No unfiltered bypass around RNNoise or its voice activity threshold.
        // Never feed a rejected block back through the dry branch.
        let cap = ramp(kept, -27., -10.) * ramp(level, -78., -60.);
        let detail_level = rms(&detail);
        let blend = 0.18 * voice * ramp(detail_level, -75., -55.);
        let cap = cap * (1. - ramp(detail_level - level, 1.5, 7.));
        let start = self.gain;
        let mix = self.mix;
        self.gain += (target - start) * if target < start { 0.9 } else { 0.65 };
        self.mix += (blend - mix) * 0.55;
        for (i, v) in wet.iter_mut().enumerate() {
            let t = (i + 1) as f32 / BLOCK as f32;
            let amount = (mix + (self.mix - mix) * t) * cap;
            let corrected = *v * (start + (self.gain - start) * t);
            *v = corrected + (detail[i] - *v) * amount;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn tone(i: usize) -> Frame {
        std::array::from_fn(|k| ((k + i * BLOCK) as f32 * 0.119).sin() * 0.2)
    }
    #[test]
    fn overlap_add_is_aligned_across_block_boundaries() {
        let mut f = Focus::new();
        for t in 0..8 {
            let a = tone(t);
            let b = tone(t + 1);
            for (k, v) in a.iter().chain(&b).enumerate() {
                f.bins[k] = Complex {
                    r: v * f.plan.window[k],
                    i: 0.,
                };
            }
            f.bins[960..].fill(Complex::default());
            f.plan.transform(&mut f.bins, false);
            let out = f.synthesize();
            if t > 0 {
                for (u, v) in a.iter().zip(out) {
                    assert!((u - v).abs() < 2e-6);
                }
            }
        }
    }
    #[test]
    fn rejected_frames_stay_silent_even_after_strong_speech() {
        let mut f = Focus::new();
        for i in 0..60 {
            f.process(&tone(i), &tone(i + 1), &mut tone(i));
        }
        let mut wet = [0.; BLOCK];
        f.process(&tone(60), &tone(61), &mut wet);
        assert_eq!(wet, [0.; BLOCK]);
    }
    #[test]
    fn bounded_predictions_and_finite_audio_across_level_steps() {
        let mut f = Focus::new();
        assert!(f.params.iter().all(|v| v.is_finite()));
        for i in 0..500 {
            let a = tone(i).map(|v| v * (i % 7) as f32);
            let mut b = a;
            f.process(&a, &tone(i + 1), &mut b);
            assert!(b.iter().all(|v| v.is_finite() && v.abs() < 3.));
        }
    }
}
