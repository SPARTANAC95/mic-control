//! Optional voice treatment. The standard graph never constructs these stages.
//! All storage is allocated when preparing the graph, never in an audio callback.
use crate::dsp::{BLOCK, Frame};
use crate::vst::Plugin;

pub const LOOK: usize = 16;
const EDGES: usize = LOOK * 2;
const LIMIT: usize = 10;

// Bridge isolated spikes only when both flanks are quiet. A longer
// oscillation must decay rapidly before we touch its high-frequency content.
#[derive(Default)]
pub struct Repair {
    tail: [f32; EDGES],
    ring_left: usize,
}

// A mechanical switch can ring for more than the available lookahead.
// Require multiple alternating excursions and a shrinking envelope.
// A bright consonant attack or sustained tone should fail the decay test.
fn decaying_ring(samples: &[f32], base: f32, jump: f32) -> bool {
    let height = jump.abs();
    let mut polarity = jump.signum();
    let mut changes = 0;
    for (k, &v) in samples.iter().enumerate() {
        let y = v - base;
        if y.abs() > height * if k < LOOK / 2 { 1.1 } else { 0.83 } {
            return false;
        }
        if y * polarity < -0.12 * height {
            changes += 1;
            polarity = -polarity;
        }
    }
    changes >= 3
}

impl Repair {
    pub fn process(&mut self, frame: &mut Frame) {
        let mut x = [0.; BLOCK + EDGES];
        x[..EDGES].copy_from_slice(&self.tail);
        x[EDGES..].copy_from_slice(frame);
        let mut rings = [false; BLOCK];
        let mut smoothing = self.ring_left > 0;
        let mut i = LOOK;
        while i < BLOCK + LOOK {
            let a = x[i - 1];
            let jump = x[i] - a;
            let height = jump.abs();
            if height > 0.007 {
                let mut left = 0.0_f32;
                for k in i - 8..i - 1 {
                    left = left.max((x[k + 1] - x[k]).abs());
                }
                if height > 6. * left {
                    // Some switch clicks ring through both polarities. A
                    // reversal followed by a quiet return need not have a
                    // second edge as large as the first. Verify both flanks
                    // before bridging, even across the packet boundary.
                    let mut endpoint = None;
                    let mut best = f32::INFINITY;
                    let mut reversed = false;
                    for end in i + 1..=i + LIMIT {
                        let b = x[end];
                        reversed |= (x[end - 1] - a) * jump < -0.25 * height * height;
                        let sharp = (x[end - 1] - b) * jump >= 0.5 * height * height;
                        if (!sharp && !reversed) || (b - a).abs() > height * 0.27 {
                            continue;
                        }
                        let mut right = 0.0_f32;
                        for k in end..end + (LOOK - LIMIT) {
                            right = right.max((x[k + 1] - x[k]).abs());
                        }
                        if height < 6. * right {
                            continue;
                        }
                        // Prefer a settled endpoint to the first zero
                        // crossing, which often still contains ringing.
                        let score = (b - a).abs() + right;
                        if score < best {
                            endpoint = Some(end);
                            best = score;
                        }
                    }
                    if let Some(end) = endpoint {
                        let step = (x[end] - a) / (end - i + 1) as f32;
                        for (j, sample) in x[i..end].iter_mut().enumerate() {
                            *sample = a + step * (j + 1) as f32;
                        }
                        i = end;
                    } else if reversed && decaying_ring(&x[i..i + LOOK], a, jump) {
                        rings[i - LOOK] = true;
                        smoothing = true;
                    }
                }
            }
            i += 1;
        }
        frame.copy_from_slice(&x[LOOK..BLOCK + LOOK]);
        if smoothing {
            // A centred triangular lowpass keeps the underlying low voice
            // in place. Fade back to full bandwidth within two milliseconds.
            for (j, v) in frame.iter_mut().enumerate() {
                if rings[j] {
                    self.ring_left = 96;
                }
                if self.ring_left > 0 {
                    let i = j + LOOK;
                    let mut low = 8. * x[i];
                    for k in 1..8 {
                        low += (8 - k) as f32 * (x[i - k] + x[i + k]);
                    }
                    let mix = self.ring_left.min(32) as f32 / 32.;
                    *v += (low / 64. - *v) * mix;
                    self.ring_left -= 1;
                }
            }
        }
        self.tail.copy_from_slice(&x[BLOCK..]);
    }
}

fn power_db(power: f32) -> f32 {
    10. * power.max(1.0e-14).log10()
}
fn amp(db: f32) -> f32 {
    10.0_f32.powf(db * 0.05)
}
fn ramp(x: f32, a: f32, b: f32) -> f32 {
    let t = ((x - a) / (b - a)).clamp(0., 1.);
    t * t * (3. - 2. * t)
}

pub struct Cleanup {
    // RNNoise buffers two complete frames. Use aligned dry samples, never
    // a mixture of the current frame and a delayed copy of the voice.
    denoiser: Option<Box<Plugin>>,
    focus: Option<Box<crate::focus::Focus>>,
    history: [Frame; 2],
    cursor: usize,
    floor: f32,
    min: f32,
    age: u32,
    natural: f32,
    gain: f32,
    breath: f32,
}

impl Cleanup {
    pub fn new(denoiser: Option<Box<Plugin>>, focus: bool) -> Self {
        Self {
            denoiser,
            focus: focus.then(|| Box::new(crate::focus::Focus::new())),
            history: [[0.; BLOCK]; 2],
            cursor: 0,
            floor: -70.,
            min: 0.,
            age: 0,
            natural: 0.,
            gain: 1.,
            breath: 0.,
        }
    }
    pub fn process(&mut self, block: &mut Frame) -> u64 {
        let mut dry = *block;
        let mut invalid = 0;
        if let Some(fx) = &mut self.denoiser {
            std::mem::swap(&mut dry, &mut self.history[self.cursor]);
            self.cursor ^= 1;
            fx.process(block);
            for x in block.iter_mut() {
                if !x.is_finite() {
                    *x = 0.;
                    invalid += 1;
                }
            }
        }
        self.shape(&dry, block, self.denoiser.is_some());
        if let Some(focus) = &mut self.focus {
            focus.process(&dry, &self.history[self.cursor], block);
        }
        invalid
    }

    fn shape(&mut self, dry: &Frame, wet: &mut Frame, suppress: bool) {
        let mut power = 0.;
        let mut high = 0.;
        let mut peak = 0.0_f32;
        let mut cleaned = 0.;
        let mut prior = dry[0];
        for (&x, &y) in dry.iter().zip(wet.iter()) {
            power += x * x;
            high += (x - prior).powi(2);
            peak = peak.max(x.abs());
            cleaned += y * y;
            prior = x;
        }
        let level = power_db(power / BLOCK as f32);
        let tilt = power_db(high / power.max(1e-14));
        let crest = power_db(peak * peak * BLOCK as f32 / power.max(1e-14));
        let retained = power_db(cleaned / power.max(1e-14));
        // Learn quiet room energy in 500 ms windows, excluding digital silence.
        // Bound upward changes so a quiet sentence cannot become the noise floor.
        if level > -100. {
            self.min = self.min.min(level);
        }
        self.age += 1;
        if self.age >= 50 {
            if self.min < -45. {
                let target = (self.min + 2.).clamp(-85., -53.);
                self.floor += (target - self.floor).clamp(-6., 2.);
            }
            self.age = 0;
            self.min = 0.;
        }
        let snr = level - self.floor;
        // A low, diffuse rush sustained across several frames may be a breath.
        // Exclude pitched vowels, sharp transients, and bright S / SH consonants.
        let airy = ramp(tilt, -18., -12.)
            * (1. - ramp(tilt, -8., -5.))
            * (1. - ramp(crest, 11., 15.))
            * (1. - ramp(level, -53., -43.));
        self.breath += (airy - self.breath) * if airy > self.breath { 0.24 } else { 0.8 };
        let attenuation = 4.5 * ramp(self.breath, 0.28, 0.85);
        let room = if suppress {
            5. * (1. - ramp(snr, 3., 13.))
        } else {
            0.
        };
        // Admit a small amount of natural detail only during clear speech.
        // Never reintroduce dry sound when RNNoise has rejected the block.
        let blend = if suppress {
            0.16 * ramp(snr, 12., 24.) * ramp(retained, -4.5, -0.8)
        } else {
            0.
        };
        let target = amp(-attenuation - room);
        let start = self.gain;
        let next = start + (target - start) * if target > start { 0.97 } else { 0.48 };
        let natural = self.natural;
        self.natural += (blend - self.natural) * if blend > self.natural { 0.35 } else { 1. };
        let cap = if suppress {
            ramp(retained, -19., -5.)
        } else {
            0.
        };
        for (i, (x, &raw)) in wet.iter_mut().zip(dry).enumerate() {
            let t = (i + 1) as f32 / BLOCK as f32;
            let mix = (natural + (self.natural - natural) * t) * cap;
            *x = (*x + (raw - *x) * mix) * (start + (next - start) * t);
        }
        self.gain = next;
    }
}

// Learn a personal reference from voiced frames. A slow estimate follows
// sustained level changes, independent of individual syllables and pauses.
// No raw samples retained. This is a level estimate, not a physical distance.
#[derive(Default)]
pub struct Distance {
    reference: f32,
    estimate: f32,
    voiced: u32,
    quiet: u32,
    trim_db: f32,
    applied_db: f32,
}

impl Distance {
    pub fn process(&mut self, block: &mut Frame) {
        let mut power = 0.;
        let mut diff = 0.;
        let mut peak = 0.0_f32;
        let mut prev = block[0];
        for &v in block.iter() {
            peak = peak.max(v.abs());
            power += v * v;
            diff += (v - prev).powi(2);
            prev = v;
        }
        let level = power_db(power / BLOCK as f32);
        let tilt = power_db(diff / power.max(1e-14));
        let voiced = (-53. ..-14.).contains(&level)
            && tilt < -12.
            && power_db(peak * peak * BLOCK as f32 / power.max(1e-14)) < 16.;
        if voiced {
            self.quiet = 0;
            if self.voiced < 120 {
                self.voiced += 1;
                self.reference += (level - self.reference) / self.voiced as f32;
                self.estimate = self.reference;
            } else {
                let change = (level - self.estimate).clamp(-10., 10.);
                self.estimate += change * 0.018;
                let error = self.reference - self.estimate;
                let target = error.signum() * ((error.abs() - 1.25) * 0.78).clamp(0., 4.5);
                self.trim_db += (target - self.trim_db).clamp(-0.1, 0.055);
            }
        } else {
            self.quiet = self.quiet.saturating_add(1);
            if self.quiet >= 800 {
                self.voiced = 0;
                self.trim_db = 0.;
            }
        }
        // Keep room tone down and retract positive gain for sudden shouts.
        let desired = if self.trim_db > 0. {
            self.trim_db
                * ramp(level, -58., -49.)
                * (1. - ramp(level, self.reference + 1., self.reference + 7.))
                * (1. - ramp(tilt, -16., -9.))
        } else {
            self.trim_db * ramp(level, -58., -49.)
        };
        let begin = self.applied_db;
        self.applied_db += (desired - begin) * if desired < begin { 0.92 } else { 0.28 };
        let target = amp(self.applied_db);
        // Retract a distance boost before a loud approach. Never force an
        // extra cut here: downstream compression still handles loud inputs.
        let end = gain_ramp(block, peak, amp(begin), target, BLOCK, peak.max(0.98));
        if end < target {
            self.applied_db = 20. * end.log10();
        }
    }
}

// The boost carried over from a soft phrase can overload the very first
// samples of a shout. Use the existing block to finish the gain ramp by the
// first hot peak. Preserve its shape, without hard clipping or extra latency.
fn gain_ramp(
    frame: &mut Frame,
    peak: f32,
    from: f32,
    mut to: f32,
    attack: usize,
    limit: f32,
) -> f32 {
    let mut span = if to < from { attack } else { BLOCK };
    if peak * from.max(to) > limit {
        to = to.min(limit / peak);
        if let Some(i) = frame.iter().position(|x| x.abs() * from > limit) {
            span = attack.min(i + 1);
        }
    }
    for (i, x) in frame.iter_mut().enumerate() {
        let t = ((i + 1) as f32 / span as f32).min(1.);
        *x *= from + (to - from) * t;
    }
    to
}

// Moderate the last few dB around the compressor's working level. Use a
// fast attack for shouts and a slower release to avoid pumping between words.
pub struct Leveler {
    level: f32,
    gain: f32,
}
impl Default for Leveler {
    fn default() -> Self {
        Self {
            level: 0.,
            gain: 1.,
        }
    }
}
impl Leveler {
    pub fn process(&mut self, frame: &mut Frame) {
        let mut peak = 0.0_f32;
        let mut energy = 0.;
        for &x in frame.iter() {
            peak = peak.max(x.abs());
            energy += x * x;
        }
        let power = energy / BLOCK as f32;
        self.level += (power - self.level) * if power > self.level { 0.88 } else { 0.17 };
        let db = power_db(self.level);
        let speech = ramp(power_db(power), -59., -46.);
        let lift = 2.8 * (1. - ramp(db, -43., -33.)) * speech;
        let trim = 3.2 * ramp(db, -29., -18.);
        let desired = amp(lift - trim);
        let begin = self.gain;
        let speed = if desired < begin {
            0.92
        } else if begin < 1. {
            0.14
        } else {
            0.19
        };
        let target = begin + (desired - begin) * speed;
        self.gain = gain_ramp(frame, peak, begin, target, 120, 0.98);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distance_follows_sustained_changes_without_lifting_silence_or_brief_shouts() {
        let mut d = Distance::default();
        let run = |d: &mut Distance, value: f32, n: usize| {
            let mut x = [value; BLOCK];
            for _ in 0..n {
                x.fill(value);
                d.process(&mut x);
            }
            x[BLOCK - 1] / value
        };
        assert_eq!(run(&mut d, 0.04, 150), 1.);
        assert!(run(&mut d, 0.014, 10) < 1.02);
        assert!((1.54..1.69).contains(&run(&mut d, 0.014, 350)));
        assert!(run(&mut d, 0.6, 1) < 1.06);
        assert!((run(&mut d, 0.00001, 20) - 1.).abs() < 0.001);
        assert!((0.58..0.71).contains(&run(&mut d, 0.11, 400)));
        run(&mut d, 0.00001, 810);
        assert_eq!(d.voiced, 0);
        assert!((run(&mut d, 0.01, 30) - 1.).abs() < 0.001);
    }
    #[test]
    fn declick_crosses_frames_and_preserves_sustained_attacks() {
        let mut x = [0.; BLOCK * 2];
        x[BLOCK - 2..BLOCK + 2].fill(0.22);
        x[600..].fill(0.09);
        let mut repair = Repair::default();
        for chunk in x.chunks_exact_mut(BLOCK) {
            repair.process(chunk.try_into().unwrap());
        }
        assert!(x[..600 + LOOK].iter().all(|x| *x == 0.));
        assert!(x[600 + LOOK..].iter().all(|x| *x == 0.09));
    }
    #[test]
    fn attenuates_ringing_switch_impulses_over_a_voiced_signal() {
        let clean: [f32; BLOCK * 2] = std::array::from_fn(|i| {
            let t = std::f32::consts::TAU * 156. * i as f32 / 48000.;
            0.038 * t.sin() + 0.009 * (3. * t).sin()
        });
        let click = [
            0.14, -0.08, 0.07, -0.05, 0.045, -0.032, 0.023, -0.016, 0.009, -0.004,
        ];
        // Include clicks crossing both the raw and delayed block boundaries.
        for start in [112, BLOCK - LOOK - 1, BLOCK - 3, BLOCK, BLOCK + 109] {
            for sign in [-1., 1.] {
                let mut raw = clean;
                for (v, s) in raw[start..].iter_mut().zip(click) {
                    *v += sign * s;
                }
                let mut repair = Repair::default();
                for block in raw.chunks_exact_mut(BLOCK) {
                    repair.process(block.try_into().unwrap());
                }
                let before = click.iter().map(|s| s * s).sum::<f32>();
                let after = raw[LOOK..]
                    .iter()
                    .zip(clean)
                    .map(|(x, y)| (x - y).powi(2))
                    .sum::<f32>();
                assert!(
                    after < before * 0.01,
                    "start {start}, residual {after} vs {before}"
                );
                assert_eq!(&raw[LOOK..LOOK + start], &clean[..start]);
                assert_eq!(
                    &raw[LOOK + start + click.len()..],
                    &clean[start + click.len()..clean.len() - LOOK]
                );
            }
        }
    }

    #[test]
    fn attenuates_damped_key_ringing_without_muting_the_vowel() {
        let clean: [f32; BLOCK * 2] = std::array::from_fn(|i| {
            0.05 * (std::f32::consts::TAU * 165. * i as f32 / 48000.).sin()
        });
        for (hz, tau) in [(5200., 28.), (6700., 11.)] {
            for start in [120, BLOCK - 61, BLOCK - LOOK - 1, BLOCK + 15] {
                let mut raw = clean;
                for (i, x) in raw[start..].iter_mut().take(120).enumerate() {
                    let phase = std::f32::consts::TAU * hz * i as f32 / 48000.;
                    *x += 0.14 * (-(i as f32) / tau).exp() * phase.cos();
                }
                let error = |signal: &[f32]| {
                    signal
                        .iter()
                        .zip(clean)
                        .map(|(x, y)| (x - y).powi(2))
                        .sum::<f32>()
                };
                let before = error(&raw);
                let mut repair = Repair::default();
                for block in raw.chunks_exact_mut(BLOCK) {
                    repair.process(block.try_into().unwrap());
                }
                let after = error(&raw[LOOK..]);
                assert!(
                    after < before * 0.04,
                    "start {start}, hz {hz}, residual {after} vs {before}"
                );
                assert_eq!(&raw[LOOK..LOOK + start], &clean[..start]);
                assert_eq!(
                    &raw[LOOK + start + 120..],
                    &clean[start + 120..clean.len() - LOOK]
                );
            }
        }
    }

    #[test]
    fn repair_keeps_a_sustained_bright_attack_and_its_pitch() {
        let clean: [f32; BLOCK * 2] = std::array::from_fn(|i| {
            if i < BLOCK - 2 {
                0.
            } else {
                0.08 * (std::f32::consts::TAU * 7400. * (i + 1) as f32 / 48000.).sin()
            }
        });
        let mut raw = clean;
        let mut repair = Repair::default();
        for block in raw.chunks_exact_mut(BLOCK) {
            repair.process(block.try_into().unwrap());
        }
        assert_eq!(&raw[LOOK..], &clean[..clean.len() - LOOK]);
    }

    #[test]
    fn shout_after_soft_speech_cannot_overload_the_leveler() {
        for first in [0, 1, 23, 119, 120, BLOCK - 1] {
            let mut leveler = Leveler::default();
            for _ in 0..80 {
                leveler.process(&mut [0.006; BLOCK]);
            }
            assert!(leveler.gain > 1.3);
            let mut sudden = [0.006; BLOCK];
            sudden[first] = -1.35;
            leveler.process(&mut sudden);
            assert!(sudden[first] < -0.6);
            assert!(sudden.iter().all(|v| v.abs() <= 0.98001));
            // Recover after the shout instead of latching the protective gain.
            for _ in 0..80 {
                leveler.process(&mut [0.006; BLOCK]);
            }
            assert!(leveler.gain > 1.3);
        }
    }

    #[test]
    fn distance_boost_retracts_by_the_first_hot_sample() {
        let mut d = Distance::default();
        for _ in 0..140 {
            d.process(&mut [0.04; BLOCK]);
        }
        for _ in 0..350 {
            d.process(&mut [0.014; BLOCK]);
        }
        assert!(d.applied_db > 4.);
        let mut x = [0.02; BLOCK];
        x[2] = -0.96;
        d.process(&mut x);
        assert!((-0.98001..-0.90).contains(&x[2]));
        assert!(d.applied_db < 0.3);
    }

    #[test]
    fn rejects_silence_without_leaking_dry_samples() {
        let mut cleaner = Cleanup::new(None, false);
        for _ in 0..30 {
            let mut strong = [0.2; BLOCK];
            cleaner.shape(&[0.2; BLOCK], &mut strong, true);
        }
        let mut quiet = [0.; BLOCK];
        cleaner.shape(&[0.2; BLOCK], &mut quiet, true);
        assert_eq!(quiet, [0.; BLOCK]);
    }
    #[test]
    fn no_gain_on_room_tone_and_bounded_lift_for_a_quiet_voice() {
        let mut unit = Leveler::default();
        for (v, lo, hi) in [
            (0.0001, 0.9999, 1.0001),
            (0.006, 1.25, 1.39),
            (0.2, 0.68, 0.78),
        ] {
            let mut x = [0.; BLOCK];
            for _ in 0..75 {
                x.fill(v);
                unit.process(&mut x);
            }
            assert!((lo..hi).contains(&(x[BLOCK - 1] / v)));
        }
    }
    #[test]
    fn breath_attenuation_spares_bright_fricatives_and_vowels() {
        for (freq, min, max) in [(220., 0.99, 1.01), (2400., 0.58, 0.69), (7600., 0.99, 1.01)] {
            let mut cleaner = Cleanup::new(None, false);
            let dry = std::array::from_fn(|i| {
                (i as f32 * std::f32::consts::TAU * freq / 48000.).sin() * 0.001
            });
            let mut frame = dry;
            for _ in 0..25 {
                frame = dry;
                cleaner.shape(&dry, &mut frame, false);
            }
            assert!((min..max).contains(&(frame[1] / dry[1])));
        }
    }
}
