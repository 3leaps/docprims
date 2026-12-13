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
- Cyclic or diamond-DAG PDF indirect object graphs (`/Pages` parent/kids cycles or shared-subgraph amplification, `/Prev` xref offset loops, recursive Form XObjects, nested arrays/dictionaries).
- Broken xref tables engineered to trigger quadratic fallback rescans, content streams executing millions of operators across Form XObjects, or huge glyph operands / multi-scalar CMap expansions exhausting memory prior to output admission.
- Malformed `/ToUnicode` CMaps (including unpaired UTF-16 surrogates), extreme transformation matrices triggering integer overflow, or encrypted files with empty owner passwords and non-empty user passwords.

## Decision

1. **Named 16-Budget `LimitsProfile` (`limits.schema.json`)**:
   Every extraction call binds an explicit `LimitsProfile` enforced with checked arithmetic:
   - Envelope & Output: `max_input_bytes`, `max_output_bytes` (bounding `utf8_len(document.text)` alongside UTF-8 byte caps `loc.part <= 512`, `loc.sheet_name <= 256`, and `cells <= 16384` where `xlsx:row` computes prospective `row_utf8_bytes` from once-normalized `sharedStrings.xml` entries and enforces `max_blocks`/`max_output_bytes` **before** copying or joining cell strings), `max_blocks` (containers + leaves), `max_pages`.
   - Decompression & Sequential Filter Chains:
     - `max_filter_chain_length` (caps filter stages per stream, default `4`).
     - Stages execute sequentially (`1..K`), retaining at most two bounded stage buffers at once and charging **every stage's emitted bytes** to both `max_decoded_stream_bytes` (per stage) and the call-wide `max_total_decoded_bytes` counter, while evaluating `max_decompression_ratio` (`d > C_0 * ratio` past `decompression_ratio_grace_bytes`) against the raw compressed stream length `C_0` with chunk-independent threshold precedence.
     - `max_archive_entries` bounds OOXML ZIP directory entries.
   - Iterative Graph, Global `/Pages` Uniqueness, XML Depth & Call-Wide Glyph/Operator Caps:
     - `max_objects` (registered indirect PDF objects).
     - `max_object_depth` (enforced iteratively with explicit depth counters on PDF arrays/dicts, `/Pages` trees, XML element nesting, and HTML element nesting).
     - Global `/Pages` visited-node uniqueness: `/Pages` enumeration tracks all visited `/Pages` and `/Page` object IDs globally (rejecting both back-edge cycles and diamond/shared-subgraph reuse with `malformed: cyclic_object_graph` in `O(max_objects)` work).
     - `max_xobject_depth` (Form XObject invocation stack; back-edges fail with `malformed: cyclic_object_graph`).
     - `max_content_operators` (single call-wide monotonic counter across all page streams and invoked Form XObjects).
     - `max_positioned_glyphs` (single call-wide pre-grouping counter across all glyph codes evaluated in `Tj`/`'`/`"`/`TJ`, paired with: (a) a universal `<= 32` scalar-per-glyph expansion cap across both `/ToUnicode` CMaps and simple-font glyph-name resolution; (b) compact non-expanded interval storage capped at `<= 65,536` records per `/ToUnicode` CMap and per CIDFont `/W` width array queried in `O(log R)`; and (c) `O(G log G)` indexed line assignment and `O(|L| log |L.spaces|)` per-pair binary-search space-midpoint checks).
     - `max_recovery_scan_bytes` (at most **one linear pass** over at most `max_recovery_scan_bytes` from EOF on broken xrefs; revisited `/Prev` or `startxref` byte offsets fail immediately with `malformed: cyclic_object_graph`).
2. **Fail-Closed Structural Budgets vs Explicit `output_overflow` Immediate-Stop Policy**:
   - All 13 structural, archive, decompression, filter-chain, operator, and glyph budgets **always** fail closed with `Refusal { kind: "limit_exceeded", code: "<budget_name>", budget }` (omitting implementation-dependent `observed` counts so refusals remain byte-identical across trees).
   - Output budgets (`max_pages`, `max_blocks`, `max_output_bytes`) admit whole leaves atomically (reserving `+2` blocks for a container plus its first leaf) and default to `output_overflow: "refuse"`. Under opt-in `output_overflow: "truncate_partial"`, `max_pages` stops before opening page `max_pages + 1`; paginated `pdf`/`pptx` pages execute page `k` to completion (preserving intra-page error refusal precedence and full-page glyph sorting) before admitting page `k`'s leaves and skip pages `k + 1 .. N_total` immediately upon the first un-admitted leaf on page `k`; streaming non-paginated formats (`xml`, `docx`, `xlsx`, `markdown`) stop token/part parsing immediately upon the first un-admitted candidate leaf; and `html` completes WHATWG HTML5 tree construction and whole-tree `max_object_depth` enforcement over the `max_input_bytes`-bounded input first (so foster-parented/reparented subtrees and trailing depth violations resolve deterministically) and then stops finalized-DOM leaf traversal immediately upon the first un-admitted candidate leaf.
3. **Strict User-Password-Only PDF Security Posture & Restricted Encrypted Success**:
   - PDF `/Filter /Standard` (revisions R2–R6) runs **exclusively the user-password authentication procedure** against `""` (never attempting owner-password recovery) and refuses inconsistent `/V`, `/R`, `/Length`, or `/CF` combinations.
   - `receipt.schema.json` restricts `outcome: "ok"` with `security_posture.state: "encrypted"` strictly to `format.kind == "pdf"`, `handler == "standard"`, `revision in {2,3,4,5,6}`, and `empty_user_password == true`.
4. **Strict Offset-0 PDF Header, DOCTYPE Prohibition & Skipped Image Codecs**:
   - PDF inputs must begin at byte offset `0` with `%PDF-1.[0-9]` or `%PDF-2.[0-9]` (unsupported major versions or leading junk refuse in Phase 3 with `malformed: invalid_pdf_header`).
   - In XML and OOXML, every `<!DOCTYPE` and `<!ENTITY` declaration (internal or external subset) is rejected immediately with `malformed: invalid_xml` before expansion.
   - Image-only filters (`DCTDecode`, `JPXDecode`, `JBIG2Decode`, `CCITTFaxDecode`), active content (`/JS`), and remote references are never decoded, executed, or fetched.
5. **Deterministic 5-Phase Refusal Precedence**:
   - Simultaneous violations evaluate in the fixed 5-phase order specified in [`docs/spec/text-assembly-v0.md` §5.6](../spec/text-assembly-v0.md).

## Consequences

- Adversarial containers fail closed within bounded memory, stack depth, and CPU across both pure-Go and `#![forbid(unsafe_code)]` Rust engines without panics, unbounded allocations, or C codec FFI exposure.
