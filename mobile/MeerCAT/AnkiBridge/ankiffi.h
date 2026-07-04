// C header for the ankiffi static library (mobile/ankiffi). Import into the iOS
// app target via the module map so Swift can call the Anki backend directly.
#ifndef ANKIFFI_H
#define ANKIFFI_H

#include <stdint.h>
#include <stddef.h>

// Result buffer. is_err: 0 = ok (protobuf response), 1 = backend error
// (encoded anki.backend.BackendError), 2 = bad args. Free ptr with
// ankiffi_free_bytes(ptr, len).
typedef struct AnkiffiBytes {
    uint8_t *ptr;
    size_t len;
    uint8_t is_err;
} AnkiffiBytes;

// Opaque backend handle.
typedef struct Backend Backend;

// Open from a protobuf-encoded anki.backend.BackendInit; null on failure.
Backend *ankiffi_open_backend(const uint8_t *init_ptr, size_t init_len);
void ankiffi_close_backend(Backend *ptr);

// Run one backend service method (indices from the generated dispatch table)
// with a protobuf input; returns a protobuf output (or BackendError).
AnkiffiBytes ankiffi_command(Backend *backend, uint32_t service, uint32_t method,
                             const uint8_t *input_ptr, size_t input_len);
void ankiffi_free_bytes(uint8_t *ptr, size_t len);

#endif
