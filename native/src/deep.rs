//! Streaming DeepFilterNet3, 48 kHz, fixed graph for the bundled export.
//! Original model © Hendrik Schröter, see ../DeepFilterNet-LICENSE-MIT.txt.
//! No runtime framework, heap allocation or I/O inside the processing path.
use std::f32::consts::TAU;
const H: usize = 480;
const N: usize = 960;
const LOW: usize = 96;
const BANDS: [usize; 32] = [
    2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 5, 5, 7, 7, 8, 10, 12, 13, 15, 18, 20, 24, 28, 31, 37,
    42, 50, 56, 67,
];
const CHANNELS: usize = 64;
const HISTORY: usize = LOW * CHANNELS;
const COUNT: usize = 2_133_871 + 513;
#[repr(C, align(64))]
struct Aligned([u8; COUNT * 4]);
static PARAMS: Aligned = Aligned(*include_bytes!("df3.bin"));
fn params() -> &'static [f32] {
    // SAFETY: little endian Windows x64, 64-byte alignment and exact length checked above.
    unsafe { std::slice::from_raw_parts(PARAMS.0.as_ptr().cast(), COUNT) }
}
#[derive(Copy, Clone, Default)]
struct C {
    r: f32,
    i: f32,
}
impl C {
    fn addmul(&mut self, a: C, b: C) {
        self.r += a.r * b.r - a.i * b.i;
        self.i += a.r * b.i + a.i * b.r;
    }
    fn power(self) -> f32 {
        self.r * self.r + self.i * self.i
    }
}
struct Plan {
    roots: Vec<C>,
    window: [f32; N],
    work: Vec<C>,
    fft: Vec<C>,
}
impl Plan {
    fn new() -> Self {
        Self {
            roots: (0..N)
                .map(|i| {
                    let (im, r) = (-TAU * i as f32 / N as f32).sin_cos();
                    C { r, i: im }
                })
                .collect(),
            window: std::array::from_fn(|i| {
                (std::f64::consts::FRAC_PI_2
                    * (std::f64::consts::PI * (i as f64 + 0.5) / N as f64)
                        .sin()
                        .powi(2))
                .sin() as f32
            }),
            work: vec![C::default(); N],
            fft: vec![C::default(); N],
        }
    }
    // Cooley-Tukey 960 = 2^6 * 3 * 5. Conjugate symmetry lets synthesis
    // use the same forward transform with a conjugated spectrum.
    fn transform(out: &mut [C], src: &[C], stride: usize, w: &[C]) {
        let n = out.len();
        if n == 15 {
            // Fold the last 3 x 5 stages together. Each input stride is
            // fixed by the 960-point plan. Keep the original tap order and
            // root lookups, without descending to 960 one-sample calls.
            const STEP: usize = N / 15;
            const FIFTH: usize = N / 5;
            debug_assert_eq!(stride, STEP);
            for j in 0..3 {
                for r in 0..5 {
                    let mut y = C::default();
                    for k in 0..5 {
                        y.addmul(src[j * STEP + k * FIFTH], w[k * r % 5 * FIFTH]);
                    }
                    out[j * 5 + r] = y;
                }
            }
            for k in 0..5 {
                let mut y = [C::default(); 3];
                for (r, v) in y.iter_mut().enumerate() {
                    for j in 0..3 {
                        v.addmul(out[j * 5 + k], w[j * (k + r * 5) % 15 * STEP]);
                    }
                }
                for r in 0..3 {
                    out[k + r * 5] = y[r];
                }
            }
            return;
        }
        let m = n / 2;
        for (j, sub) in out.chunks_exact_mut(m).enumerate() {
            Self::transform(sub, &src[j * stride..], stride * 2, w);
        }
        for k in 0..m {
            let a = out[k];
            let mut b = C::default();
            b.addmul(out[k + m], w[k * stride]);
            out[k] = C {
                r: a.r + b.r,
                i: a.i + b.i,
            };
            out[k + m] = C {
                r: a.r - b.r,
                i: a.i - b.i,
            };
        }
    }
    fn run(&mut self) {
        Self::transform(&mut self.fft, &self.work, 1, &self.roots)
    }
}

// Weights are packed in execution order, in input-major order for dense layers.
struct Weights(&'static [f32]);
fn sigmoid(v: f32) -> f32 {
    1. / (1. + (-v).exp())
}
#[inline(always)]
fn add_scaled(out: &mut [f32], x: f32, w: &[f32]) {
    for (a, b) in out.iter_mut().zip(w) {
        *a += x * b;
    }
}
fn linear(out: &mut [f32], x: &[f32], w: &[f32]) {
    // Dispatch once per matrix, not per row. No FMA or reassociation, so
    // wider vectors preserve the reference model's order of accumulation.
    #[cfg(target_arch = "x86_64")]
    if std::is_x86_feature_detected!("avx") && out.len() >= 64 {
        // SAFETY: guarded by the runtime CPU and OS feature probe.
        return unsafe { linear_wide(out, x, w) };
    }
    linear_default(out, x, w)
}
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx")]
unsafe fn linear_wide(out: &mut [f32], x: &[f32], w: &[f32]) {
    linear_default(out, x, w)
}
#[inline(always)]
fn linear_default(out: &mut [f32], x: &[f32], w: &[f32]) {
    for (&v, row) in x.iter().zip(w.chunks_exact(out.len())) {
        add_scaled(out, v, row)
    }
}
// The same square matrix projects every frequency bin in a layer. Fix
// its width and select the instruction set once for the entire layer.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx")]
unsafe fn mix_wide<const M: usize>(x: &[f32], out: &mut [f32], w: &[f32], bias: &[f32]) {
    mix_default::<M>(x, out, w, bias)
}
#[inline(always)]
fn mix_default<const M: usize>(x: &[f32], out: &mut [f32], w: &[f32], bias: &[f32]) {
    for (a, d) in x.chunks_exact(M).zip(out.chunks_exact_mut(M)) {
        d.copy_from_slice(bias);
        linear_default(d, a, w);
        relu(d);
    }
}
fn relu(a: &mut [f32]) {
    for v in a {
        *v = v.max(0.)
    }
}
impl Weights {
    fn take(&mut self, n: usize) -> &'static [f32] {
        let (a, b) = self.0.split_at(n);
        self.0 = b;
        a
    }
    fn grouped<const M: usize>(&mut self, x: &[f32], g: usize) -> [f32; M] {
        let mut out = [0.; M];
        for (s, d) in x.chunks_exact(x.len() / g).zip(out.chunks_exact_mut(M / g)) {
            linear(d, s, self.take(s.len() * d.len()));
        }
        out
    }
    fn gru(&mut self, x: &[f32; 256], h: &mut [f32; 256]) {
        // ONNX order is update, reset, candidate. Linear-before-reset GRU.
        let w = self.take(768 * 256);
        let r = self.take(768 * 256);
        let b = self.take(1536);
        let mut a = [0.; 768];
        let mut v = [0.; 768];
        a.copy_from_slice(&b[..768]);
        v.copy_from_slice(&b[768..]);
        linear(&mut a, x, w);
        linear(&mut v, h, r);
        for j in 0..256 {
            let z = sigmoid(a[j] + v[j]);
            let reset = sigmoid(a[256 + j] + v[256 + j]);
            let c = (a[512 + j] + reset * v[512 + j]).tanh();
            h[j] = z * h[j] + (1. - z) * c;
        }
    }
    fn recurrent(&mut self, x: &[f32; 512], h: &mut [[f32; 256]]) -> [f32; 512] {
        let mut a = self.grouped::<256>(x, 16);
        relu(&mut a);
        for state in h {
            self.gru(&a, state);
            a = *state
        }
        let mut y = self.grouped::<512>(&a, 16);
        relu(&mut y);
        y
    }
    fn mix<const M: usize>(&mut self, x: &[f32], out: &mut [f32]) {
        let w = self.take(M * M);
        let bias = self.take(M);
        #[cfg(target_arch = "x86_64")]
        if M == 64 && std::is_x86_feature_detected!("avx") {
            // SAFETY: the runtime probe checks both CPU and OS support.
            return unsafe { mix_wide::<M>(x, out, w, bias) };
        }
        mix_default::<M>(x, out, w, bias);
    }
    // First causal 3 x 3 convolution. Feature history is [time, complex, bin].
    fn first<const BINS: usize, const NC: usize>(&mut self, x: &[f32], out: &mut [f32]) {
        let w = self.take(64 * 9);
        let bias = if NC == 1 { self.take(64) } else { &[0.; 64] };
        // Transpose the nine taps once per layer so every multiply can
        // accumulate a contiguous group of independent output channels.
        let mut taps = [[0.; CHANNELS]; 9];
        for (c, h) in w.chunks_exact(9).enumerate() {
            for i in 0..9 {
                taps[i][c] = h[i];
            }
        }
        let width = CHANNELS / NC;
        for (i, row) in out.chunks_exact_mut(CHANNELS).enumerate() {
            row.copy_from_slice(bias);
            for (source, d) in row.chunks_exact_mut(width).enumerate() {
                let channels = source * width..(source + 1) * width;
                for j in 0..3 {
                    let k = (j * NC + source) * BINS + i;
                    if i != 0 {
                        add_scaled(d, x[k - 1], &taps[j * 3][channels.clone()]);
                    }
                    add_scaled(d, x[k], &taps[j * 3 + 1][channels.clone()]);
                    if i + 1 < BINS {
                        add_scaled(d, x[k + 1], &taps[j * 3 + 2][channels.clone()]);
                    }
                }
            }
        }
        if NC == 1 {
            relu(out)
        }
    }
    // Depthwise 1 x 3 followed by pointwise projection.
    fn conv(&mut self, x: &[f32], out: &mut [f32], tmp: &mut [f32]) {
        let w = self.take(64 * 3);
        let bins = x.len() / 64;
        let n = out.len() / 64;
        for (i, row) in tmp[..out.len()].chunks_exact_mut(64).enumerate() {
            let idx = if n > bins { i / 2 } else { i * (bins / n) };
            for (c, v) in row.iter_mut().enumerate() {
                let k = idx * 64 + c;
                let p = c * 3;
                *v = if n > bins {
                    if i % 2 == 0 {
                        x[k] * w[p + 1]
                    } else {
                        x[k] * w[p + 2] + if idx + 1 < bins { x[k + 64] * w[p] } else { 0. }
                    }
                } else {
                    let mut t = x[k] * w[p + 1];
                    if idx > 0 {
                        t += x[k - 64] * w[p]
                    }
                    if idx + 1 < bins {
                        t += x[k + 64] * w[p + 2]
                    }
                    t
                };
            }
        }
        self.mix::<64>(&tmp[..out.len()], out);
    }
    fn skip(&mut self, enc: &[f32], x: &mut [f32]) {
        let w = self.take(64);
        let b = self.take(64);
        for (i, (v, e)) in x.iter_mut().zip(enc).enumerate() {
            *v += (w[i % 64] * e + b[i % 64]).max(0.)
        }
    }
    fn mask(&mut self, x: &[f32]) -> [f32; 32] {
        let w = self.take(192);
        let b = self.take(1)[0];
        std::array::from_fn(|f| {
            let mut v = b;
            for c in 0..64 {
                let k = f * 64 + c;
                if f > 0 {
                    v += x[k - 64] * w[c * 3]
                }
                v += x[k] * w[c * 3 + 1];
                if f < 31 {
                    v += x[k + 64] * w[c * 3 + 2]
                }
            }
            sigmoid(v)
        })
    }
}

struct Network {
    erb: [f32; 96],
    spec: [f32; 576],
    hidden: [[f32; 256]; 5],
    conv: Vec<f32>,
    tmp: Vec<f32>,
    down: Vec<f32>,
}
impl Network {
    fn new() -> Self {
        Self {
            erb: [0.; 96],
            spec: [0.; 576],
            hidden: [[0.; 256]; 5],
            conv: vec![0.; 5 * HISTORY],
            tmp: vec![0.; HISTORY],
            down: vec![0.; HISTORY / 2],
        }
    }
    // Five frame histories feed two groups of five filters. Each group
    // sees one half of the channels. Process four independent bins together
    // to reuse each weight. Each sum still accumulates in frame/channel order.
    fn history_filter(&self, filters: &[f32]) -> [f32; N] {
        const LANES: usize = 4;
        const WIDTH: usize = CHANNELS / 2;
        const _: () = assert!(LOW.is_multiple_of(LANES) && LOW * 10 == N);
        let mut result = [0.; N];
        let (rows, _) = self.conv.as_chunks::<CHANNELS>();
        let (weights, _) = filters.as_chunks::<{ WIDTH * 5 }>();
        for (tile, dest) in result.chunks_exact_mut(LANES * 10).enumerate() {
            for group in 0..2 {
                let mut sums = [[0.; LANES]; 5];
                let start = group * 5;
                let taps = &weights[start..start + 5];
                for (k, frame) in rows.chunks_exact(LOW).enumerate() {
                    let bins = &frame[tile * LANES..(tile + 1) * LANES];
                    for c in 0..WIDTH {
                        for (acc, coefficients) in sums.iter_mut().zip(taps) {
                            let weight = coefficients[c * 5 + k];
                            for lane in 0..LANES {
                                acc[lane] += bins[lane][group * WIDTH + c] * weight;
                            }
                        }
                    }
                }
                for (j, acc) in sums.iter().enumerate() {
                    for lane in 0..LANES {
                        dest[lane * 10 + start + j] = acc[lane];
                    }
                }
            }
        }
        result
    }
    fn forward(&mut self, e: &[f32; 32], s: &[f32; 192]) -> ([f32; 32], [f32; N], f32) {
        let mut w = Weights(params());
        self.erb.copy_within(32.., 0);
        self.erb[64..].copy_from_slice(e);
        self.spec.copy_within(192.., 0);
        self.spec[384..].copy_from_slice(s);
        let mut e0 = [0.; 2048];
        let mut e1 = [0.; 1024];
        let mut e2 = [0.; 512];
        let mut e3 = [0.; 512];
        w.first::<32, 1>(&self.erb, &mut e0);
        w.conv(&e0, &mut e1, &mut self.tmp);
        w.conv(&e1, &mut e2, &mut self.tmp);
        w.conv(&e2, &mut e3, &mut self.tmp);
        self.conv.copy_within(HISTORY.., 0);
        w.first::<96, 2>(&self.spec, &mut self.tmp);
        let c0 = &mut self.conv[4 * HISTORY..];
        w.mix::<64>(&self.tmp, c0);
        w.conv(c0, &mut self.down, &mut self.tmp);
        let mut c = w.grouped::<512>(&self.down, 32);
        relu(&mut c);
        add_scaled(&mut c, 1., &e3);
        let emb = w.recurrent(&c, &mut self.hidden[..1]);

        // The verified encoder also outputs local SNR. Reuse its embedding
        // for the sidechain without adding a second detector or lookahead.
        let weights = w.take(512);
        let mut score = w.take(1)[0];
        for (value, weight) in emb.iter().zip(weights) {
            score += value * weight;
        }
        let snr = 50. * sigmoid(score) - 15.;

        let mut a = w.recurrent(&emb, &mut self.hidden[1..3]);
        let mut b = [0.; 512];
        let mut d = [0.; 1024];
        let mut f = [0.; 2048];
        w.skip(&e3, &mut a);
        w.conv(&a, &mut b, &mut self.tmp);
        w.skip(&e2, &mut b);
        w.conv(&b, &mut d, &mut self.tmp);
        w.skip(&e1, &mut d);
        w.conv(&d, &mut f, &mut self.tmp);
        w.skip(&e0, &mut f);
        let mask = w.mask(&f);

        let mut u = w.grouped::<256>(&emb, 8);
        relu(&mut u);
        w.gru(&u, &mut self.hidden[3]);
        let h = self.hidden[3];
        w.gru(&h, &mut self.hidden[4]);
        let mut res = w.grouped::<256>(&emb, 16);
        add_scaled(&mut res, 1., &self.hidden[4]);
        let t = self.history_filter(w.take(10 * 32 * 5));
        let mut coef = [0.; N];
        w.mix::<10>(&t, &mut coef);
        let logits = w.grouped::<N>(&res, 16);
        for (a, b) in coef.iter_mut().zip(logits) {
            *a += b.tanh()
        }
        debug_assert!(w.0.is_empty());
        (mask, coef, snr)
    }
}

pub struct Deep {
    plan: Plan,
    net: Network,
    prev: [f32; H],
    overlap: [f32; H],
    spec: Vec<C>,
    means: [f32; 32],
    unit: [f32; LOW],
    startup: u8,
    pub snr_db: f32,
}
impl Deep {
    pub fn new() -> Self {
        let mut state = Self {
            plan: Plan::new(),
            net: Network::new(),
            prev: [0.; H],
            overlap: [0.; H],
            spec: vec![C::default(); 5 * (H + 1)],
            means: [0.; 32],
            unit: [0.; LOW],
            startup: 0,
            snr_db: 0.,
        };
        state.reset();
        state
    }
    // Start a new stream without rebuilding the FFT plan or reallocating
    // the network. Scratch buffers are fully overwritten before use.
    pub fn reset(&mut self) {
        self.prev.fill(0.);
        self.overlap.fill(0.);
        self.spec.fill(C::default());
        self.net.erb.fill(0.);
        self.net.spec.fill(0.);
        self.net.conv.fill(0.);
        self.net.hidden.fill([0.; 256]);
        self.means = std::array::from_fn(|i| -60. - 30. * i as f32 / 31.);
        self.unit = std::array::from_fn(|i| 0.001 - 0.0009 * i as f32 / 95.);
        self.startup = 2;
        self.snr_db = -15.;
    }
    pub fn process(&mut self, x: &mut [f32; H]) {
        let p = &mut self.plan;
        for (j, v) in self.prev.iter().chain(x.iter()).enumerate() {
            p.work[j] = C {
                r: v * p.window[j],
                i: 0.,
            }
        }
        self.prev = *x;
        p.run();
        const F: usize = H + 1;
        self.spec.copy_within(F.., 0);
        let z = &mut self.spec[4 * F..];
        for (v, f) in z.iter_mut().zip(&p.fft) {
            *v = C {
                r: f.r / N as f32,
                i: f.i / N as f32,
            }
        }
        let mut k = 0;
        let features = std::array::from_fn(|i| {
            let n = BANDS[i];
            let level = 10.
                * (z[k..k + n].iter().map(|v| v.power()).sum::<f32>() / n as f32 + 1e-10).log10();
            k += n;
            self.means[i] = self.means[i] * 0.99 + level * 0.01;
            (level - self.means[i]) / 40.
        });
        let mut low = [0.; 192];
        for (i, f) in z[..LOW].iter().enumerate() {
            self.unit[i] = 0.99 * self.unit[i] + 0.01 * f.power().sqrt();
            let den = self.unit[i].max(1e-20).sqrt();
            low[i] = f.r / den;
            low[i + LOW] = f.i / den;
        }
        // The encoder sees frame t+2. Wait for real context before touching
        // recurrent state, so startup matches the offline reference.
        if self.startup > 0 {
            self.startup -= 1;
            x.fill(0.);
            return;
        }
        let (mask, coef, snr) = self.net.forward(&features, &low);
        self.snr_db = snr;
        let mut i = 0;
        for (gain, count) in mask.into_iter().zip(BANDS) {
            for _ in 0..count {
                let mut v = C::default();
                if i < LOW {
                    for j in 0..5 {
                        let a = i * 10 + j * 2;
                        v.addmul(
                            self.spec[j * F + i],
                            C {
                                r: coef[a],
                                i: coef[a + 1],
                            },
                        );
                    }
                } else {
                    let q = self.spec[2 * F + i];
                    v = C {
                        r: q.r * gain,
                        i: q.i * gain,
                    };
                }
                p.work[i] = C { r: v.r, i: -v.i };
                if i != 0 && i < H {
                    p.work[N - i] = v
                }
                i += 1;
            }
        }
        p.run();
        for (i, v) in x.iter_mut().enumerate() {
            *v = self.overlap[i] + p.fft[i].r * p.window[i];
            self.overlap[i] = p.fft[i + H].r * p.window[i + H];
        }
    }
}

#[cfg(test)]
mod kernel_tests {
    use super::*;

    #[test]
    fn folded_fft_leaf_matches_separate_radix_five_and_three_passes() {
        let mut p = Plan::new();
        for (i, v) in p.work.iter_mut().enumerate() {
            (v.i, v.r) = (i as f32 * 0.031).sin_cos();
        }
        let stride = N / 15;
        for base in 0..stride {
            let mut actual = [C::default(); 15];
            Plan::transform(&mut actual, &p.work[base..], stride, &p.roots);
            for (bin, result) in actual.iter().enumerate() {
                let mut expected = C::default();
                for j in 0..3 {
                    let mut inner = C::default();
                    for k in 0..5 {
                        let x = p.work[base + (j + 3 * k) * stride];
                        inner.addmul(x, p.roots[k * bin * 3 * stride % N]);
                    }
                    expected.addmul(inner, p.roots[j * bin * stride % N]);
                }
                assert_eq!(result.r.to_bits(), expected.r.to_bits());
                assert_eq!(result.i.to_bits(), expected.i.to_bits());
            }
        }
    }

    #[test]
    fn grouped_convolutions_preserve_scalar_tap_order() {
        fn first<const B: usize, const NC: usize>() {
            let input: Vec<_> = (0..3 * NC * B).map(|i| (i as f32 * 0.07).sin()).collect();
            let mut out = vec![0.; B * CHANNELS];
            let w = params();
            Weights(w).first::<B, NC>(&input, &mut out);
            for (i, row) in out.chunks_exact(CHANNELS).enumerate() {
                for (c, value) in row.iter().enumerate() {
                    let mut sum = if NC == 1 { w[CHANNELS * 9 + c] } else { 0. };
                    for j in 0..3 {
                        let source = c / (CHANNELS / NC);
                        for k in 0..3 {
                            if (1..=B).contains(&(i + k)) {
                                let index = (j * NC + source) * B + i + k - 1;
                                sum += input[index] * w[c * 9 + j * 3 + k];
                            }
                        }
                    }
                    if NC == 1 {
                        sum = sum.max(0.);
                    }
                    assert_eq!(value.to_bits(), sum.to_bits());
                }
            }
        }
        first::<32, 1>();
        first::<96, 2>();

        let mut net = Network::new();
        for (i, v) in net.conv.iter_mut().enumerate() {
            *v = (i as f32 * 0.027).cos();
        }
        let taps = &params()[..10 * 32 * 5];
        let out = net.history_filter(taps);
        for (i, row) in out.chunks_exact(10).enumerate() {
            for (j, value) in row.iter().enumerate() {
                let mut sum = 0.;
                for k in 0..5 {
                    for c in 0..32 {
                        let index = k * HISTORY + i * CHANNELS + (j / 5) * 32 + c;
                        sum += net.conv[index] * taps[(j * 32 + c) * 5 + k];
                    }
                }
                assert_eq!(value.to_bits(), sum.to_bits());
            }
        }
    }

    #[test]
    fn batched_projection_matches_individual_scalar_rows() {
        fn check<const M: usize>() {
            let input = &params()[45..45 + M * 7];
            let mut actual = vec![0.; input.len()];
            let mut fallback = actual.clone();
            let mut expected = actual.clone();
            let (w, rest) = params().split_at(M * M);
            let bias = &rest[..M];
            Weights(params()).mix::<M>(input, &mut actual);
            mix_default::<M>(input, &mut fallback, w, bias);
            for (src, dest) in input.chunks_exact(M).zip(expected.chunks_exact_mut(M)) {
                for j in 0..M {
                    let mut sum = bias[j];
                    for i in 0..M {
                        sum += src[i] * w[i * M + j];
                    }
                    dest[j] = sum.max(0.);
                }
            }
            assert_eq!(actual, expected);
            assert_eq!(fallback, expected);
        }
        check::<64>();
        check::<10>();
    }

    #[test]
    fn dense_layers_preserve_multiply_and_accumulate_order() {
        for width in [16, 32, 64, 768] {
            let mut a = vec![0.037; width];
            let mut b = a.clone();
            let x: [f32; 256] = std::array::from_fn(|i| (i as f32 * 0.019).cos());
            let w = &super::params()[..width * x.len()];
            super::linear_default(&mut a, &x, w);
            super::linear(&mut b, &x, w);
            assert_eq!(a, b);
        }
    }
}
