# docprims Text-Assembly & Geometry Profile Specification (`docprims-text-assembly/v0`)

- **Profile ID:** `docprims-text-assembly/v0`
- **Status:** Proposed (normative for `contract: docprims-extraction/v0`)
- **License:** CC0-1.0

This specification defines the exact, language-independent rules for character filtering, Unicode handling, decimal-scaled fixed-point PDF geometry, glyph metrics, line assembly, byte-range indexing, output truncation, and refusal precedence across all `docprims` Profile B implementations (`Go` and `Rust`). Neither implementation defines truth; both conform to this profile and are verified against independently authored `doccorpus` expectations.

---

## 1. Character Hygiene & Unicode Invariants (All Formats)

1. **Permitted Output Scalar Set**:
   Every emitted `block.text` and `document.text` string (and every element of `block.cells` in `xlsx:row`) MUST contain only Unicode scalar values in XML 1.0 §2.2 `Char` **excluding CR (`U+000D`) and excluding DEL / C1 controls (`U+007F..=U+009F`)**:
   - Allowed: `U+0009` (`\t`), `U+000A` (`\n`), `U+0020..=U+D7FF`, `U+E000..=U+FFFD`, `U+10000..=U+10FFFF`.
   - Dropped prior to trimming, block emptiness checks, and `doc_text_range` calculation: `U+0000..=U+0008`, `U+000B`, `U+000C`, `U+000E..=U+001F`, `U+007F..=U+009F`, `U+FFFE`, `U+FFFF`.
   - Format-specific NUL handling: Markdown and HTML parsers following CommonMark/WHATWG preprocessing replace raw input `U+0000` with `U+FFFD` before the output filter runs; XML, OOXML, and PDF drop `U+0000`.
2. **Line-Ending Normalization**:
   All `\r\n` (`0x0D 0x0A`) sequences and bare `\r` (`0x0D`) scalars are normalized to `\n` (`0x0A`) before filtering, trimming, or offset indexing.
3. **No Implicit Unicode Normalization (Non-NFC / Verbatim Codepoints)**:
   Implementations MUST NOT apply NFC, NFD, NFKC, or NFKD normalization, case folding, or compatibility ligature decomposition.
   - Example: If a PDF `/ToUnicode` CMap maps a glyph to `U+FB01` (`ﬁ`), `docprims` emits `U+FB01` verbatim (`3` UTF-8 bytes, `1` scalar). If the CMap maps the glyph to `<00660069>` (`fi`), `docprims` emits `U+0066 U+0069` (`2` UTF-8 bytes, `2` scalars).
   - Bidi and directional format controls (`U+200E`, `U+200F`, `U+202A..=U+202E`, `U+2066..=U+2069`) are preserved verbatim as legitimate RTL text content.
4. **XML / OOXML / HTML Entity & DOCTYPE Rules**:
   - **Strict XML & OOXML**: Any `<!DOCTYPE` or `<!ENTITY` declaration (whether external or internal subset, blocking billion-laughs / entity-expansion attacks) MUST fail closed immediately with `malformed: invalid_xml` before expansion. XML element nesting depth is counted incrementally on a streaming parser and refuses with `limit_exceeded: max_object_depth` when depth exceeds `max_object_depth`.
   - **HTML**: `<!DOCTYPE html>` preambles are permitted without entity declarations; HTML element nesting depth is bounded by `max_object_depth`.
   - **Numeric Character References (`&#...;` / `&#x...;`)**: Resolve if and only if the decoded integer is a valid XML 1.0 §2.2 `Char`, after which §1.1–1.2 apply; out-of-range references fail with `malformed: invalid_xml` in XML/OOXML and are dropped (or replaced per HTML5 specification) in HTML.
5. **Canonical Ordering of `capabilities` and `quality.reasons`**:
   - Every wire payload (`document`, `receipt`, `limits`) emits `"capabilities": ["contract: docprims-extraction/v0"]` (exact single-element array in `v0`).
   - `quality.reasons` (in both `document` and `receipt`) MUST be sorted in **strictly ascending ASCII lexicographic order** with no duplicates, and MUST be `[]` when `quality.status == "complete"` and non-empty when `quality.status == "partial"`.

---

## 2. Document Text Joining, Whitespace Trimming, Hierarchy & Cumulative Byte Ranges

1. **Single Separator Rule**:
   `document.text` is formed by joining all emitted **leaf** blocks in strict document order using a single LF (`"\n"`, `1` UTF-8 byte) between adjacent leaves — both within a page/slide and across page/slide boundaries. When zero leaf blocks are emitted, `document.text` is `""`.
2. **Whitespace Trimming & Non-Empty Leaf / Container Rule**:
   - Define **trim-whitespace** as ASCII space (`U+0020`), horizontal tab (`U+0009`), and line feed (`U+000A`).
   - For **`pdf:line`**: leading and trailing ASCII space (`U+0020`) and horizontal tab (`U+0009`) characters on the assembled line are stripped. If the resulting string is empty (`""`), the line is omitted (so a line consisting solely of spaces and/or tabs is never emitted). Internal tabs and spaces are preserved.
   - For **OOXML (`docx:paragraph`, `pptx:paragraph`), `xml:text`, and `html:*` / `markdown:*` non-code blocks**: if a candidate leaf contains zero characters outside trim-whitespace (`U+0020`, `U+0009`, `U+000A`), it is omitted. For `xlsx:row`, cell values have character hygiene applied; rows where every cell is empty after trim-whitespace check are omitted, otherwise `text` joins `cells` with `"\t"`.
   - `blocks[]` MUST NEVER contain a leaf block with `text == ""`.
   - In paginated formats (`pdf`, `pptx`), every walked page/slide `1..K` is recorded in `pages[]` (even when `line_count == 0`). If a page emits `0` leaf blocks, its `pdf:page` / `pptx:slide` container block MUST be omitted from `blocks[]`.
3. **Block IDs, Ordering & Cumulative UTF-8 Byte Ranges**:
   - `blocks[]` is ordered in strict pre-order traversal: each non-empty container block (`id: "p<1-based-page>"`) immediately precedes its ordered leaf children.
   - Leaf block IDs are `"b0"`, `"b1"`, …, `"b<M-1>"` numbered monotonically across the entire document.
   - Leaf `doc_text_range` offsets MUST be **cumulative** (preventing repeated identical lines from pointing at the same slice):
     - For `b0`: `start_byte = 0`, `end_byte = utf8_len(b0.text)`.
     - For `b_i` (`i > 0`): `start_byte = b_{i-1}.end_byte + 1`, `end_byte = start_byte + utf8_len(b_i.text)`.
     - `document.text_bytes[start_byte:end_byte] == b_i.text_bytes`, and for the final leaf `b_{M-1}`, `b_{M-1}.end_byte == utf8_len(document.text)`.
   - Every container block omits `text` and `parent`, lists non-empty `children: ["b...", ...]`, and carries `doc_text_range: { start_byte: first_child.start_byte, end_byte: last_child.end_byte }`.
   - Every leaf in a paginated format (`pdf:line`, `pptx:paragraph`) carries `parent: "p<page>"`, and `c.children` contains `b.id` if and only if `b.parent == c.id`.
   - Locator coupling: `pdf:page` and `pdf:line` use `pdf:locator` (`loc.page` MUST equal the integer `<page>` of `p<page>`); `pptx:slide` uses `pptx:locator` without `paragraph_index`; `pptx:paragraph` uses `pptx:locator` with required `paragraph_index` and `loc.slide == <slide>`.
4. **Count Units (`utf8_bytes` and `scalar_count`)**:
   - `page.utf8_bytes` equals the sum of `utf8_len(leaf.text)` across all **emitted** leaf blocks on that page (excluding inter-line `\n` separators).
   - `page.scalar_count` equals the sum of Unicode scalar values across all **emitted** leaf blocks on that page.
   - `page.line_count` equals the number of **emitted** leaf blocks on that page.

---

## 3. Decimal-Scaled Fixed-Point PDF Geometry & Exact Operation Order

To eliminate floating-point drift across languages and architectures (including Go `arm64` `FMADD` fusion vs Rust):

1. **Decimal `10^6` Fixed-Point Representation (`SCALE = 1_000_000`)**:
   - Every PDF real or integer numeric token (`[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)`) is parsed directly from ASCII digits into a signed 64-bit integer scaled by `SCALE = 1_000_000` (1 micro-unit = `10^-6`), rounding the 7th fractional decimal digit (`>= 5`) **half-away-from-zero**:
     - Define `round_div(num: i128, den: i128) -> i128` (for `den > 0`):
       - If `num >= 0`: `(num + den / 2) / den` (truncating integer division).
       - If `num < 0`: `-((-num + den / 2) / den)`.
     - All matrix entries `[a, b, c, d, e, f]` store `a, b, c, d` as `10^6`-scaled dimensionless integers (identity = `[1_000_000, 0, 0, 1_000_000, 0, 0]`) and `e, f` as `10^6`-scaled coordinates (micro-points, `1 pt = 1_000_000 upt`).
   - Zero `float32`/`float64`/`f32`/`f64` operations may execute in matrix multiplication, glyph positioning, or bbox rounding.
2. **Exact Affine Matrix Multiplication & Sum-Before-Round Rule**:
   - Given two `3x3` PDF affine row-vector matrices `M1 = [a1, b1, c1, d1, e1, f1]` and `M2 = [a2, b2, c2, d2, e2, f2]`, `M = M1 x M2` MUST sum the exact 128-bit products **before** a single `round_div(..., SCALE)` per output component:
     - `a = round_div(i128(a1)*i128(a2) + i128(b1)*i128(c2), SCALE)`
     - `b = round_div(i128(a1)*i128(b2) + i128(b1)*i128(d2), SCALE)`
     - `c = round_div(i128(c1)*i128(a2) + i128(d1)*i128(c2), SCALE)`
     - `d = round_div(i128(c1)*i128(b2) + i128(d1)*i128(d2), SCALE)`
     - `e = round_div(i128(e1)*i128(a2) + i128(f1)*i128(c2), SCALE) + e2`
     - `f = round_div(i128(e1)*i128(b2) + i128(f1)*i128(d2), SCALE) + f2`
   - Transforming a micro-point `(x_upt, y_upt)` by matrix `M = [a, b, c, d, e, f]` computes:
     - `x'_upt = round_div(i128(x_upt)*i128(a) + i128(y_upt)*i128(c), SCALE) + e`
     - `y'_upt = round_div(i128(x_upt)*i128(b) + i128(y_upt)*i128(d), SCALE) + f`
3. **Fixed Matrix Association Order (`Trm`) & Text State Updates**:
   - When `cm` concatenates matrix `M_cm` onto `CTM`: `CTM <- M_cm x CTM`.
   - `Td(tx, ty)` updates text line matrix `Tlm <- [1_000_000, 0, 0, 1_000_000, tx_upt, ty_upt] x Tlm`, then sets `Tm <- Tlm`. (`TD(tx, ty)` sets `TL <- -ty_upt` then executes `Td(tx, ty)`; `T*` executes `Td(0, -TL)`.)
   - Let `M_text_param = [round_div(i128(Tfs_upt) * i128(Th_pct_scaled), 100 * SCALE), 0, 0, Tfs_upt, 0, Trise_upt]` where `Tfs_upt` is `Tf` font size in micro-points, `Th_pct_scaled` is `Tz` horizontal scaling (`100` -> `100_000_000`, so `100%` yields `Tfs_upt`), and `Trise_upt` is `Ts` text rise in micro-points.
   - Text rendering matrix association is fixed as **`Trm = (M_text_param x Tm) x CTM`** (evaluating `T_local = M_text_param x Tm` first, then `Trm = T_local x CTM`).*(For Type 3 fonts with custom `/FontMatrix`, `M_font_norm = FontMatrix / 0.001` is pre-multiplied onto `M_text_param` as `M_type3 = M_font_norm x M_text_param` before `(M_type3 x Tm) x CTM`; standard 1000-unit fonts use `M_font_norm = Identity`.)*
4. **Top-Left Page Normalization & Millipoint Conversion (`bbox_mpt`)**:
   - Effective visible page box `B = [bx0, by0, bx1, by1]` (in `upt`, normalized so `bx0 < bx1` and `by0 < by1`; invalid/degenerate box with `bx0 == bx1` or `by0 == by1` fails with `malformed: invalid_pdf_object`) is the intersection of `/CropBox` and `/MediaBox` (or `/MediaBox` when `/CropBox` is absent; empty intersection fails with `malformed: invalid_pdf_object`). Let `W_raw = bx1 - bx0`, `H_raw = by1 - by0`.
   - Given `/Rotate` normalized modulo 360 to `R in {0, 90, 180, 270}` (any other value fails with `malformed: invalid_pdf_object`), a PDF user-space point `(ux, uy)` (in `upt`) maps to top-left page coordinates `(px, py)` (in `upt`) by:
     - `R == 0`: `px = ux - bx0`, `py = by1 - uy` (`width = W_raw`, `height = H_raw`)
     - `R == 90`: `px = uy - by0`, `py = bx1 - ux` (`width = H_raw`, `height = W_raw`)
     - `R == 180`: `px = bx1 - ux`, `py = uy - by0` (`width = W_raw`, `height = H_raw`)
     - `R == 270`: `px = by1 - uy`, `py = ux - bx0` (`width = H_raw`, `height = W_raw`)
   - Page `width_mpt = round_div(width, 1000)` and `height_mpt = round_div(height, 1000)`.
   - Any micro-point coordinate `c_upt` converts to millipoints via `c_mpt = round_div(c_upt, 1000)`.
   - Overflow check: if any intermediate 128-bit value exceeds signed 64-bit micro-point storage during assignment, or any output JSON integer falls outside `[-9007199254740991, 9007199254740991]`, fail closed immediately with `malformed: coordinate_overflow`.

---

## 4. PDF Glyph Metrics, Vertical Extent, Decoding, Visibility & Line Grouping

1. **Glyph Decoding Rules (`/ToUnicode`, AGL, Simple Fonts)**:
   For each glyph code `cid` in a string operand:
   1. **`/ToUnicode` CMap** (when present; malformed CMap syntax fails closed with `malformed: invalid_cmap`):
      - UTF-16BE target hex strings are decoded per RFC 2781: valid surrogate pairs (`D800..DBFF` followed by `DC00..DFFF`) decode to supplementary Unicode scalar values (`U+10000..U+10FFFF`); **unpaired surrogates** fail closed with `malformed: invalid_cmap`.
      - A `/ToUnicode` entry mapping explicitly to an empty sequence (`<>`) emits `0` scalars and does **not** increment `unmapped_glyph_count` (the glyph still advances `Tm` by its width).
   2. **Simple Fonts without `/ToUnicode` (`Type1`, `TrueType`, `MMType1`, `Type3`)**:
      - Base encoding defaults: if `/Encoding` is absent, Standard-14 `Symbol` uses `SymbolEncoding`, Standard-14 `ZapfDingbats` uses `ZapfDingbatsEncoding`, and all other simple fonts default to `StandardEncoding` (embedded Type 1 / TrueType font program internal encoding tables are not parsed in `v0`; non-standard symbolic fonts without `/Encoding` or `/ToUnicode` treat codes outside standard mappings as unmapped).
      - Glyph name resolution (`/Encoding` name + `/Differences` overrides): strip any `.` suffix and everything after it (`a.sc` -> `a`), drop `_` ligature-component separators by splitting on `_` and concatenating resolved components (`f_i` -> `f` + `i`), resolve against the **Adobe Glyph List (`AGL`, v2.0)**, else `uniXXXX` (one or more 4-uppercase-hex BMP scalar chunks excluding surrogates `D800..DFFF`), else `uXXXX`..`uXXXXXX` (4–6 uppercase hex digits in `0000..10FFFF` excluding surrogates).
   3. **Unmapped Glyphs**:
      - Any glyph code not resolved by steps 1–2 (including `Identity-H`/`Identity-V` CIDFonts lacking `/ToUnicode`, or `.notdef`) emits `0` scalars and increments `page.unmapped_glyph_count` by `1`. Whenever `unmapped_glyph_count > 0` on any walked page, `document.quality.status = "partial"` with `"undecodable_glyphs"` in `quality.reasons` and an `undecodable_font` gap for that page.
2. **Glyph Horizontal Advance & `Tm` Update**:
   - Font glyph width `w_1000` (in `1/1000` glyph-space units, integer/fixed-point):
     - Simple fonts: `/Widths[code - FirstChar]` if in range; else `/FontDescriptor /MissingWidth` if present and non-zero; else **Standard-14 built-in Adobe AFM width table** if `/BaseFont` (stripping subset prefix `ABCDEF+`) is one of the 14 standard PDF fonts; else `500`.
     - CIDFonts (`Type0`): `/W` entry for `cid` if present; else `/DW` if present; else `1000`.
   - For horizontal writing mode (`wmode == 0`):
     - `word_space_upt = Tw_upt` **if and only if** the raw character code operand is the **single-byte code `0x20` (`32`)** (i.e. `char_byte_len == 1 && code == 32`, per ISO 32000-1 §9.3.3); otherwise `0`.
     - Per-glyph displacement in unscaled text space (`upt`):
       `tx_upt = round_div((round_div(i128(w_1000) * i128(Tfs_upt), 1000) + i128(Tc_upt) + i128(word_space_upt)) * i128(Th_pct_scaled), 100 * SCALE)`
     - Immediately after positioning the glyph at current `Tm`, advance `Tm <- [1_000_000, 0, 0, 1_000_000, tx_upt, 0] x Tm`.
   - For `TJ` array numeric adjustment `adj` (in `1/1000` text-space units):
     - Displacement `tx_adj_upt = round_div(round_div(-i128(adj_scaled) * i128(Tfs_upt), 1000 * SCALE) * i128(Th_pct_scaled), 100 * SCALE)` (for integer `adj`, `-adj * Tfs_upt / 1000 * Th / 100`), applied via `Tm <- [1_000_000, 0, 0, 1_000_000, tx_adj_upt, 0] x Tm`.
3. **Glyph Vertical Extent (`y0`, `y1`) & Bounding Box**:
   - Let `(ascent_1000, descent_1000)` (in `1/1000` glyph-space units) be determined from the font once:
     1. If `/FontDescriptor` provides both `/Ascent` (`> 0`) and `/Descent` (`!= 0`; using `-abs(Descent)` so positive sign typos in producers normalize downward): `(Ascent, -abs(Descent))`.
     2. Else if Standard-14 font: its canonical Adobe AFM `(Ascender, Descender)`.
     3. Else default: `(800, -200)` (`0.8 * em` above baseline, `-0.2 * em` below baseline).
   - For each glyph positioned at current `Tm` (before its advance `tx_upt`), compute `Trm = (M_text_param x Tm) x CTM` (where `M_text_param` already scales by `Tfs_upt` and `Th`). Define glyph-local corners in normalized `1.0 = SCALE` em-units:
     - `x_start_em = 0`, `x_end_em = w_1000 * 1000` (`w_1000 / 1000 * SCALE`), `y_bot_em = descent_1000 * 1000`, `y_top_em = ascent_1000 * 1000`.
     - Transform all 4 corners `(x_start_em, y_bot_em)`, `(x_end_em, y_bot_em)`, `(x_start_em, y_top_em)`, `(x_end_em, y_top_em)` through `Trm` to PDF user-space `upt`, convert to top-left page `upt` (§3.4), round each corner to `mpt`, and take `[min(px), min(py), max(px), max(py)]` as the glyph's `bbox_mpt`, with `baseline_pt_mpt` equal to the transformed origin `(0, 0)` through `Trm` in top-left page `mpt`.
     - Effective rendered font size `font_size_mpt = max(1, hypot_approx_or_axis_height)` is fixed without roots as `max(1, abs(y_top_page_mpt - y_bot_page_mpt))` (vertical height of the transformed `(0, 0) -> (0, SCALE)` unit em-vector in top-left page `mpt`).
4. **Visibility, OCR Layer (`Tr 3`), and Page Crop Box Filtering**:
   - **Text rendering mode `Tr == 3` (invisible text)**: **INCLUDED** in extraction (standard searchable OCR text layers over scanned images use `Tr 3`). Consequently, an OCR-layered scanned PDF extracts its OCR text lines normally and is **not** marked `image_only`.
   - **Crop box containment**: Vector clipping paths (`W`, `W*`) are not intersected against glyphs in `v0`, **except** against the effective page visible box `[0, 0, page_width_mpt, page_height_mpt]`: any glyph whose `bbox_mpt` has zero intersection with `[0, 0, page_width_mpt, page_height_mpt]` (`x1_mpt < 0 || x0_mpt > page_width_mpt || y1_mpt < 0 || y0_mpt > page_height_mpt`) is discarded before line grouping (eliminating off-page bleed/hidden margin artifacts).
5. **Atomic Glyph Units (Replacing Ambiguous "Runs"), Fixed-Anchor Line Grouping & Space Synthesis**:
   - Grouping operates directly on **individual emitted glyphs** (each glyph in `Tj`, `'`, `"`, or a `TJ` string element produces one positioned glyph item `(seq, baseline_y_mpt, x0_mpt, y0_mpt, x1_mpt, y1_mpt, font_size_mpt, scalars)` with `seq = 0, 1, 2, ...` assigned in content-stream execution order, so `Tj` vs `TJ` string splitting never alters behavior!).
   - Glyphs whose decoded `scalars` after §1.1 filtering are empty are omitted from grouping (after advancing `Tm`).
   - **Whitespace glyphs** (glyphs whose post-filter scalars consist solely of `U+0020` and/or `U+0009`) are **retained during intra-line assembly** only if bounded by non-whitespace glyphs on the same line, handled cleanly by:
     1. Partition glyphs into **non-whitespace glyphs** (`G_ink`) and **explicit whitespace glyphs** (`G_ws`, containing `U+0020` or `U+0009`). If `G_ink` is empty on a page, the page emits `0` lines!
     2. Sort `G_ink` by total key `(baseline_y_mpt, x0_mpt, seq)`.
     3. **Greedy Fixed-Anchor Line Assignment**: Iterate `g` in sorted `G_ink`:
        - Maintain open/created lines in creation order. Compare `g` **only against the most recently created line `L_curr`** using `L_curr`'s **fixed anchor** (the first ink glyph assigned to `L_curr`, never drifting as later glyphs join):
          `|g.baseline_y_mpt - L_curr.anchor_baseline_y_mpt| <= max(1500, (L_curr.anchor_font_size_mpt * 350) / 1000)`.
        - If within tolerance, append `g` to `L_curr`; otherwise start a new line `L_new` with anchor `g`.
     4. Attach any explicit tab glyph (`U+0009` in `G_ws`) to the first line `L` matching its baseline within `L`'s anchor tolerance (preserving explicit `\t` characters when positioned between ink glyphs; explicit `U+0020` space glyphs act via their `Tm` advance gap below so trailing/standalone spaces never create phantom lines or double spaces!).
     5. **Intra-Line Sort & Space Synthesis**: For each line `L`, sort its glyphs by `(x0_mpt, seq)`. Concatenate glyph `scalars` in order; between adjacent glyphs `A` and `B`, if `A` is not `U+0009` and `B` is not `U+0009`, insert one `U+0020` space when:
        `B.x0_mpt - A.x1_mpt >= max(500, (min(A.font_size_mpt, B.font_size_mpt) * 180) / 1000)`.
     6. Strip leading/trailing `U+0020` and `U+0009` (§2.2). Line `bbox_mpt` is the union of the `bbox_mpt` of the **ink (`G_ink`) glyphs** on `L`.
     7. Order completed lines on the page by `(anchor_baseline_y_mpt, line_x0_mpt, anchor_seq)`.
6. **`image_count` and `image_only_pages` / `image_only` Gap Rule**:
   - `page.image_count` counts **executed image-painting operations** during the page's content stream (and any invoked Form XObjects on that page): each `Do` operator referencing an `/XObject` with `/Subtype /Image` increments `image_count` by `1` (painting the same image XObject twice counts `2`), and each inline image (`BI ... ID ... EI`) increments `image_count` by `1`. Unpainted images merely listed in `/Resources` count `0`.
   - A walked page receives a page-scoped `image_only` gap in `CoverageFacts` **if and only if** `page.line_count == 0 && page.image_count > 0` (before any `limit_truncated` cutoff on that page).
   - `"image_only_pages"` is added to `quality.reasons` (`quality.status = "partial"`) **if and only if** at least one walked page triggered an `image_only` gap.

---

## 5. `max_output_bytes` Accounting, Truncation, Page Enumeration & 5-Phase Refusal Precedence

1. **`max_output_bytes`, `max_blocks`, and Metadata Length Bounds**:
   - Locator string caps (enforced in schema & engine): `loc.part <= 512` UTF-8 bytes, `loc.sheet_name <= 256` UTF-8 bytes, `cells` max `16384` entries per row.
   - `max_output_bytes` measures **`utf8_len(document.text)`** (sum of emitted `leaf.text` UTF-8 bytes plus `(emitted_leaf_count - 1)` single-byte `"\n"` separators; note for `xlsx:row`, `leaf.text` already equals `"\t".join(cells)`, so every cell byte is charged directly to `max_output_bytes`!).
   - `max_blocks` counts total elements in `document.blocks` (containers + leaves). Admitting the first leaf of a page/slide requires `+2` blocks (`1` container + `1` leaf) to fit within `max_blocks`.
2. **Exact `truncate_partial` Stop Behavior, `pages[]`, and `pages_enumerated`**:
   - Total page count `N_total` is established by walking the `/Pages` tree structure iteratively during Phase 4/5 setup (checking `/Pages` node cycles and `max_objects` — **never** trusting an unverified `/Count` integer alone without enumerating the leaf `/Page` nodes!).
   - Pages are processed sequentially `1..N_total`.
   - When `output_overflow == "truncate_partial"` and admitting a leaf on page `k` (or starting page `k` when `k > max_pages`) would exceed `max_pages`, `max_blocks`, or `max_output_bytes`:
     - Extraction **stops processing content streams immediately** (pages `k+1 .. N_total` are **not** content-executed).
     - `pages[]` contains entries **only for pages whose walk began before stopping**:
       - If stopped by `max_pages` before starting page `k`: `pages[]` has `k - 1` entries (`1 .. k-1`), `pages_enumerated` claim has `observed: k - 1, expected: N_total`, and a gap `{ code: "limit_truncated", scope: { prefix: "pages" } }` (or partition `page: "k"` when `k == N_total`) records the unwalked suffix.
       - If stopped mid-page `k` by `max_blocks` or `max_output_bytes`: page `k` **is** included in `pages[]` with its **emitted** `line_count`, `utf8_bytes`, and `scalar_count` (`0` if `0` lines on page `k` fit, in which case `p<k>` is omitted from `blocks[]`), `pages_enumerated` records `observed: k` (or `N_total` if `k == N_total`) and `expected: N_total`, page `k` receives a `{ code: "limit_truncated", scope: { partition: { page: "<k>" } } }` gap, and if `k < N_total` remaining pages `k+1..N_total` are omitted from `pages[]` (`observed: k, expected: N_total`).
     - Accumulated `quality.reasons` from earlier walked pages (such as `"image_only_pages"` or `"undecodable_glyphs"` on page `1`) are **preserved and merged** with `"limit_truncated"` in ascending ASCII lexicographic order — including when `max_output_bytes == 0`!
3. **Chunk-Independent Decompression & Filter-Chain Accounting**:
   - For chained PDF filters (`/Filter [/ASCII85Decode /FlateDecode]`), **every stage** is evaluated as a streaming pipeline charging its emitted bytes against `max_decoded_stream_bytes` (taking the maximum stage output for that stream) and `max_total_decoded_bytes` (summing final decoded bytes across streams, while bounding every intermediate stage buffer to `max_decoded_stream_bytes`).
   - Let `C` be the exact byte length of the raw encoded stream slice (`0 <= C <= max_input_bytes`).
   - At each logical decoded byte index `D` (`1, 2, ...`, evaluated independent of internal `zlib`/buffer chunk sizes by checking exact byte thresholds before emitting chunk slices):
     - Threshold `T_stream = max_decoded_stream_bytes + 1`
     - Threshold `T_total = (max_total_decoded_bytes - prior_streams_decoded_bytes) + 1`
     - Threshold `T_ratio`: if `C == 0`, ratio limit triggers at `D = max(1, decompression_ratio_grace_bytes + 1)`; if `C > 0`, ratio limit triggers at the smallest `D > decompression_ratio_grace_bytes` satisfying `i128(D) > i128(C) * i128(max_decompression_ratio)`.
     - Whichever threshold (`T_stream`, `T_total`, `T_ratio`) is **numerically smallest** fires first! On an exact tie (`T_a == T_b`), tie-break precedence is fixed as:
       `max_decoded_stream_bytes` -> `max_total_decoded_bytes` -> `max_decompression_ratio`.
     - Consequently, a 1-byte reader and a 64 KiB buffered reader ALWAYS report the exact same `limit_exceeded` code!
4. **Byte-Identical `Refusal` & Receipt `security_posture` Rules**:
   - `Refusal` carries `{ kind, code }` (plus required `budget` equal to the configured `LimitsProfile.budgets[code]` value when `kind == "limit_exceeded"`). Implementation-dependent `observed` byte counts are omitted so `Refusal` is byte-identical across trees.
   - `receipt.effective_limits_jcs_sha256` is the SHA-256 digest of the `canonprims` RFC 8785 JCS serialization of the **complete effective `LimitsProfile` object** (`capabilities`, `profile_id`, `revision`, `output_overflow`, `budgets`).
   - `receipt.security_posture` uses three explicit states (`state: "uninspected" | "unencrypted" | "encrypted"`):
     - `"uninspected"`: emitted whenever extraction refuses in Phase 1, Phase 2, Phase 3, or Phase 4 *before* the container's encryption dictionary/header has been parsed.
     - `"unencrypted"`: container framing/xref succeeded and no encryption dictionary/flag is present.
     - `"encrypted"`: encryption dictionary/flag is present (`handler` required; when `outcome == "ok"`, `empty_user_password: true`, `revision`, and `permissions_mask` are all required). PDF authentication runs **only** the ISO 32000 **user-password** algorithm against `""` (never falling back to an empty owner-password check!) and refuses malformed/inconsistent `/V`, `/R`, `/Length`, or `/CF` combinations.
5. **Strict 5-Phase Refusal Precedence & Iterative Graph Walk**:
   - **Phase 1 (Input Envelope)**: `limit_exceeded: max_input_bytes` on `len(input_bytes)` (`security_posture.state = "uninspected"`).
   - **Phase 2 (Format Dispatch)**: `unsupported: unknown_format | format_disabled | format_not_implemented_in_tree` (`security_posture.state = "uninspected"`).
   - **Phase 3 (Container Framing)**: `malformed: invalid_pdf_header | invalid_zip | invalid_utf8` (`security_posture.state = "uninspected"`).
   - **Phase 4 (Index, Iterative Page-Tree Enumeration & Security Gate)**:
     - PDF: xref chain walk tracks visited byte offsets; revisiting any xref offset fails immediately with `malformed: cyclic_object_graph`. Broken-xref fallback performs **at most one linear pass** over at most `max_recovery_scan_bytes` from EOF (exceeding fails with `limit_exceeded: max_recovery_scan_bytes`). Total registered indirect objects > `max_objects` fails with `limit_exceeded: max_objects`; malformed xref fails with `malformed: invalid_pdf_xref`. Security dictionary check runs next (`unsupported: unsupported_security_handler` -> `encrypted: unsupported_encryption_revision` -> `encrypted: password_required`). Then `/Pages` tree is enumerated **iteratively** with an explicit stack tracking active ancestors (`back-edge` -> `malformed: cyclic_object_graph`; stack depth > `max_object_depth` -> `limit_exceeded: max_object_depth`).
     - OOXML: `encrypted: encrypted_archive` -> `limit_exceeded: max_archive_entries` -> `malformed: missing_required_part`.
   - **Phase 5 (Ordered Document Walk, pages/parts `1..N_total`)**:
     - `max_content_operators` is **one call-wide monotonic counter** across all content streams and invoked Form XObjects in the document.
     - Object parsing and Form XObject invocation run iteratively/explicitly bounded: active ancestor cycle -> `malformed: cyclic_object_graph`; object nesting > `max_object_depth` -> `limit_exceeded: max_object_depth`; Form XObject nesting > `max_xobject_depth` -> `limit_exceeded: max_xobject_depth`.
     - Per-page sequence: page budget (`limit_exceeded: max_pages` if `output_overflow == "refuse"`) -> stream filter & chunk-independent decompression (§5.3) -> content/XML/CMap execution (`limit_exceeded: max_content_operators` -> `malformed: invalid_pdf_object | invalid_cmap | invalid_xml | coordinate_overflow`) -> output admission (`limit_exceeded: max_blocks` -> `limit_exceeded: max_output_bytes` if `output_overflow == "refuse"`).
