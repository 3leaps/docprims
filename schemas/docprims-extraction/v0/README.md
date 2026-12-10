# docprims Extraction Schemas v0 (Proposed)

Proposed machine-contract family `contract: docprims-extraction/v0` for `docprims` Profile B (`Rust` and pure `Go` implementations).

## Contract Entry Point & Schemas

Resolve `contract: docprims-extraction/v0` through [`contract.json`](contract.json):

- `document.schema.json` (`entry_schema`): Deterministic extracted document payload serialized via RFC 8785 JCS (`canonprims`). Carries zero paths, timestamps, UUIDs, or engine version strings so Go and Rust produce byte-identical outputs.
- `receipt.schema.json` (`object_schemas.receipt`): Per-call envelope binding input SHA-256, format, engine (`tree` and `version`), `docprims-text-assembly/v0` profile, effective limits JCS SHA-256, encryption/security posture, and exactly one of (`document_jcs_sha256` + `quality`) or `refusal`.
- `limits.schema.json` (`object_schemas.limits`): Named, versioned resource-budget profile and `output_overflow` policy (`"refuse"` default, `"truncate_partial"` opt-in).
- `refusal.schema.json` (`object_schemas.refusal`): Closed refusal vocabulary (`unsupported`, `encrypted`, `limit_exceeded`, `malformed`) with closed sub-code enums.

Per-page completeness reuses `contract: coverage-attestation/v0` from `3leaps/crucible` (`v0.2.21`). Historical `schemas/v0/extract/` remains preserved for v0.1 compatibility.

## Reference Validation Examples (`examples/`)

1. **`ex1-two-page-multibyte.*`**: Two-page multibyte UTF-8 PDF (`Résumé — Étude α`, `Coût: 45 € · 東京`, `Note ﬁnale: café`) demonstrating verbatim non-NFC ligature preservation (`U+FB01`), `utf8_bytes` vs `scalar_count`, `pdf:page` -> `pdf:line` half-open `doc_text_range` slices without duplicated text, integer millipoint `bbox_mpt`, receipt digest binding, and `coverage-attestation/v0` `pages_enumerated` + per-page `utf8_bytes` claims.
2. **`ex2-two-page-all-scanned.*`**: Two-page image-only PDF (`text: ""`, `blocks: []`, two `pages[]` entries with `image_count: 1`, `quality: {status: "partial", reasons: ["image_only_pages"]}`) paired with `coverage-attestation/v0` (`pages_enumerated` `observed: 2, expected: 2` plus two page-scoped `image_only` gaps).
3. **`ex3a-cap50-refuse.*` & `ex3b-cap50-truncate.*`**: Output truncation boundary (`max_output_bytes: 50` on Example 1's 66-byte text, where Page 1 occupies 46 UTF-8 bytes) showing `"refuse"` (`limit_exceeded: max_output_bytes`) versus `"truncate_partial"` (preserving Page 1 cleanly, omitting Page 2's empty container, and recording a page-2 `limit_truncated` gap).
