use crc32fast::Hasher;

#[cfg(all(
    target_arch = "aarch64",
    target_endian = "little",
    any(target_os = "linux", target_os = "macos")
))]
mod arm;

#[inline]
pub(super) fn try_hash(data: &[u8]) -> Option<Hasher> {
    #[cfg(all(
        target_arch = "aarch64",
        target_endian = "little",
        any(target_os = "linux", target_os = "macos")
    ))]
    if data.len() >= arm::MIN_PARALLEL {
        return arm::try_hash(data);
    }

    let _ = data;
    None
}
