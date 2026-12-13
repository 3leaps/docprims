# docprims Extraction Schemas v0 (Proposed)

Proposed machine-contract family `contract: docprims-extraction/v0` for `docprims` Profile B (`Rust` and pure `Go` implementations).

## Contract Entry Point & Schemas

Resolve `contract: docprims-extraction/v0` through [`contract.json`](contract.json):

- `document.schema.json` (`entry_schema`): Deterministic extracted document payload serialized via RFC 8785 JCS (`canonprims`). Carries zero paths, timestamps, UUIDs, or engine version strings, enforces 1:1 block-to-locator coupling, and uses sorted `quality.reasons` so Go and Rust produce byte-identical outputs.
- `receipt.schema.json` (`object_schemas.receipt`): Per-call envelope binding input SHA-256, coupled `format` (`family`/`kind`), engine (`tree` and `version`), `docprims-text-assembly/v0` profile, full-profile `effective_limits_jcs_sha256`, three-state `security_posture` (`uninspected`, `unencrypted`, `encrypted` restricted on `outcome: "ok"` to PDF `/Standard` R2–R6 with `empty_user_password: true`), and exactly one of (`document_jcs_sha256` + `quality`) or `refusal`.
- `limits.schema.json` (`object_schemas.limits`): Named, versioned 16-budget resource-limit profile and `output_overflow` policy (`"refuse"` default, `"truncate_partial"` opt-in).
- `refusal.schema.json` (`object_schemas.refusal`): Closed refusal vocabulary (`unsupported`, `encrypted`, `limit_exceeded`, `malformed`) omitting implementation-dependent `observed` byte counts so refusals remain byte-identical across engines.

Per-page completeness reuses `contract: coverage-attestation/v0` from `3leaps/crucible` (`v0.2.21`), binding `subject.subject_uri` to `urn:docprims:receipt:<receipt_jcs_hex>`. Historical `schemas/v0/extract/` remains preserved for v0.1 compatibility.

## Reference Validation Examples (`examples/`)

1. **`ex1-two-page-multibyte.*`**: Two-page multibyte UTF-8 PDF (`Résumé — Étude α`, `Coût: 45 € · 東京`, `Note ﬁnale: café`) with empty-user-password `/Standard` R6 AES-256 `security_posture`, verbatim non-NFC ligature preservation (`U+FB01`), `utf8_bytes` vs `scalar_count`, `pdf:page` -> `pdf:line` cumulative `doc_text_range` slices, integer millipoint `bbox_mpt`, and receipt-bound `coverage-attestation/v0`.
2. **`ex2-two-page-all-scanned.*`**: Two-page image-only PDF (`text: ""`, `blocks: []`, two `pages[]` entries with `image_count: 1`, `quality: {status: "partial", reasons: ["image_only_pages"]}`) paired with `coverage-attestation/v0` (`pages_enumerated` `observed: 2, expected: 2` plus two page-scoped `image_only` gaps).
3. **`ex3a-cap50-refuse.*` & `ex3b-cap50-truncate.*`**: Output truncation boundary (`max_output_bytes: 50` on Example 1's 66-byte text, where Page 1 occupies 46 UTF-8 bytes) showing `"refuse"` (`limit_exceeded: max_output_bytes`, `budget: 50`) versus `"truncate_partial"` (preserving Page 1 cleanly, omitting Page 2's empty container, and recording a page-2 `limit_truncated` gap).
4. **`ex4-early-input-refusal.*`**: Early Phase 1 `max_input_bytes` refusal (`budget: 1024`) recording `security_posture: {"state": "uninspected"}` before container framing or encryption inspection.
5. **`ex5-cap0-combined-reasons.*`**: Zero-output `max_output_bytes: 0` truncation under `"truncate_partial"` preserving accumulated earlier reasons in ascending ASCII lexicographic order (`["image_only_pages", "limit_truncated", "undecodable_glyphs"]`) and stopping after page 2 of a 3-page document (`pages_enumerated` `observed: 2, expected: 3`, gaps ordered by `(page, code)`).
6. **`ex6-xlsx-sparse-rows.*`**: Multi-row XLSX worksheet (`Synthèse`) demonstrating sparse column gap preservation (`["Item", "", "Coût €"]`), rich inline string (`<is><r><t>`) and boolean (`TRUE`) normalization, trailing empty-cell omission, cell character hygiene, and exact `text == "\t".join(cells)` binding.
7. **`ex7-maxpages1-image-page1.*`**: Page-boundary `max_pages: 1` truncation under `"truncate_partial"` on a 2-page PDF whose completed first page is image-only (`line_count: 0, image_count: 1`), preserving both `"image_only_pages"` and `"limit_truncated"` in `quality.reasons` and recording page-1 `image_only` followed by prefix `pages` `limit_truncated` in `coverage-attestation/v0`.
8. **`ex8-maxpages0-truncate.*`**: Zero-page `max_pages: 0` boundary truncation under `"truncate_partial"` on a 2-page PDF (`pages: []`, `blocks: []`, `text: ""`, `pages_enumerated` `observed: 0, expected: 2`) recording the document-wide `{ "code": "limit_truncated", "scope": { "prefix": "pages" } }` gap.
