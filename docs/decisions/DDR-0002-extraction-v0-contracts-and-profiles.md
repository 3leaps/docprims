# DDR-0002: Extraction v0 Contract Family, Canonical Receipts, and Coverage Composition

> **Status**: Proposed
> **Date**: 2026-12-10

## Context

In Profile B ([ADR-0007](ADR-0007-profile-b-go-and-rust-lockstep.md)), independent pure-Go and Rust trees must emit byte-identical results for identical input bytes and limits, while verification harnesses (`docpresser`) and evidence pipelines (`sourcerender/v0`, `coverage-attestation/v0`) need machine-verifiable receipts, closed refusal codes, and per-page completeness facts.

Historical `schemas/v0/extract/` embedded runtime fields (`source.uri`, `generator.version`) inside the extracted payload and used undeployed `https://schemas.3leaps.dev/...` `$id`s, preventing cross-tree byte comparison.

## Decision

1. **Single Hostless Proposed Contract Family (`contract: docprims-extraction/v0`)**:
   - Defined under `schemas/docprims-extraction/v0/` with L2 manifest `contract.json` (`status: "proposed"`), `entry_schema: "document.schema.json"`, and `object_schemas` for `receipt.schema.json`, `limits.schema.json`, and `refusal.schema.json`.
   - Every wire payload (`document`, `receipt`, `limits`) carries `"capabilities": ["contract: docprims-extraction/v0"]` (exact single-element array in `v0`) and uses hostless `contract:docprims-extraction/v0/...` `$id`s. Historical `schemas/v0/extract/` remains untouched for `v0.1` reference.
2. **Byte-Identical Canonical `document` via `canonprims` JCS**:
   - `document` excludes all paths, URIs, timestamps, UUIDs, and engine versions, forbids optional empty-vs-omitted spellings (`quality.reasons` is always `[]` when `complete` and sorted in ascending ASCII lexicographic order when `partial`), couples block `kind` 1:1 with locator `kind`, bounds all integers within RFC 7493 I-JSON `±(2^53 - 1)`, represents PDF geometry in decimal-scaled fixed-point integer millipoints (`bbox_mpt`), and serializes via `canonprims` RFC 8785 JCS.
   - Text assembly, character hygiene, non-NFC verbatim scalar preservation, and zero-float geometry follow the normative [`docprims-text-assembly/v0`](../spec/text-assembly-v0.md) specification.
3. **Replayable `receipt` Envelope**:
   - Binds `input_sha256`, `input_bytes`, `format` (with coupled `family`/`kind` validation), `engine` (`tree: "go" | "rust"`, `version`), `text_assembly_profile: "docprims-text-assembly/v0"`, `limits_profile` (where `effective_limits_jcs_sha256` is the SHA-256 of the `canonprims` RFC 8785 JCS bytes of the **entire effective `LimitsProfile` object**, not an override diff), three-state `security_posture` (`"uninspected" | "unencrypted" | "encrypted"`), `sensitivity: "unknown"`, and an exclusive `oneOf` between (`outcome: "ok"`, `document_jcs_sha256`, `quality`) and (`outcome: "refused"`, `refusal`).
4. **Clock-Free `coverage-attestation/v0` Composition & Receipt-Bound `subject_uri`**:
   - The pure extraction core returns deterministic `CoverageFacts` `{coverage_state, claims, gaps}` without reading the clock or RNG, using canonical ordering (`pages_enumerated` at claim index `0` followed by ascending per-page `utf8_bytes` claims for `line_count > 0` pages; `gaps` sorted by `(page, code)` followed by any `max_pages` prefix gap, deduplicated, and omitted when empty as specified in [`docs/spec/text-assembly-v0.md` §5.3](../spec/text-assembly-v0.md)).
   - When an outer caller or CLI helper stamps `attestation_id` and `as_of` to emit a Crucible `contract: coverage-attestation/v0` sidecar without a separate `data-artifact/v0` `artifact_id`, `subject.subject_uri` binds the exact **receipt JCS digest** (`urn:docprims:receipt:<receipt_jcs_hex>`) so a complete attestation and a `limit_truncated` attestation over the same source PDF bytes are cryptographically distinct and non-interchangeable.

## Consequences

- `make crosscheck` and `docpresser` compare Go and Rust `document` JCS outputs and `refusal` payloads by exact SHA-256 digest with zero path, float, or observed-counter scrubbing.
- Any downstream verifier holding input bytes, `limits`, `receipt`, and optional `coverage-attestation/v0` has full cryptographic binding across every artifact.
