// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! C-ABI bridge to the Anki backend for the iOS/Swift frontend.
//!
//! Mirrors `pylib/rsbridge`: `init_backend(BackendInit bytes) -> Backend`, then
//! `Backend::run_service_method(service, method, input_bytes) -> Ok/Err bytes`.
//! Swift encodes a protobuf request, calls `ankiffi_command`, and decodes the
//! protobuf response — the exact same command channel the desktop uses. This is
//! how MeerCAT's `confidence` service (ConceptOverview / GenerateProficiencyTest
//! / RecordQuestionOutcome) becomes available on mobile with zero logic changes.

use std::slice;

use anki::backend::init_backend;
use anki::backend::Backend;

/// Result buffer handed back to Swift. `is_err`: 0 = ok (protobuf response),
/// 1 = backend error (encoded BackendError protobuf), 2 = bad arguments.
/// Free every non-null `ptr` with `ankiffi_free_bytes(ptr, len)`.
#[repr(C)]
pub struct AnkiffiBytes {
    pub ptr: *mut u8,
    pub len: usize,
    pub is_err: u8,
}

impl AnkiffiBytes {
    fn from_vec(mut v: Vec<u8>, is_err: u8) -> Self {
        let boxed = std::mem::take(&mut v).into_boxed_slice();
        let len = boxed.len();
        let ptr = Box::into_raw(boxed) as *mut u8;
        AnkiffiBytes { ptr, len, is_err }
    }
    fn bad() -> Self {
        AnkiffiBytes { ptr: std::ptr::null_mut(), len: 0, is_err: 2 }
    }
}

/// Open a backend from a protobuf-encoded `anki.backend.BackendInit`.
/// Returns an opaque pointer, or null on failure. Close with `ankiffi_close_backend`.
///
/// # Safety
/// `init_ptr` must point to `init_len` readable bytes (may be null if len == 0).
#[no_mangle]
pub unsafe extern "C" fn ankiffi_open_backend(init_ptr: *const u8, init_len: usize) -> *mut Backend {
    let init = if init_ptr.is_null() { &[][..] } else { slice::from_raw_parts(init_ptr, init_len) };
    match init_backend(init) {
        Ok(backend) => Box::into_raw(Box::new(backend)),
        Err(_) => std::ptr::null_mut(),
    }
}

/// Drop a backend previously returned by `ankiffi_open_backend`.
///
/// # Safety
/// `ptr` must be a value returned by `ankiffi_open_backend` (or null), used once.
#[no_mangle]
pub unsafe extern "C" fn ankiffi_close_backend(ptr: *mut Backend) {
    if !ptr.is_null() {
        drop(Box::from_raw(ptr));
    }
}

/// Run one backend service method (indices come from the generated backend
/// dispatch table — see README_iOS.md) with a protobuf `input`.
///
/// # Safety
/// `backend` must be a live pointer from `ankiffi_open_backend`; `input_ptr`
/// must point to `input_len` readable bytes (may be null if len == 0).
#[no_mangle]
pub unsafe extern "C" fn ankiffi_command(
    backend: *mut Backend,
    service: u32,
    method: u32,
    input_ptr: *const u8,
    input_len: usize,
) -> AnkiffiBytes {
    if backend.is_null() {
        return AnkiffiBytes::bad();
    }
    let backend = &*backend;
    let input = if input_ptr.is_null() { &[][..] } else { slice::from_raw_parts(input_ptr, input_len) };
    match backend.run_service_method(service, method, input) {
        Ok(out) => AnkiffiBytes::from_vec(out, 0),
        Err(err) => AnkiffiBytes::from_vec(err, 1),
    }
}

/// Free a buffer returned in `AnkiffiBytes`.
///
/// # Safety
/// `ptr`/`len` must be exactly the values from a prior `ankiffi_command` result
/// (or `ptr` null), freed once.
#[no_mangle]
pub unsafe extern "C" fn ankiffi_free_bytes(ptr: *mut u8, len: usize) {
    if !ptr.is_null() {
        let s = slice::from_raw_parts_mut(ptr, len);
        drop(Box::from_raw(s as *mut [u8]));
    }
}
