# SecDR-0001: Container and PDF Resource Bounds, Encryption Posture, and Refusal Precedence

> **Status**: Proposed
> **Date**: 2026-12-10
> **Extends**: [ADR-0003](ADR-0003-input-validation-policy.md)

## Threat Model

### Assets
- Host process availability (memory, CPU, call-stack depth, execution latency).
- Integrity and provenance accuracy of extracted text passed to downstream indexing, review, or sentinel pipelines.
- Permissive (`MIT OR Apache-2.0`) dependency closure across both Go and Rust trees.

### Threat Actors & Attack Vectors
Untrusted documents from uploads, crawls, email attachments, or adversarial corpora exercising:
- Decompression bombs in `FlateDecode`, `LZWDecode`, chained PDF stream filters, or lying OOXML ZIP local-file headers.
- Cyclic or deeply nested PDF indirect object graphs (`/Pages` parent/kids cycles, `/Prev` xref loops, recursive Form XObjects, nested arrays/dictionaries) and deeply nested XML trees.
- Broken xref tables engineered to trigger quadratic fallback scans, or content streams executing millions of operators with minimal byte size.
- Malformed `/ToUnicode` CMaps, extreme transformation matrices triggering integer/float overflow, or encrypted files inducing password-guessing work.

## Decision

1. **Named 14-Budget `LimitsProfile` (`limits.schema.json`)**:
   Every extraction call binds an explicit `LimitsProfile` enforced with checked arithmetic *before* or *while* performing the guarded work:
   - Envelope & Output: `max_input_bytes`, `max_output_bytes` (bounding `utf8_len(document.text)`), `max_blocks` (containers + leaves), `max_pages`.
   - Decompression (measured on **actual decompressed output bytes**, never header declarations): `max_decoded_stream_bytes` (single stream or ZIP part), `max_total_decoded_bytes` (aggregate across the call), `max_decompression_ratio` (enforced once decoded bytes exceed `decompression_ratio_grace_bytes`), `max_archive_entries`.
   - Graph & Execution: `max_objects`, `max_object_depth`, `max_xobject_depth`, `max_content_operators`, `max_recovery_scan_bytes`.
2. **Fail-Closed Structural Budgets vs Explicit `output_overflow` Policy**:
   - All 10 structural, archive, decompression, and operator budgets **always** fail closed with `Refusal { kind: "limit_exceeded", code: "<budget_name>", budget }`.
   - Output budgets (`max_pages`, `max_blocks`, `max_output_bytes`) default to `output_overflow: "refuse"` (fail closed) and support opt-in `output_overflow: "truncate_partial"` (stopping cleanly on block/page boundaries without empty blocks and recording `limit_truncated` in both `document.quality.reasons` and `coverage-attestation/v0` `gaps`).
3. **PDF Security Handler Posture (Empty User Password Only)**:
   - Standard security handler (`/Filter /Standard`, revisions R2–R6 including ISO 32000-2 `/V 5 /R 6` AES-256) is supported **strictly with an empty user open-password (`""`)** so owner-permission-locked published documents extract identically to unprotected builds while recording `security_posture` in `receipt`.
   - Neither tree ever guesses or brute-forces passwords. Any non-empty user password refuses immediately with `encrypted: password_required`; unsupported handlers or revisions refuse with `unsupported: unsupported_security_handler` or `encrypted: unsupported_encryption_revision`.
4. **Skipped Image Filters & Zero Active Content Execution**:
   - Image-only compression filters (`DCTDecode`, `JPXDecode`, `JBIG2Decode`, `CCITTFaxDecode`) are never decoded during text extraction; image XObject headers are counted for `image_count` and `image_only` coverage gaps without invoking image codec attack surface.
   - Embedded JavaScript (`/JS`, `/JavaScript`), external URI actions, external XML entities (`DOCTYPE` / XXE), and remote references are never evaluated or fetched.
5. **Deterministic 5-Phase Refusal Precedence**:
   - Simultaneous violations evaluate in the fixed 5-phase order specified in [`docs/spec/text-assembly-v0.md` §5.2](../spec/text-assembly-v0.md) so Go and Rust emit identical `Refusal` codes on multi-fault hostile inputs.

## Consequences

- Adversarial containers fail closed within bounded memory and CPU across both pure-Go and `#![forbid(unsafe_code)]` Rust engines without panics, unbounded allocations, or C codec FFI exposure.
