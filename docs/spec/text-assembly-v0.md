# docprims Text-Assembly & Geometry Profile Specification (`docprims-text-assembly/v0`)

- **Profile ID:** `docprims-text-assembly/v0`
- **Status:** Proposed (normative for `contract: docprims-extraction/v0`)
- **License:** CC0-1.0

This specification defines the exact, language-independent rules for character filtering, Unicode handling, decimal-scaled fixed-point PDF geometry, glyph metrics, line assembly, non-PDF leaf construction, byte-range indexing, `CoverageFacts` serialization, output truncation, and refusal precedence across all `docprims` Profile B implementations (`Go` and `Rust`). Neither implementation defines truth; both conform to this profile and are verified against independently authored `doccorpus` expectations.

---

## 1. Character Hygiene & Unicode Invariants (All Formats)

1. **Permitted Output Scalar Set**:
   Every emitted `block.text` and `document.text` string, and every element of `block.cells` in `xlsx:row`, MUST contain only Unicode scalar values in XML 1.0 §2.2 `Char` **excluding CR (`U+000D`) and excluding DEL / C1 controls (`U+007F..=U+009F`)**:
   - Allowed: `U+0009` (`\t`), `U+000A` (`\n`), `U+0020..=U+D7FF`, `U+E000..=U+FFFD`, `U+10000..=U+10FFFF`.
   - Dropped prior to trimming, block emptiness checks, and `doc_text_range` calculation: `U+0000..=U+0008`, `U+000B`, `U+000C`, `U+000E..=U+001F`, `U+007F..=U+009F`, `U+FFFE`, `U+FFFF`.
   - Format-specific NUL handling: Markdown and HTML parsers following CommonMark/WHATWG preprocessing replace raw input `U+0000` with `U+FFFD` before the output filter runs; XML, OOXML, and PDF drop `U+0000`.
2. **Line-Ending Normalization**:
   All `\r\n` (`0x0D 0x0A`) sequences and bare `\r` (`0x0D`) scalars are normalized to `\n` (`0x0A`) before filtering, trimming, or offset indexing.
3. **No Implicit Unicode Normalization (Non-NFC / Verbatim Codepoints)**:
   Implementations MUST NOT apply NFC, NFD, NFKC, or NFKD normalization, case folding, or compatibility ligature decomposition.
   - Example: `U+FB01` (`ﬁ`), `U+FB02` (`ﬂ`), or decomposed `e + U+0301` remain verbatim as decoded.
   - Bidi and directional format controls (`U+200E`, `U+200F`, `U+202A..=U+202E`, `U+2066..=U+2069`) are preserved verbatim as legitimate RTL text content.
4. **XML / OOXML / HTML Entity & DOCTYPE Rules**:
   - **Strict XML & OOXML**: Any `<!DOCTYPE` or `<!ENTITY` declaration (external or internal subset) MUST fail closed immediately with `malformed: invalid_xml` before expansion. XML element nesting depth is counted incrementally on a streaming parser and refuses with `limit_exceeded: max_object_depth` when depth exceeds `max_object_depth`.
   - **HTML**: `<!DOCTYPE html>` preambles without entity declarations are permitted; HTML element nesting depth is bounded by `max_object_depth`.
   - **Numeric Character References (`&#...;` / `&#x...;`)**: Resolve if and only if the decoded integer is a valid XML 1.0 §2.2 `Char`, after which §1.1–1.2 apply; out-of-range references fail with `malformed: invalid_xml` in XML/OOXML and follow HTML5 replacement/drop rules in HTML.
5. **Canonical Ordering & Closed `quality.reasons`**:
   - Every wire payload (`document`, `receipt`, `limits`) emits `"capabilities": ["contract: docprims-extraction/v0"]` (exact 1-element array in `v0`).
   - `quality.reasons` (in both `document` and `receipt`) MUST be sorted in **strictly ascending ASCII lexicographic order** with no duplicates, MUST be `[]` when `quality.status == "complete"`, and MUST contain one or more tokens from the closed 4-value enum when `quality.status == "partial"`:
     - `"image_only_pages"`: emitted iff `>= 1` walked page had `line_count == 0 && image_count > 0` prior to truncation on that page (§4.6).
     - `"limit_truncated"`: emitted iff `output_overflow == "truncate_partial"` stopped admission of at least one page or non-empty leaf (§5.2).
     - `"uncertain_reading_order"`: emitted iff `>= 1` ink glyph on any walked page has a non-horizontal page-space baseline vector satisfying `|dy_page_upt| * 57 > |dx_page_upt|` or `dx_page_upt <= 0` (§4.5).
     - `"undecodable_glyphs"`: emitted iff `>= 1` walked page had `unmapped_glyph_count > 0` (§4.1).

---

## 2. Document Text Joining, Leaf Construction Across Formats, Hierarchy & Cumulative Byte Ranges

1. **Single Separator Rule**:
   `document.text` is formed by joining all emitted **leaf** blocks in strict document order using a single LF (`"\n"`, `1` UTF-8 byte) between adjacent leaves — both within a page/slide and across page/slide boundaries. When zero leaf blocks are emitted, `document.text` is `""`.
2. **Trim-Whitespace & Non-PDF Candidate Leaf Construction**:
   Define **trim-whitespace** as ASCII space (`U+0020`), horizontal tab (`U+0009`), and line feed (`U+000A`).
   - **XML (`xml:text`)**:
     - Concatenate adjacent XML `Text`, resolved standard/numeric `EntityRef`, and `CData` events without parser-chunk boundaries. Flush the accumulated buffer **at every element start tag (`<tag>`) and every element end tag (`</tag>`)**, and at `EOF`.
     - Apply §1.1–1.2 character hygiene, then strip leading and trailing trim-whitespace (`U+0020`, `U+0009`, `U+000A`). If non-empty, emit one `xml:text` leaf with `loc: { kind: "xml:locator", index: k }` (`k = 0, 1, ...` counting emitted `xml:text` leaves). *(Example: `<r>A<b>B</b>C</r>` flushes `"A"` at `<b>`, `"B"` at `</b>`, and `"C"` at `</r>`, emitting 3 leaves `"A"`, `"B"`, `"C"` joined as `"A\nB\nC"`.)*
   - **DOCX (`docx:paragraph`)**:
     - Read `"word/document.xml"` (missing -> `malformed: missing_required_part`). Walk `<w:p>` elements in document order (for nested `<w:p>` inside tables/textboxes, flush the outer buffer at inner `<w:p>` start/end boundaries so paragraphs never interleave). Within `<w:p>`, accumulate text inside `<w:t>` / `<w:delText>` excluded (only non-deleted `<w:t>`), emit `"\n"` for `<w:br/>` / `<w:cr/>`, and emit `"\t"` for `<w:tab/>`.
     - Apply §1.1–1.2 character hygiene and strip leading/trailing trim-whitespace. `paragraph_index` (`0, 1, ...`) counts **non-empty emitted** paragraphs in that `part` (`loc: { kind: "docx:locator", part: "word/document.xml", paragraph_index }`).
   - **PPTX (`pptx:slide` -> `pptx:paragraph`)**:
     - Parse `"ppt/presentation.xml"` (`<p:sldId r:id="..."/>` in document order) and `"ppt/_rels/presentation.xml.rels"` (missing either -> `malformed: missing_required_part`). Resolve relative targets within `"ppt/"` (any target escaping `"ppt/"` or exceeding `512` UTF-8 bytes fails with `malformed: invalid_ooxml_part_name`).
     - Each resolved slide `s` (`1..N_total`) records an entry in `pages[]` (`page: s`, `width_mpt` and `height_mpt` from `<p:sldSz cx cy>` in EMUs converted via `round_div(emu * 1000, 12700)` or default `960000 x 540000` when `<p:sldSz>` is absent, `rotation_deg: 0`, `image_count` = `<p:pic>` count on slide `s`, `unmapped_glyph_count: 0`).
     - Within slide `s`, walk `<a:p>` elements in XML document order (`<a:t>` text, `<a:br>` -> `"\n"`, `<a:tab>` -> `"\t"`), filter §1.1–1.2, strip leading/trailing trim-whitespace, and emit non-empty `pptx:paragraph` leaves (`parent: "p<s>"`, `loc: { kind: "pptx:locator", part, slide: s, paragraph_index }` where `paragraph_index = 0, 1, ...` counts emitted paragraphs on slide `s`) under container `pptx:slide` (`id: "p<s>"`, `loc: { kind: "pptx:locator", part, slide: s }`).
   - **XLSX (`xlsx:row`)**:
     - Parse `"xl/workbook.xml"` (`<sheet name="..." r:id="..."/>` in document order), `"xl/_rels/workbook.xml.rels"` (missing either -> `malformed: missing_required_part`), and optional `"xl/sharedStrings.xml"` (`<si>` entries concatenated over `<t>` descendants, filtered via §1.1–1.2). If a resolved part path exceeds `512` UTF-8 bytes or a sheet `name` exceeds `256` UTF-8 bytes, fail with `malformed: invalid_ooxml_part_name`.
     - For each worksheet (`sheet_index = 0, 1, ...` in `<sheet>` order), walk `<row>` elements in XML order (`row_1based` from valid positive `r` attribute, else `prev_row_1based + 1` starting at `1`).
     - Within a `<row>`, resolve each `<c>` cell's column index (`1`-based from `r` column letters `A=1..XFD=16384`, else `prev_col + 1`; column `> 16384` fails with `malformed: invalid_xml`), decode cell string (`t="s"` shared string index, `t="inlineStr"` `<is><t>` text, `t="b"` `"TRUE"`/`"FALSE"`, `t="str"` or numeric `<v>` text), apply §1.1–1.2 character hygiene, and replace any internal `"\t"` or `"\n"` inside a cell value with a single ASCII space `" "` so `"\t"` unambiguously separates cells and `"\n"` unambiguously separates rows.
     - Construct dense `cells` array from column `1` through the **last cell in the row that is non-empty after stripping trim-whitespace** (filling intermediate omitted columns with `""`, and dropping trailing trim-whitespace-only cells). If no non-empty cell exists in the row, omit the row; otherwise emit `xlsx:row` with `cells` and `text = "\t".join(cells)`.
3. **Block IDs, Strict Pre-Order Traversal & Cumulative UTF-8 Byte Ranges**:
   - `blocks[]` is ordered in strict pre-order traversal: for paginated formats, containers appear in strictly increasing page order (`p1`, `p2`, …), and all children of `p<k>` appear contiguously immediately after `p<k>` before `p<k+1>`.
   - Leaf block IDs are `"b0"`, `"b1"`, …, `"b<M-1>"` numbered monotonically across the entire document.
   - Cumulative leaf byte ranges:
     - `b0`: `start_byte = 0`, `end_byte = utf8_len(b0.text)`.
     - `b_i` (`i > 0`): `start_byte = b_{i-1}.end_byte + 1`, `end_byte = start_byte + utf8_len(b_i.text)`.
     - `document.text_bytes[start_byte:end_byte] == b_i.text_bytes`, and for `M > 0`, `b_{M-1}.end_byte == utf8_len(document.text)`.
   - Container blocks omit `text` and `parent`, list non-empty `children`, and have `doc_text_range: { start_byte: first_child.start_byte, end_byte: last_child.end_byte }`.

---

## 3. Decimal-Scaled Fixed-Point PDF Geometry & Exact Operation Order

1. **Decimal `10^6` Fixed-Point Representation (`SCALE = 1_000_000`)**:
   - Every PDF numeric token (including matrix entries, page boxes, `Tf`/`Tc`/`Tw`/`Tz`/`Ts`/`TL`, `TJ` adjustments, `/Widths`, `/MissingWidth`, `/W`, `/DW`, `/Ascent`, `/Descent`) is parsed directly from ASCII digits into a signed 64-bit integer scaled by `SCALE = 1_000_000` (`val_scaled`, where integer `500` parses as `500_000_000`), rounding the 7th fractional decimal digit (`>= 5`) half-away-from-zero:
     - `round_div(num: i128, den: i128) -> i128` (`den > 0`): `(num + den / 2) / den` if `num >= 0`, else `-((-num + den / 2) / den)`.
   - Zero floating-point instructions may execute in matrix multiplication, glyph advance, or coordinate rounding.
2. **Exact Affine Matrix Multiplication & Sum-Before-Round Rule**:
   - Given `M1 = [a1, b1, c1, d1, e1, f1]` and `M2 = [a2, b2, c2, d2, e2, f2]`, `M = M1 x M2` sums the exact 128-bit products before one `round_div(..., SCALE)` per component:
     - `a = round_div(i128(a1)*i128(a2) + i128(b1)*i128(c2), SCALE)`
     - `b = round_div(i128(a1)*i128(b2) + i128(b1)*i128(d2), SCALE)`
     - `c = round_div(i128(c1)*i128(a2) + i128(d1)*i128(c2), SCALE)`
     - `d = round_div(i128(c1)*i128(b2) + i128(d1)*i128(d2), SCALE)`
     - `e = round_div(i128(e1)*i128(a2) + i128(f1)*i128(c2), SCALE) + e2`
     - `f = round_div(i128(e1)*i128(b2) + i128(f1)*i128(d2), SCALE) + f2`
   - Point transform `(x_upt, y_upt)` through `M`:
     - `x'_upt = round_div(i128(x_upt)*i128(a) + i128(y_upt)*i128(c), SCALE) + e`
     - `y'_upt = round_div(i128(x_upt)*i128(b) + i128(y_upt)*i128(d), SCALE) + f`
3. **Fixed Matrix Association Order (`Trm`) & Font Matrix**:
   - Define normalized font matrix `M_font_norm`:
     - Standard 1000-unit fonts (`Type1`, `TrueType`, `MMType1`, `Type0`/CID): `M_font_norm = [1_000_000, 0, 0, 1_000_000, 0, 0]` (Identity).
     - `Type3` fonts with `/FontMatrix [fa fb fc fd fe ff]` (parsed at `10^6` scale, e.g. `0.001` -> `1000`): scale by `1000` so standard `[0.001 0 0 0.001 0 0]` becomes Identity: `M_font_norm = [fa*1000, fb*1000, fc*1000, fd*1000, fe*1000, ff*1000]`.
   - Define `M_text_param = [round_div(i128(Tfs_upt) * i128(Th_pct_scaled), 100 * SCALE), 0, 0, Tfs_upt, 0, Trise_upt]`.
   - Effective local glyph matrix `M_glyph_param = M_font_norm x M_text_param`.
   - Left-associated text rendering matrix: **`Trm = (M_glyph_param x Tm) x CTM`** (computing `T_local = M_glyph_param x Tm` first, then `Trm = T_local x CTM`).
4. **Handedness-Preserving Clockwise `/Rotate` & Top-Left Page Normalization (`bbox_mpt`)**:
   - Effective visible page box `B = [bx0, by0, bx1, by1]` (in `upt`, `bx0 < bx1`, `by0 < by1`) is `/CropBox` intersected with `/MediaBox` (or `/MediaBox` when `/CropBox` is absent). Let `W_raw = bx1 - bx0`, `H_raw = by1 - by0`.
   - **Minimum Sub-Millipoint Page Dimension Rule**: If `round_div(W_raw, 1000) < 1` or `round_div(H_raw, 1000) < 1` (i.e. visible page width or height `< 0.5 mpt`), fail closed with `malformed: invalid_pdf_object`.
   - Per ISO 32000-1 §7.7.3.3, `/Rotate` is **clockwise** (`R in {0, 90, 180, 270}` modulo 360; any other value fails with `malformed: invalid_pdf_object`). Mapping PDF y-up user-space `(ux, uy)` (in `upt`) to y-down top-left page coordinates `(px, py)` (in `upt`, determinant `-1` in all 4 rotations):
     - `R == 0`: `px = ux - bx0`, `py = by1 - uy` (`width = W_raw`, `height = H_raw`)
     - `R == 90`: `px = uy - by0`, `py = ux - bx0` (`width = H_raw`, `height = W_raw`)
     - `R == 180`: `px = bx1 - ux`, `py = uy - by0` (`width = W_raw`, `height = H_raw`)
     - `R == 270`: `px = by1 - uy`, `py = bx1 - ux` (`width = H_raw`, `height = W_raw`)
   - `width_mpt = round_div(width, 1000)`, `height_mpt = round_div(height, 1000)`, and any coordinate `c_mpt = round_div(c_upt, 1000)`.
   - Overflow check: any intermediate 64-bit micro-point assignment overflow or any output JSON integer outside `[-9007199254740991, 9007199254740991]` fails closed immediately with `malformed: coordinate_overflow`.

---

## 4. PDF Glyph Metrics, Vertical Extent, Writing Mode, Decoding & Line Grouping

1. **Horizontal Writing Mode Requirement (`WMode == 0`)**:
   - In `v0`, only horizontal writing mode (`WMode == 0`) is supported. Any font or CMap specifying vertical writing mode (`/WMode 1`, including `Identity-V`) fails closed deterministically when selected/executed with `unsupported: unsupported_pdf_writing_mode`.
2. **Glyph Decoding Rules (`/ToUnicode`, AGL, Simple Fonts)**:
   1. **`/ToUnicode` CMap**: Valid UTF-16BE surrogate pairs decode to `U+10000..U+10FFFF`; unpaired surrogates or syntax errors fail with `malformed: invalid_cmap`. Empty target `<>` emits `0` scalars without incrementing `unmapped_glyph_count`. Mapping expansion per glyph is capped at `32` Unicode scalars (`> 32` scalars in one CMap entry fails with `malformed: invalid_cmap`).
   2. **Simple Fonts without `/ToUnicode`**: Base encoding defaults to `SymbolEncoding` (`Symbol`), `ZapfDingbatsEncoding` (`ZapfDingbats`), else `StandardEncoding`; glyph names strip `.suffix`, split `_` components, and resolve via **AGL v2.0** -> `uniXXXX` -> `uXXXX..uXXXXXX`.
   3. **Unmapped Glyphs**: Emit `0` scalars, increment `page.unmapped_glyph_count` by `1`, and trigger `"undecodable_glyphs"` + page-scoped `undecodable_font` gap.
3. **Exact Scaled Metric Storage, Horizontal Advance & `Type3` `Tm` Update**:
   - All font metrics are stored at `10^6` scale (`w_scaled`, `ascent_scaled`, `descent_scaled` where an integral PDF metric `500` is `500 * SCALE = 500_000_000`, and fractional `500.25` is `500_250_000`):
     - Simple fonts: `/Widths[code - FirstChar]` (parsed at `10^6` scale) -> `/FontDescriptor /MissingWidth` (parsed at `10^6` scale, if non-zero) -> Standard-14 canonical AFM integer width `* SCALE` -> `500 * SCALE`.
     - CIDFonts (`WMode == 0`): `/W` entry (parsed at `10^6` scale) -> `/DW` (parsed at `10^6` scale) -> `1000 * SCALE`.
   - Normalized em-fraction width (`1.0 em = SCALE`): `w_em = round_div(i128(w_scaled), 1000)` (so `500.25` -> `500_250`).
   - Apply `M_font_norm = [fn_a, fn_b, fn_c, fn_d, fn_e, fn_f]` (§3.3; Identity for non-Type3, so `w_font_x = w_em`, `w_font_y = 0`):
     - `w_font_x = round_div(i128(w_em) * i128(fn_a), SCALE)`
     - `w_font_y = round_div(i128(w_em) * i128(fn_b), SCALE)`
   - `word_space_upt = Tw_upt` iff raw character code is single-byte `0x20` (`char_byte_len == 1 && code == 32`), else `0`.
   - Unrotated/general text-space displacement `(tx_upt, ty_upt)`:
     - `tx_upt = round_div((round_div(i128(w_font_x) * i128(Tfs_upt), SCALE) + i128(Tc_upt) + i128(word_space_upt)) * i128(Th_pct_scaled), 100 * SCALE)`
     - `ty_upt = round_div(i128(w_font_y) * i128(Tfs_upt), SCALE)`
     - Advance `Tm <- [1_000_000, 0, 0, 1_000_000, tx_upt, ty_upt] x Tm`.
   - `TJ` numeric adjustment `adj_scaled` (`10^6`-scaled `1/1000` units):
     - `adj_em = round_div(-i128(adj_scaled), 1000)`
     - `adj_font_x = round_div(i128(adj_em) * i128(fn_a), SCALE)`, `adj_font_y = round_div(i128(adj_em) * i128(fn_b), SCALE)`
     - `tx_adj_upt = round_div(round_div(i128(adj_font_x) * i128(Tfs_upt), SCALE) * i128(Th_pct_scaled), 100 * SCALE)`
     - `ty_adj_upt = round_div(i128(adj_font_y) * i128(Tfs_upt), SCALE)`
     - Advance `Tm <- [1_000_000, 0, 0, 1_000_000, tx_adj_upt, ty_adj_upt] x Tm`.
4. **Glyph Vertical Extent, Orientation-Safe `font_size_mpt`, `Tr 3`, and Crop Box**:
   - Font `(ascent_scaled, descent_scaled)` (at `10^6` scale): `/FontDescriptor` `(Ascent > 0, -abs(Descent != 0))` -> Standard-14 AFM `(Ascender * SCALE, Descender * SCALE)` -> `(800 * SCALE, -200 * SCALE)`.
   - Em-fractions: `y_top_em = round_div(i128(ascent_scaled), 1000)`, `y_bot_em = round_div(i128(descent_scaled), 1000)`.
   - Transform all 4 corners `(0, y_bot_em)`, `(w_em, y_bot_em)`, `(0, y_top_em)`, `(w_em, y_top_em)` through `Trm = (M_glyph_param x Tm) x CTM` to PDF user-space `upt`, map to top-left page `upt` (§3.4), round each corner to `mpt`, and take `[min(px), min(py), max(px), max(py)]` as `bbox_mpt`.
   - Let `P0 = (px0_upt, py0_upt)` be `(0, 0)` transformed through `Trm` to top-left page `upt`, `Px1 = (px_x1_upt, py_x1_upt)` be `(SCALE, 0)` (unit baseline vector), and `Py1 = (px_y1_upt, py_y1_upt)` be `(0, SCALE)` (unit em-height vector).
     - **Orientation-safe `font_size_mpt`**: `em_span_upt = max(abs(px_y1_upt - px0_upt), abs(py_y1_upt - py0_upt))`, `font_size_mpt = max(1, round_div(em_span_upt, 1000))` (so 90°-rotated `Tm` text retains its full `font_size_mpt`, e.g. `12000 mpt`, instead of collapsing to `1 mpt`!).
     - **`uncertain_reading_order` Trigger**: Let `dx_page_upt = px_x1_upt - px0_upt` and `dy_page_upt = py_x1_upt - py0_upt` (the glyph's baseline advance direction in top-left page coordinates after `/Rotate` normalization). If any ink glyph (`G_ink`) on a walked page satisfies **`dx_page_upt <= 0` or `abs(dy_page_upt) * 57 > dx_page_upt`** (baseline rotated by `> ~1°` or upside-down in page space; note `/Rotate 90` with matching 90° rotated page text aligns horizontally in top-left page space and does *not* false-trigger!), add `"uncertain_reading_order"` to `quality.reasons` (`status = "partial"`).
   - **Call-Wide Positioned Glyph Budget**: Every glyph code evaluated in `Tj`, `'`, `"`, or `TJ` (before crop-box or whitespace filtering) increments a call-wide counter against `max_positioned_glyphs`; exceeding `max_positioned_glyphs` fails closed immediately with `limit_exceeded: max_positioned_glyphs`.
   - **`Tr == 3` & Crop Box**: `Tr == 3` invisible OCR text is **included**. Any glyph whose `bbox_mpt` has zero intersection with `[0, 0, page_width_mpt, page_height_mpt]` (`x1_mpt < 0 || x0_mpt > page_width_mpt || y1_mpt < 0 || y0_mpt > page_height_mpt`) is discarded before line grouping.
5. **Atomic Glyph Line Grouping & Explicit-vs-Synthesized Spaces**:
   - Partition surviving glyphs on the page into **ink glyphs** (`G_ink`, post-filter scalars contain at least one scalar outside `{U+0020, U+0009}`) and **whitespace glyphs** (`G_ws`, post-filter scalars non-empty and all in `{U+0020, U+0009}`). If `G_ink` is empty, the page emits `0` lines.
   - Sort `G_ink` by `(baseline_y_mpt, x0_mpt, seq)` where `baseline_y_mpt = round_div(py0_upt, 1000)`.
   - **Greedy Fixed-Anchor Line Creation**: Iterate `g` in sorted `G_ink`, comparing `g` only against the most recently created line `L_curr`'s fixed anchor (first ink glyph on `L_curr`):
     `|g.baseline_y_mpt - L_curr.anchor_baseline_y_mpt| <= max(1500, (L_curr.anchor_font_size_mpt * 350) / 1000)`.
     If true, append `g` to `L_curr`; else create a new line with anchor `g`. *(Note: under 90°-rotated `Tm` on an unrotated page, each glyph's `baseline_y_mpt` differs by ~1 advance, emitting one glyph per line accompanied by `"uncertain_reading_order"` in `quality.reasons` — intentional for `v0`.)*
   - **Attaching Explicit Tabs & Tracking Explicit Spaces (`G_ws`)**:
     - Attach each explicit tab glyph (`U+0009` in `G_ws`) to the first created line `L` satisfying `|w.baseline_y_mpt - L.anchor_baseline_y_mpt| <= max(1500, (L.anchor_font_size_mpt * 350) / 1000)`.
     - Associate each explicit space glyph (`U+0020` in `G_ws`) with the first created line `L` matching that same baseline tolerance (`L.spaces`).
   - **Intra-Line Sort & Single-Space Emission**:
     - Sort `G_ink` + attached `U+0009` glyphs on `L` by `(x0_mpt, seq)`.
     - Concatenate their `scalars` in order; between adjacent items `A` and `B`, when neither `A` ends with `{U+0020, U+0009}` nor `B` starts with `{U+0020, U+0009}`, emit **at most one** `U+0020` space if **either**:
       1. `B.x0_mpt - A.x1_mpt >= max(500, (min(A.font_size_mpt, B.font_size_mpt) * 180) / 1000)`, **or**
       2. At least one explicit space glyph `w` in `L.spaces` lies horizontally between `A` and `B` (`A.x0_mpt <= w.x0_mpt && w.x0_mpt <= B.x0_mpt`).
     *(This guarantees two or more consecutive literal space glyphs collapse to one `U+0020`, narrow single explicit space glyphs still emit one `U+0020` instead of merging words, and `TJ` gaps `>= 0.18 * em` synthesize one `U+0020`.)*
   - Strip leading and trailing `U+0020` and `U+0009` from the completed line string. Line `bbox_mpt` is the union of `bbox_mpt` over `G_ink` glyphs on `L`. Order lines on the page by `(anchor_baseline_y_mpt, line_x0_mpt, anchor_seq)`.
6. **`image_count` and `image_only` Rule**:
   - `page.image_count` counts executed `Do` operations on `/Subtype /Image` XObjects plus inline `BI..ID..EI` images during the page's stream and invoked Form XObjects.
   - Walked page `p` receives an `image_only` gap iff `p` completed content execution (was not cut off mid-page before emitting lines by `limit_truncated`) and `p.line_count == 0 && p.image_count > 0`.

---

## 5. `CoverageFacts`, Truncation, Stream Filter Chains & 5-Phase Refusal Precedence

1. **Exact Deterministic `CoverageFacts` Core Output**:
   For paginated formats (`pdf`, `pptx`) when `outcome == "ok"`, the pure extraction core computes deterministic `CoverageFacts` `{ coverage_state, claims, gaps }`:
   - `coverage_state`: `"complete"` iff `document.quality.status == "complete"`, else `"partial"`.
   - `claims` (strictly ordered array; every claim uses `basis: "confirmed"`, `method: "enumerated"`, and integer `volume` values):
     1. Index `0` is **always** the document-wide enumeration claim:
        `{ "scope": { "prefix": "pages" }, "basis": "confirmed", "method": "enumerated", "volume": { "unit": "pages_enumerated", "observed": len(document.pages), "expected": N_total } }`.
     2. Followed by one claim per page `p` in ascending page order (`1..len(document.pages)`) **for which `p.line_count > 0`**:
        `{ "scope": { "partition": { "page": "<decimal-p>" } }, "basis": "confirmed", "method": "enumerated", "volume": { "unit": "utf8_bytes", "observed": p.utf8_bytes } }` (where `<decimal-p>` is base-10 ASCII without leading zeros, e.g. `"1"`, `"2"`). Pages with `p.line_count == 0` emit **no** `utf8_bytes` claim.
   - `gaps`:
     - Collected in ascending page order (`1..len(document.pages)`), and within the same page in ascending ASCII `code` order (`image_only`, `limit_truncated`, `undecodable_font`), deduplicated by `(page, code)` with `scope: { "partition": { "page": "<decimal-p>" } }`:
       - `image_only`: emitted on page `p` iff `p` was not cut off at `0` lines by `limit_truncated` and `p.line_count == 0 && p.image_count > 0`.
       - `undecodable_font`: emitted on page `p` iff `p.unmapped_glyph_count > 0`.
       - `limit_truncated`: emitted on page `k` when `truncate_partial` stopped mid-page `k` (`max_blocks` or `max_output_bytes`). If `truncate_partial` stopped on `max_pages` before starting page `k` (`len(document.pages) == k - 1 < N_total`), emit one trailing `{ "code": "limit_truncated", "scope": { "prefix": "pages" } }` gap.
     - In `coverage-attestation/v0` JSON output: **omit** the `"gaps"` member when `gaps` is empty (`coverage_state == "complete"`), and include non-empty `"gaps"` when `gaps` has `>= 1` entry.
2. **Sequential Stage-by-Stage Filter-Chain Execution & Decompression Precedence**:
   - Filter chains (`/Filter [...]`) exceeding `max_filter_chain_length` (default `4`) fail immediately before decoding with `limit_exceeded: max_filter_chain_length`.
   - Stages execute **strictly sequentially `stage s = 1 .. K`** (never concurrently/pipelined with unbounded eager lookahead): stage `s` decodes its entire bounded output buffer `B_s` from input `B_{s-1}` (where `B_0` is the raw stream slice of length `C_0 = len(B_0)`), releasing `B_{s-2}` immediately so at most two buffers (`<= 2 * max_decoded_stream_bytes`) exist at once.
   - **Every stage `s`** charges each decoded byte `d = 1, 2, ...` to **both** `stage_bytes = d` (against `max_decoded_stream_bytes`) **and** the single call-wide `total_decoded_bytes` counter (against `max_total_decoded_bytes`), while checking ratio against **the original compressed stream length `C_0`**:
     - `T_stream = max_decoded_stream_bytes + 1`
     - `T_total = (max_total_decoded_bytes - total_decoded_before_stage_s) + 1`
     - `T_ratio`: if `C_0 == 0`, `max(1, decompression_ratio_grace_bytes + 1)`; else smallest `d > decompression_ratio_grace_bytes` with `i128(d) > i128(C_0) * i128(max_decompression_ratio)`.
     - Smallest threshold fires first at stage `s` (tie-break: `max_decoded_stream_bytes` -> `max_total_decoded_bytes` -> `max_decompression_ratio`), completely independent of buffer chunk sizes!
3. **Strict Offset-0 PDF Header & Global `/Pages` Tree Uniqueness (5-Phase Precedence)**:
   - **Phase 1 (Input Envelope)**: `limit_exceeded: max_input_bytes` on `len(input_bytes)` (`security_posture.state = "uninspected"`).
   - **Phase 2 (Format Dispatch)**: `unsupported: unknown_format | format_disabled | format_not_implemented_in_tree` (`security_posture.state = "uninspected"`).
   - **Phase 3 (Container Framing — Strict Offset 0)**:
     - **PDF Header Position**: `input_bytes` MUST begin at **byte offset `0`** (allowing only an optional UTF-8 BOM? **No — strict offset `0` exact bytes `%PDF-1.` or `%PDF-2.`**, i.e. `input_bytes[0:5] == b"%PDF-"` followed by `[0-9]\.[0-9]`). Leading junk bytes before `%PDF-` (e.g. `%PDF-` at offset `45`) are **rejected** with `malformed: invalid_pdf_header` (`security_posture.state = "uninspected"`).
     - OOXML/XML/Text: `malformed: invalid_zip | invalid_utf8`.
   - **Phase 4 (Index, Security Gate & Global-Visited `/Pages` Tree Walk)**:
     - PDF: visited xref offset repeat -> `malformed: cyclic_object_graph`; broken-xref single linear pass > `max_recovery_scan_bytes` -> `limit_exceeded: max_recovery_scan_bytes`; registered objects > `max_objects` -> `limit_exceeded: max_objects`; invalid xref -> `malformed: invalid_pdf_xref`.
     - Security dictionary (evaluated in exact order):
       1. Non-`/Standard` `/Filter` -> `unsupported: unsupported_security_handler`.
       2. `/Filter /Standard` with unrecognized or future revision (`/R` outside `{2, 3, 4, 5, 6}`, such as `/R 7`, or `/V` outside `{1, 2, 4, 5}`) -> `encrypted: unsupported_encryption_revision`.
       3. Malformed or inconsistent encryption parameters for a supported `/V` and `/R` (e.g. `/V 5` paired with `/R 4`, missing/wrong-length `/O`, `/U`, `/OE`, `/UE`, `/Perms`, invalid `/Length`, or missing `/CF` `/AESV2`/`/AESV3` dictionary) -> **`malformed: invalid_pdf_object`**.
       4. User-password-only authentication against `""` fails -> `encrypted: password_required` (owner-password fallback is forbidden).
     - `/Pages` enumeration: iterative depth-first walk maintaining **both** active-ancestor set **and a global visited node set** across `/Pages` and `/Page` indirect object references: any revisited `/Pages` or `/Page` object reference (whether back-edge cycle or diamond/shared-subgraph reuse!) fails immediately with `malformed: cyclic_object_graph`; depth > `max_object_depth` fails with `limit_exceeded: max_object_depth`. This bounds enumeration work strictly to `O(max_objects)`.
     - OOXML: `encrypted: encrypted_archive` -> `limit_exceeded: max_archive_entries` -> `malformed: missing_required_part | invalid_ooxml_part_name`.
   - **Phase 5 (Ordered Document Walk, pages/parts `1..N_total`)**:
     - Iterative object/XObject walk (`malformed: cyclic_object_graph` -> `limit_exceeded: max_object_depth` -> `limit_exceeded: max_xobject_depth`) -> page budget (`limit_exceeded: max_pages` under `"refuse"`) -> filter chain length (`limit_exceeded: max_filter_chain_length`) & sequential stage decompression (`unsupported: unsupported_pdf_filter` -> `limit_exceeded: max_decoded_stream_bytes | max_total_decoded_bytes | max_decompression_ratio` -> `malformed: invalid_pdf_stream`) -> content/font/XML execution (`unsupported: unsupported_pdf_writing_mode` -> `limit_exceeded: max_content_operators` -> `limit_exceeded: max_positioned_glyphs` -> `malformed: invalid_pdf_object | invalid_cmap | invalid_xml | coordinate_overflow`) -> output admission (`limit_exceeded: max_blocks` -> `limit_exceeded: max_output_bytes` under `"refuse"`).
