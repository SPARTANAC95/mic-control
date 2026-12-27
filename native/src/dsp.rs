//! The same streaming graph runs for hardware and offline comparisons.
//! All plugin loading, parameter changes, and storage allocation happen before handoff.
use crate::{
    adaptive::{Cleanup, Distance, LOOK, Leveler, Repair},
    gate::SmartGate,
    vst::Plugin,
};
use serde::Deserialize;
use std::{f64::consts::TAU, path::Path};

pub const BLOCK: usize = 480;
pub const RATE: f64 = 48000.;
pub type Frame = [f32; BLOCK];
// Align graphs at a common point, including when a preset swaps suppressors.
// Publish the block in the same callback that completes it. Packets shorter
// than a block can leave 0..479 frames in the assembler (reported separately).
// 3 DF3 hops, Nova, Kotelnikov, LoudMax ISP, optional Adaptive repair.
pub const ALIGN: usize = 3 * BLOCK + 184 + 184 + 66 + LOOK;
pub const LATENCY: usize = ALIGN;
// On an interruption allow for every unsubmitted partial block too.
pub const FLUSH: usize = LATENCY + BLOCK;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spec {
    pub gain: f64,
    pub stages: Vec<StageSpec>,
}
#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase", deny_unknown_fields)]
pub enum StageSpec {
    Repair,
    DeepFilter,
    Cleanup {
        #[serde(default)]
        focus: bool,
        params: Option<Vec<(usize, f32)>>,
    },
    Distance,
    Leveler,
    Filter {
        design: String,
        hz: f64,
        q: f64,
        db: f64,
    },
    Gate {
        args: [f32; 5],
    },
    Effect {
        file: String,
        #[serde(default)]
        params: Vec<(usize, f32)>,
        #[serde(default)]
        named: Vec<(String, f32)>,
    },
}

struct Filter {
    coefs: [f64; 5],
    z1: f64,
    z2: f64,
}
impl Filter {
    fn new(design: &str, hz: f64, q: f64, db: f64) -> Result<Self, String> {
        if !(10. ..=22000.).contains(&hz)
            || !(0.1..=10.).contains(&q)
            || !(-24. ..=24.).contains(&db)
        {
            return Err("Invalid EQ settings".into());
        }
        let w = TAU * hz / RATE;
        let (c, alpha, a) = (w.cos(), w.sin() / (2. * q), 10_f64.powf(db / 40.));
        let (b0, b1, b2, a0, a1, a2) = match design {
            "HPQ" | "LPQ" => {
                let s = if design == "HPQ" { 1. } else { -1. };
                let b = (1. + s * c) * 0.5;
                (b, -2. * s * b, b, 1. + alpha, -2. * c, 1. - alpha)
            }
            "PK" => (
                1. + alpha * a,
                -2. * c,
                1. - alpha * a,
                1. + alpha / a,
                -2. * c,
                1. - alpha / a,
            ),
            "LSC" | "HSC" => {
                let s = if design == "LSC" { 1. } else { -1. };
                let (p, m, b) = (a + 1., a - 1., 2. * a.sqrt() * alpha);
                (
                    a * (p - s * m * c + b),
                    2. * s * a * (m - s * p * c),
                    a * (p - s * m * c - b),
                    p + s * m * c + b,
                    -2. * s * (m + s * p * c),
                    p + s * m * c - b,
                )
            }
            _ => return Err("Unsupported filter".into()),
        };
        Ok(Self {
            coefs: [b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0],
            z1: 0.,
            z2: 0.,
        })
    }
    fn apply(&mut self, samples: &mut Frame) {
        let [b0, b1, b2, a1, a2] = self.coefs;
        for v in samples {
            let x = f64::from(*v);
            let y = b0 * x + self.z1;
            self.z1 = b1 * x - a1 * y + self.z2;
            self.z2 = b2 * x - a2 * y;
            *v = y as f32;
        }
        if self.z1.abs() < 1e-24 {
            self.z1 = 0.;
        }
        if self.z2.abs() < 1e-24 {
            self.z2 = 0.;
        }
    }
}
enum Stage {
    Repair(Repair),
    DeepFilter(Box<crate::deep::Deep>),
    Cleanup(Box<Cleanup>),
    Distance(Distance),
    Leveler(Leveler),
    Filter(Filter),
    Gate(SmartGate),
    Effect(Box<Plugin>),
}

pub struct Graph {
    gain: f64,
    stages: Vec<Stage>,
    delay: Vec<f32>,
    cursor: usize,
    pub id: u64,
    pub threshold: Option<f32>,
    pub invalid: u64,
}
impl Spec {
    pub fn build(self, dir: &Path, id: u64) -> Result<Box<Graph>, String> {
        if !(0. ..=16.).contains(&self.gain) || self.stages.len() > 32 {
            return Err("Invalid signal chain".into());
        }
        let mut stages = Vec::new();
        let mut delay = 0usize;
        let mut adaptive = false;
        for stage in self.stages {
            stages.push(match stage {
                StageSpec::DeepFilter => {
                    delay += 3 * BLOCK;
                    Stage::DeepFilter(Box::new(crate::deep::Deep::new()))
                }
                StageSpec::Repair => {
                    delay += LOOK;
                    Stage::Repair(Repair::default())
                }
                StageSpec::Cleanup { params, focus } => {
                    adaptive = true;
                    let denoiser = if let Some(values) = params {
                        let effect = Plugin::open_indexed(&dir.join("rnnoise-mono.dll"), &values)?;
                        if effect.latency() != 2 * BLOCK {
                            return Err("Unexpected RNNoise delay".into());
                        }
                        delay += effect.latency();
                        Some(Box::new(effect))
                    } else {
                        None
                    };
                    if focus && denoiser.is_none() {
                        return Err("Neural Focus requires noise suppression".into());
                    }
                    Stage::Cleanup(Box::new(Cleanup::new(denoiser, focus)))
                }
                StageSpec::Distance => Stage::Distance(Distance::default()),
                StageSpec::Leveler => Stage::Leveler(Leveler::default()),
                StageSpec::Filter { design, hz, q, db } => {
                    Stage::Filter(Filter::new(&design, hz, q, db)?)
                }
                StageSpec::Gate {
                    args: [threshold, range, attack, hold, release],
                } => {
                    if !(-80. ..=-10.).contains(&threshold)
                        || !(6. ..=60.).contains(&range)
                        || !(0.1..=20.).contains(&attack)
                        || !(0. ..=500.).contains(&hold)
                        || !(20. ..=1000.).contains(&release)
                    {
                        return Err("Invalid gate controls".into());
                    }
                    Stage::Gate(
                        SmartGate::new(threshold, range, attack, hold, release)
                            .with_soft_tails(adaptive),
                    )
                }
                StageSpec::Effect {
                    file,
                    params,
                    named,
                } => {
                    if Path::new(&file).file_name().and_then(|s| s.to_str()) != Some(file.as_str())
                        || file.contains(['/', '\\', ':', '\0'])
                        || (!params.is_empty() && !named.is_empty())
                    {
                        return Err("Invalid effect name or controls".into());
                    }
                    let path = dir.join(file);
                    let plug = if !named.is_empty() {
                        Plugin::open_named(&path, &named)?
                    } else {
                        Plugin::open_indexed(&path, &params)?
                    };
                    delay = delay.saturating_add(plug.latency());
                    Stage::Effect(Box::new(plug))
                }
            });
            if delay > ALIGN {
                return Err(
                    "This rack exceeds the live delay budget. Remove a lookahead effect.".into(),
                );
            }
        }
        Ok(Box::new(Graph {
            gain: self.gain,
            stages,
            delay: vec![0.; ALIGN - delay],
            cursor: 0,
            id,
            threshold: None,
            invalid: 0,
        }))
    }
}
impl Graph {
    pub fn process(&mut self, block: &mut Frame) {
        for v in &mut *block {
            // Match the offline renderer's +18 dB headroom. A corrupt
            // but finite value can overflow after gain and poison filter
            // history long after the bad packet has passed.
            *v = if v.abs() <= 8. {
                (f64::from(*v) * self.gain) as f32
            } else {
                self.invalid += 1;
                0.
            };
        }
        let mut snr = None;
        for s in &mut self.stages {
            match s {
                Stage::Repair(r) => r.process(block),
                Stage::DeepFilter(net) => {
                    net.process(block);
                    snr = Some(net.snr_db);
                }
                Stage::Cleanup(c) => self.invalid += c.process(block),
                Stage::Distance(d) => d.process(block),
                Stage::Leveler(l) => l.process(block),
                Stage::Filter(f) => f.apply(block),
                Stage::Gate(g) => {
                    g.process(block, snr);
                    self.threshold = Some(g.threshold())
                }
                Stage::Effect(p) => {
                    p.process(block);
                    for v in &mut *block {
                        if !v.is_finite() {
                            *v = 0.;
                            self.invalid += 1;
                        }
                    }
                }
            }
        }
        if !self.delay.is_empty() {
            for v in block {
                std::mem::swap(v, &mut self.delay[self.cursor]);
                self.cursor += 1;
                if self.cursor == self.delay.len() {
                    self.cursor = 0;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_and_streaming() {
        for design in ["HPQ", "LPQ", "PK", "LSC", "HSC"] {
            let mut filter = Filter::new(design, 75., 0.71, 4.).unwrap();
            let mut b = [0.; BLOCK];
            b[BLOCK - 1] = 1.;
            filter.apply(&mut b);
            let mut tail = [0.; BLOCK];
            filter.apply(&mut tail);
            assert!(tail[0].abs() > 1e-8 && tail.iter().all(|x| x.is_finite()));
        }
        assert!(Filter::new("PK", 200., 0., 0.).is_err());
        assert!(Filter::new("XX", 200., 1., 0.).is_err());
    }
}
