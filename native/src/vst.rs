//! VST2 host for the installed 64-bit voice effects. Construct, change presets and
//! drop on the control thread. Only process() belongs on the processing thread.
use std::{
    ffi::{c_char, c_void},
    fs::{self, File},
    io::Read,
    os::windows::{ffi::OsStrExt, fs::OpenOptionsExt},
    path::{Component, Path},
    ptr::{self, NonNull},
};

const BLOCK: usize = 480;
const RATE: usize = 48_000;
const MAX_CHANNELS: usize = 16;
const MAX_PARAMS: usize = 1024;
const MAX_BYTES: u64 = 32 << 20;
type Audio = [f32; BLOCK];
type Handle = *mut c_void;
type Callback = unsafe extern "C" fn(*mut Effect, i32, i32, isize, Handle, f32) -> isize;
type Set = unsafe extern "C" fn(*mut Effect, i32, f32);
type Process = unsafe extern "C" fn(*mut Effect, *mut *mut f32, *mut *mut f32, i32);
type Main = unsafe extern "C" fn(Callback) -> *mut Effect;

// The x64 AEffect ABI is shared with vsthost.py. Nullable function pointers
// stay optional until checked, and the plugin retains ownership of AEffect.
#[repr(C)]
struct Effect {
    magic: i32,
    dispatcher: Option<Callback>,
    process: Handle,
    set: Option<Set>,
    get: Handle,
    programs: i32,
    parameters: i32,
    inputs: i32,
    outputs: i32,
    flags: i32,
    reserved: [isize; 2],
    delay: i32,
    realtime_quality: i32,
    offline_quality: i32,
    io_ratio: f32,
    object: Handle,
    user: Handle,
    id: i32,
    version: i32,
    replacing: Option<Process>,
    double_replacing: Handle,
    future: [u8; 56],
}
const _: () = {
    assert!(size_of::<Effect>() == 192);
    assert!(std::mem::offset_of!(Effect, replacing) == 120);
};

unsafe extern "C" fn host(
    _: *mut Effect,
    opcode: i32,
    _: i32,
    _: isize,
    _: Handle,
    _: f32,
) -> isize {
    match opcode {
        1 => 2400, // audioMasterVersion
        16 => RATE as isize,
        17 => BLOCK as isize,
        _ => 0,
    }
}

#[link(name = "kernel32")]
unsafe extern "system" {
    fn LoadLibraryExW(path: *const u16, file: Handle, flags: u32) -> Handle;
    fn GetProcAddress(module: Handle, name: *const c_char) -> Handle;
    fn FreeLibrary(module: Handle) -> i32;
}

#[link(name = "bcrypt")]
unsafe extern "system" {
    fn BCryptOpenAlgorithmProvider(
        alg: *mut Handle,
        name: *const u16,
        provider: *const u16,
        flags: u32,
    ) -> i32;
    fn BCryptHash(
        alg: Handle,
        secret: *const u8,
        secret_size: u32,
        input: *const u8,
        input_size: u32,
        output: *mut u8,
        output_size: u32,
    ) -> i32;
    fn BCryptCloseAlgorithmProvider(alg: Handle, flags: u32) -> i32;
}

// Same builds as tools/get_plugins.py. The live engine must not silently
// execute a new binary against a parameter layout from a different version.
#[rustfmt::skip]
const EFFECTS: &[(&str, &str)] = &[
    ("rnnoise-mono.dll", "664ce729baca985652c24515593e43a7c0105f7a0fb64e75b6b90776b9bd6495"),
    ("reagate-standalone.dll", "36cde76c3dbd1d79275c5e52a7120c3ccb1e21ae144cfd5f0e70a0f939e29998"),
    ("reacomp-standalone.dll", "4c0862ab3cfd8a0345481b4792c07bf8d5a9761014f217d4e13669bf8143c7a0"),
    ("TDR Kotelnikov.dll", "6ea04f20e46c9e214739441b67de7c219fd4fa34e91e59aa0e68d7e1f67a2438"),
    ("TDR Nova.dll", "149fff806b68f9332322d9244f552b7a1b52be99c1a62516ada4a4f18dcfe48d"),
    ("TDR SlickEQ.dll", "333ba09fcdd333c6f5065fbe5eac50c1852f8de8ca69c3100c991bd91bc1c560"),
    ("LoudMax64.dll", "fbc6783043c06f36ac4b5b5a4cb1ae90e0ee19bbd91fad0ce4ad456ef51bb012"),
    ("TSE808.dll", "57c5ec7d11dbf1c394004a626bbe3d3984d254d880ee3924c74ca09afdd8da41"),
    ("DragonflyEarly.dll", "b30361386ed23a2d4f0b717afb491e27d4349490671d38a3b9afc9884182d03f"),
    ("DragonflyHall.dll", "d4b2f1ff7bffbf9bf054b00a481e740636655be8944b5c7af2d6b9f0450bfffd"),
    ("DragonflyPlate.dll", "b02dee977abcd3d90952c4019bf49a548c3bc51759c51b376226edc4c8ef700e"),
    ("DragonflyRoom.dll", "8ec98026268fc427717ef80566577134a3213b5552a1e062496f1804259c1a7b"),
    ("ValhallaSupermassive.dll", "10c97dd93a94198577654c5c4ce8725a00a57050d9baca32aa9867af6d234ac1"),
    ("Graillon.dll", "1d4b2a1d35174624a3e57621dc45b103a5438cb4bc8939683b7494a7b204e04a"),
];

fn digest(data: &[u8]) -> Result<String, String> {
    use std::fmt::Write;
    let mut alg = ptr::null_mut();
    let name: Vec<u16> = "SHA256\0".encode_utf16().collect();
    let mut hash = [0u8; 32];
    // SAFETY: All buffer sizes are exact and provider storage lives for both calls.
    // No hash object is retained across calls or used on the processing thread.
    unsafe {
        if BCryptOpenAlgorithmProvider(&mut alg, name.as_ptr(), ptr::null(), 0) < 0 {
            return Err("Windows SHA-256 is unavailable".into());
        }
        let result = BCryptHash(
            alg,
            ptr::null(),
            0,
            data.as_ptr(),
            data.len() as u32,
            hash.as_mut_ptr(),
            hash.len() as u32,
        );
        BCryptCloseAlgorithmProvider(alg, 0);
        if result < 0 {
            return Err("Cannot verify voice effect".into());
        }
    }
    let mut out = String::with_capacity(64);
    for byte in hash {
        let _ = write!(out, "{byte:02x}");
    }
    Ok(out)
}

struct Module(NonNull<c_void>);

impl Module {
    fn load(path: &Path) -> Result<Self, String> {
        let file = path.file_name().and_then(|s| s.to_str()).unwrap_or("");
        let Some(&(_, hash)) = EFFECTS.iter().find(|(name, _)| *name == file) else {
            return Err("Unknown voice effect".into());
        };
        let parent = path.parent().ok_or("Invalid voice effect folder")?;
        if !path.is_absolute()
            || path.components().any(|c| c == Component::ParentDir)
            || parent.file_name().is_none_or(|s| s != "plugins")
        {
            return Err("Expected a bundled voice effect in the plugins folder".into());
        }
        let missing = || format!("{file} is unavailable");
        let directory = parent.canonicalize().map_err(|_| missing())?;
        let dll = path.canonicalize().map_err(|_| missing())?;
        if directory.file_name().is_none_or(|s| s != "plugins")
            || dll != directory.join(file)
            || !fs::symlink_metadata(path).map_err(|_| missing())?.is_file()
        {
            return Err("Unexpected voice effect path".into());
        }
        // Keep this file open with only FILE_SHARE_READ until Windows has mapped it.
        let mut guard = File::options()
            .read(true)
            .share_mode(1)
            .open(&dll)
            .map_err(|_| missing())?;
        let len = guard.metadata().map_err(|_| missing())?.len();
        if !(1..=MAX_BYTES).contains(&len) {
            return Err(format!("Invalid file size for {file}"));
        }
        let mut data = Vec::with_capacity(len as usize);
        guard.read_to_end(&mut data).map_err(|_| missing())?;
        if digest(&data)? != hash {
            return Err(format!(
                "{file} differs from the tested build. Restore the bundled version."
            ));
        }
        let name: Vec<u16> = dll.as_os_str().encode_wide().chain([0]).collect();
        // SAFETY: NUL-terminated full path to the verified file. Only resolve
        // dependencies from System32; no current directory or PATH lookups.
        let module = unsafe { LoadLibraryExW(name.as_ptr(), ptr::null_mut(), 0x800) };
        NonNull::new(module)
            .map(Self)
            .ok_or_else(|| format!("Could not load {file}"))
    }
}

impl Drop for Module {
    fn drop(&mut self) {
        // SAFETY: A Module owns exactly one successful LoadLibraryExW reference.
        unsafe {
            FreeLibrary(self.0.as_ptr());
        }
    }
}

struct Instance {
    effect: NonNull<Effect>,
    dispatch: Callback,
    started: bool,
    _module: Module,
}
impl Instance {
    fn new(path: &Path) -> Result<Self, String> {
        let module = Module::load(path)?;
        // SAFETY: Pinned x64 VST2 modules export VSTPluginMain with the Main ABI.
        // Every function pointer below remains valid until effClose frees the effect.
        unsafe {
            let entry = GetProcAddress(module.0.as_ptr(), c"VSTPluginMain".as_ptr());
            if entry.is_null() {
                return Err("The effect has no VST2 entry point".into());
            }
            let main: Main = std::mem::transmute(entry);
            let effect = NonNull::new(main(host)).ok_or("Could not create voice effect")?;
            if effect.as_ref().magic != 0x56737450 {
                return Err("Invalid VST2 signature".into());
            }
            let dispatch = effect
                .as_ref()
                .dispatcher
                .ok_or("Invalid VST2 dispatcher")?;
            let instance = Self {
                effect,
                dispatch,
                started: false,
                _module: module,
            };
            instance.call(0, 0, 0.0); // effOpen
            instance.call(10, 0, RATE as f32);
            instance.call(11, BLOCK as isize, 0.0);
            Ok(instance)
        }
    }
    fn start(&mut self) {
        self.call(12, 1, 0.0); // mains on
        self.call(71, 0, 0.0); // start process
        self.started = true;
    }
    fn call(&self, op: i32, value: isize, opt: f32) {
        // SAFETY: restricted to lifecycle opcodes that accept a null payload.
        unsafe {
            (self.dispatch)(self.effect.as_ptr(), op, 0, value, ptr::null_mut(), opt);
        }
    }
    fn index(&self, target: &str, count: usize) -> Result<usize, String> {
        for index in 0..count {
            let mut buf = [0u8; 512];
            // SAFETY: effGetParamName takes a writable string buffer. count is
            // validated before this routine runs; do not trust a NUL terminator.
            unsafe {
                (self.dispatch)(
                    self.effect.as_ptr(),
                    8,
                    index as i32,
                    0,
                    buf.as_mut_ptr().cast(),
                    0.0,
                );
            }
            let end = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
            if buf[..end].trim_ascii() == target.as_bytes() {
                return Ok(index);
            }
        }
        Err(format!("Voice effect parameter {target} was not found"))
    }
}
impl Drop for Instance {
    fn drop(&mut self) {
        if self.started {
            self.call(72, 0, 0.0); // stop process
            self.call(12, 0, 0.0); // mains off
        }
        self.call(1, 0, 0.0); // effClose deletes the instance, then _module drops
    }
}

pub struct Plugin {
    instance: Instance,
    replacing: Process,
    inputs: Box<[Audio]>,
    outputs: Box<[Audio]>,
    delay: usize,
}

// SAFETY: The handle has one owner. The allowlisted effects support construction
// on the control thread and audio processing on another thread. No UI, mutable
// callbacks, shared effect access or retained external buffers. Not Sync.
// Transfer the instance back to the control thread before dropping it.
unsafe impl Send for Plugin {}

impl Plugin {
    #[allow(dead_code)]
    pub fn open(path: &Path, params: &[f32]) -> Result<Self, String> {
        if params.len() > MAX_PARAMS {
            return Err("Too many effect parameters".into());
        }
        let indexed: Vec<_> = params.iter().copied().enumerate().collect();
        Self::open_indexed(path, &indexed)
    }

    // Catalog parameters are frequently sparse and not sorted by index. Never
    // assume that their position in the UI is the actual plugin index.
    pub fn open_indexed(path: &Path, params: &[(usize, f32)]) -> Result<Self, String> {
        Self::configured(path, params, |_, i, _| Ok(*i))
    }

    pub fn open_named(path: &Path, params: &[(String, f32)]) -> Result<Self, String> {
        Self::configured(path, params, |instance, name, count| {
            if name.is_empty() || name.len() > 128 || !name.is_ascii() {
                return Err("Invalid effect parameter name".into());
            }
            instance.index(name, count)
        })
    }

    fn configured<K>(
        path: &Path,
        params: &[(K, f32)],
        resolve: impl Fn(&Instance, &K, usize) -> Result<usize, String>,
    ) -> Result<Self, String> {
        if params.len() > MAX_PARAMS || params.iter().any(|(_, v)| !(0.0..=1.0).contains(v)) {
            return Err("Invalid voice effect parameters".into());
        }
        let mut instance = Instance::new(path)?;
        // SlickEQ latches its output stage on mains-on. Setting it later leaves
        // Warmth dry. Keep the tested startup order for all other effects.
        let defer_start = path.file_name().is_some_and(|s| s == "TDR SlickEQ.dll");
        if !defer_start {
            instance.start();
        }
        // SAFETY: The instance is exclusively owned. Copy out the fields before
        // calling back into the DLL, which may modify the effect in place.
        let e = unsafe { instance.effect.as_ref() };
        let count = e.parameters as usize;
        if count > MAX_PARAMS || params.len() > count {
            return Err("Unsupported voice effect parameters".into());
        }
        let set = e.set.ok_or("Missing VST2 parameter setter")?;
        let mut seen = [false; MAX_PARAMS];
        for (key, value) in params {
            let index = resolve(&instance, key, count)?;
            if index >= count || seen[index] {
                return Err("Unknown or duplicate voice effect parameter".into());
            }
            seen[index] = true;
            // SAFETY: Index, count and normalized value are all checked.
            unsafe {
                set(instance.effect.as_ptr(), index as i32, *value);
            }
        }
        if defer_start {
            instance.start();
        }

        // Some effects change latency when the quality parameter is set.
        let e = unsafe { instance.effect.as_ref() };
        let (ins, outs) = (e.inputs as usize, e.outputs as usize);
        if !(1..=MAX_CHANNELS).contains(&ins)
            || !(1..=MAX_CHANNELS).contains(&outs)
            || !(0..=RATE as i32).contains(&e.delay)
            || e.flags & 16 == 0
        {
            return Err("Unsupported VST2 layout, mode or delay".into());
        }
        let replacing = e.replacing.ok_or("Missing VST2 processing callback")?;
        // RNNoise buffers two ten-millisecond frames without reporting them.
        let delay = if e.delay == 0 && path.file_name().is_some_and(|s| s == "rnnoise-mono.dll") {
            BLOCK * 2
        } else {
            e.delay as usize
        };
        Ok(Self {
            instance,
            replacing,
            delay,
            inputs: vec![[0.; BLOCK]; ins.max(2)].into_boxed_slice(),
            outputs: vec![[0.; BLOCK]; outs.max(2)].into_boxed_slice(),
        })
    }

    pub fn latency(&self) -> usize {
        self.delay
    }

    /// The host performs no allocation, DLL loading or locking here. The two
    /// main inputs are identical, sidechain inputs silent, only main left used.
    pub fn process(&mut self, samples: &mut Audio) {
        let mut src = [ptr::null_mut(); MAX_CHANNELS];
        let mut dst = [ptr::null_mut(); MAX_CHANNELS];
        for (i, channel) in self.inputs.iter_mut().enumerate() {
            if i < 2 {
                channel.copy_from_slice(samples);
            } else {
                channel.fill(0.0);
            }
            src[i] = channel.as_mut_ptr();
        }
        for (i, channel) in self.outputs.iter_mut().enumerate() {
            channel.fill(0.0);
            dst[i] = channel.as_mut_ptr();
        }
        // SAFETY: Every declared channel has its own live, writable BLOCK-sized
        // array until processReplacing returns. self is exclusively borrowed.
        unsafe {
            (self.replacing)(
                self.instance.effect.as_ptr(),
                src.as_mut_ptr(),
                dst.as_mut_ptr(),
                BLOCK as i32,
            );
        }
        samples.copy_from_slice(&self.outputs[0]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn bundled() -> PathBuf {
        let root = option_env!("CARGO_MANIFEST_DIR")
            .map(|p| Path::new(p).parent().unwrap().to_owned())
            .unwrap_or_else(|| std::env::current_dir().unwrap());
        root.join("plugins")
    }

    #[test]
    fn verifies_binary_identity_and_parameters() {
        assert_eq!(
            digest(b"abc").unwrap(),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert!(Plugin::open(Path::new("plugins/LoudMax64.dll"), &[]).is_err());
        assert!(Plugin::open(&bundled().join("unlisted.dll"), &[]).is_err());
        assert!(Plugin::open(&bundled().join("../plugins/LoudMax64.dll"), &[]).is_err());
        let dll = bundled().join("TDR Nova.dll");
        for v in [f32::NAN, f32::INFINITY, 1.1, -0.01] {
            assert!(Plugin::open(&dll, &[v]).is_err());
        }
        assert!(Plugin::open(&dll, &[0.; MAX_PARAMS + 1]).is_err());
    }

    #[test]
    #[ignore = "requires installed local voice plugins"]
    fn slick_eq_warmth_applies_drive_without_latency() {
        let dll = bundled().join("TDR SlickEQ.dll");
        // A failed setup must close the instance even before mains have started.
        assert!(Plugin::open_indexed(&dll, &[(usize::MAX, 0.0)]).is_err());
        // Warmth at +11 dB, Deep output stage, Auto Gain and Live quality.
        let params = [
            (0, 0.5),
            (1, 0.297),
            (3, 0.5),
            (4, 0.69897),
            (5, 0.5),
            (6, 0.68364),
            (8, 0.0),
            (13, 0.5),
            (2, 0.0),
            (7, 0.0),
            (9, 0.245),
            (10, 0.0),
            (11, 0.75),
            (12, 0.61),
            (19, 0.75),
            (20, 0.875),
        ];
        let mut effect = Plugin::open_indexed(&dll, &params).unwrap();
        assert_eq!(effect.latency(), 0);
        const AMPLITUDE: f64 = 0.3;
        const WARMUP: usize = 2;
        const MEASURE: usize = 50;
        let phase = |i: usize| 120.0 * std::f64::consts::TAU * i as f64 / RATE as f64;
        let mut dry_power = 0.0;
        let mut difference = 0.0;
        let (mut third_sin, mut third_cos) = (0.0, 0.0);
        for n in 0..WARMUP + MEASURE {
            let dry = std::array::from_fn(|i| (AMPLITUDE * phase(n * BLOCK + i).sin()) as f32);
            let mut wet = dry;
            effect.process(&mut wet);
            assert!(wet.iter().all(|x| x.is_finite()));
            // Ignore the first 20 ms, then compare 60 complete cycles.
            if n >= WARMUP {
                for (i, (x, y)) in dry.into_iter().zip(wet).enumerate() {
                    dry_power += f64::from(x).powi(2);
                    difference += f64::from(y - x).powi(2);
                    let (sin, cos) = (3.0 * phase(n * BLOCK + i)).sin_cos();
                    third_sin += f64::from(y) * sin;
                    third_cos += f64::from(y) * cos;
                }
            }
        }
        let change = (difference / dry_power).sqrt();
        assert!(
            (0.008..0.012).contains(&change),
            "Warmth RMS change {change}"
        );
        // The bundled saturator adds a 360 Hz harmonic. A gain shift alone fails.
        let third = third_sin.hypot(third_cos) * 2.0 / (MEASURE * BLOCK) as f64 / AMPLITUDE;
        assert!((0.0025..0.0035).contains(&third), "Third harmonic {third}");
    }

    #[test]
    #[ignore = "requires installed local voice plugins"]
    fn podcast_chain_moves_and_returns_to_control_thread() {
        let root = bundled();
        let gate = root.join("reagate-standalone.dll");
        assert!(Plugin::open_indexed(&gate, &[(usize::MAX, 0.0)]).is_err());
        assert!(Plugin::open_indexed(&gate, &[(1, 0.0), (1, 0.1)]).is_err());
        assert!(Plugin::open_named(&gate, &[("unavailable".into(), 0.0)]).is_err());
        let effects = [
            Plugin::open(&root.join("rnnoise-mono.dll"), &[0.0]).unwrap(),
            Plugin::open_named(&gate, &[("Thresh".into(), 0.001), ("RMS size".into(), 0.0)])
                .unwrap(),
            Plugin::open_indexed(&root.join("TDR Nova.dll"), &[(67, 0.495)]).unwrap(),
            Plugin::open_indexed(&root.join("TDR Kotelnikov.dll"), &[(17, 0.495)]).unwrap(),
            Plugin::open_indexed(
                &root.join("LoudMax64.dll"),
                &[(0, 1.0), (1, 0.95), (3, 1.0)],
            )
            .unwrap(),
        ];
        // LoudMax reports an extra six frames when ISP detection is enabled.
        assert_eq!(
            effects.each_ref().map(Plugin::latency),
            [960, 0, 184, 184, 66]
        );
        let audio = std::thread::spawn(move || {
            let mut chain = effects;
            let mut peak = 0f32;
            let mut valid = true;
            for n in 0..100 {
                let mut input = std::array::from_fn(|i| {
                    let t = (n * BLOCK + i) as f32 / RATE as f32;
                    0.2 * ((130.0 + t * 20.0) * t * std::f32::consts::TAU).sin()
                });
                for effect in &mut chain {
                    effect.process(&mut input);
                }
                for x in input {
                    valid &= x.is_finite();
                    peak = peak.max(x.abs());
                }
            }
            (chain, peak, valid)
        });
        let (chain, peak, valid) = audio.join().unwrap();
        drop(chain);
        assert!(
            valid && (0.000001..=1.).contains(&peak),
            "Invalid output peak {peak}"
        );
    }

    #[test]
    #[ignore = "requires all local optional plugins"]
    fn installed_plugins_process_and_close() {
        for (dll, _) in EFFECTS {
            let mut effect = Plugin::open(&bundled().join(dll), &[])
                .unwrap_or_else(|error| panic!("{dll} failed: {error}"));
            for _ in 0..8 {
                let mut data = [0.01; BLOCK];
                effect.process(&mut data);
                assert!(data.iter().all(|x| x.is_finite()), "{dll}");
            }
        }
    }
}
