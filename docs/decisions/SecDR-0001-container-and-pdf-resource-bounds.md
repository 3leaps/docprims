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
- Decompression bombs in `FlateDecode`, `LZWDecode`, multi-stage chained PDF stream filters, or lying OOXML ZIP local-file headers.
- XML `DOCTYPE` internal-subset entity expansion (billion-laughs) or deeply nested XML/HTML element spines.
- Cyclic or deeply nested PDF indirect object graphs (`/Pages` parent/kids cycles, `/Prev` xref offset loops, recursive Form XObjects, nested arrays/dictionaries).
- Broken xref tables engineered to trigger quadratic fallback rescans, or content streams executing millions of operators across Form XObjects.
- Malformed `/ToUnicode` CMaps (including unpaired UTF-16 surrogates), extreme transformation matrices triggering integer overflow, or encrypted files with empty owner passwords and non-empty user passwords.

## Decision

1. **Named 14-Budget `LimitsProfile` (`limits.schema.json`)**:
   Every extraction call binds an explicit `LimitsProfile` enforced with checked arithmetic:
   - Envelope & Output: `max_input_bytes`, `max_output_bytes` (bounding `utf8_len(document.text)` alongside schema caps on locator strings and `cells` length), `max_blocks` (containers + leaves), `max_pages`.
   - Decompression & Filter Chains (measured on **actual decompressed output bytes at every filter stage**, with chunk-size-independent logical threshold precedence): `max_decoded_stream_bytes` (every stage of a single stream or ZIP part), `max_total_decoded_bytes` (call-wide aggregate), `max_decompression_ratio` (`D > C * ratio` once `D > decompression_ratio_grace_bytes`, refusing `C == 0` past grace), `max_archive_entries`.
   - Iterative Graph, XML Depth & Call-Wide Execution:
     - `max_objects` (registered indirect PDF objects).
     - `max_object_depth` (enforced iteratively with explicit depth counters on PDF arrays/dicts, `/Pages` trees, XML element nesting, and HTML element nesting — never via unbounded call-stack recursion).
     - `max_xobject_depth` (Form XObject invocation stack; back-edges fail with `malformed: cyclic_object_graph`).
     - `max_content_operators` (single **call-wide** monotonic counter across all page content streams and invoked Form XObjects).
     - `max_recovery_scan_bytes` (at most **one linear pass** over at most `max_recovery_scan_bytes` from EOF on broken xrefs; revisited `/Prev` or `startxref` byte offsets fail immediately with `malformed: cyclic_object_graph`).
2. **Fail-Closed Structural Budgets vs Explicit `output_overflow` Policy**:
   - All 10 structural, archive, decompression, and operator budgets **always** fail closed with `Refusal { kind: "limit_exceeded", code: "<budget_name>", budget }` (omitting implementation-dependent `observed` counts so refusals remain byte-identical across trees).
   - Output budgets (`max_pages`, `max_blocks`, `max_output_bytes`) default to `output_overflow: "refuse"` (fail closed) and support opt-in `output_overflow: "truncate_partial"` (stopping content execution immediately on block/page boundaries without empty blocks and merging `"limit_truncated"` into sorted `quality.reasons` and `coverage-attestation/v0` `gaps`).
3. **Strict User-Password-Only PDF Security Posture & Three-State Receipt**:
   - Standard security handler (`/Filter /Standard`, revisions R2–R6 including ISO 32000-2 `/V 5 /R 6` AES-256) runs **exclusively the user-password authentication procedure** against the empty byte string `""` (never attempting owner-password recovery, which would erroneously decrypt user-locked files whose owner password happens to be empty) and refuses inconsistent `/V`, `/R`, `/Length`, or `/CF` combinations.
   - `receipt.security_posture` explicitly distinguishes `state: "uninspected"` (Phase 1–4 refusals prior to encryption header parse), `state: "unencrypted"`, and `state: "encrypted"` (requiring `empty_user_password: true`, `handler`, `revision`, and `permissions_mask` whenever `outcome == "ok"`).
4. **DOCTYPE / Entity Prohibition, Skipped Image Codecs & Zero Active Content**:
   - In XML and OOXML, **every** `<!DOCTYPE` and `<!ENTITY` declaration (internal or external subset) is rejected immediately with `malformed: invalid_xml` before expansion.
   - Image-only compression filters (`DCTDecode`, `JPXDecode`, `JBIG2Decode`, `CCITTFaxDecode`) are never decoded during text extraction; painted image operations (`Do` on `/Subtype /Image` and inline `BI..ID..EI`) are counted for `image_count` without invoking image codec attack surface.
   - Embedded JavaScript (`/JS`, `/JavaScript`), external URI actions, and remote references are never evaluated or fetched.
5. **Deterministic 5-Phase Refusal Precedence**:
   - Simultaneous violations evaluate in the fixed 5-phase order specified in [`docs/spec/text-assembly-v0.md` §5.5](../spec/text-assembly-v0.md) so Go and Rust emit identical `Refusal` payloads on multi-fault hostile inputs.

## Consequences

- Adversarial containers fail closed within bounded memory, stack depth, and CPU across both pure-Go and `#![forbid(unsafe_code)]` Rust engines without panics, unbounded allocations, or C codec FFI exposure.
