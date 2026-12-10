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
4. **XML / OOXML / HTML Entity, DOCTYPE & Nesting Depth Origin Rules**:
   - **Strict XML & OOXML**: Any `<!DOCTYPE` or `<!ENTITY` declaration (whether external or internal subset, blocking billion-laughs / entity-expansion attacks) MUST fail closed immediately with `malformed: invalid_xml` before expansion. XML Comments (`<!-- ... -->`), Processing Instructions (`<?...?>`), and element attribute values are not extracted as text unless explicitly named by an OOXML format rule below.
   - **Element Nesting Depth Origin (`root == depth 1`)**: In XML, every OOXML XML part, and HTML, element nesting depth is `1`-based on a streaming parser: the **root element is depth `1`**, each open child start tag increments depth by `+1` (`N` nested open elements == depth `N`), and each end tag decrements depth by `1`. Entering a start tag with `depth > max_object_depth` (e.g., a `65`th nested element under default `max_object_depth == 64`, whereas `64` nested elements is depth `64` and succeeds) fails closed immediately with `limit_exceeded: max_object_depth`.
   - **HTML**: `<!DOCTYPE html>` preambles without entity declarations are permitted; HTML element nesting depth uses the same `root == depth 1` rule against `max_object_depth`.
   - **Numeric Character References (`&#...;` / `&#x...;`)**: Resolve if and only if the decoded integer is a valid XML 1.0 §2.2 `Char`, after which §1.1–1.2 apply; out-of-range references fail with `malformed: invalid_xml` in XML/OOXML and follow HTML5 replacement/drop rules in HTML.
5. **Canonical Ordering & Closed `quality.reasons`**:
   - Every wire payload (`document`, `receipt`, `limits`) emits `"capabilities": ["contract: docprims-extraction/v0"]` (exact single-element array in `v0`).
   - `quality.reasons` (in both `document` and `receipt`) MUST be sorted in **strictly ascending ASCII lexicographic order** with no duplicates, MUST be `[]` when `quality.status == "complete"`, and MUST contain one or more tokens from the closed 4-value enum when `quality.status == "partial"`:
     - `"image_only_pages"`: emitted iff `>= 1` walked page had `line_count == 0 && image_count > 0` without being cut off mid-page at `0` lines by `limit_truncated` (§4.6).
     - `"limit_truncated"`: emitted iff `output_overflow == "truncate_partial"` stopped admission of at least one page or non-empty leaf (§5.2).
     - `"uncertain_reading_order"`: emitted iff `>= 1` ink glyph on any walked page has a non-horizontal page-space baseline vector satisfying `dx_page_upt <= 0` or `abs(dy_page_upt) * 57 > dx_page_upt` (§4.4).
     - `"undecodable_glyphs"`: emitted iff `>= 1` walked page had `unmapped_glyph_count > 0` (§4.2).

---

## 2. Document Text Joining, Leaf Construction Across Formats, Hierarchy & Cumulative Byte Ranges

1. **Single Separator Rule**:
   `document.text` is formed by joining all emitted **leaf** blocks in strict document order using a single LF (`"\n"`, `1` UTF-8 byte) between adjacent leaves — both within a page/slide and across page/slide boundaries. When zero leaf blocks are emitted, `document.text` is `""`.
2. **Whitespace Trimming & Candidate Leaf Construction Across Formats**:
   Define **trim-whitespace** as ASCII space (`U+0020`), horizontal tab (`U+0009`), and line feed (`U+000A`).
   - **`pdf:line`**: Leading and trailing ASCII space (`U+0020`) and horizontal tab (`U+0009`) characters on the assembled line are stripped; if empty (`""`), the line is omitted. Internal tabs and spaces are preserved (§4.5).
   - **XML (`xml:text`)**:
     - Concatenate adjacent XML `Text`, resolved standard (`lt`, `gt`, `amp`, `apos`, `quot`) or numeric `EntityRef`, and `CData` events (ignoring parser chunking, comments, processing instructions, and attribute values). Flush the accumulated text buffer **at every element start tag (`<tag>`) and every element end tag (`</tag>`)**, and at `EOF`.
     - Apply §1.1–1.2 character hygiene, then strip leading and trailing trim-whitespace (`U+0020`, `U+0009`, `U+000A`). If non-empty, emit one `xml:text` leaf with `loc: { kind: "xml:locator", index: k }` (`k = 0, 1, ...` counting emitted leaves).
   - **OOXML Container Rules (DOCX, XLSX, PPTX)**:
     - **Encrypted CFB & All-Entry ZIP Encryption Scan**: An input dispatched as `docx`, `xlsx`, or `pptx` beginning at offset `0` with the 8-byte OLE Compound File Binary (`CFB`) signature (`D0 CF 11 E0 A1 B1 1A E1`, standard Office encrypted package container) refuses in **Phase 3/4** directly with **`encrypted: encrypted_archive`** (`security_posture: { "state": "encrypted", "handler": "ooxml-cfb" }`), *not* `invalid_zip`. Within a valid ZIP archive, Phase 4 scans **every** entry in the Central Directory **before** checking `max_archive_entries`: if **any** archive entry (even one the extractor would never open) has general-purpose bit `0` (encryption) set, refuse immediately with **`encrypted: encrypted_archive`** (`security_posture: { "state": "encrypted", "handler": "zip-crypto" }`).
     - **Required Parts (`missing_required_part`) & Normalized `loc.part` Resolution (`invalid_ooxml_part_name`)**:
       - `[Content_Types].xml` is **required** in every OOXML archive (`docx`, `xlsx`, `pptx`), plus format-specific main parts:
         - `docx`: `[Content_Types].xml` and `word/document.xml` (`_rels/.rels` is not consulted in `v0`; `docx:locator.part` is always `"word/document.xml"`).
         - `xlsx`: `[Content_Types].xml`, `xl/workbook.xml`, and `xl/_rels/workbook.xml.rels` (`xl/sharedStrings.xml` is optional; a `<sheet r:id>` whose resolved worksheet part is absent from the ZIP archive fails with `malformed: missing_required_part`).
         - `pptx`: `[Content_Types].xml`, `ppt/presentation.xml`, and `ppt/_rels/presentation.xml.rels` (a `<p:sldId r:id>` whose resolved slide part is absent from the ZIP archive fails with `malformed: missing_required_part`).
       - For `xlsx` (`xl/_rels/workbook.xml.rels`, base directory `"xl/"`) and `pptx` (`ppt/_rels/presentation.xml.rels`, base directory `"ppt/"`), each relationship `Target` is resolved per OPC (root-anchored by removing **at most one** leading `"/"` if `Target` starts with `"/"`, otherwise relative to the base directory), resolving `"."` and `".."` segments into a **normalized ZIP-relative POSIX part path** with no leading `"/"`, no trailing `"/"`, no `"./"`, and no `".."` segments (e.g., `"xl/worksheets/sheet1.xml"`, `"ppt/slides/slide2.xml"`), which is emitted verbatim as `loc.part`. Any `Target` containing backslashes (`\`), `"//"`, trailing `"/"`, empty/malformed segments, `".."` escaping outside `"xl/"` (for worksheets) or `"ppt/"` (for slides), or normalized UTF-8 length `> 512` bytes fails closed with `malformed: invalid_ooxml_part_name`.
     - **ZIP Decompression Denominator `C_0`**: For each read ZIP entry, `C_0` in the decompression-ratio check (§5.4) is the entry's **Central Directory `compressed_size`** verified to match the exact compressed byte slice read for that entry (mismatched local/central compressed size or truncated stream fails with `malformed: invalid_zip`).
   - **DOCX (`docx:paragraph`)**:
     - Only **`"word/document.xml"`** is walked in `v0` (headers, footers, footnotes, endnotes, and comments are excluded in `v0`).
     - `<w:p>` elements are walked in XML document order (including paragraphs inside `<w:tbl>` cells and `<w:txbxContent>` text boxes; if a `<w:txbxContent>` nests an inner `<w:p>` inside an outer `<w:p>`, the outer buffer flushes at the inner `<w:p>` start and resumes/flushes at outer `</w:p>` so paragraphs never interleave).
     - Run content inside `<w:p>`:
       - Excluded subtrees (skipped completely with all descendants): `<w:del>` (deleted revisions), **`<w:moveFrom>`** (WordprocessingML moved-from revisions, case-sensitive lowercase `m`; `<w:moveTo>`, `<w:ins>`, and `<w:vanish>` have normal `<w:t>` descendants and **are** extracted; empty range markers `<w:moveFromRangeStart/>`, `<w:moveFromRangeEnd/>`, `<w:moveToRangeStart/>`, `<w:moveToRangeEnd/>` carry no text and are ignored), and `<w:instrText>` (field instruction codes; field *display results* between `fldCharType="separate"` and `"end"` have normal `<w:t>` elements and **are** extracted).
       - Emitted elements: `<w:t>` (text), `<w:tab/>` -> `"\t"`, `<w:br/>` and `<w:cr/>` -> `"\n"`, `<w:noBreakHyphen/>` -> `"-" (`U+002D`)`, `<w:softHyphen/>` -> `U+00AD` (soft hyphen), `<w:sym>` -> omitted (`0` scalars).
     - Apply §1.1–1.2 character hygiene and strip leading/trailing trim-whitespace (`U+0020`, `U+0009`, `U+000A`). Empty paragraphs are omitted. `paragraph_index` (`0, 1, ...`) counts **emitted non-empty** `docx:paragraph` leaves in `"word/document.xml"`.
   - **XLSX (`xlsx:row`)**:
     - Walk all `<sheet>` elements in `"xl/workbook.xml"` in XML document order (`sheet_index = 0, 1, ...` increments across **every** `<sheet>` in `workbook.xml`, **including hidden/veryHidden sheets**, which are extracted normally). `sheet_name` (`name` attribute after §1.1–1.2 filtering; empty after filtering fails `invalid_xml`) `> 256` UTF-8 bytes fails with `malformed: invalid_ooxml_part_name`.
     - Walk all `<row>` elements in each worksheet in XML document order (**including `hidden="1"` rows**). `row_1based` is parsed from `<row r="...">` (non-positive or decreasing `<row r>` fails with `malformed: invalid_xml`); if `r` is omitted, `row_1based = prev_row_1based + 1` (starting at `1`).
     - Cell decoding (`<c>`) & Pre-Materialization Shared-String Accounting:
       - Every `<si>` entry in `sharedStrings.xml` is hygiene-filtered (§1.1–1.2) and cell-normalized (`\t`/`\n` -> `" "`) **once** when loading the shared-string table (whose raw/decoded bytes are bounded by `max_decoded_stream_bytes` and `max_total_decoded_bytes`), recording each entry's normalized UTF-8 byte length and non-whitespace flag.
       - Column index (`1`-based): parsed from `<c r="COLROW">` ASCII letters (`A=1 .. XFD=16384`), else `prev_col + 1` (starting at `1`). **Every** resolved column index (both explicit `<c r="...">` and implicit `prev_col + 1`, such as an unreferenced `<c>` after `XFD`) MUST satisfy `prev_col < col <= 16384`; column `> 16384` or duplicate/non-increasing column index within the same `<row>` fails closed with `malformed: invalid_xml`.
       - Value by `t` attribute (formulas `<f>` are ignored; only cached values are read, and number formats/styles/dates are **not** formatted — raw lexical cached `<v>` text is used):
         - `t="s"`: integer index into `sharedStrings.xml` `<si>` table (each `<si>` concatenates all `<t>` descendants outside `<rPh>` phonetic guides; out-of-range index or missing `sharedStrings.xml` fails with `malformed: invalid_xml`).
         - `t="inlineStr"`: concatenation of all `<t>` descendants inside `<is>` (covering both `<is><t>` and rich `<is><r><t>`, excluding `<rPh>`).
         - `t="b"`: `"TRUE"` if trimmed `<v>` is `"1"` or `"true"` (ASCII case-insensitive), `"FALSE"` if `"0"` or `"false"`, else raw `<v>`.
         - `t="str"`, `t="e"` (error literal e.g. `#DIV/0!`), `t="n"`, or `t` omitted: raw lexical text of `<v>` (empty `""` if `<v>` is absent).
       - Apply §1.1–1.2 character hygiene to each inline cell value, then replace every `"\t"` (`U+0009`) or `"\n"` (`U+000A`) inside a cell string with a single ASCII space `" "` (`U+0020`). **Individual cell strings are NOT stripped of leading/trailing spaces** — trim-whitespace stripping is used *only* as the emptiness test (`cell.strip(TRIM_WS) == ""`), so a padded cell preserves its spaces verbatim (e.g., `cells: ["", " padded "]`, `text: "\t padded "`).
     - Pre-Materialization Budget Check & `cells` Construction: while scanning `<c>` elements in `<row>`, hold lightweight cell descriptors (shared-string index or normalized inline string) without copying shared-string bytes. Determine `C_last` (last column whose cell string is non-empty after testing against trim-whitespace; if none, omit the row). Before allocating `cells[]` or copying/joining shared-string bytes, compute prospective `row_utf8_bytes = sum_{col=1..C_last} cell_utf8_len(col) + (C_last - 1)` with checked 64-bit arithmetic and enforce the §5.1 whole-leaf budget check (`emitted_blocks + 1 <= max_blocks`, `emitted_utf8_bytes + sep_bytes + row_utf8_bytes <= max_output_bytes`) so repeated references to large shared strings cannot amplify memory before refusal or `truncate_partial` stopping. Only after admission passes, materialize dense `cells` (`1..C_last`, gap or whitespace-only cells before `C_last` preserved verbatim — `""` for omitted cells, verbatim spaces for space-padded cells — and trailing empty/trim-whitespace-only cells after `C_last` dropped) and `text = "\t".join(cells)`.
   - **PPTX (`pptx:slide` -> `pptx:paragraph`)**:
     - Walk slides in `"ppt/presentation.xml"` `<p:sldIdLst>` `<p:sldId>` order (`s = 1..N_total`); slide notes, slide layouts, and slide masters are **excluded** in `v0`. Resolved slide path escaping `"ppt/"` or `> 512` UTF-8 bytes fails with `malformed: invalid_ooxml_part_name`.
     - Slide dimensions in `pages[]`: if `<p:sldSz cx="..." cy="..."/>` is present (`cx, cy > 0` in EMUs, `1 pt = 12700 EMU`), `width_mpt = round_div(i128(cx) * 1000, 12700)` and `height_mpt = round_div(i128(cy) * 1000, 12700)` (if either `< 1`, fail `malformed: invalid_xml`); if `<p:sldSz>` is absent, default `width_mpt = 960000`, `height_mpt = 540000`. `rotation_deg` is always `0`; `unmapped_glyph_count` is always `0`; `image_count` counts `<p:pic>` elements anywhere in slide `s`'s XML.
     - Within slide `s`, walk the XML tree in document order (naturally traversing `<p:spTree>`, recursing into `<p:grpSp>` group shapes and `<a:tbl>` graphic-frame tables in document order): for each `<a:p>`, concatenate `<a:t>` text, `<a:br/>` -> `"\n"`, and `<a:tab/>` -> `"\t"` (ignoring `<a:fld>` type codes, extracting `<a:fld><a:t>` display text). Apply §1.1–1.2 character hygiene and strip leading/trailing trim-whitespace; omit empty paragraphs. `paragraph_index` (`0, 1, ...`) counts **emitted non-empty** `pptx:paragraph` leaves on slide `s`.
   - `blocks[]` MUST NEVER contain a leaf block with `text == ""`.
   - In paginated formats (`pdf`, `pptx`), every walked page/slide `1..K` is recorded in `pages[]` (even when `line_count == 0`). If a page emits `0` leaf blocks, its `pdf:page` / `pptx:slide` container block MUST be omitted from `blocks[]`.
3. **Block IDs, Strict Pre-Order Traversal, Locator Coupling & Cumulative UTF-8 Byte Ranges**:
   - `blocks[]` is ordered in strict pre-order traversal: each non-empty container block (`id: "p<1-based-page>"`, in strictly increasing page order) immediately precedes all of its contiguous ordered leaf children before the next container begins.
   - Leaf block IDs are `"b0"`, `"b1"`, …, `"b<M-1>"` numbered monotonically across the entire document.
   - Leaf `doc_text_range` offsets MUST be **cumulative**:
     - For `b0`: `start_byte = 0`, `end_byte = utf8_len(b0.text)`.
     - For `b_i` (`i > 0`): `start_byte = b_{i-1}.end_byte + 1`, `end_byte = start_byte + utf8_len(b_i.text)`.
     - `document.text_bytes[start_byte:end_byte] == b_i.text_bytes`, and for `M > 0`, `b_{M-1}.end_byte == utf8_len(document.text)`.
   - Every container block omits `text` and `parent`, lists non-empty `children: ["b...", ...]`, and carries `doc_text_range: { start_byte: first_child.start_byte, end_byte: last_child.end_byte }`.
   - Every leaf in a paginated format (`pdf:line`, `pptx:paragraph`) carries `parent: "p<page>"`, and `c.children` contains `b.id` if and only if `b.parent == c.id`.
   - Locator coupling: `pdf:page` and `pdf:line` use `pdf:locator` (`loc.page` MUST equal `<page>` of `p<page>`); `pptx:slide` uses `pptx:locator` without `paragraph_index` (`loc.slide == <slide>`); `pptx:paragraph` uses `pptx:locator` with required `paragraph_index` (`loc.slide == <slide>`).
4. **Count Units (`utf8_bytes`, `scalar_count`, and `line_count`)**:
   - `page.utf8_bytes` equals the sum of `utf8_len(leaf.text)` across all **emitted** leaf blocks on that page (excluding inter-line `\n` separators).
   - `page.scalar_count` equals the sum of Unicode scalar values across all **emitted** leaf blocks on that page.
   - `page.line_count` equals the number of **emitted** leaf blocks on that page.

---

## 3. Decimal-Scaled Fixed-Point PDF Geometry & Exact Operation Order

1. **Decimal `10^6` Fixed-Point Representation (`SCALE = 1_000_000`)**:
   - Every PDF real or integer numeric token (`[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)`) is parsed directly from ASCII digits into a signed 64-bit integer scaled by `SCALE = 1_000_000`, rounding the 7th fractional decimal digit (`>= 5`) **half-away-from-zero**:
     - `round_div(num: i128, den: i128) -> i128` (`den > 0`): `(num + den / 2) / den` if `num >= 0`, else `-((-num + den / 2) / den)`.
   - Zero `float32`/`float64`/`f32`/`f64` operations may execute in matrix multiplication, glyph positioning, or coordinate rounding.
2. **Exact Affine Matrix Multiplication & Sum-Before-Round Rule**:
   - Given `M1 = [a1, b1, c1, d1, e1, f1]` and `M2 = [a2, b2, c2, d2, e2, f2]`, `M = M1 x M2` sums the exact 128-bit products **before** a single `round_div(..., SCALE)` per output component:
     - `a = round_div(i128(a1)*i128(a2) + i128(b1)*i128(c2), SCALE)`
     - `b = round_div(i128(a1)*i128(b2) + i128(b1)*i128(d2), SCALE)`
     - `c = round_div(i128(c1)*i128(a2) + i128(d1)*i128(c2), SCALE)`
     - `d = round_div(i128(c1)*i128(b2) + i128(d1)*i128(d2), SCALE)`
     - `e = round_div(i128(e1)*i128(a2) + i128(f1)*i128(c2), SCALE) + e2`
     - `f = round_div(i128(e1)*i128(b2) + i128(f1)*i128(d2), SCALE) + f2`
   - Transforming `(x_upt, y_upt)` by `M`:
     - `x'_upt = round_div(i128(x_upt)*i128(a) + i128(y_upt)*i128(c), SCALE) + e`
     - `y'_upt = round_div(i128(x_upt)*i128(b) + i128(y_upt)*i128(d), SCALE) + f`
3. **Fixed Matrix Association Order (`Trm`), Text State Updates (`Td`/`TD`/`T*`), and Font Matrix**:
   - When `cm` concatenates matrix `M_cm` onto `CTM`: `CTM <- M_cm x CTM`.
   - `Td(tx, ty)` updates the text line matrix `Tlm <- [1_000_000, 0, 0, 1_000_000, tx_upt, ty_upt] x Tlm`, then sets `Tm <- Tlm`. `TD(tx, ty)` sets `TL <- -ty_upt` then executes `Td(tx, ty)`. `T*` executes `Td(0, -TL)`. `'` executes `T*` then `Tj(s)`. `"` sets `Tw`, sets `Tc`, then executes `'` (`T*` then `Tj(s)`).
   - Normalized font matrix `M_font_norm`: Identity `[1_000_000, 0, 0, 1_000_000, 0, 0]` for standard 1000-unit fonts (`Type1`, `TrueType`, `MMType1`, `Type0`/CID); **`[fa*1000, fb*1000, fc*1000, fd*1000, fe, ff]`** for `Type3` fonts with `/FontMatrix [fa fb fc fd fe ff]` (parsed at `10^6` scale; dividing glyph coordinates by `1000` into normalized `w_em` scales only the four linear components `fa..fd` by `1000`, preserving `fe, ff` directly in 1-unit text space).
   - `M_text_param = [round_div(i128(Tfs_upt) * i128(Th_pct_scaled), 100 * SCALE), 0, 0, Tfs_upt, 0, Trise_upt]`.
   - `M_glyph_param = M_font_norm x M_text_param`.
   - Left-associated text rendering matrix: **`Trm = (M_glyph_param x Tm) x CTM`**.
4. **Handedness-Preserving Clockwise `/Rotate`, `/UserUnit`, & Top-Left Page Normalization (`bbox_mpt`)**:
   - Page `/UserUnit` (ISO 32000-1 §7.7.3.3 Table 30, default `1.0` -> `U_scaled = 1_000_000`, maximum `75,000.0` -> `75_000_000_000`): if `/UserUnit` is present, parse at `10^6` scale (`U_scaled`; if `U_scaled <= 0` or `U_scaled > 75_000_000_000`, fail with `malformed: invalid_pdf_object`). Initialize the page's base `CTM_0 = [U_scaled, 0, 0, U_scaled, 0, 0]` and scale the raw `/MediaBox` and `/CropBox` endpoints by `round_div(i128(coord_scaled) * i128(U_scaled), SCALE)` so both `B` and `Trm` operate directly in true PDF points (`1/72 inch`, `1 pt = 1_000_000 upt`)! (When `/UserUnit` is absent or `1`, `U_scaled = SCALE` and `CTM_0 = Identity`, leaving coordinates unchanged.)
   - Effective visible page box `B = [bx0, by0, bx1, by1]` (in true-point `upt`, `bx0 < bx1`, `by0 < by1`; empty or degenerate intersection fails `malformed: invalid_pdf_object`) is `/CropBox` intersected with `/MediaBox` (or `/MediaBox` if `/CropBox` is absent). Let `W_raw = bx1 - bx0`, `H_raw = by1 - by0`.
   - If `round_div(W_raw, 1000) < 1` or `round_div(H_raw, 1000) < 1` (sub-millipoint visible dimension `< 0.5 mpt`), fail closed with `malformed: invalid_pdf_object`.
   - Per ISO 32000-1 §7.7.3.3, `/Rotate` is **clockwise** (`R in {0, 90, 180, 270}` modulo 360; any other value fails `malformed: invalid_pdf_object`). Mapping true-point user-space `(ux, uy)` (`upt`) to y-down top-left page coordinates `(px, py)` (`upt`):
     - `R == 0`: `px = ux - bx0`, `py = by1 - uy` (`width = W_raw`, `height = H_raw`)
     - `R == 90`: `px = uy - by0`, `py = ux - bx0` (`width = H_raw`, `height = W_raw`)
     - `R == 180`: `px = bx1 - ux`, `py = uy - by0` (`width = W_raw`, `height = H_raw`)
     - `R == 270`: `px = by1 - uy`, `py = bx1 - ux` (`width = H_raw`, `height = W_raw`)
   - `width_mpt = round_div(width, 1000)`, `height_mpt = round_div(height, 1000)`, and `c_mpt = round_div(c_upt, 1000)`.
   - Overflow check: if any intermediate 128-bit value exceeds signed 64-bit micro-point storage during assignment, or any output JSON integer falls outside `[-9007199254740991, 9007199254740991]`, fail closed immediately with `malformed: coordinate_overflow`.

---

## 4. PDF Glyph Metrics, Vertical Extent, Writing Mode, Decoding & Line Grouping

1. **Horizontal Writing Mode Requirement (`WMode == 0`)**:
   - In `v0`, only horizontal writing mode (`WMode == 0`) is supported. Any font or CMap specifying vertical writing mode (`/WMode 1`, including `Identity-V`) fails closed when selected/executed with `unsupported: unsupported_pdf_writing_mode`.
2. **Glyph Decoding Rules, Compact Range Tables & Common 32-Scalar Expansion Bound (`/ToUnicode`, AGL, Simple Fonts)**:
   - **Universal Per-Glyph Expansion Cap**: Every glyph-decoding path (`/ToUnicode` CMap entry **and** simple-font `_`-ligature / `uniXXXX` name resolution) MUST enforce a hard pre-materialization cap of **`<= 32` Unicode scalars per glyph code**. Exceeding `32` scalars in a `/ToUnicode` CMap entry fails with `malformed: invalid_cmap`; exceeding `32` scalars (or `> 32` `_`-separated components) in a simple-font glyph name fails with `malformed: invalid_pdf_object`.
   1. **`/ToUnicode` CMap (Compact Non-Expanded Intervals, `<= 65,536` Records)**:
      - Hex character codes in `bfchar`/`bfrange` MUST be `1..=4` bytes (`<= 32`-bit unsigned big-endian integers); `> 4`-byte codes, `srcLo`/`srcHi` differing in byte length, `srcLo > srcHi`, unpaired UTF-16BE surrogates, or syntax errors fail closed with `malformed: invalid_cmap`.
      - Implementations MUST accumulate `bfrange <srcLo> <srcHi> <dstLo>` definitions without per-code expansion, compile them **once** per CMap via an `O(R log R)` sweep-line over the `2R` interval endpoints (with last-definition-wins precedence, producing `<= 2R - 1` disjoint sorted intervals and a precomputed sorted start-key array), and query glyph codes in `O(log R)` binary search without rebuilding index slices per lookup. Total parsed mapping definitions per CMap (`bfchar` singletons + `bfrange` string-target intervals + `bfrange` array-target elements) MUST NOT exceed **`65,536` records** (exceeding `65,536` fails closed prior to compilation with `malformed: invalid_cmap`). When a glyph hits a string-target interval, `mapped_last = dst_last_scalar + (code - src_lo)` exceeding `0x10FFFF` or landing in `0xD800..=0xDFFF` fails closed with `malformed: invalid_cmap`. Empty target `<>` emits `0` scalars without incrementing `unmapped_glyph_count`.
   2. **Simple Fonts without `/ToUnicode`**: Base encoding defaults to `SymbolEncoding` (`Symbol`), `ZapfDingbatsEncoding` (`ZapfDingbats`), else `StandardEncoding`; glyph names strip `.suffix`, split `_` components (`<= 32` components), and resolve via **AGL v2.0** -> `uniXXXX` -> `uXXXX..uXXXXXX`.
   3. **Unmapped Glyphs**: Emit `0` scalars, increment `page.unmapped_glyph_count` by `1`, and trigger `"undecodable_glyphs"` + page-scoped `undecodable_font` gap.
3. **Exact Scaled Metric Storage, Compact CID `/W` Intervals, Glyph Width Advance vs Text-Space `TJ` Adjustment**:
   - All font metrics are stored at `10^6` scale (`w_scaled`, `ascent_scaled`, `descent_scaled` where `500` is `500_000_000` and `500.25` is `500_250_000`):
     - Simple fonts: `/Widths[code - FirstChar]` -> `/FontDescriptor /MissingWidth` (if non-zero) -> Standard-14 canonical AFM integer width `* SCALE` -> `500 * SCALE`.
     - CIDFonts (`WMode == 0`): `/W` entry -> `/DW` -> `1000 * SCALE`. CID `/W` range triples `c_first c_last w` require `0 <= c_first <= c_last <= 65535` (else `malformed: invalid_pdf_object`), MUST be compiled **once** via an `O(R log R)` endpoint sweep-line into disjoint sorted interval records with a precomputed start-key array queried in `O(log R)` (never expanded per CID and never sorted incrementally per definition), and total `/W` records (`c [w_1 ... w_k]` elements + `c_first c_last w` intervals) per CIDFont MUST NOT exceed **`65,536` records** (else `malformed: invalid_pdf_object`).
   - Normalized em-fraction width: `w_em = round_div(i128(w_scaled), 1000)`.
   - Apply `M_font_norm = [fn_a, fn_b, fn_c, fn_d, fn_e, fn_f]` (§3.3; Identity for non-Type3) **only to the glyph-space width `w_em`** (per ISO 32000-1 §9.4.4, `Tc`, `Tw`, and `TJ` numeric adjustments are already in unscaled **text space**, NOT glyph space, and are never multiplied by `/FontMatrix`!):
     - `w_font_x = round_div(i128(w_em) * i128(fn_a), SCALE)`
     - `w_font_y = round_div(i128(w_em) * i128(fn_b), SCALE)`
   - `word_space_upt = Tw_upt` iff raw character code is single-byte `0x20` (`char_byte_len == 1 && code == 32`), else `0`.
   - Glyph displacement `(tx_upt, ty_upt)` applied via `Tm <- [1_000_000, 0, 0, 1_000_000, tx_upt, ty_upt] x Tm`:
     - `tx_upt = round_div((round_div(i128(w_font_x) * i128(Tfs_upt), SCALE) + i128(Tc_upt) + i128(word_space_upt)) * i128(Th_pct_scaled), 100 * SCALE)`
     - `ty_upt = round_div(i128(w_font_y) * i128(Tfs_upt), SCALE)`
   - **`TJ` Numeric Adjustment** (`adj_scaled` at `10^6` scale in `1/1000` unscaled **text-space** units, independent of `/FontMatrix`):
     - `tx_adj_upt = round_div(round_div(-i128(adj_scaled) * i128(Tfs_upt), 1000 * SCALE) * i128(Th_pct_scaled), 100 * SCALE)`
     - Advance `Tm <- [1_000_000, 0, 0, 1_000_000, tx_adj_upt, 0] x Tm`.
4. **Glyph Vertical Extent, Orientation-Safe `font_size_mpt`, `Tr 3`, and Crop Box**:
   - Font `(ascent_scaled, descent_scaled)`: `/FontDescriptor` `(Ascent > 0, -abs(Descent != 0))` -> Standard-14 AFM `(Ascender * SCALE, Descender * SCALE)` -> `(800 * SCALE, -200 * SCALE)`.
   - `y_top_em = round_div(i128(ascent_scaled), 1000)`, `y_bot_em = round_div(i128(descent_scaled), 1000)`.
   - Transform all 4 corners `(0, y_bot_em)`, `(w_em, y_bot_em)`, `(0, y_top_em)`, `(w_em, y_top_em)` through `Trm = (M_glyph_param x Tm) x CTM` to true-point user-space `upt`, map to top-left page `upt` (§3.4), round each corner to `mpt`, and take `[min(px), min(py), max(px), max(py)]` as `bbox_mpt`.
   - Let `P0 = (px0_upt, py0_upt)`, `Px1 = (px_x1_upt, py_x1_upt)` (`(SCALE, 0)`), and `Py1 = (px_y1_upt, py_y1_upt)` (`(0, SCALE)`) be transformed through `Trm` to top-left page `upt`:
     - `font_size_mpt = max(1, round_div(max(abs(px_y1_upt - px0_upt), abs(py_y1_upt - py0_upt)), 1000))`.
     - `uncertain_reading_order`: emitted iff any ink glyph (`G_ink`) on a walked page has `dx_page_upt = px_x1_upt - px0_upt` and `dy_page_upt = py_x1_upt - py0_upt` satisfying **`dx_page_upt <= 0` or `abs(dy_page_upt) * 57 > dx_page_upt`**.
   - **Call-Wide Positioned Glyph Budget**: Every glyph code evaluated in `Tj`, `'`, `"`, or `TJ` increments a single call-wide counter against `max_positioned_glyphs` before crop-box or whitespace filtering; exceeding `max_positioned_glyphs` fails closed immediately with `limit_exceeded: max_positioned_glyphs`.
   - **`Tr == 3` & Crop Box**: `Tr == 3` invisible OCR text is **included**. Any glyph whose `bbox_mpt` has zero intersection with `[0, 0, page_width_mpt, page_height_mpt]` (`x1_mpt < 0 || x0_mpt > page_width_mpt || y1_mpt < 0 || y0_mpt > page_height_mpt`) is discarded before line grouping.
5. **Atomic Glyph Line Grouping, Space Midpoint Rule & `O(G log G)` Sweep**:
   - Glyphs whose post-filter `scalars` are empty (`""`) are omitted from grouping after advancing `Tm`.
   - Partition surviving glyphs on the page into **ink glyphs** (`G_ink`, containing `>= 1` scalar outside `{U+0020, U+0009}`) and **whitespace glyphs** (`G_ws`, non-empty and all scalars in `{U+0020, U+0009}`). If `G_ink` is empty, the page emits `0` lines.
   - Sort `G_ink` by `(baseline_y_mpt, x0_mpt, seq)` where `baseline_y_mpt = round_div(py0_upt, 1000)`.
   - **Greedy Fixed-Anchor Line Creation**: Iterate `g` in sorted `G_ink`, comparing `g` only against the most recently created line `L_curr`'s fixed anchor (first ink glyph on `L_curr`, never updated):
     `|g.baseline_y_mpt - L_curr.anchor_baseline_y_mpt| <= max(1500, (L_curr.anchor_font_size_mpt * 350) / 1000)`.
     If true, append `g` to `L_curr`; else create a new line with anchor `g`.
   - **Indexed `O(G log G)` Whitespace Assignment**: Sort created lines' anchors by `anchor_baseline_y_mpt` (breaking ties by creation index) and use binary search (+ local window scan across overlapping baseline bands; or two-pointer sweep) to assign each `w` in `G_ws` to the earliest-created line `L` matching `|w.baseline_y_mpt - L.anchor_baseline_y_mpt| <= max(1500, (L.anchor_font_size_mpt * 350) / 1000)`:
     - Explicit tab glyphs (`U+0009`) attach directly to `L`'s item list.
     - Explicit space glyphs (`U+0020`) record their integer twice-midpoint `m2 = w.x0_mpt + w.x1_mpt` into `L.space_midpoints_2x`.
   - **Intra-Line Sort & `O(|L| log |L.spaces|)` Binary-Search Space-Midpoint Check**:
     - Sort `G_ink` + attached `U+0009` glyphs on `L` by `(x0_mpt, seq)`, and sort `L.space_midpoints_2x` in ascending integer order.
     - Note that sorting items by `x0_mpt` does **not** make `x1_mpt` monotonic when wide glyphs overlap narrower subsequent glyphs, so implementations MUST NOT advance a destructive cursor on `A.x1_mpt` across pairs. Instead, concatenate item `scalars` in order using per-pair binary search (`O(|L| log |L.spaces|) <= O(G log G)` total work): between adjacent items `A` and `B`, when neither `A` ends with `{U+0020, U+0009}` nor `B` starts with `{U+0020, U+0009}`, emit **at most one** `U+0020` space if **either**:
       1. `B.x0_mpt - A.x1_mpt >= max(500, (min(A.font_size_mpt, B.font_size_mpt) * 180) / 1000)`, **or**
       2. `2 * A.x1_mpt <= 2 * B.x0_mpt` and `idx = lower_bound(L.space_midpoints_2x, 2 * A.x1_mpt)` satisfies **`idx < len(L.space_midpoints_2x) && L.space_midpoints_2x[idx] <= 2 * B.x0_mpt`** (preserving zero-width combining marks such as `e + U+0301` at `x0 == x1` before a space as well as spaces following narrower glyphs overlapped by an earlier wide glyph box).
   - Strip leading and trailing `U+0020` and `U+0009` from the completed line string. Line `bbox_mpt` is the union of `bbox_mpt` over `G_ink` glyphs on `L`. Order lines on the page by `(anchor_baseline_y_mpt, line_x0_mpt, anchor_seq)`.
6. **`image_count` and `image_only` Rule**:
   - `page.image_count` counts executed `Do` operations on `/Subtype /Image` XObjects plus inline `BI..ID..EI` images during the page's stream and invoked Form XObjects (unpainted `/Resources` entries count `0`; painting twice counts `2`).
   - Walked page `p` receives a page-scoped `image_only` gap iff `p` completed content execution (was not interrupted at `0` lines by `limit_truncated`) and `p.line_count == 0 && p.image_count > 0`. `"image_only_pages"` is in `quality.reasons` iff `>= 1` walked page received an `image_only` gap.

---

## 5. Output Budgets, Truncation, `CoverageFacts`, Filter Chains & 5-Phase Refusal Precedence

1. **`max_output_bytes`, `max_blocks`, and Metadata UTF-8 Length Bounds**:
   - Locator UTF-8 byte caps (enforced in engine; exceeding fails `malformed: invalid_ooxml_part_name`): `utf8_len(loc.part) <= 512`, `utf8_len(loc.sheet_name) <= 256`, and `len(cells) <= 16384` per `xlsx:row`.
   - `max_output_bytes` measures **`utf8_len(document.text)`** — the exact UTF-8 byte count of emitted `leaf.text` strings plus `(emitted_leaf_count - 1)` single-byte `"\n"` separators (`0` when `0` leaves are emitted; for `xlsx:row`, `leaf.text == "\t".join(cells)` charges every cell byte directly to `max_output_bytes`).
   - `max_blocks` counts **total elements in `document.blocks`** (containers + leaves). Admitting the first leaf of a new page/slide container requires **atomic `+2` reservation** (`1` container + `1` leaf) within `max_blocks`; a container without at least one admitted child is never emitted.
   - **Whole-Leaf Atomic Admission Formula (Never Split a Leaf String)**:
     - Let `emitted_leaves`, `emitted_blocks`, and `emitted_utf8_bytes` be the counts admitted so far (`0, 0, 0` initially).
     - For the next non-empty candidate leaf `L` (`L_bytes = utf8_len(L.text) >= 1`, on page/slide `k` when paginated):
       - `sep_bytes = 0` if `emitted_leaves == 0` else `1` (accounting for the single `"\n"` separator before `L`).
       - `new_container = 1` if paginated and `p<k>` has not yet been emitted (`page_k.line_count == 0` so far), else `0`.
       - `blocks_needed = new_container + 1` (`+2` for the first leaf on a page/slide; `+1` for subsequent leaves on that page/slide or any non-paginated leaf).
       - `bytes_needed = sep_bytes + L_bytes`.
     - Check budgets in exact order: (1) `emitted_blocks + blocks_needed <= max_blocks`; (2) `emitted_utf8_bytes + bytes_needed <= max_output_bytes`.
     - Candidate leaves are admitted **whole or not at all** — a leaf's text is never sliced mid-string or mid-scalar (for example, candidate leaf `"ABC"` under `max_output_bytes == 2` is rejected whole, leaving `0` emitted leaves and `document.text == ""` rather than `"AB"`), and when rejected on `new_container == 1`, container `p<k>` is not emitted.
2. **Exact `truncate_partial` Immediate-Stop Behavior, `pages[]`, and Reason Merging**:
   - Total page count `N_total` is established by iteratively enumerating the leaf `/Page` nodes of the `/Pages` tree in Phase 4 (or `<p:sldId>` entries in PPTX) — **never** trusting an unverified `/Count` integer alone.
   - Pages (or non-paginated parts/leaves) are processed sequentially (`1..N_total`).
   - When `output_overflow == "refuse"` (**default**): exceeding `max_pages` before starting page `k`, or exceeding `max_blocks` or `max_output_bytes` when admitting the next whole leaf (checked in exact order `max_pages` -> `max_blocks` -> `max_output_bytes`), fails closed immediately with `limit_exceeded`.
   - When `output_overflow == "truncate_partial"` (**opt-in**):
     - **Format-Specific Execution vs Admission Stopping Boundary**:
       1. **Page/Slide Cap (`k > max_pages` in `pdf` and `pptx`)**: Checked **before** decompressing or executing page/slide `k`; pages/slides `max_pages + 1 .. N_total` are **never** decompressed, executed, or inspected (malformed content on unwalked pages `max_pages + 1 .. N_total` never causes refusal).
       2. **Paginated Intra-Page Execution (`pdf` and `pptx`)**: Because PDF line grouping (§4.5) sorts all surviving glyphs across page `k` and PPTX slide summaries (§2.2) count `<p:pic>` elements across slide `k`, **page/slide `k`'s stream decompression and operator/XML execution run to completion for page/slide `k` before candidate leaves on page/slide `k` enter output admission**. Consequently, any stream-filter, operator, glyph-cap, font/CMap, or XML error *within page/slide `k`* fails closed during page/slide `k`'s execution *before* output admission (refusal takes precedence over intra-page `truncate_partial` on the same page/slide `k`). Once page/slide `k` finishes execution cleanly (`image_count`, `unmapped_glyph_count`, and any `uncertain_reading_order` observed on page `k` are finalized; if page/slide `k` produced `0` candidate leaves, it completes normally and advances to `k + 1`), its ordered non-empty candidate leaves `L_1 .. L_m` are admitted sequentially (§5.1). As soon as some `L_j` (`1 <= j <= m`) exceeds `max_blocks` or `max_output_bytes`, `L_j .. L_m` are rejected whole, **and all subsequent pages/slides `k + 1 .. N_total` are never decompressed, executed, or inspected**!
       3. **Streaming Non-Paginated Execution (`xml`, `docx`, `xlsx`, `markdown`, `html`)**: Candidate leaves are admitted incrementally in streaming document order at each leaf boundary (`</w:p>`, `</row>`, `<tag>`/`</tag>`, block end, including pre-materialization row length checking in `xlsx`). As soon as a non-empty candidate leaf exceeds `max_blocks` or `max_output_bytes`, it is rejected whole and **streaming token/part execution stops immediately** without parsing remaining tokens in the current part or decompressing subsequent archive entries!
     - **`pages[]` after `truncate_partial` (`pdf`, `pptx`)**: contains entries **only for pages/slides whose walk began before stopping**:
       - **Page-cap stop (`max_pages`, before starting page `k`, so `k - 1 == max_pages < N_total`)**: `pages[]` has `k - 1` completed entries (`0` entries when `max_pages == 0`); every entry in `pages[]` completed normally (so a completed image-only page `k - 1` still triggers `"image_only_pages"` and its `image_only` gap); `pages_enumerated` records `observed: k - 1, expected: N_total`; and `CoverageFacts.gaps` records `{ "code": "limit_truncated", "scope": { "prefix": "pages" } }`.
       - **Mid-page admission stop (`max_blocks` or `max_output_bytes` rejecting `L_j` on page `k`, `1 <= j <= m`)**: page `k` **is** included as the final entry in `pages[]` with its **admitted** `line_count` (`j - 1`), `utf8_bytes`, and `scalar_count` (and its page-wide `image_count` and `unmapped_glyph_count`); if `j == 1` (`0` admitted lines out of `m >= 1` candidate lines), `p<k>` is omitted from `blocks[]` and page `k` receives `limit_truncated` (never `image_only`, because page `k` had non-empty candidate text lines cut off by budget); pages `k + 1 .. N_total` are omitted from `pages[]`; `pages_enumerated` records `observed: k, expected: N_total`; and `CoverageFacts.gaps` records `{ "code": "limit_truncated", "scope": { "partition": { "page": "<decimal-k>" } } }`.
     - Accumulated `quality.reasons` from all walked pages (including earlier completed pages and `unmapped_glyph_count` / `uncertain_reading_order` finalized on page `k`) are **preserved and merged** with `"limit_truncated"` in strictly ascending ASCII lexicographic order — including when `max_output_bytes == 0`!
3. **Exact Deterministic `CoverageFacts` Core Output**:
   For paginated formats (`pdf`, `pptx`) when `outcome == "ok"`, the pure core computes `{ coverage_state, claims, gaps }`:
   - `coverage_state`: `"complete"` iff `document.quality.status == "complete"`, else `"partial"`.
   - `claims[]` (all `basis: "confirmed"`, `method: "enumerated"`, integer volumes):
     1. Index `0`: `{ "scope": { "prefix": "pages" }, "basis": "confirmed", "method": "enumerated", "volume": { "unit": "pages_enumerated", "observed": len(document.pages), "expected": N_total } }`.
     2. Followed in ascending page order `1..len(document.pages)` by `{ "scope": { "partition": { "page": "<decimal-p>" } }, "basis": "confirmed", "method": "enumerated", "volume": { "unit": "utf8_bytes", "observed": p.utf8_bytes } }` **only for pages with `p.line_count > 0`**.
   - `gaps[]`: page-scoped gaps (`scope: { "partition": { "page": "<decimal-p>" } }`) ordered by ascending `(page_int, code_ascii)` and deduplicated, followed (when `max_pages` stopped before starting page `k <= N_total`) by `{ "code": "limit_truncated", "scope": { "prefix": "pages" } }`. When `gaps` is empty, the `"gaps"` member is omitted from `coverage-attestation/v0` JSON.
4. **Sequential Stage-by-Stage Filter-Chain Execution & Decompression Precedence**:
   - Filter chains (`/Filter [...]`) exceeding `max_filter_chain_length` (default `4`) fail before decoding with `limit_exceeded: max_filter_chain_length`.
   - Stages execute **strictly sequentially `s = 1 .. K`** (retaining at most two stage buffers `<= 2 * max_decoded_stream_bytes`). Every stage `s` charges each decoded byte `d = 1, 2, ...` to **both** `stage_bytes = d` (against `max_decoded_stream_bytes`) and the call-wide `total_decoded_bytes` counter (against `max_total_decoded_bytes`), while checking ratio against **raw encoded slice length `C_0`** (for OOXML ZIP entries, `C_0` is the verified Central Directory `compressed_size`):
     - `T_stream = max_decoded_stream_bytes + 1`
     - `T_total = (max_total_decoded_bytes - total_decoded_before_stage_s) + 1`
     - `T_ratio`: if `C_0 == 0`, `max(1, decompression_ratio_grace_bytes + 1)`; else smallest `d > decompression_ratio_grace_bytes` with `i128(d) > i128(C_0) * i128(max_decompression_ratio)`.
     - Smallest threshold fires first at stage `s` (tie-break: `max_decoded_stream_bytes` -> `max_total_decoded_bytes` -> `max_decompression_ratio`), independent of decoder chunk sizes.
5. **Byte-Identical `Refusal` & Receipt `security_posture` Rules**:
   - `Refusal` carries `{ kind, code }` (plus required `budget` equal to configured `LimitsProfile.budgets[code]` when `kind == "limit_exceeded"`; `observed` is omitted).
   - `receipt.effective_limits_jcs_sha256` is the SHA-256 of the `canonprims` RFC 8785 JCS bytes of the **complete effective `LimitsProfile` object** (`capabilities`, `profile_id`, `revision`, `output_overflow`, `budgets`).
   - `receipt.security_posture` uses three states (`state: "uninspected" | "unencrypted" | "encrypted"`) governed by a complete `(format, outcome, refusal.code, state, handler)` matrix (`receipt.schema.json`):
     - **`format.family == "unknown"`**: `outcome` MUST be `"refused"`, `refusal.code` in `{"max_input_bytes", "unknown_format"}`, and `state == "uninspected"`.
     - **`format.family == "text"`** (`markdown`, `html`, `xml`): `state == "encrypted"` is forbidden; `outcome == "ok"` requires `state == "unencrypted"`; `outcome == "refused"` requires `state == "uninspected"` for `{"max_input_bytes", "format_disabled", "format_not_implemented_in_tree", "invalid_utf8"}` and `state == "unencrypted"` for `{"max_object_depth", "max_blocks", "max_output_bytes"}` (plus `"invalid_xml"` when `format.kind == "xml"`). All PDF/OOXML refusal codes are forbidden on `text`.
     - **`format.family == "ooxml"`** (`docx`, `xlsx`, `pptx`): `outcome == "ok"` requires `state == "unencrypted"`; `outcome == "refused"` requires `state == "uninspected"` for `{"max_input_bytes", "format_disabled", "format_not_implemented_in_tree"}`, `state == "encrypted"` with `handler in {"ooxml-cfb", "zip-crypto"}` (and no PDF revision/password/permissions fields) strictly for `"encrypted_archive"`, `state in {"uninspected", "unencrypted"}` for `"invalid_zip"`, and `state == "unencrypted"` for all post-gate OOXML codes (`{"max_archive_entries", "missing_required_part", "invalid_ooxml_part_name", "max_decoded_stream_bytes", "max_total_decoded_bytes", "max_decompression_ratio", "max_object_depth", "invalid_xml", "max_blocks", "max_output_bytes"}`, plus `"max_pages"` when `format.kind == "pptx"`). All PDF-only refusal codes are forbidden on `ooxml`.
     - **`format.family == "pdf"`** (`pdf`): OOXML/text-only refusal codes (`encrypted_archive`, `invalid_zip`, `max_archive_entries`, `missing_required_part`, `invalid_ooxml_part_name`, `invalid_xml`, `invalid_utf8`, `unknown_format`) are forbidden; `state == "uninspected"` is required on `{"max_input_bytes", "format_disabled", "format_not_implemented_in_tree", "invalid_pdf_header", "max_recovery_scan_bytes", "invalid_pdf_xref"}` (and used if `/Encrypt` itself is syntactically malformed/cyclic before a valid posture is parsed); `"unsupported_security_handler"` requires `state == "encrypted"` with `handler` not in `{"standard", "ooxml-cfb", "zip-crypto"}`; `"unsupported_encryption_revision"` requires `state == "encrypted"` and `handler == "standard"` (`empty_user_password: false` if present); `"password_required"` requires `state == "encrypted"`, `handler == "standard"`, `revision in {2..6}` (if present), and `empty_user_password: false` (if present); and **every** `outcome == "ok"` or post-auth encrypted PDF refusal (including stream/filter/decompression and Phase-5 codes) requires `{ state: "encrypted", handler: "standard", revision: 2..6, empty_user_password: true, permissions_mask: <int> }`.
6. **Strict 5-Phase Refusal Precedence, 1-Based Depth Origins & Global-Visited Iterative Walks**:
   - **Depth Origins (`1`-based everywhere)**: PDF indirect object outermost array/dict container is depth `1` (nested array/dict increments `+1`; `depth > max_object_depth` refuses `limit_exceeded: max_object_depth`); root `/Pages` node is depth `1` (each child `/Pages`/`/Page` step increments `+1` against `max_object_depth`); a page content stream's direct `Do` invocation of a Form XObject is `xobject_depth = 1` (nested Form `Do` increments `+1`; `xobject_depth > max_xobject_depth` refuses `limit_exceeded: max_xobject_depth`); XML/OOXML/HTML root element is depth `1` (§1.4).
   - **Phase 1 (Input Envelope)**: `limit_exceeded: max_input_bytes` on `len(input_bytes)` (`security_posture.state = "uninspected"`).
   - **Phase 2 (Format Dispatch)**: `unsupported: unknown_format | format_disabled | format_not_implemented_in_tree` (`security_posture.state = "uninspected"`).
   - **Phase 3 (Container Framing — Strict Offset 0 & Version Grammar)**:
     - **PDF Header Grammar**: `len(input_bytes) >= 8`, exact ASCII prefix `input_bytes[0:5] == b"%PDF-"` at **byte offset `0`**, `input_bytes[5]` in `{b'1', b'2'}`, `input_bytes[6] == b'.'`, and `input_bytes[7]` in `b'0'..=b'9'` (so `%PDF-1.0`..`%PDF-1.9` and `%PDF-2.0`..`%PDF-2.9` are accepted; `%PDF-0.0`, `%PDF-3.0`, `%PDF-9.9`, or `%PDF-` at offset `> 0` all fail in Phase 3 with `malformed: invalid_pdf_header` and `security_posture.state = "uninspected"`!).
     - **OOXML Framing**: 8-byte OLE/CFB magic (`D0 CF 11 E0 A1 B1 1A E1`) at offset `0` -> `encrypted: encrypted_archive` (`security_posture: { "state": "encrypted", "handler": "ooxml-cfb" }`); otherwise invalid ZIP central directory -> `malformed: invalid_zip`.
     - **Text / Markdown / HTML / XML**: invalid UTF-8 -> `malformed: invalid_utf8`.
   - **Phase 4 (Index, Security Gate & Global-Visited `/Pages` Enumeration)**:
     - PDF: visited xref offset repeat -> `malformed: cyclic_object_graph`; broken-xref single linear pass > `max_recovery_scan_bytes` -> `limit_exceeded: max_recovery_scan_bytes`; registered objects > `max_objects` -> `limit_exceeded: max_objects`; invalid xref -> `malformed: invalid_pdf_xref`.
     - PDF Security Dictionary (in order): non-`/Standard` `/Filter` -> `unsupported: unsupported_security_handler`; `/R` outside `{2..6}` or `/V` outside `{1,2,4,5}` -> `encrypted: unsupported_encryption_revision`; malformed/inconsistent `/V`/`/R`/`/Length`/`/O`/`/U`/`/OE`/`/UE`/`/Perms`/`/CF` -> `malformed: invalid_pdf_object`; user-password-only auth against `""` fails -> `encrypted: password_required`.
     - PDF `/Pages` Enumeration: iterative DFS tracking both active ancestors and a **global visited-node set** across `/Pages` and `/Page` indirect refs (any revisit -> `malformed: cyclic_object_graph`; depth > `max_object_depth` -> `limit_exceeded: max_object_depth`).
     - OOXML: any ZIP entry encrypted bit `0` set -> `encrypted: encrypted_archive`; total ZIP entries > `max_archive_entries` -> `limit_exceeded: max_archive_entries`; missing `[Content_Types].xml` or format main/rels part -> `malformed: missing_required_part`; escaping/overlong part or sheet name -> `malformed: invalid_ooxml_part_name`.
   - **Phase 5 (Ordered Document Walk, pages/parts `1..N_total`)**:
     - `max_content_operators` and `max_positioned_glyphs` are **single call-wide monotonic counters** across all pages and invoked Form XObjects.
     - Per-page/part order: iterative object/XObject cycle & depth check (`malformed: cyclic_object_graph` -> `limit_exceeded: max_object_depth` -> `limit_exceeded: max_xobject_depth`) -> page budget (`limit_exceeded: max_pages` under `"refuse"`, or immediate stop under `"truncate_partial"`) -> filter chain length (`limit_exceeded: max_filter_chain_length`) & sequential stage decompression (§5.4) -> content/font/XML execution (`unsupported: unsupported_pdf_writing_mode` -> `limit_exceeded: max_content_operators` -> `limit_exceeded: max_positioned_glyphs` -> `malformed: invalid_pdf_object | invalid_cmap | invalid_xml | coordinate_overflow`) -> whole-leaf output admission (`limit_exceeded: max_blocks` -> `limit_exceeded: max_output_bytes` under `"refuse"`, or immediate stop under `"truncate_partial"`).
