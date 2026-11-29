//! Parallel CRC32 for large, immutable buffers on ARM64.

use core::arch::{aarch64::*, asm};
use crc32fast::Hasher;
use rayon_core::{ThreadPool, ThreadPoolBuilder};
use std::sync::{
    atomic::{AtomicUsize, Ordering},
    Mutex, OnceLock,
};

pub(super) const MIN_PARALLEL: usize = 16 << 20;
const LANES: usize = 8;
const BLOCK: usize = LANES * 16;
const ALIGNMENT: usize = 64;
const WORKERS: usize = 3; // The calling thread also takes work.
const MIN_CHUNK: usize = 1 << 20;
const MAX_CHUNKS: usize = 64;

static POOL: Mutex<Pool> = Mutex::new(Pool::Uninitialized);

enum Pool {
    Uninitialized,
    Unavailable,
    Ready { pid: u32, threads: ThreadPool },
}

fn supports_kernel() -> bool {
    std::arch::is_aarch64_feature_detected!("crc")
        && std::arch::is_aarch64_feature_detected!("aes")
        && std::arch::is_aarch64_feature_detected!("sha3")
}

impl Pool {
    fn new(pid: u32) -> Self {
        if !supports_kernel()
            || !std::thread::available_parallelism().is_ok_and(|n| n.get() > WORKERS)
        {
            return Self::Unavailable;
        }
        ThreadPoolBuilder::new()
            .num_threads(WORKERS)
            .thread_name(|i| format!("pycrc32-{i}"))
            .build()
            .map_or(Self::Unavailable, |threads| Self::Ready { pid, threads })
    }
}

#[cold]
pub(super) fn try_hash(data: &[u8]) -> Option<Hasher> {
    debug_assert!(data.len() >= MIN_PARALLEL);
    let pid = std::process::id();
    // Don't wait behind another caller. After fork, the pool is either locked or
    // owned by the parent; no worker threads survive in the child.
    let mut pool = POOL.try_lock().ok()?;
    if matches!(*pool, Pool::Uninitialized) {
        *pool = Pool::new(pid);
    }
    let Pool::Ready {
        pid: owner,
        threads,
    } = &*pool
    else {
        return None;
    };
    if *owner != pid {
        return None;
    }

    // Claim short chunks dynamically so a busy or slower core does not hold up
    // a fixed quarter of the buffer. Keep result storage bounded for huge inputs.
    let chunk_size = data.len().div_ceil(MAX_CHUNKS).next_multiple_of(MIN_CHUNK);
    let count = data.len().div_ceil(chunk_size);
    let next = AtomicUsize::new(0);
    let slots: Vec<_> = (0..count).map(|_| OnceLock::new()).collect();
    let work = || loop {
        let index = next.fetch_add(1, Ordering::Relaxed);
        let Some(slot) = slots.get(index) else {
            break;
        };
        let start = index * chunk_size;
        let end = (start + chunk_size).min(data.len());
        // SAFETY: Pool::new checked the required instructions. Each job
        // borrows its input only until in_place_scope returns.
        slot.get_or_init(|| unsafe { chunk_hash(&data[start..end]) });
    };
    threads.in_place_scope(|scope| {
        scope.spawn_broadcast(|_, _| work());
        work();
    });
    // The workers can finish in any order; combine checksums in byte order.
    let mut combined = Hasher::new();
    for part in slots {
        combined.combine(&part.into_inner().expect("each chunk was computed"));
    }
    Some(combined)
}

// x^exponent modulo the IEEE polynomial, in reflected representation. Shift
// left once to account for the reflected bit order in carry-less multiplication.
const fn fold_key(exponent: usize) -> u64 {
    let mut r = 1u32 << 31;
    let mut i = 0;
    while i < exponent {
        r = (r >> 1) ^ (0xedb8_8320 & (r & 1).wrapping_neg());
        i += 1;
    }
    (r as u64) << 1
}

#[target_feature(enable = "aes,sha3")]
#[inline]
fn fold(a: uint64x2_t, b: uint64x2_t, k: uint64x2_t) -> uint64x2_t {
    let low = vmull_p64(vgetq_lane_u64::<0>(a), vgetq_lane_u64::<0>(k));
    let high = vmull_high_p64(vreinterpretq_p64_u64(a), vreinterpretq_p64_u64(k));
    veor3q_u64(vreinterpretq_u64_p128(low), vreinterpretq_u64_p128(high), b)
}

#[inline(always)]
unsafe fn load_pair<const OFFSET: usize>(p: *const u8) -> [uint64x2_t; 2] {
    let low;
    let high;
    // SAFETY: The caller provides 32 readable bytes at p + OFFSET. The
    // non-temporal hint reduces cache pollution when reading a large buffer.
    unsafe {
        asm!(
            "ldnp {low:q}, {high:q}, [{p}, #{offset}]",
            low = out(vreg) low,
            high = out(vreg) high,
            p = in(reg) p,
            offset = const OFFSET,
            options(nostack, readonly, preserves_flags),
        );
    }
    [low, high]
}

#[target_feature(enable = "crc,aes,sha3")]
unsafe fn chunk_hash(data: &[u8]) -> Hasher {
    let head = data.as_ptr().align_offset(ALIGNMENT).min(data.len());
    let (prefix, data_aligned) = data.split_at(head);
    let mut prefix_hasher = Hasher::new();
    prefix_hasher.update(prefix);
    let initial = prefix_hasher.finalize();
    let blocks = data_aligned.len() / BLOCK;
    if blocks == 0 {
        let mut hasher = Hasher::new_with_initial_len(initial, head as u64);
        hasher.update(data_aligned);
        return hasher;
    }

    // SAFETY: Every pair read below belongs to a complete BLOCK in data_aligned.
    // Incomplete blocks are passed to crc32fast without reading past their end.
    let crc = unsafe { fold_blocks(data_aligned.as_ptr(), blocks, initial) };
    let mut hasher = Hasher::new_with_initial_len(crc, (head + blocks * BLOCK) as u64);
    hasher.update(&data_aligned[blocks * BLOCK..]);
    hasher
}

#[target_feature(enable = "crc,aes,sha3")]
unsafe fn fold_blocks(mut p: *const u8, mut blocks: usize, initial: u32) -> u32 {
    let mut lanes = [vdupq_n_u64(0); LANES];
    // SAFETY: The caller provides at least one block and exactly `blocks`
    // whole blocks of readable data. Each pointer advance consumes one block.
    unsafe {
        macro_rules! load {
            ($i:literal) => {{
                let [a, b] = load_pair::<{ $i * 16 }>(p);
                lanes[$i] = a;
                lanes[$i + 1] = b;
            }};
        }
        load!(0);
        load!(2);
        load!(4);
        load!(6);
        let state = vsetq_lane_u64::<0>(u64::from(!initial), vdupq_n_u64(0));
        lanes[0] = veorq_u64(lanes[0], state);
        p = p.add(BLOCK);
        blocks -= 1;

        // Multiply the two reflected 64-bit lanes by x^(BLOCK*8+32) and
        // x^(BLOCK*8-32) to shift each accumulator ahead by one block.
        const LOW: u64 = fold_key(BLOCK * 8 + 32);
        const HIGH: u64 = fold_key(BLOCK * 8 - 32);
        let k = vsetq_lane_u64::<1>(HIGH, vdupq_n_u64(LOW));
        if blocks != 0 {
            let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = lanes;
            // Keep all eight independent folds in registers and use immediate
            // offsets for the four non-temporal pair loads. This is the same
            // low-product XOR high-product XOR next-block fold as `fold`.
            macro_rules! fold_pair {
                ($offset:literal, $even:literal, $odd:literal) => {
                    concat!(
                        "ldnp {x:q}, {y:q}, [{p}, #",
                        $offset,
                        "]\n",
                        "pmull {lo:v}.1q, {",
                        $even,
                        ":v}.1d, {k:v}.1d\n",
                        "pmull2 {",
                        $even,
                        ":v}.1q, {",
                        $even,
                        ":v}.2d, {k:v}.2d\n",
                        "eor3 {",
                        $even,
                        ":v}.16b, {",
                        $even,
                        ":v}.16b, {lo:v}.16b, {x:v}.16b\n",
                        "pmull {lo:v}.1q, {",
                        $odd,
                        ":v}.1d, {k:v}.1d\n",
                        "pmull2 {",
                        $odd,
                        ":v}.1q, {",
                        $odd,
                        ":v}.2d, {k:v}.2d\n",
                        "eor3 {",
                        $odd,
                        ":v}.16b, {",
                        $odd,
                        ":v}.16b, {lo:v}.16b, {y:v}.16b",
                    )
                };
            }
            asm!(
                ".p2align 6",
                "2:",
                // PRFM is a non-faulting hint, not an architectural load.
                "prfm pldl2keep, [{p}, #4096]",
                fold_pair!(0, "a", "b"),
                fold_pair!(32, "c", "d"),
                fold_pair!(64, "e", "f"),
                fold_pair!(96, "g", "h"),
                "add {p}, {p}, #{stride}",
                "subs {blocks}, {blocks}, #1",
                "b.ne 2b",
                p = inout(reg) p => _,
                blocks = inout(reg) blocks => _,
                stride = const BLOCK,
                k = in(vreg) k,
                x = out(vreg) _, y = out(vreg) _, lo = out(vreg) _,
                a = inout(vreg) a, b = inout(vreg) b,
                c = inout(vreg) c, d = inout(vreg) d,
                e = inout(vreg) e, f = inout(vreg) f,
                g = inout(vreg) g, h = inout(vreg) h,
                options(readonly, nostack),
            );
            lanes = [a, b, c, d, e, f, g, h];
        }
    }

    // Fold the lanes back into one 128-bit accumulator and reduce to a CRC32.
    const LOW: u64 = fold_key(160);
    const HIGH: u64 = fold_key(96);
    let k = vsetq_lane_u64::<1>(HIGH, vdupq_n_u64(LOW));
    let v = lanes[1..].iter().fold(lanes[0], |a, &b| fold(a, b, k));
    let crc = __crc32d(0, vgetq_lane_u64::<0>(v));
    !__crc32d(crc, vgetq_lane_u64::<1>(v))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunk_boundaries_and_alignment() {
        if !supports_kernel() {
            return;
        }
        let data: Vec<u8> = (0..(4096u32 + 256))
            .map(|i| (i.wrapping_mul(1664525).rotate_left(i % 31) >> 12) as u8)
            .collect();
        for offset in 0..ALIGNMENT {
            for size in [0, 1, 63, 127, 128, 129, 191, 257, 512, 1023, 4095] {
                let slice = &data[offset..offset + size];
                let chunk = unsafe { chunk_hash(slice) };
                assert_eq!(chunk.total_len(), size as u64);
                assert_eq!(chunk.finalize(), crc32fast::hash(slice));
            }
        }
    }
}
