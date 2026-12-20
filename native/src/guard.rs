//! Repair local input faults before they reach the recurrent noise filter.
//! Use only the 480 samples already buffered by the adapter. A valid loud
//! syllable, sustained tone or clipped input must not be treated as a dropout.
const HOP: usize = 480;
const HISTORY: usize = 8;
const FADE: usize = 32;

#[derive(Default)]
pub(super) struct InputGuard {
    history: [f32; HISTORY],
    fade_in: usize,
    bad_run: usize,
    before_bad: f32,
}

impl InputGuard {
    pub(super) fn repair(&mut self, frame: &mut [f32; HOP]) {
        let mut i = 0;
        let mut left = self.history[HISTORY - 1];
        while i < HOP {
            let x = frame[i];
            // Leave ample headroom above the maximum normal mic gain (+24 dB).
            if !x.is_finite() || x.abs() > 32. {
                let start = i;
                while i < HOP && (!frame[i].is_finite() || frame[i].abs() > 32.) {
                    i += 1;
                }
                let n = i - start;
                if self.bad_run == 0 && n <= 8 && i < HOP {
                    let end = frame[i];
                    for (j, v) in frame[start..i].iter_mut().enumerate() {
                        *v = left + (end - left) * ((j + 1) as f32 / (n + 1) as f32);
                    }
                } else {
                    if self.bad_run == 0 {
                        self.before_bad = left;
                    }
                    for v in &mut frame[start..i] {
                        self.bad_run = (self.bad_run + 1).min(FADE);
                        *v = self.before_bad * ((FADE - self.bad_run) as f32 / FADE as f32);
                    }
                    self.fade_in = FADE;
                }
                left = frame[i - 1];
                continue;
            }
            if self.fade_in != 0 {
                if self.bad_run != 0 {
                    self.before_bad = left;
                    self.bad_run = 0;
                }
                self.fade_in -= 1;
                frame[i] = x + (self.before_bad - x) * (self.fade_in as f32 / FADE as f32);
            }
            left = frame[i];
            i += 1;
        }

        // Only bridge a brief excursion if BOTH sides match, are locally
        // smooth, and the return edge is as sharp as the initial jump.
        // If there isn't enough right context, leave the sound alone.
        let mut buf = [0.; HISTORY + HOP];
        buf[..HISTORY].copy_from_slice(&self.history);
        buf[HISTORY..].copy_from_slice(frame);
        let mut i = HISTORY;
        while i + HISTORY + 4 <= buf.len() {
            let a = buf[i - 1];
            let jump = buf[i] - a;
            let height = jump.abs();
            if height >= 0.045
                && buf[i - HISTORY..i]
                    .windows(2)
                    .all(|v| (v[1] - v[0]).abs() * 10. < height)
            {
                for n in 1..=4 {
                    let b = buf[i + n];
                    if (b - a).abs() > height * 0.12
                        || (buf[i + n - 1] - b) * jump < 0.75 * height * height
                    {
                        continue;
                    }
                    if buf[i + n..i + n + HISTORY]
                        .windows(2)
                        .all(|v| (v[1] - v[0]).abs() * 10. < height)
                    {
                        for j in 0..n {
                            buf[i + j] = a + (b - a) * ((j + 1) as f32 / (n + 1) as f32);
                        }
                        i += n;
                        break;
                    }
                }
            }
            i += 1;
        }
        self.history.copy_from_slice(&buf[HOP..]);
        frame.copy_from_slice(&buf[HISTORY..]);
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn isolated_impulse_and_invalid_samples() {
        for length in 1..=4 {
            for index in [0, 1, 100, 465] {
                let mut g = InputGuard::default();
                let mut x = [0.1; HOP];
                g.repair(&mut x);
                x[index..index + length].fill(-0.7);
                g.repair(&mut x);
                assert_eq!(x, [0.1; HOP]);
            }
        }
        let mut g = InputGuard::default();
        let mut x = [0.1; HOP];
        x[10] = f32::NAN;
        x[18] = f32::INFINITY;
        x[19] = f32::NEG_INFINITY;
        x[40] = 1e20;
        g.repair(&mut x);
        assert_eq!(x, [0.1; HOP]);
    }
    #[test]
    fn invalid_burst_has_smooth_edges_and_recovers() {
        let mut g = InputGuard::default();
        let mut x = [0.4; HOP];
        x[475..].fill(f32::NAN);
        g.repair(&mut x);
        let mut y = [-0.2; HOP];
        y[..100].fill(f32::NAN);
        g.repair(&mut y);
        assert!(x[479] > y[0] && (x[479] - y[0]).abs() < 0.02);
        assert!(y.windows(2).all(|p| (p[0] - p[1]).abs() < 0.02));
        assert_eq!(y[80], 0.);
        assert_eq!(y[140], -0.2);
        let mut z = [f32::NAN; HOP];
        g.repair(&mut z);
        assert!(z[32..].iter().all(|x| *x == 0.));
    }
    #[test]
    fn steady_signals_and_onsets_are_untouched() {
        let mut g = InputGuard::default();
        for hz in [90., 500., 3200., 8300., 15500.] {
            let mut x = std::array::from_fn(|i| {
                if i < 60 {
                    0.
                } else {
                    0.9 * (i as f32 * hz * std::f32::consts::TAU / 48000.).sin()
                }
            });
            let original = x;
            g.repair(&mut x);
            assert_eq!(x, original);
        }
    }
}
