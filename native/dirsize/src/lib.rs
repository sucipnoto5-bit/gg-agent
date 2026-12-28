//! Read-only byte counts for the sidecar. Never return a partial count on I/O failure.
use std::ffi::{c_char, CStr};
use std::fs;
use std::io;
use std::path::Path;

fn is_link(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
        if meta.is_dir() && meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return true;
        }
    }
    meta.is_symlink()
}

fn dir_size(root: &Path, exclude_dot: bool) -> io::Result<u64> {
    let meta = fs::symlink_metadata(root)?;
    if !meta.is_dir() || is_link(&meta) {
        return Ok(0);
    }
    let mut pending = vec![root.to_path_buf()];
    let mut total = 0_u64;
    while let Some(dir) = pending.pop() {
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            if exclude_dot && entry.file_name().as_encoded_bytes().starts_with(b".") {
                continue;
            }
            // DirEntry::metadata does not follow symbolic links.
            let meta = entry.metadata()?;
            if is_link(&meta) {
                continue;
            }
            if meta.is_dir() {
                pending.push(entry.path());
            } else if meta.is_file() {
                total = total
                    .checked_add(meta.len())
                    .ok_or_else(|| io::Error::other("size overflow"))?;
            }
        }
    }
    Ok(total)
}

/// Returns logical bytes, or -1 to retry the entire directory in Python.
///
/// # Safety
/// `root` must be null or point to a NUL-terminated UTF-8 string valid for this call.
#[no_mangle]
pub unsafe extern "C" fn gga_dir_size_v1(root: *const c_char, exclude_dot: u8) -> i64 {
    if root.is_null() {
        return -1;
    }
    std::panic::catch_unwind(|| {
        // SAFETY: the caller retains the input bytes until this function returns.
        let path = unsafe { CStr::from_ptr(root) }.to_str().ok()?;
        let count = dir_size(Path::new(path), exclude_dot != 0).ok()?;
        i64::try_from(count).ok()
    })
    .ok()
    .flatten()
    .unwrap_or(-1)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_inputs_request_fallback() {
        // SAFETY: null is explicitly supported; both buffers are NUL-terminated.
        unsafe {
            assert_eq!(gga_dir_size_v1(std::ptr::null(), 0), -1);
            assert_eq!(gga_dir_size_v1(c"\xff".as_ptr(), 0), -1);
            assert_eq!(gga_dir_size_v1(c"".as_ptr(), 0), -1);
        }
    }
}
