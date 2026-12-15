//! Offline DSP for a single mono float recording. No I/O, allocation, or device state.
//! Public functions return zero on success. A nonzero return leaves the caller free
//! to reject the take. The owner supplies contiguous, exclusively borrowed samples.
use std::slice;

const MAX: usize = 22 * 48_000;

#[unsafe(no_mangle)]
pub extern "C" fn voice_abi() -> u32 { 1 }

fn valid<T>(ptr: *const T, n: usize) -> bool {
    !ptr.is_null() && ptr.is_aligned() && n > 0 && n <= MAX
}

/// # Safety
/// data must point to n contiguous initialized f32 samples, exclusively held by the caller.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn voice_gain(data: *mut f32, n: usize, gain: f64) -> i32 {
    if !valid(data, n) || !(0.0..=16.0).contains(&gain) { return 1; }
    let xs = unsafe { slice::from_raw_parts_mut(data, n) };
    for v in xs { *v = (f64::from(*v) * gain) as f32; }
    0
}

/// # Safety
/// data must point to n contiguous initialized f32 samples, exclusively held by the caller.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn voice_biquad(
    data: *mut f32, n: usize, b0: f64, b1: f64, b2: f64, a1: f64, a2: f64
) -> i32 {
    if !valid(data, n) || ![b0,b1,b2,a1,a2].iter().all(|x| x.is_finite()) { return 1; }
    // Transposed direct form II. Retain the reference implementation's precision
    // and operation order, with one f32 rounding per stage.
    let xs = unsafe { slice::from_raw_parts_mut(data, n) };
    let (mut z1,mut z2) = (0.0_f64,0.0_f64);
    for v in xs {
        let x = f64::from(*v);
        let y = b0 * x + z1;
        z1 = b1 * x - a1 * y + z2;
        z2 = b2 * x - a2 * y;
        *v = y as f32;
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_invalid_buffers() {
        let mut x = [0.25_f32; 10];
        unsafe {
            assert_ne!(voice_gain(std::ptr::null_mut(), 1, 1.0),0);
            assert_ne!(voice_gain(x.as_mut_ptr(), MAX+1, 1.0),0);
            assert_ne!(voice_biquad(x.as_mut_ptr(),10,1.0,1.0,0.0,f64::NAN,0.0),0);
        }
        assert_eq!(x,[0.25_f32;10]);
    }
    #[test]
    fn multiple_calls_are_independent() {
        for _ in 0..3 {
            let mut x=[1.0_f32,0.,0.,0.];
            unsafe {
                assert_eq!(voice_gain(x.as_mut_ptr(),4,0.5),0);
                assert_eq!(voice_biquad(x.as_mut_ptr(),4,1.,0.,0.,-0.5,0.),0);
            }
            assert_eq!(x,[0.5,0.25,0.125,0.0625]);
        }
    }
}
