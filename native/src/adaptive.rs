//! Optional voice treatment. The standard graph never constructs these stages.
//! All storage is allocated when preparing the graph, never in an audio callback.
use crate::dsp::{BLOCK, Frame};
use crate::vst::Plugin;

pub const LOOK: usize = 16;
const EDGES: usize = LOOK * 2;
const LIMIT: usize = 7;

// An isolated discontinuity must have a comparably sharp return and locally
// quiet neighbours on BOTH sides. Preserve consonant attacks and sustained edges.
#[derive(Default)]
pub struct Repair {
    tail: [f32; EDGES],
}

impl Repair {
    pub fn process(&mut self, frame: &mut Frame) {
        let mut x = [0.; BLOCK + EDGES];
        x[..EDGES].copy_from_slice(&self.tail);
        x[EDGES..].copy_from_slice(frame);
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
                    for end in i + 1..=i + LIMIT {
                        let b = x[end];
                        if (x[end - 1] - b) * jump < 0.5 * height * height
                            || (b - a).abs() > height * 0.27
                        {
                            continue;
                        }
                        let mut right = 0.0_f32;
                        for k in end..end + 7 {
                            right = right.max((x[k + 1] - x[k]).abs());
                        }
                        if height < 6. * right {
                            continue;
                        }
                        let step = (b - a) / (end - i + 1) as f32;
                        for (j, sample) in x[i..end].iter_mut().enumerate() {
                            *sample = a + step * (j + 1) as f32;
                        }
                        i = end;
                        break;
                    }
                }
            }
            i += 1;
        }
        frame.copy_from_slice(&x[LOOK..BLOCK + LOOK]);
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
        let a = amp(begin);
        let b = amp(self.applied_db);
        for (i, v) in block.iter_mut().enumerate() {
            *v *= a + (b - a) * (i + 1) as f32 / BLOCK as f32;
        }
    }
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
        let power = frame.iter().map(|x| x * x).sum::<f32>() / BLOCK as f32;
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
        self.gain += (desired - begin) * speed;
        for (i, x) in frame.iter_mut().enumerate() {
            let t = if desired < begin {
                ((i + 1) as f32 / 120.).min(1.)
            } else {
                (i + 1) as f32 / BLOCK as f32
            };
            *x *= begin + (self.gain - begin) * t;
        }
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
