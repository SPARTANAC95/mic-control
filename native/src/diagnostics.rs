//! Read-only 48 kHz mono output checks. These count suspected events, not
//! affected samples. All windows span callback boundaries, with bounded state.

const MS: usize = 48;
// Buffer lengths 128, 240, 256, 480, 512, 960, 1024, 1440, 1920 at 48 kHz,
// in samples after 8:1 decimation. The ring holds just over 40 ms.
const LAGS: [usize; 9] = [16, 30, 32, 60, 64, 120, 128, 180, 240];
const STEP: usize = 30; // 5 ms at 6 kHz

#[derive(Debug, Copy, Clone, Default, Eq, PartialEq)]
pub struct Counts {
    pub dropouts: u64,
    pub repeats: u64,
    pub crackles: u64,
    pub clip_runs: u64,
}

#[derive(Default)]
pub struct Detector {
    totals: Counts,
    last: f32,
    older: f32,
    slope: f32,
    activity: u64,
    confirm: usize,
    silence: usize,
    abrupt: bool,
    plateau: usize,
    clip_hold: usize,
    impulses: usize,
    impulse_age: usize,
    impulse_spacing: usize,
    in_burst: bool,

    // Two moving box averages give a triangular lowpass for repeat checks.
    sum: f32,
    weighted: f32,
    tail: f32,
    phase: usize,
    history: [[f32; 32]; 8],
    cursor: usize,
    window: Window,
    matches: [usize; LAGS.len()],
    repeat_hold: usize,
}

#[derive(Default)]
struct Window {
    n: usize,
    error: [f32; LAGS.len()],
    energy: f32,
    delta: f32,
    neighbours: f32,
    cross: f32,
    slope_peak: f32,
    slope_energy: f32,
}

impl Detector {
    pub fn counts(&self) -> Counts {
        self.totals
    }

    /// Discard context at a known mute, stream switch or intentional stop.
    pub fn reset(&mut self) {
        *self = Self {
            totals: self.totals,
            ..Self::default()
        };
    }

    #[inline]
    pub fn observe(&mut self, x: f32) {
        if !x.is_finite() {
            self.reset();
            return;
        }
        let x = x.clamp(-1., 1.);
        let a = x.abs();
        let d = (x - self.last).abs();

        // Only count near-digital silence entered AND left abruptly. Natural
        // pauses, a smooth gate release and extended idle time are excluded.
        if a <= 1e-7 {
            if self.silence == 0 {
                self.abrupt = self.last.abs() > 0.003 && self.activity.count_ones() >= 24;
            }
            self.silence = self.silence.saturating_add(1);
        } else {
            if self.abrupt && self.silence >= 2 * MS && self.silence <= 80 * MS && a > 0.003 {
                self.confirm = MS;
            }
            self.silence = 0;
        }
        // Require several audible samples on both sides of the gap so
        // the spaces in a burst of clicks do not count as dropouts.
        self.activity = (self.activity << 1) | u64::from(a > 0.001);
        if self.confirm > 0 {
            self.confirm -= 1;
            if self.confirm == 0 && self.activity.count_ones() >= 20 {
                self.totals.dropouts += 1;
            }
        }

        // Full-scale contact alone can be a valid peak. Require three
        // consecutive samples on the same rail and merge hits within 20 ms.
        self.clip_hold = self.clip_hold.saturating_sub(1);
        self.plateau = if a < 0.999999 {
            0
        } else if x * self.last > 0. {
            self.plateau.saturating_add(1)
        } else {
            1
        };
        if self.plateau >= 3 {
            if self.clip_hold == 0 {
                self.totals.clip_runs += 1;
            }
            self.clip_hold = 20 * MS;
        }

        // Three isolated, unusually steep excursions over a 40 ms window.
        // Adjacent samples must return close to their local baseline.
        self.impulse_age = self.impulse_age.saturating_sub(1);
        self.impulse_spacing = self.impulse_spacing.saturating_sub(1);
        if self.impulse_spacing == 0
            && d > 0.08
            && d > 7. * self.slope
            && (self.older - x).abs() < 0.15 * d
        {
            if self.impulse_age == 0 {
                self.impulses = 0;
                self.in_burst = false;
                self.impulse_age = 40 * MS;
            }
            self.impulses = self.impulses.saturating_add(1);
            if self.impulses >= 3 {
                if !self.in_burst {
                    self.totals.crackles += 1;
                }
                self.in_burst = true;
                self.impulse_age = 40 * MS;
            }
            self.impulse_spacing = MS;
        }
        self.slope += (d - self.slope) * 0.01;
        if self.slope < 1e-15 {
            self.slope = 0.;
        }
        self.older = self.last;
        self.last = x;

        self.window.slope_peak = self.window.slope_peak.max(d);
        self.window.slope_energy += d * d;
        self.phase += 1;
        self.sum += x;
        self.weighted += self.sum;
        if self.phase == 8 {
            // Combine rising and falling weights from two adjacent bins
            // into a triangular 15-sample lowpass before downsampling.
            let v = (self.weighted + self.tail) / 64.;
            self.tail = 8. * self.sum - self.weighted;
            self.phase = 0;
            self.weighted = 0.;
            self.sum = 0.;
            self.compare(v);
        }
    }

    fn sample(&self, lag: usize) -> f32 {
        let i = self.cursor.wrapping_sub(lag) & 255;
        self.history[i / 32][i % 32]
    }

    fn compare(&mut self, v: f32) {
        let x = self.sample(1);
        let neighbours = self.sample(2) + v;
        for (i, lag) in LAGS.iter().enumerate() {
            let e = v - self.sample(*lag);
            self.window.error[i] += e * e;
        }
        self.history[self.cursor / 32][self.cursor % 32] = v;
        self.cursor = (self.cursor + 1) & 255;
        let w = &mut self.window;
        w.n += 1;
        w.energy += x * x;
        w.delta += (x - v) * (x - v);
        w.cross += neighbours * x;
        w.neighbours += neighbours * neighbours;
        if w.n < STEP {
            return;
        }

        // A steady sinusoid obeys x[n-1]+x[n+1] = 2*cos(w)*x[n].
        // Reject that fit and require either a seam or broadband texture.
        // Near-periodic vowels usually fail both texture and residual tests.
        let textured = w.energy * w.neighbours - w.cross * w.cross > 0.001 * w.energy * w.energy
            && (w.slope_peak * w.slope_peak * (STEP * 8) as f32 > 28. * w.slope_energy
                || w.delta > 0.55 * w.energy);
        self.repeat_hold = self.repeat_hold.saturating_sub(1);
        for (i, lag) in LAGS.iter().enumerate() {
            let matched = w.energy > STEP as f32 * 1e-6
                && w.error[i] < 0.09 * w.delta
                && w.error[i] < 0.035 * w.energy;
            self.matches[i] = if matched {
                self.matches[i].saturating_add(1)
            } else {
                0
            };
            if textured && self.matches[i] >= 4.max(lag.div_ceil(STEP)) {
                if self.repeat_hold == 0 {
                    self.totals.repeats += 1;
                }
                self.repeat_hold = 20; // group adjacent matches and harmonic lags for 100 ms
            }
        }
        *w = Window::default();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::f32::consts::TAU;

    fn tone(n: usize, hz: f32) -> f32 {
        ((n % 48000) as f32 * hz / 48000. * TAU).sin()
    }

    fn noise(n: usize) -> f32 {
        let mut seed = (n as u32).wrapping_add(1).wrapping_mul(0x627E5B91);
        seed ^= seed >> 15;
        seed = seed.wrapping_mul(0xCB1AB31F);
        (seed as i32) as f32 / i32::MAX as f32
    }

    #[test]
    fn quiet_speech_sustained_notes_and_fades() {
        for hz in [
            50., 100., 120., 150., 200., 700., 1000., 1500., 2300., 8000.,
        ] {
            let mut d = Detector::default();
            for n in 0..48000 {
                d.observe(0.5 * tone(n, hz));
            }
            assert_eq!(d.counts(), Counts::default(), "{hz} Hz");
        }
        let mut d = Detector::default();
        for n in 0..96000 {
            let envelope = (((n % 12000) as f32 / 6000. - 1.).abs() * 2. - 0.5).clamp(0., 1.);
            let vowel = 0.12 * tone(n, 100.) + 0.08 * tone(n, 300.) + 0.02 * tone(n, 1000.);
            d.observe(envelope * (vowel + 0.006 * noise(n)));
        }
        assert_eq!(d.counts(), Counts::default());
        for i in 0..48000 {
            d.observe(0.09 * noise(i));
        }
        assert_eq!(d.counts(), Counts::default());
    }

    #[test]
    fn digital_silence_requires_abrupt_edges_and_reset_preserves_totals() {
        let mut d = Detector::default();
        for _ in 0..300 {
            d.observe(0.02);
        }
        for _ in 0..480 {
            d.observe(0.);
        }
        for _ in 0..300 {
            d.observe(0.02);
        }
        for _ in 0..480 {
            d.observe(0.);
        }
        d.reset();
        for _ in 0..300 {
            d.observe(0.03);
        }
        for _ in 0..5000 {
            d.observe(0.);
        }
        d.observe(0.08);
        d.observe(f32::NAN);
        d.observe(f32::INFINITY);
        assert_eq!(
            d.counts(),
            Counts {
                dropouts: 1,
                ..Counts::default()
            }
        );
    }

    #[test]
    fn clip_bursts_and_isolated_impulses() {
        let mut d = Detector::default();
        for n in 0..4800 {
            d.observe(
                if n == 200 || n == 2200 || n == 2700 || n == 3000 || n == 3200 {
                    0.2
                } else {
                    0.
                },
            );
        }
        assert_eq!(
            d.counts(),
            Counts {
                crackles: 1,
                ..Counts::default()
            }
        );
        for n in 0..1600 {
            d.observe(match n {
                5..=6 | 15..=17 | 90..=200 => 1.,
                1300..=1310 => -1.,
                _ => 0.,
            });
        }
        assert_eq!(d.counts().clip_runs, 2);
    }

    #[test]
    fn repeated_buffers_survive_interpolation_without_double_counting() {
        for length in [128usize, 240, 256, 480, 512, 960, 1024, 1440, 1920] {
            let mut d = Detector::default();
            for n in 0..9600 {
                let p = n as f32 * 1.0003;
                let i = p as usize;
                let v = noise(i % length);
                d.observe(0.1 * (v + (noise((i + 1) % length) - v) * p.fract()));
            }
            assert_eq!(d.counts().repeats, 1, "period {length}");
        }
    }
}
