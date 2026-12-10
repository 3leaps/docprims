# DDR-0002: Extraction v0 Contract Family, Canonical Receipts, and Coverage Composition

> **Status**: Proposed
> **Date**: 2026-12-10

## Context

In Profile B ([ADR-0007](ADR-0007-profile-b-go-and-rust-lockstep.md)), independent pure-Go and Rust trees must emit byte-identical results for identical input bytes and limits, while verification harnesses (`docpresser`) and evidence pipelines (`sourcerender/v0`, `coverage-attestation/v0`) need machine-verifiable receipts, closed refusal codes, and per-page completeness facts.

Historical `schemas/v0/extract/` embedded runtime fields (`source.uri`, `generator.version`) inside the extracted payload and used undeployed `https://schemas.3leaps.dev/...` `$id`s, preventing cross-tree byte comparison.

## Decision

1. **Single Hostless Proposed Contract Family (`contract: docprims-extraction/v0`)**:
   - Defined under `schemas/docprims-extraction/v0/` with L2 manifest `contract.json` (`status: "proposed"`), `entry_schema: "document.schema.json"`, and `object_schemas` for `receipt.schema.json`, `limits.schema.json`, and `refusal.schema.json`.
   - Every wire payload (`document`, `receipt`, `limits`) carries `"capabilities": ["contract: docprims-extraction/v0"]` and uses hostless `contract:docprims-extraction/v0/...` `$id`s. Historical `schemas/v0/extract/` remains untouched for `v0.1` reference.
2. **Byte-Identical Canonical `document` via `canonprims` JCS**:
   - `document` excludes all paths, URIs, timestamps, UUIDs, and engine versions, forbids optional empty-vs-omitted spellings (`quality.reasons` is always `[]` when `complete`), bounds all integers within RFC 7493 I-JSON `±(2^53 - 1)`, represents PDF geometry in fixed-point integer millipoints (`bbox_mpt`), and serializes via `canonprims` RFC 8785 JCS.
   - Text assembly, character hygiene, non-NFC verbatim scalar preservation, and zero-float geometry follow the normative [`docprims-text-assembly/v0`](../spec/text-assembly-v0.md) specification.
3. **Replayable `receipt` Envelope**:
   - Binds `input_sha256`, `input_bytes`, `format`, `engine` (`tree: "go" | "rust"`, `version`), `text_assembly_profile: "docprims-text-assembly/v0"`, `limits_profile` (including `effective_limits_jcs_sha256` over any caller overrides), `security_posture` (recording empty-user-password PDF encryption revision and permissions mask), `sensitivity: "unknown"`, and an exclusive `oneOf` between (`outcome: "ok"`, `document_jcs_sha256`, `quality`) and (`outcome: "refused"`, `refusal`).
4. **Clock-Free `coverage-attestation/v0` Composition**:
   - The pure extraction core returns deterministic `{coverage_state, claims, gaps}` without reading the clock or RNG. Every paginated run includes one confirmed `pages_enumerated` claim (`scope: {prefix: "pages"}`, `observed` walked pages, `expected` total when known), per-page `utf8_bytes` claims for text-bearing pages, and page-scoped `gaps[]` (`image_only`, `undecodable_font`, `limit_truncated`, `encrypted_part`, `malformed_page_stream`).
   - An outer caller or CLI helper supplies `subject`, `attestation_id`, and `as_of` to emit a conformant Crucible `contract: coverage-attestation/v0` document.

## Consequences

- `make crosscheck` and `docpresser` compare Go and Rust `document` JCS outputs by exact SHA-256 digest with zero path or float scrubbing.
- Any downstream verifier holding input bytes, `limits`, and `receipt` has every parameter needed to replay and verify the extraction outcome offline.
