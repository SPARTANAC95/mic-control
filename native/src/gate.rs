//! Optional microphone gate. A single 10 ms block is the detector window.
//! No audio is queued here, and the gain envelope runs at the sample rate.

const FS_MS: f32 = 48.0;
const LEARN_BLOCKS: u8 = 25;
const HYSTERESIS_POWER: f32 = 0.39810717; // close 4 dB below opening

fn db_amp(db: f32) -> f32 {
    10.0_f32.powf(db * 0.05)
}

fn ramp(ms: f32) -> f32 {
    // Move 99% of the way to the target in the requested time.
    1.0 - (-100.0_f32.ln() / (FS_MS * ms)).exp()
}

pub struct SmartGate {
    ceiling: f32,
    opening_db: f32,
    opening_power: f32,
    floor_gain: f32,
    gain: f32,
    attack: f32,
    release: f32,
    hold: usize,
    remaining: usize,
    open: bool,
    room_power: f32,
    blocks: u8,
    quietest: f32,
    loudest: f32,
    peak_power: f32,
}

impl SmartGate {
    /// The user threshold is an upper bound. In a quiet room allow speech up
    /// to 12 dB softer to open the gate, including the first words at startup.
    pub fn new(thresh: f32, range: f32, attack: f32, hold: f32, release: f32) -> Self {
        let ceiling = thresh.clamp(-80.0, -10.0);
        let opening_db = (ceiling - 12.0).max(-80.0);
        let floor_gain = if range >= 60.0 {
            0.0
        } else {
            db_amp(-range.max(6.0))
        };
        Self {
            ceiling,
            opening_db,
            opening_power: db_amp(opening_db).powi(2),
            floor_gain,
            gain: floor_gain,
            attack: ramp(attack.clamp(0.1, 20.0)),
            release: ramp(release.clamp(20.0, 1000.0)),
            hold: (hold.clamp(0.0, 500.0) * FS_MS).round() as usize,
            remaining: 0,
            open: false,
            room_power: f32::INFINITY,
            blocks: 0,
            quietest: f32::INFINITY,
            loudest: 0.0,
            peak_power: 0.0,
        }
    }

    pub fn threshold(&self) -> f32 {
        self.opening_db
    }

    fn learn(&mut self, power: f32, peak_power: f32) {
        self.quietest = self.quietest.min(power);
        self.loudest = self.loudest.max(power);
        self.peak_power = self.peak_power.max(peak_power);
        self.blocks += 1;
        if self.blocks != LEARN_BLOCKS {
            return;
        }

        // Reference the quietest RMS in 250 ms. Leave about 10 dB for
        // ordinary noise peaks and another 7 dB of separation. Never chase
        // a transient, changing speech or a sustained low-crest vowel upward.
        let estimate = 10.0 * self.quietest.max(1e-14).log10() + 17.0;
        let target = estimate.clamp((self.ceiling - 12.0).max(-80.0), self.ceiling);
        let steady_noise =
            self.loudest <= self.quietest * 4.0 && self.peak_power >= 4.0 * self.loudest;
        if target < self.opening_db || steady_noise {
            self.opening_db += (target - self.opening_db).clamp(-6.0, 2.0);
            self.opening_power = db_amp(self.opening_db).powi(2);
        }
        self.room_power = self.quietest.max(1e-14);
        self.blocks = 0;
        self.quietest = f32::INFINITY;
        self.loudest = 0.0;
        self.peak_power = 0.0;
    }

    pub fn process(&mut self, samples: &mut [f32; 480]) {
        let mut peak = 0.0_f32;
        let mut energy = 0.0_f64;
        for x in samples.iter_mut() {
            if !x.is_finite() {
                *x = 0.0;
            }
            peak = peak.max(x.abs());
            energy += f64::from(*x) * f64::from(*x);
        }
        let power = (energy / samples.len() as f64) as f32;
        let peak_power = peak * peak;
        self.learn(power, peak_power);

        // Peak detection preserves consonants. Limit the weight of an
        // isolated spike to 12 dB above the block RMS.
        let level = peak_power.min(power * 16.0);
        let threshold = if self.open {
            self.opening_power * HYSTERESIS_POWER
        } else {
            self.opening_power
        };
        let present = level >= threshold;
        if present {
            self.open = true;
            self.remaining = self.hold;
        }
        // A quiet consonant just below opening can precede the first vowel.
        // Ease it in over the last 6 dB if it clears recent room RMS by 12 dB.
        // This does not trigger hold, and the full-mute setting stays strict.
        let mut closed = self.floor_gain;
        if !present && closed > 0.0 && power > 16.0 * self.room_power {
            let knee = ((level / self.opening_power - 0.25) / 0.75).clamp(0.0, 1.0);
            closed += (1.0 - closed) * knee.sqrt();
        }
        for x in samples {
            if !present && self.open {
                if self.remaining == 0 {
                    self.open = false;
                } else {
                    self.remaining -= 1;
                }
            }
            let target = if self.open { 1.0 } else { closed };
            let rate = if target > self.gain {
                self.attack
            } else {
                self.release
            };
            self.gain += (target - self.gain) * rate;
            if (self.gain - target).abs() < 1e-6 {
                self.gain = target;
            }
            *x *= self.gain;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn podcast() -> SmartGate {
        SmartGate::new(-39.0, 25.0, 1.0, 100.0, 200.0)
    }

    fn tone(g: &mut SmartGate, db: f32) -> f32 {
        let amp = db_amp(db);
        let mut block = [amp; 480];
        g.process(&mut block);
        block[479] / amp
    }

    #[test]
    fn preserves_quiet_words_and_reduces_room_tone() {
        let mut g = podcast();
        let floor = db_amp(-25.0);
        for _ in 0..300 {
            assert!((tone(&mut g, -95.0) - floor).abs() < 1e-5);
        }
        assert_eq!(g.threshold(), -51.0);
        for db in [-44., -49., -54., -51., -50., -28.] {
            assert!(tone(&mut g, db) > 0.999);
        }
        for _ in 0..100 {
            tone(&mut g, -95.0);
        }
        assert!((tone(&mut g, -95.0) - floor).abs() < 1e-4);
    }

    #[test]
    fn noisy_room_moves_threshold_up_then_back_down_with_bounds() {
        let mut g = podcast();
        // Deterministic noise with 10 dB crest, -56 dB RMS.
        for _ in 0..200 {
            let mut frame = [0.0; 480];
            for x in frame.iter_mut().step_by(10) {
                *x = db_amp(-46.0);
            }
            let prior = g.threshold();
            g.process(&mut frame);
            assert!((-51.0..=-39.0).contains(&g.threshold()));
            assert!((0.0..=2.0).contains(&(g.threshold() - prior)));
        }
        assert!(g.threshold() > -40.0);
        assert!(tone(&mut g, -46.0) < 0.07);
        for _ in 0..50 {
            g.process(&mut [0.0; 480]);
        }
        assert_eq!(g.threshold(), -51.0);
        assert!(tone(&mut g, -46.0) > 0.99);
    }

    #[test]
    fn vowel_and_single_transient_do_not_raise_threshold() {
        let mut g = podcast();
        for _ in 0..200 {
            assert!(tone(&mut g, -49.0) > 0.99);
        }
        let mut isolated = [0.; 480];
        isolated[27] = 0.9;
        g.process(&mut isolated);
        for _ in 0..50 {
            g.process(&mut [0.; 480]);
        }
        assert_eq!(g.threshold(), -51.);
    }

    #[test]
    fn smooth_open_hysteresis_and_sample_hold() {
        let mut g = SmartGate::new(-39., 25., 1., 12., 20.);
        let mut frame = [0.1; 480];
        g.process(&mut frame);
        assert!(frame[0] > 0.0 && frame[0] < frame[47] && frame[47] > 0.098);
        assert!(frame.windows(2).all(|w| w[0] <= w[1]));
        for _ in 0..30 {
            assert!(tone(&mut g, -54.) > 0.999); // below opening, above closing
        }
        assert_eq!(tone(&mut g, -70.), 1.0);
        let level = db_amp(-70.);
        let mut frame = [level; 480];
        g.process(&mut frame);
        assert_eq!(frame[95], level); // 2 ms since previous complete block
        assert!(frame[96] < level && frame[96] > frame[479]);
        assert!(frame.windows(2).all(|w| w[1] <= w[0]));
    }

    #[test]
    fn soft_onsets_do_not_latch_and_full_mute_remains_strict() {
        let mut g = podcast();
        let mut hard = SmartGate::new(-39., 60., 1., 100., 200.);
        for _ in 0..50 {
            g.process(&mut [0.; 480]);
            hard.process(&mut [0.; 480]);
        }
        let partial = tone(&mut g, -54.);
        assert!((0.45..0.75).contains(&partial) && !g.open);
        assert_eq!(tone(&mut hard, -54.), 0.0);
        assert!(tone(&mut hard, -50.) > 0.999);
        for _ in 0..100 {
            hard.process(&mut [0.; 480]);
        }
        assert_eq!(tone(&mut hard, -75.), 0.0);
    }

    #[test]
    fn bounds_and_bad_samples_never_corrupt_future_audio() {
        for thresh in [-80., -76., -39., -10.] {
            let mut g = SmartGate::new(thresh, 60., 0.1, 0., 1000.);
            let mut frame = [f32::NAN; 480];
            frame[1] = f32::INFINITY;
            frame[2] = f32::NEG_INFINITY;
            g.process(&mut frame);
            assert_eq!(frame, [0.; 480]);
            assert!(g.threshold() >= -80.0 && g.threshold() <= thresh);
            assert!(tone(&mut g, -9.) > 0.999);
        }
    }
}
