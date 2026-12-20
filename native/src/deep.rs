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
        if n == 1 {
            out[0] = src[0];
            return;
        }
        let radix = if n.is_multiple_of(2) {
            2
        } else if n == 15 {
            3
        } else {
            5
        };
        let m = n / radix;
        for (j, sub) in out.chunks_exact_mut(m).enumerate() {
            Self::transform(sub, &src[j * stride..], stride * radix, w);
        }
        if radix == 2 {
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
        } else {
            for k in 0..m {
                let mut y = [C::default(); 5];
                for (r, v) in y.iter_mut().take(radix).enumerate() {
                    for j in 0..radix {
                        v.addmul(out[k + j * m], w[(j * (k + r * m) * stride) % N]);
                    }
                }
                for r in 0..radix {
                    out[k + r * m] = y[r];
                }
            }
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
    fn mix(&mut self, x: &[f32], out: &mut [f32], size: usize) {
        let w = self.take(size * size);
        let bias = self.take(size);
        for (a, b) in x.chunks_exact(size).zip(out.chunks_exact_mut(size)) {
            b.copy_from_slice(bias);
            linear(b, a, w);
            relu(b)
        }
    }
    // First causal 3 x 3 convolution. Feature history is [time, complex, bin].
    fn first(&mut self, x: &[f32], out: &mut [f32], bins: usize, nc: usize) {
        let w = self.take(64 * 9);
        let bias = if nc == 1 { self.take(64) } else { &[0.; 64] };
        for (i, row) in out.chunks_exact_mut(64).enumerate() {
            row.copy_from_slice(bias);
            for (c, a) in row.iter_mut().enumerate() {
                let source = c / (64 / nc);
                for j in 0..3 {
                    let k = (j * nc + source) * bins + i;
                    let p = c * 9 + j * 3;
                    if i != 0 {
                        *a += x[k - 1] * w[p]
                    }
                    *a += x[k] * w[p + 1];
                    if i + 1 < bins {
                        *a += x[k + 1] * w[p + 2]
                    }
                }
            }
        }
        if nc == 1 {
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
        self.mix(&tmp[..out.len()], out, 64);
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
        w.first(&self.erb, &mut e0, 32, 1);
        w.conv(&e0, &mut e1, &mut self.tmp);
        w.conv(&e1, &mut e2, &mut self.tmp);
        w.conv(&e2, &mut e3, &mut self.tmp);
        self.conv.copy_within(HISTORY.., 0);
        w.first(&self.spec, &mut self.tmp, 96, 2);
        let c0 = &mut self.conv[4 * HISTORY..];
        w.mix(&self.tmp, c0, 64);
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
        let filters = w.take(10 * 32 * 5);
        let mut t = [0.; N];
        for (i, row) in t.chunks_exact_mut(10).enumerate() {
            for (j, v) in row.iter_mut().enumerate() {
                for k in 0..5 {
                    let index = k * HISTORY + i * 64 + (j / 5) * 32;
                    for c in 0..32 {
                        *v += self.conv[index + c] * filters[(j * 32 + c) * 5 + k]
                    }
                }
            }
        }
        let mut coef = [0.; N];
        w.mix(&t, &mut coef, 10);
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
        Self {
            plan: Plan::new(),
            net: Network::new(),
            prev: [0.; H],
            overlap: [0.; H],
            spec: vec![C::default(); 5 * (H + 1)],
            means: std::array::from_fn(|i| -60. - 30. * i as f32 / 31.),
            unit: std::array::from_fn(|i| 0.001 - 0.0009 * i as f32 / 95.),
            startup: 2,
            snr_db: -15.,
        }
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
