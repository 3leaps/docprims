# docprims Text-Assembly & Geometry Profile Specification (`docprims-text-assembly/v0`)

- **Profile ID:** `docprims-text-assembly/v0`
- **Status:** Proposed (normative for `contract: docprims-extraction/v0`)
- **License:** CC0-1.0

This specification defines the exact, language-independent rules for character filtering, Unicode handling, fixed-point PDF geometry, line assembly, byte-range indexing, output truncation, and refusal precedence across all `docprims` Profile B implementations (`Go` and `Rust`). Neither implementation defines truth; both conform to this profile and are verified against independently authored `doccorpus` expectations.

---

## 1. Character Hygiene & Unicode Invariants (All Formats)

1. **Permitted Output Scalar Set**:
   Every emitted `block.text` and `document.text` string MUST contain only Unicode scalar values in XML 1.0 §2.2 `Char` **excluding CR (`U+000D`) and excluding DEL / C1 controls (`U+007F..=U+009F`)**:
   - Allowed: `U+0009` (`\t`), `U+000A` (`\n`), `U+0020..=U+D7FF`, `U+E000..=U+FFFD`, `U+10000..=U+10FFFF`.
   - Dropped prior to block emptiness checks and `doc_text_range` calculation: `U+0000..=U+0008`, `U+000B`, `U+000C`, `U+000E..=U+001F`, `U+007F..=U+009F`, `U+FFFE`, `U+FFFF`.
   - Format-specific NUL handling: Markdown and HTML parsers that follow CommonMark/WHATWG preprocessing replace raw input `U+0000` with `U+FFFD` before the output filter runs; XML, OOXML, and PDF drop `U+0000`.
2. **Line-Ending Normalization**:
   All `\r\n` (`0x0D 0x0A`) sequences and bare `\r` (`0x0D`) scalars are normalized to `\n` (`0x0A`) before filtering, trimming, or offset indexing.
3. **No Implicit Unicode Normalization (Non-NFC / Verbatim Codepoints)**:
   Implementations MUST NOT apply NFC, NFD, NFKC, or NFKD normalization, case folding, or compatibility ligature decomposition.
   - Example: If a PDF `/ToUnicode` CMap maps a glyph to `U+FB01` (`ﬁ`), `docprims` emits `U+FB01` verbatim (`3` UTF-8 bytes, `1` scalar). If the CMap maps the glyph to `<00660069>` (`fi`), `docprims` emits `U+0066 U+0069` (`2` UTF-8 bytes, `2` scalars).
   - Bidi and directional format controls (e.g. `U+200E`, `U+200F`, `U+202A..=U+202E`, `U+2066..=U+2069`) are preserved verbatim as legitimate RTL text content.
4. **Numeric Character References (XML / OOXML / HTML)**:
   Numeric character references (`&#...;` / `&#x...;`) resolve if and only if the decoded integer is a valid XML 1.0 §2.2 `Char` (`#x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF]`), after which §1.1–1.2 apply; out-of-range references are dropped in lenient HTML or handled per XML 1.0 well-formedness in strict XML/OOXML (`malformed: invalid_xml`).

---

## 2. Document Text Joining, Hierarchy & Byte Ranges

1. **Single Separator Rule**:
   `document.text` is formed by joining all emitted **leaf** blocks in strict document order using a single LF (`"\n"`, `1` UTF-8 byte) between adjacent leaves — both within a page/slide and across page/slide boundaries. When zero leaf blocks are emitted, `document.text` is `""`.
2. **Non-Empty Leaf & Container Rule**:
   - Any candidate leaf block whose post-filter text is empty (`""`) or whitespace-only where the format trims empty paragraphs/lines MUST be omitted. `blocks[]` MUST NEVER contain a leaf block with `text == ""`.
   - In paginated formats (`pdf`, `pptx`), every walked page `1..K` is recorded in `pages[]` (even when `line_count == 0`). If a page emits `0` leaf blocks, its `pdf:page` / `pptx:slide` container block MUST be omitted from `blocks[]`.
3. **Block IDs, Ordering & Bidirectional Parent/Child Links**:
   - `blocks[]` is ordered in strict pre-order traversal: each non-empty container block (`id: "p<1-based-page>"`) immediately precedes its ordered leaf children.
   - Leaf block IDs are `"b0"`, `"b1"`, …, `"b<M-1>"` numbered monotonically across the entire document.
   - Every leaf block carries `doc_text_range: { start_byte, end_byte }` (half-open UTF-8 byte offsets into `document.text`) such that `document.text_bytes[start_byte:end_byte] == leaf.text_bytes`.
   - Every container block omits `text` and `parent`, lists non-empty `children: ["b...", ...]`, and carries `doc_text_range: { start_byte: first_child.start_byte, end_byte: last_child.end_byte }` (spanning its children and internal `\n` separators, excluding the `\n` separator after `last_child`).
   - Every leaf in a paginated format (`pdf:line`, `pptx:paragraph`) carries `parent: "p<page>"`, and `c.children` contains `b.id` if and only if `b.parent == c.id`.
4. **Count Units (`utf8_bytes` and `scalar_count`)**:
   - `page.utf8_bytes` equals the sum of `len_utf8(leaf.text)` across all emitted leaf blocks on that page (excluding inter-line `\n` separators added when joining into `document.text`).
   - `page.scalar_count` equals the sum of Unicode scalar values (`rune` / `char` count) across all emitted leaf blocks on that page.

---

## 3. FMA-Proof Fixed-Point PDF Geometry & Coordinate Bounds

To prevent floating-point rounding drift across languages and CPU architectures (specifically Go `arm64` fused multiply-add `FMADD` vs unfused IEEE-754 operations in Rust):

1. **Zero-Float Decimal Parsing (`Q44.20` / Scaled Integer Representation)**:
   - PDF real and integer operands in page boxes (`/MediaBox`, `/CropBox`), `/Rotate`, graphics state matrices (`cm`), text matrices (`Tm`, `Td`, `TD`, `T*`, `TL`, `Tf`, `Tc`, `Tw`, `Tz`, `Ts`), and glyph widths (`/W`, `/Widths`) MUST be parsed directly from ASCII decimal tokens (`[+-]?[0-9]*(\.[0-9]*)?`) into **signed 64-bit fixed-point integers in micro-points (`1 pt = 1_000_000 upt`)**, rounding fractional digits beyond `10^-6` half-away-from-zero during token parse.
   - Dimensionless scale factors (`Tz / 100`, font-space `1/1000` units, matrix coefficients `a, b, c, d`) use signed `10^6`-scaled fixed-point integers (`SCALE = 1_000_000`), with matrix products computed via **exact 128-bit signed integer multiplication** (`i128` in Rust; `math/big` or `math/bits.Mul64` signed 128-bit helper in Go) divided by `SCALE` with deterministic **round-half-away-from-zero** (`(num + sign * (SCALE / 2)) / SCALE`).
   - No `float32` / `float64` / `f32` / `f64` instructions may execute in the PDF coordinate transform or line-sorting pipeline.
2. **Normalized Top-Left Page Coordinate System & Millipoint Output (`bbox_mpt`)**:
   - Effective page box is `/CropBox` intersected with `/MediaBox` (or `/MediaBox` if `/CropBox` is absent), translated so `(box_x0, box_y0)` maps to PDF user-space `(0, 0)`, and rotated by `/Rotate` (`0`, `90`, `180`, `270` degrees modulo 360; any other `/Rotate` refuses with `malformed: invalid_pdf_object`) into **top-left page coordinates** where `+X` points right (`0..width_upt`) and `+Y` points down (`0..height_upt`).
   - Conversion from micro-points (`upt`, `10^-6 pt`) to wire **millipoints** (`mpt`, `10^-3 pt`, `1 pt = 1000 mpt`) divides by `1000` using round-half-away-from-zero.
   - Each `bbox_mpt` is `[x0_mpt, y0_mpt, x1_mpt, y1_mpt]` with `x0_mpt <= x1_mpt` and `y0_mpt <= y1_mpt`. A `pdf:page` container's `bbox_mpt` is the component-wise bounding union `[min(x0), min(y0), max(x1), max(y1)]` of its child `pdf:line` blocks.
3. **RFC 7493 I-JSON Safe Integer Guard**:
   - Every integer written to `document`, `receipt`, `limits`, or `refusal` MUST lie within `[-9007199254740991, 9007199254740991]` (`±(2^53 - 1)`). If any fixed-point matrix operation overflows signed 128-bit / micro-point bounds or produces a millipoint coordinate outside `±(2^53 - 1)`, extraction fails closed with `malformed: coordinate_overflow` before JCS serialization.

---

## 4. PDF Glyph Decoding, Word-Space Synthesis & Line Grouping (`v0`)

1. **Glyph-to-Scalar Resolution Order**:
   For each glyph code in a string operand (`Tj`, `TJ`, `'`, `"`):
   1. Font's `/ToUnicode` CMap (if present and valid; malformed CMap fails closed with `malformed: invalid_cmap`).
   2. For simple fonts (`Type1`, `TrueType`, `MMType1`, `Type3`): `/Encoding` (`/Differences` array overriding base `WinAnsiEncoding`, `MacRomanEncoding`, `StandardEncoding`, or `PDFDocEncoding`) mapped via the Adobe Glyph List (AGL).
   3. For CIDFonts with `Identity-H` / `Identity-V` and **no** `/ToUnicode` CMap (or any glyph code unmapped after steps 1–2): increment `page.unmapped_glyph_count` by `1` and **do not** emit guessed ASCII or `U+FFFD`. When `unmapped_glyph_count > 0` on any page, set `document.quality.status = "partial"`, add `"undecodable_glyphs"` to `quality.reasons`, and emit an `undecodable_font` gap for that page in `CoverageFacts`.
2. **Positioned Span Extraction & Word-Space Synthesis**:
   - Consecutive decoded glyphs within text objects record `(page, seq, baseline_y_mpt, x0_mpt, x1_mpt, y0_mpt, y1_mpt, font_size_mpt, scalars)`.
   - **Horizontal / Axis-Aligned vs Rotated Runs**: If a text run's effective baseline vector deviates from horizontal (`0°`) by more than `~1°` (`|dy_upt| * 57 > |dx_upt|`), add `"uncertain_reading_order"` to `quality.reasons` (`status = "partial"`).
   - **Line Grouping**: Within each page, non-whitespace glyph runs are sorted preliminarily by `(baseline_y_mpt, x0_mpt, seq)` and grouped into lines when `|run.baseline_y_mpt - line_anchor_baseline_y_mpt| <= max(1500, line_anchor_font_size_mpt * 350 / 1000)` (`0.35 * font_size`, min `1.5 pt`).
   - **Intra-Line Ordering & Space Synthesis**: Within each grouped line, runs are ordered by `(x0_mpt, seq)`. Between adjacent runs `A` and `B` on the same line, if `A` does not end with ASCII space/tab and `B` does not start with ASCII space/tab, insert a single ASCII space (`U+0020`) when `B.x0_mpt - A.x1_mpt >= max(500, min(A.font_size_mpt, B.font_size_mpt) * 180 / 1000)` (`0.18 * font_size`, min `0.5 pt`). Leading and trailing ASCII spaces (`U+0020`) on a completed `pdf:line` are trimmed; internal spaces are preserved.
   - **Final Line Reading Order**: Completed non-empty lines on a page are ordered by total key `(line_baseline_y_mpt, line_x0_mpt, first_run_seq)`.

---

## 5. `max_output_bytes` Accounting, Truncation & 5-Phase Refusal Precedence

1. **`max_output_bytes` & `max_blocks` Accounting**:
   - `max_output_bytes` measures **`utf8_len(document.text)`** — the exact UTF-8 byte count of emitted leaf `text` strings plus single-byte `"\n"` separators between adjacent leaves (`0` when `0` leaves are emitted).
   - `max_blocks` counts **total elements in `document.blocks`** (both container blocks like `pdf:page` and leaf blocks like `pdf:line`). Before admitting the first leaf of a new page/slide container, both the container (`+1` block) and the leaf (`+1` block) MUST fit within `max_blocks`; a container without at least one admitted child is never emitted.
   - When admitting the next leaf would exceed `max_blocks` or `max_output_bytes` (or walking the next page would exceed `max_pages`):
     - If `output_overflow == "refuse"` (**default**): fail closed immediately with `limit_exceeded` (`code`: `"max_pages"`, `"max_blocks"`, or `"max_output_bytes"`, checked in that exact order when tripped on the same step).
     - If `output_overflow == "truncate_partial"` (**opt-in**): stop admitting further blocks/pages, retain all already-admitted complete leaves and non-empty containers, set `quality.status = "partial"`, add `"limit_truncated"` to `quality.reasons`, and record `limit_truncated` in `CoverageFacts`. If `max_output_bytes == 0` and at least `1` non-empty leaf exists in the document, emit `text: ""`, `blocks: []`, and `quality: {status: "partial", reasons: ["limit_truncated"]}`.
2. **Strict 5-Phase Refusal Precedence**:
   When an input violates multiple constraints simultaneously, both Go and Rust MUST evaluate phases in this exact order and return the first triggered refusal:
   - **Phase 1 (Input Envelope)**: `limit_exceeded: max_input_bytes` on `len(input_bytes)`.
   - **Phase 2 (Format Dispatch)**: `unsupported: unknown_format | format_disabled | format_not_implemented_in_tree` (strictly from caller-supplied `Format`; content sniffing is forbidden).
   - **Phase 3 (Container Framing)**: `malformed: invalid_pdf_header | invalid_zip | invalid_utf8`.
   - **Phase 4 (Index & Security Gate)**:
     - PDF: `limit_exceeded: max_recovery_scan_bytes` -> `limit_exceeded: max_objects` -> `malformed: invalid_pdf_xref` -> security handler check (`unsupported: unsupported_security_handler` -> `encrypted: unsupported_encryption_revision` -> `encrypted: password_required`).
     - OOXML: `encrypted: encrypted_archive` -> `limit_exceeded: max_archive_entries` -> `malformed: missing_required_part`.
   - **Phase 5 (Ordered Document Walk, pages/parts `1..N`)**:
     1. Graph cycle / depth check (`malformed: cyclic_object_graph` -> `limit_exceeded: max_object_depth` -> `limit_exceeded: max_xobject_depth`)
     2. Page/slide budget check (`limit_exceeded: max_pages` when `output_overflow == "refuse"`)
     3. Stream filter & bounded decompression (`unsupported: unsupported_pdf_filter` -> streaming `limit_exceeded: max_decoded_stream_bytes` -> `limit_exceeded: max_total_decoded_bytes` -> `limit_exceeded: max_decompression_ratio` once decoded bytes exceed `decompression_ratio_grace_bytes` -> `malformed: invalid_pdf_stream`)
     4. Content / XML / CMap execution (`limit_exceeded: max_content_operators` -> `malformed: invalid_pdf_object | invalid_cmap | invalid_xml | coordinate_overflow`)
     5. Output block & byte admission (`limit_exceeded: max_blocks` -> `limit_exceeded: max_output_bytes` when `output_overflow == "refuse"`).
