#!/usr/bin/env python3
"""Validate contract: docprims-extraction/v0 schemas, inventory, cross-artifact tie-outs, fixed-point geometry/rotation/admission vectors, and negative controls."""

from __future__ import annotations

import bisect
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
BASE = REPO / "schemas/docprims-extraction/v0"
EXAMPLES = BASE / "examples"
GONEAT = shutil.which("goneat") or str(Path.home() / ".local/bin/goneat")
CRUCIBLE_COV_SCHEMA = Path(
    os.environ.get(
        "DOCPRIMS_CRUCIBLE_COVERAGE_SCHEMA",
        str(REPO.parent / "crucible/schemas/coverage-attestation/v0/coverage-attestation.schema.json"),
    )
)

SCALE = 1_000_000
TRIM_WS = " \t\n"

SCHEMA_NEG_CONTROLS = 0
SEMANTIC_NEG_CONTROLS = 0

EXPECTED_EXAMPLE_FILES = (
    "default-limits.json",
    "ex1-two-page-multibyte.coverage.json",
    "ex1-two-page-multibyte.document.json",
    "ex1-two-page-multibyte.receipt.json",
    "ex2-two-page-all-scanned.coverage.json",
    "ex2-two-page-all-scanned.document.json",
    "ex2-two-page-all-scanned.receipt.json",
    "ex3a-cap50-refuse.limits.json",
    "ex3a-cap50-refuse.receipt.json",
    "ex3b-cap50-truncate.coverage.json",
    "ex3b-cap50-truncate.document.json",
    "ex3b-cap50-truncate.limits.json",
    "ex3b-cap50-truncate.receipt.json",
    "ex4-early-input-refusal.limits.json",
    "ex4-early-input-refusal.receipt.json",
    "ex5-cap0-combined-reasons.coverage.json",
    "ex5-cap0-combined-reasons.document.json",
    "ex5-cap0-combined-reasons.limits.json",
    "ex5-cap0-combined-reasons.receipt.json",
    "ex6-xlsx-sparse-rows.document.json",
    "ex6-xlsx-sparse-rows.receipt.json",
    "ex7-maxpages1-image-page1.coverage.json",
    "ex7-maxpages1-image-page1.document.json",
    "ex7-maxpages1-image-page1.limits.json",
    "ex7-maxpages1-image-page1.receipt.json",
    "ex8-maxpages0-truncate.coverage.json",
    "ex8-maxpages0-truncate.document.json",
    "ex8-maxpages0-truncate.limits.json",
    "ex8-maxpages0-truncate.receipt.json",
)

FORMAT_ALLOWED_KINDS: dict[str, tuple[set[str], set[str]]] = {
    "pdf": ({"pdf:page"}, {"pdf:line"}),
    "pptx": ({"pptx:slide"}, {"pptx:paragraph"}),
    "docx": (set(), {"docx:paragraph"}),
    "xlsx": (set(), {"xlsx:row"}),
    "markdown": (
        set(),
        {"markdown:heading", "markdown:paragraph", "markdown:list_item", "markdown:code"},
    ),
    "html": (
        set(),
        {"html:heading", "html:paragraph", "html:list_item", "html:code", "html:blockquote"},
    ),
    "xml": (set(), {"xml:text"}),
}


class ControlFailure(AssertionError):
    pass


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise ControlFailure(msg)


def is_exact_int(val: object) -> bool:
    return type(val) is int


def check_allowed_scalars(s: str, label: str, forbid_tab_lf: bool = False) -> None:
    for ch in s:
        cp = ord(ch)
        ok = (
            cp in (0x09, 0x0A)
            or (0x20 <= cp <= 0xD7FF)
            or (0xE000 <= cp <= 0xFFFD)
            or (0x10000 <= cp <= 0x10FFFF)
        ) and not (0x7F <= cp <= 0x9F)
        require(ok, f"{label}: forbidden scalar U+{cp:04X}")
        if forbid_tab_lf:
            require(cp not in (0x09, 0x0A), f"{label}: cell contains unnormalized tab/LF U+{cp:04X}")


def filter_hygiene(raw: str) -> str:
    norm = raw.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for ch in norm:
        cp = ord(ch)
        if (
            cp in (0x09, 0x0A)
            or (0x20 <= cp <= 0xD7FF)
            or (0xE000 <= cp <= 0xFFFD)
            or (0x10000 <= cp <= 0x10FFFF)
        ) and not (0x7F <= cp <= 0x9F):
            out.append(ch)
    return "".join(out)


def unique_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in pairs:
        require(k not in out, f"duplicate JSON member: {k}")
        out[k] = v
    return out


def read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_bytes(), object_pairs_hook=unique_members)


def goneat_validate_schema(schema_path: Path) -> None:
    subprocess.run(
        [GONEAT, "schema", "validate-schema", str(schema_path)],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def goneat_validate_data(schema_path: Path, data_path: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [
            GONEAT,
            "validate",
            "data",
            "--schema-file",
            str(schema_path),
            "--ref-dir",
            str(BASE),
            "--data",
            str(data_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def assert_valid(schema_path: Path, data_path: Path) -> None:
    res = goneat_validate_data(schema_path, data_path)
    if res.returncode != 0:
        raise ControlFailure(
            f"expected valid: {data_path.name} against {schema_path.name}\n"
            f"stdout: {res.stdout.decode()}\nstderr: {res.stderr.decode()}"
        )


def assert_invalid_schema_obj(schema_path: Path, obj: object, label: str) -> None:
    global SCHEMA_NEG_CONTROLS
    SCHEMA_NEG_CONTROLS += 1
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=True) as tmp:
        json.dump(obj, tmp, ensure_ascii=False)
        tmp.flush()
        res = goneat_validate_data(schema_path, Path(tmp.name))
        if res.returncode == 0:
            raise ControlFailure(f"schema negative control unexpectedly passed ({label})")


def assert_semantic_failure(fn, label: str) -> None:
    global SEMANTIC_NEG_CONTROLS
    SEMANTIC_NEG_CONTROLS += 1
    try:
        fn()
    except ControlFailure:
        return
    raise ControlFailure(f"semantic negative control unexpectedly passed ({label})")


def jcs_hex_via_goneat(data_path: Path) -> str:
    res = subprocess.run(
        [GONEAT, "canon", "jcs", str(data_path)],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return hashlib.sha256(res.stdout).hexdigest()


def jcs_digest_via_goneat(data_path: Path) -> str:
    return "sha256:" + jcs_hex_via_goneat(data_path)


def round_div(num: int, den: int) -> int:
    assert den > 0
    if num >= 0:
        return (num + den // 2) // den
    return -((-num + den // 2) // den)


def mat_mul(
    m1: tuple[int, int, int, int, int, int], m2: tuple[int, int, int, int, int, int]
) -> tuple[int, int, int, int, int, int]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        round_div(a1 * a2 + b1 * c2, SCALE),
        round_div(a1 * b2 + b1 * d2, SCALE),
        round_div(c1 * a2 + d1 * c2, SCALE),
        round_div(c1 * b2 + d1 * d2, SCALE),
        round_div(e1 * a2 + f1 * c2, SCALE) + e2,
        round_div(e1 * b2 + f1 * d2, SCALE) + f2,
    )


def transform_pt(x_upt: int, y_upt: int, m: tuple[int, int, int, int, int, int]) -> tuple[int, int]:
    a, b, c, d, e, f = m
    return (
        round_div(x_upt * a + y_upt * c, SCALE) + e,
        round_div(x_upt * b + y_upt * d, SCALE) + f,
    )


def apply_user_unit(
    raw_box_upt: tuple[int, int, int, int], user_unit_scaled: int
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int, int, int]]:
    require(0 < user_unit_scaled <= 75_000_000, f"invalid /UserUnit scaled={user_unit_scaled}")
    scaled_box = tuple(round_div(c * user_unit_scaled, SCALE) for c in raw_box_upt)
    ctm_0 = (user_unit_scaled, 0, 0, user_unit_scaled, 0, 0)
    return scaled_box, ctm_0  # type: ignore[return-value]


def map_user_to_page_upt(
    ux: int, uy: int, box: tuple[int, int, int, int], rotate_deg: int
) -> tuple[int, int, int, int]:
    bx0, by0, bx1, by1 = box
    require(bx0 < bx1 and by0 < by1, "invalid visible box")
    w_raw = bx1 - bx0
    h_raw = by1 - by0
    require(round_div(w_raw, 1000) >= 1 and round_div(h_raw, 1000) >= 1, "sub-millipoint page box")
    if rotate_deg == 0:
        return ux - bx0, by1 - uy, w_raw, h_raw
    if rotate_deg == 90:
        return uy - by0, ux - bx0, h_raw, w_raw
    if rotate_deg == 180:
        return bx1 - ux, uy - by0, w_raw, h_raw
    if rotate_deg == 270:
        return by1 - uy, bx1 - ux, h_raw, w_raw
    raise ControlFailure(f"invalid rotation {rotate_deg}")


def compute_glyph_and_tj_advance_upt(
    w_scaled: int,
    m_font_norm: tuple[int, int, int, int, int, int],
    tfs_upt: int,
    th_pct_scaled: int,
    tc_upt: int,
    word_space_upt: int,
    tj_adj_scaled: int,
) -> tuple[tuple[int, int], tuple[int, int]]:
    w_em = round_div(w_scaled, 1000)
    fn_a, fn_b, _, _, _, _ = m_font_norm
    w_font_x = round_div(w_em * fn_a, SCALE)
    w_font_y = round_div(w_em * fn_b, SCALE)
    tx_upt = round_div((round_div(w_font_x * tfs_upt, SCALE) + tc_upt + word_space_upt) * th_pct_scaled, 100 * SCALE)
    ty_upt = round_div(w_font_y * tfs_upt, SCALE)
    # TJ adjustment is in unscaled text space (1/1000 Tfs), independent of FontMatrix!
    tx_adj_upt = round_div(round_div(-tj_adj_scaled * tfs_upt, 1000 * SCALE) * th_pct_scaled, 100 * SCALE)
    return (tx_upt, ty_upt), (tx_adj_upt, 0)


def check_pdf_header(raw: bytes) -> str:
    require(
        len(raw) >= 8
        and raw[:5] == b"%PDF-"
        and raw[5:6] in (b"1", b"2")
        and raw[6:7] == b"."
        and b"0" <= raw[7:8] <= b"9",
        f"malformed: invalid_pdf_header ({raw[:12]!r})",
    )
    return raw[5:8].decode("ascii")


def check_glyph_expansion_bound(scalars: str, component_count: int = 1, is_cmap: bool = True) -> None:
    err = "malformed: invalid_cmap" if is_cmap else "malformed: invalid_pdf_object"
    require(component_count <= 32 and len(scalars) <= 32, f"{err} (components={component_count}, scalars={len(scalars)})")


def assemble_line_with_space_midpoints(
    items: list[tuple[int, int, int, int, str]],
    space_boxes: list[tuple[int, int]],
) -> str:
    """Items: (x0_mpt, x1_mpt, font_size_mpt, seq, scalars); space_boxes: (x0_mpt, x1_mpt)."""
    ordered = sorted(items, key=lambda it: (it[0], it[3]))
    mids_2x = sorted(w0 + w1 for w0, w1 in space_boxes)
    out: list[str] = []
    sp_cursor = 0
    for idx, item in enumerate(ordered):
        if idx > 0:
            prev = ordered[idx - 1]
            a_x1, a_fs, a_txt = prev[1], prev[2], prev[4]
            b_x0, b_fs, b_txt = item[0], item[2], item[4]
            if not (a_txt[-1] in (" ", "\t") or b_txt[0] in (" ", "\t")):
                gap_thresh = max(500, (min(a_fs, b_fs) * 180) // 1000)
                need_space = (b_x0 - a_x1) >= gap_thresh
                if not need_space and mids_2x:
                    lo = 2 * a_x1
                    hi = 2 * b_x0
                    sp_cursor = bisect.bisect_left(mids_2x, lo, sp_cursor)
                    if sp_cursor < len(mids_2x) and mids_2x[sp_cursor] <= hi:
                        need_space = True
                if need_space:
                    out.append(" ")
        out.append(item[4])
    return "".join(out).strip(" \t")


def parse_col_1based(cell_ref: str) -> int:
    m = re.match(r"^([A-Z]+)[0-9]+$", cell_ref)
    require(m is not None, f"malformed: invalid_xml bad cell ref {cell_ref!r}")
    col = 0
    for ch in m.group(1):  # type: ignore[union-attr]
        col = col * 26 + (ord(ch) - ord("A") + 1)
    require(1 <= col <= 16384, f"malformed: invalid_xml column out of range {col}")
    return col


def decode_xlsx_row_xml(row_xml: str, shared_strings: list[str] | None = None) -> list[str] | None:
    root = ET.fromstring(row_xml)
    prev_col = 0
    by_col: dict[int, str] = {}
    for c_el in root.findall("c"):
        ref = c_el.get("r")
        col = parse_col_1based(ref) if ref is not None else prev_col + 1
        require(col > prev_col, f"malformed: invalid_xml duplicate or non-increasing column {col} after {prev_col}")
        prev_col = col
        ctype = c_el.get("t", "n")
        raw_val = ""
        if ctype == "inlineStr":
            is_el = c_el.find("is")
            if is_el is not None:
                parts: list[str] = []
                for child in is_el:
                    if child.tag == "rPh":
                        continue
                    if child.tag == "t":
                        parts.append(child.text or "")
                    else:
                        for t_desc in child.iter("t"):
                            parts.append(t_desc.text or "")
                raw_val = "".join(parts)
        elif ctype == "s":
            v_el = c_el.find("v")
            idx = int((v_el.text or "").strip()) if v_el is not None else -1
            require(
                shared_strings is not None and 0 <= idx < len(shared_strings),
                f"malformed: invalid_xml out-of-range shared string {idx}",
            )
            raw_val = shared_strings[idx]  # type: ignore[index]
        elif ctype == "b":
            v_el = c_el.find("v")
            v_txt = (v_el.text or "") if v_el is not None else ""
            low = v_txt.strip().lower()
            raw_val = "TRUE" if low in ("1", "true") else ("FALSE" if low in ("0", "false") else v_txt)
        else:
            v_el = c_el.find("v")
            raw_val = (v_el.text or "") if v_el is not None else ""
        cleaned = filter_hygiene(raw_val).replace("\t", " ").replace("\n", " ")
        by_col[col] = cleaned

    non_empty_cols = [col for col, val in by_col.items() if val.strip(TRIM_WS) != ""]
    if not non_empty_cols:
        return None
    c_last = max(non_empty_cols)
    return [by_col.get(col, "") for col in range(1, c_last + 1)]


def simulate_atomic_admission(
    candidates: list[tuple[int | None, str]],
    *,
    paginated: bool,
    max_blocks: int,
    max_output_bytes: int,
    overflow_policy: str,
) -> tuple[str, int, list[str], int]:
    """Candidates: list of (page_1based_or_None, leaf_text_or_BOOM_sentinel). Returns (text, block_count, reasons, inspected_count)."""
    emitted_leaves: list[str] = []
    emitted_containers: set[int] = set()
    emitted_blocks = 0
    emitted_bytes = 0
    reasons: list[str] = []
    inspected = 0
    for page_num, leaf_text in candidates:
        inspected += 1
        require(leaf_text != "__MALFORMED_SUFFIX__", "executed uninspected suffix past truncate_partial stop")
        l_bytes = len(leaf_text.encode("utf-8"))
        sep_bytes = 0 if not emitted_leaves else 1
        new_container = 1 if (paginated and page_num is not None and page_num not in emitted_containers) else 0
        blocks_needed = new_container + 1
        bytes_needed = sep_bytes + l_bytes
        if emitted_blocks + blocks_needed > max_blocks:
            if overflow_policy == "refuse":
                raise ControlFailure("limit_exceeded: max_blocks")
            reasons.append("limit_truncated")
            break
        if emitted_bytes + bytes_needed > max_output_bytes:
            if overflow_policy == "refuse":
                raise ControlFailure("limit_exceeded: max_output_bytes")
            reasons.append("limit_truncated")
            break
        if new_container == 1 and page_num is not None:
            emitted_containers.add(page_num)
        emitted_leaves.append(leaf_text)
        emitted_blocks += blocks_needed
        emitted_bytes += bytes_needed
    return "\n".join(emitted_leaves), emitted_blocks, sorted(set(reasons)), inspected


def verify_fixed_point_geometry_vectors() -> None:
    # 1. Signed half-away-from-zero boundary checks
    require(round_div(500, 1000) == 1, "round_div +0.5 must round to +1")
    require(round_div(-500, 1000) == -1, "round_div -0.5 must round to -1")
    require(round_div(499, 1000) == 0, "round_div +0.499 must round to 0")
    require(round_div(-499, 1000) == 0, "round_div -0.499 must round to 0")

    # 2. Discriminating vector: sum-before-round vs per-product-round
    m_disc = (400_000, 0, 400_000, 0, 499, 0)
    x_upt, _ = transform_pt(1, 1, m_disc)
    require(x_upt == 500 and round_div(x_upt, 1000) == 1, "sum-before-round discriminating vector failed")

    # 3. Non-identity CTM association discriminator: (M_glyph x Tm) x CTM vs M_glyph x (Tm x CTM)
    m_glyph = (12_000_000, 0, 0, 12_000_000, 0, 0)
    tm = (400_000, 0, 0, 400_000, 0, 0)
    ctm = (400_001, 0, 0, 400_001, 0, 0)
    trm_left = mat_mul(mat_mul(m_glyph, tm), ctm)
    trm_right = mat_mul(m_glyph, mat_mul(tm, ctm))
    require(trm_left[0] == 1_920_005 and trm_right[0] == 1_920_000, "non-identity association discriminator failed")

    # 4. Fractional font metric, rotated/scaled Type3 FontMatrix glyph advance vs independent text-space TJ adjustment
    m_font_type3 = (2_000_000, 1_000_000, -1_000_000, 2_000_000, 0, 0)  # FontMatrix [0.002, 0.001, -0.001, 0.002, 0, 0]
    glyph_adv, tj_adv = compute_glyph_and_tj_advance_upt(
        w_scaled=500_250_000,
        m_font_norm=m_font_type3,
        tfs_upt=12_000_000,
        th_pct_scaled=100_000_000,
        tc_upt=0,
        word_space_upt=0,
        tj_adj_scaled=500_000_000,
    )
    require(glyph_adv == (12_006_000, 6_003_000), f"Type3 rotated glyph advance mismatch: {glyph_adv}")
    require(tj_adv == (-6_000_000, 0), f"Type3 TJ text-space adjustment must be (-6pt, 0pt), got {tj_adv}")

    # 5. /UserUnit scaling vector (612 x 792 with /UserUnit 2 -> 1224pt x 1584pt = 1224000 x 1584000 mpt)
    scaled_box, ctm_u2 = apply_user_unit((0, 0, 612_000_000, 792_000_000), 2_000_000)
    ux_u2, uy_u2 = transform_pt(72_000_000, 720_000_000, ctm_u2)
    px_u2, py_u2, w_u2, h_u2 = map_user_to_page_upt(ux_u2, uy_u2, scaled_box, 0)
    require(
        (round_div(px_u2, 1000), round_div(py_u2, 1000), round_div(w_u2, 1000), round_div(h_u2, 1000))
        == (144_000, 144_000, 1_224_000, 1_584_000),
        "non-default /UserUnit=2 scaling vector failed",
    )
    assert_semantic_failure(lambda: apply_user_unit((0, 0, 612_000_000, 792_000_000), 0), "/UserUnit 0 rejected")
    assert_semantic_failure(
        lambda: apply_user_unit((0, 0, 612_000_000, 792_000_000), 75_000_001), "/UserUnit > 75000 rejected"
    )

    # 6. Clockwise /Rotate 0/90/180/270 handedness & non-zero CropBox origin vectors
    letter = (0, 0, 612_000_000, 792_000_000)
    corners = [(72_000_000, 718_000_000), (96_000_000, 718_000_000), (72_000_000, 728_000_000), (96_000_000, 728_000_000)]
    pts90 = [map_user_to_page_upt(x, y, letter, 90) for x, y in corners]
    bbox90 = [
        round_div(min(p[0] for p in pts90), 1000),
        round_div(min(p[1] for p in pts90), 1000),
        round_div(max(p[0] for p in pts90), 1000),
        round_div(max(p[1] for p in pts90), 1000),
    ]
    require(bbox90 == [718_000, 72_000, 728_000, 96_000], f"R90 clockwise bbox mismatch: {bbox90}")
    pts270 = [map_user_to_page_upt(x, y, letter, 270) for x, y in corners]
    bbox270 = [
        round_div(min(p[0] for p in pts270), 1000),
        round_div(min(p[1] for p in pts270), 1000),
        round_div(max(p[0] for p in pts270), 1000),
        round_div(max(p[1] for p in pts270), 1000),
    ]
    require(bbox270 == [64_000, 516_000, 74_000, 540_000], f"R270 clockwise bbox mismatch: {bbox270}")

    crop = (10_000_000, 20_000_000, 210_000_000, 320_000_000)
    for rot in (0, 90, 180, 270):
        c_pts = [
            map_user_to_page_upt(10_000_000, 20_000_000, crop, rot),
            map_user_to_page_upt(210_000_000, 20_000_000, crop, rot),
            map_user_to_page_upt(10_000_000, 320_000_000, crop, rot),
            map_user_to_page_upt(210_000_000, 320_000_000, crop, rot),
        ]
        w_exp, h_exp = c_pts[0][2], c_pts[0][3]
        require(
            {p[0] for p in c_pts} == {0, w_exp} and {p[1] for p in c_pts} == {0, h_exp},
            f"CropBox corner mapping failed for rot={rot}",
        )

    assert_semantic_failure(
        lambda: map_user_to_page_upt(0, 0, (0, 0, 499, 10_000_000), 0),
        "sub-millipoint page width",
    )

    # 7. Strict PDF header version grammar (%PDF-1.[0-9] and %PDF-2.[0-9] at offset 0 only)
    require(check_pdf_header(b"%PDF-1.7\n") == "1.7", "PDF 1.7 header must pass")
    require(check_pdf_header(b"%PDF-2.0\r\n") == "2.0", "PDF 2.0 header must pass")
    for bad_hdr in (b"%PDF-0.0\n", b"%PDF-3.0\n", b"%PDF-9.9\n", b"   %PDF-1.7\n", b"%PDF-1."):
        assert_semantic_failure(lambda h=bad_hdr: check_pdf_header(h), f"disallowed PDF header {bad_hdr!r}")

    # 8. Universal <= 32 scalar-per-glyph expansion bound across CMaps and simple-font glyph names
    check_glyph_expansion_bound("a" * 32, component_count=32, is_cmap=False)
    assert_semantic_failure(
        lambda: check_glyph_expansion_bound("a" * 33, component_count=1, is_cmap=True),
        "CMap > 32 scalars rejected",
    )
    assert_semantic_failure(
        lambda: check_glyph_expansion_bound("a" * 33, component_count=33, is_cmap=False),
        "simple-font glyph name > 32 components/scalars rejected",
    )

    # 9. Zero-width combining mark + explicit space midpoint sweep ("e" + U+0301 + " " + "n" -> "e\u0301 n")
    assembled = assemble_line_with_space_midpoints(
        items=[
            (90_000, 96_000, 12_000, 0, "e"),
            (96_000, 96_000, 12_000, 1, "\u0301"),
            (102_000, 108_000, 12_000, 3, "n"),
        ],
        space_boxes=[(96_000, 102_000)],
    )
    require(assembled == "e\u0301 n", f"combining mark + explicit space assembly mismatch: {assembled!r}")

    # 10. XLSX rich inline string (<is><r><t>) + duplicate/non-increasing column coordinate refusals
    rich_row = decode_xlsx_row_xml(
        '<row r="4">'
        '<c r="A4" t="inlineStr"><is><r><t>Note </t></r><rPh><t>skip</t></rPh><r><t>riche</t></r></is></c>'
        '<c r="B4" t="b"><v>1</v></c>'
        '<c r="C4" t="inlineStr"><is><t>   </t></is></c>'
        "</row>"
    )
    require(rich_row == ["Note riche", "TRUE"], f"XLSX rich inline string decode mismatch: {rich_row}")
    assert_semantic_failure(
        lambda: decode_xlsx_row_xml('<row r="1"><c r="B1"><v>1</v></c><c r="B1"><v>2</v></c></row>'),
        "XLSX duplicate cell coordinate B1 rejected",
    )
    assert_semantic_failure(
        lambda: decode_xlsx_row_xml('<row r="1"><c r="C1"><v>1</v></c><c r="A1"><v>2</v></c></row>'),
        "XLSX decreasing cell coordinate C1->A1 rejected",
    )
    assert_semantic_failure(
        lambda: decode_xlsx_row_xml('<row r="1"><c r="XFE1"><v>1</v></c></row>'),
        "XLSX column XFE (16385 > 16384) rejected",
    )

    # 11. Whole-leaf atomic admission, separator accounting, container +2 reservation, and immediate stop
    txt_abc, blks_abc, rsn_abc, insp_abc = simulate_atomic_admission(
        [(1, "ABC"), (1, "__MALFORMED_SUFFIX__")],
        paginated=True,
        max_blocks=10,
        max_output_bytes=2,
        overflow_policy="truncate_partial",
    )
    require(
        (txt_abc, blks_abc, rsn_abc, insp_abc) == ("", 0, ["limit_truncated"], 1),
        "whole-leaf rejection and immediate-stop boundary failed",
    )
    txt_sep, blks_sep, rsn_sep, _ = simulate_atomic_admission(
        [(None, "AB"), (None, "CD")],
        paginated=False,
        max_blocks=10,
        max_output_bytes=4,  # "AB" (2) + "\n" (1) + "CD" (2) = 5 > 4
        overflow_policy="truncate_partial",
    )
    require((txt_sep, blks_sep, rsn_sep) == ("AB", 1, ["limit_truncated"]), "separator byte accounting failed")
    txt_cnt, blks_cnt, rsn_cnt, _ = simulate_atomic_admission(
        [(1, "A")],
        paginated=True,
        max_blocks=1,  # p1 + b0 requires +2 blocks
        max_output_bytes=100,
        overflow_policy="truncate_partial",
    )
    require((txt_cnt, blks_cnt, rsn_cnt) == ("", 0, ["limit_truncated"]), "paginated +2 container reservation failed")


def check_bbox(bbox: list[int], label: str) -> None:
    require(len(bbox) == 4, f"{label}: bbox length != 4")
    require(all(is_exact_int(v) for v in bbox), f"{label}: non-integer bbox {bbox}")
    require(bbox[0] <= bbox[2] and bbox[1] <= bbox[3], f"{label}: inverted bbox {bbox}")


def check_document_invariants(
    doc: dict[str, object],
    expected_format_kind: str,
    label: str,
    *,
    cutoff_cause: str = "none",
) -> None:
    require(cutoff_cause in ("none", "max_pages", "mid_page"), f"{label}: bad cutoff_cause {cutoff_cause}")
    require(expected_format_kind in FORMAT_ALLOWED_KINDS, f"{label}: unsupported format kind {expected_format_kind}")
    allowed_containers, allowed_leaves = FORMAT_ALLOWED_KINDS[expected_format_kind]

    quality: dict[str, object] = doc["quality"]  # type: ignore[assignment]
    reasons: list[str] = quality["reasons"]  # type: ignore[assignment]
    require(reasons == sorted(reasons), f"{label}: quality.reasons not in ascending ASCII order: {reasons}")

    if "limit_truncated" not in reasons:
        require(cutoff_cause == "none", f"{label}: non-truncated document given cutoff_cause={cutoff_cause}")
    else:
        require(cutoff_cause in ("max_pages", "mid_page"), f"{label}: truncated document missing cutoff_cause")

    paginated = expected_format_kind in ("pdf", "pptx")
    if paginated:
        require("pages" in doc, f"{label}: paginated format requires pages[]")
    else:
        require("pages" not in doc, f"{label}: non-paginated format must omit pages[]")

    text_str: str = doc["text"]  # type: ignore[assignment]
    text_bytes = text_str.encode("utf-8")
    check_allowed_scalars(text_str, label)

    pages_by_num: dict[int, dict[str, int]] = {}
    if paginated:
        pages_list: list[dict[str, int]] = doc["pages"]  # type: ignore[assignment]
        for idx, p in enumerate(pages_list, start=1):
            require(p["page"] == idx, f"{label}: non-sequential page {p['page']}")
            pages_by_num[idx] = p

    blocks: list[dict[str, object]] = doc["blocks"]  # type: ignore[assignment]
    seen_ids: set[str] = set()
    containers: dict[str, dict[str, object]] = {}
    leaves: list[dict[str, object]] = []
    parent_to_children: dict[str, list[str]] = {}
    current_open_container: str | None = None
    last_container_page = 0

    for blk in blocks:
        bid = str(blk["id"])
        bkind = str(blk["kind"])
        require(bid not in seen_ids, f"{label}: duplicate block id {bid}")
        seen_ids.add(bid)

        loc: dict[str, object] = blk["loc"]  # type: ignore[assignment]
        if "part" in loc:
            part_bytes = len(str(loc["part"]).encode("utf-8"))
            require(1 <= part_bytes <= 512, f"{label}:{bid}: loc.part UTF-8 bytes {part_bytes} > 512")
        if "sheet_name" in loc:
            sname_bytes = len(str(loc["sheet_name"]).encode("utf-8"))
            require(1 <= sname_bytes <= 256, f"{label}:{bid}: loc.sheet_name UTF-8 bytes {sname_bytes} > 256")
        if loc["kind"] == "pdf:locator":
            check_bbox(loc["bbox_mpt"], f"{label}:{bid}")  # type: ignore[arg-type]

        if "children" in blk:
            require(bkind in allowed_containers, f"{label}:{bid}: container kind {bkind} forbidden for {expected_format_kind}")
            pnum = int(bid[1:])
            require(pnum in pages_by_num, f"{label}:{bid}: container page {pnum} missing from pages[]")
            require(pnum > last_container_page, f"{label}:{bid}: containers not in strictly increasing page order")
            last_container_page = pnum
            current_open_container = bid
            containers[bid] = blk
            parent_to_children[bid] = []
            if bkind == "pdf:page":
                require(loc["page"] == pnum, f"{label}:{bid}: loc.page {loc['page']} != {pnum}")
            elif bkind == "pptx:slide":
                require(loc["slide"] == pnum, f"{label}:{bid}: loc.slide {loc['slide']} != {pnum}")
        else:
            require(bkind in allowed_leaves, f"{label}:{bid}: leaf kind {bkind} forbidden for {expected_format_kind}")
            leaves.append(blk)
            if paginated:
                pid = str(blk["parent"])
                require(
                    pid == current_open_container,
                    f"{label}:{bid}: non-preorder leaf placement (parent {pid}, current container {current_open_container})",
                )
                parent_to_children[pid].append(bid)
                pnum = int(pid[1:])
                if bkind == "pdf:line":
                    require(loc["page"] == pnum, f"{label}:{bid}: loc.page {loc['page']} != parent {pid}")
                elif bkind == "pptx:paragraph":
                    require(loc["slide"] == pnum, f"{label}:{bid}: loc.slide {loc['slide']} != parent {pid}")

            if bkind == "xlsx:row":
                cells: list[str] = blk["cells"]  # type: ignore[assignment]
                for c_idx, cell_val in enumerate(cells):
                    check_allowed_scalars(cell_val, f"{label}:{bid}:cell[{c_idx}]", forbid_tab_lf=True)
                require(
                    any(c.strip(TRIM_WS) != "" for c in cells),
                    f"{label}:{bid}: xlsx:row has zero non-whitespace cells",
                )
                require(
                    cells[-1].strip(TRIM_WS) != "",
                    f"{label}:{bid}: xlsx:row retained trailing empty cell",
                )
                require(
                    blk["text"] == "\t".join(cells),
                    f"{label}:{bid}: xlsx:row text != tab-joined cells",
                )

    cursor = 0
    for idx, leaf in enumerate(leaves):
        require(str(leaf["id"]) == f"b{idx}", f"{label}: non-monotonic leaf id {leaf['id']}")
        leaf_bytes = str(leaf["text"]).encode("utf-8")
        rng: dict[str, int] = leaf["doc_text_range"]  # type: ignore[assignment]
        expected_start = 0 if idx == 0 else cursor + 1
        expected_end = expected_start + len(leaf_bytes)
        require(
            rng["start_byte"] == expected_start and rng["end_byte"] == expected_end,
            f"{label}: non-cumulative leaf range on {leaf['id']}: got {rng}, expected {expected_start}..{expected_end}",
        )
        if idx > 0:
            require(text_bytes[cursor : cursor + 1] == b"\n", f"{label}: missing LF separator before {leaf['id']}")
        require(text_bytes[expected_start:expected_end] == leaf_bytes, f"{label}: leaf slice mismatch on {leaf['id']}")
        cursor = expected_end

    if not leaves:
        require(len(text_bytes) == 0, f"{label}: non-empty text with zero leaves")
    else:
        require(cursor == len(text_bytes), f"{label}: trailing bytes after last leaf ({cursor} != {len(text_bytes)})")

    leaf_by_id = {str(b["id"]): b for b in leaves}
    for cid, cblk in containers.items():
        declared_children: list[str] = cblk["children"]  # type: ignore[assignment]
        require(declared_children == parent_to_children[cid], f"{label}: container {cid} children mismatch")
        first_leaf = leaf_by_id[declared_children[0]]
        last_leaf = leaf_by_id[declared_children[-1]]
        crng: dict[str, int] = cblk["doc_text_range"]  # type: ignore[assignment]
        require(
            crng["start_byte"] == first_leaf["doc_text_range"]["start_byte"]  # type: ignore[index]
            and crng["end_byte"] == last_leaf["doc_text_range"]["end_byte"],  # type: ignore[index]
            f"{label}: container {cid} span does not match first..last child",
        )
        if cblk["kind"] == "pdf:page":
            child_boxes = [leaf_by_id[ch]["loc"]["bbox_mpt"] for ch in declared_children]  # type: ignore[index]
            expected_union = [
                min(b[0] for b in child_boxes),
                min(b[1] for b in child_boxes),
                max(b[2] for b in child_boxes),
                max(b[3] for b in child_boxes),
            ]
            require(
                cblk["loc"]["bbox_mpt"] == expected_union,  # type: ignore[index]
                f"{label}: container {cid} bbox {cblk['loc']['bbox_mpt']} != child union {expected_union}",  # type: ignore[index]
            )

    if paginated:
        pages_list = list(pages_by_num.values())
        total_pages = len(pages_list)
        if cutoff_cause == "mid_page":
            require(total_pages >= 1, f"{label}: mid-page cutoff requires >= 1 walked page")
        completed_image_only = False
        has_unmapped = False
        for idx, p in enumerate(pages_list, start=1):
            if p["unmapped_glyph_count"] > 0:
                has_unmapped = True
            cid = f"p{idx}"
            interrupted_mid_page = cutoff_cause == "mid_page" and idx == total_pages
            if p["line_count"] == 0:
                require(cid not in containers, f"{label}: empty container {cid} present")
                require(p["utf8_bytes"] == 0 and p["scalar_count"] == 0, f"{label}: non-zero counts on empty page")
                # Exempt ONLY a genuinely interrupted mid-page stop; max_pages boundary stops completed every walked page!
                if p["image_count"] > 0 and not interrupted_mid_page:
                    completed_image_only = True
            else:
                require(cid in containers, f"{label}: missing container {cid}")
                c_leaves = [leaf_by_id[ch] for ch in containers[cid]["children"]]  # type: ignore[index]
                require(p["line_count"] == len(c_leaves), f"{label}: line_count mismatch on page {idx}")
                require(
                    p["utf8_bytes"] == sum(len(str(x["text"]).encode("utf-8")) for x in c_leaves),
                    f"{label}: utf8_bytes mismatch on page {idx}",
                )
                require(
                    p["scalar_count"] == sum(len(str(x["text"])) for x in c_leaves),
                    f"{label}: scalar_count mismatch on page {idx}",
                )
        if completed_image_only:
            require("image_only_pages" in reasons, f"{label}: completed image-only page missing image_only_pages reason")
        else:
            require("image_only_pages" not in reasons, f"{label}: spurious image_only_pages reason without completed image-only page")
        if has_unmapped:
            require("undecodable_glyphs" in reasons, f"{label}: unmapped glyphs missing undecodable_glyphs reason")
        else:
            require("undecodable_glyphs" not in reasons, f"{label}: spurious undecodable_glyphs reason")


def check_coverage_profile(
    stem: str,
    cov: dict[str, object],
    doc: dict[str, object],
    expected_subject_uri: str,
    *,
    lim_obj: dict[str, object] | None = None,
    cutoff_cause: str | None = None,
) -> str:
    require(
        cov["subject"] == {"subject_uri": expected_subject_uri},
        f"{stem}: coverage subject {cov['subject']} != {expected_subject_uri}",
    )
    reasons: list[str] = doc["quality"]["reasons"]  # type: ignore[index]
    doc_status = str(doc["quality"]["status"])  # type: ignore[index]
    require(cov["coverage_state"] == doc_status, f"{stem}: coverage_state != document.quality.status")

    pages: list[dict[str, int]] = doc["pages"]  # type: ignore[assignment]
    walked_count = len(pages)

    claims: list[dict[str, object]] = cov["claims"]  # type: ignore[assignment]
    require(len(claims) >= 1, f"{stem}: empty claims")

    c0 = claims[0]
    require(c0["scope"] == {"prefix": "pages"}, f"{stem}: claim[0] must be prefix='pages'")
    require(c0["basis"] == "confirmed" and c0["method"] == "enumerated", f"{stem}: claim[0] bad basis/method")
    v0: dict[str, object] = c0["volume"]  # type: ignore[assignment]
    require(v0["unit"] == "pages_enumerated", f"{stem}: claim[0] bad unit {v0.get('unit')}")
    require(
        is_exact_int(v0.get("observed")) and v0["observed"] == walked_count,
        f"{stem}: claim[0] observed {v0.get('observed')} != {walked_count}",
    )
    require("expected" in v0 and is_exact_int(v0["expected"]), f"{stem}: claim[0] missing integral expected total")
    expected_total = int(v0["expected"])  # type: ignore[arg-type]
    require(expected_total >= walked_count, f"{stem}: expected total {expected_total} < observed {walked_count}")

    truncated = "limit_truncated" in reasons
    if not truncated:
        require(expected_total == walked_count, f"{stem}: non-truncated run expected {expected_total} != {walked_count}")
        if cutoff_cause is not None:
            require(cutoff_cause == "none", f"{stem}: non-truncated coverage given cutoff_cause={cutoff_cause}")
        resolved_cause = "none"
    else:
        if cutoff_cause is not None:
            require(cutoff_cause in ("max_pages", "mid_page"), f"{stem}: bad cutoff_cause {cutoff_cause}")
            resolved_cause = cutoff_cause
        else:
            raw_gaps: list[dict[str, object]] = cov.get("gaps", [])  # type: ignore[assignment]
            trunc_gaps = [g for g in raw_gaps if g.get("code") == "limit_truncated"]
            require(
                len(trunc_gaps) == 1,
                f"{stem}: truncated coverage requires exactly 1 limit_truncated gap, got {trunc_gaps}",
            )
            t_scope = trunc_gaps[0].get("scope")
            if t_scope == {"prefix": "pages"}:
                resolved_cause = "max_pages"
            elif walked_count >= 1 and t_scope == {"partition": {"page": str(walked_count)}}:
                resolved_cause = "mid_page"
            else:
                raise ControlFailure(f"{stem}: invalid limit_truncated gap scope {t_scope} for walked_count={walked_count}")

        if resolved_cause == "max_pages":
            require(
                expected_total > walked_count,
                f"{stem}: max_pages truncation requires expected ({expected_total}) > observed ({walked_count})",
            )
            if lim_obj is not None:
                max_p = int(lim_obj["budgets"]["max_pages"])  # type: ignore[index]
                require(
                    walked_count == max_p,
                    f"{stem}: max_pages prefix gap requires walked_count ({walked_count}) == budgets.max_pages ({max_p})",
                )
        else:
            require(walked_count >= 1, f"{stem}: mid-page truncation requires >= 1 walked page")
            if lim_obj is not None:
                max_p = int(lim_obj["budgets"]["max_pages"])  # type: ignore[index]
                require(
                    walked_count <= max_p,
                    f"{stem}: walked_count ({walked_count}) exceeds budgets.max_pages ({max_p})",
                )

    expected_text_pages = [p for p in pages if p["line_count"] > 0]
    require(
        len(claims) == 1 + len(expected_text_pages),
        f"{stem}: expected {1 + len(expected_text_pages)} claims, got {len(claims)}",
    )
    for claim, p in zip(claims[1:], expected_text_pages):
        p_str = str(p["page"])
        require(
            claim["scope"] == {"partition": {"page": p_str}},
            f"{stem}: expected scope page={p_str}, got {claim['scope']}",
        )
        require(claim["basis"] == "confirmed" and claim["method"] == "enumerated", f"{stem}: page {p_str} bad basis/method")
        vol: dict[str, object] = claim["volume"]  # type: ignore[assignment]
        require(vol["unit"] == "utf8_bytes" and "expected" not in vol, f"{stem}: page {p_str} bad volume shape {vol}")
        require(
            is_exact_int(vol.get("observed")) and vol["observed"] == p["utf8_bytes"],
            f"{stem}: page {p_str} observed {vol.get('observed')} != {p['utf8_bytes']}",
        )

    expected_gaps: list[dict[str, object]] = []
    for idx, p in enumerate(pages, start=1):
        p_str = str(idx)
        page_codes: list[str] = []
        interrupted_here = resolved_cause == "mid_page" and idx == walked_count
        if p["line_count"] == 0 and p["image_count"] > 0 and not interrupted_here:
            page_codes.append("image_only")
        if p["unmapped_glyph_count"] > 0:
            page_codes.append("undecodable_font")
        if interrupted_here:
            page_codes.append("limit_truncated")
        for code in sorted(page_codes):
            expected_gaps.append({"code": code, "scope": {"partition": {"page": p_str}}})

    if resolved_cause == "max_pages":
        expected_gaps.append({"code": "limit_truncated", "scope": {"prefix": "pages"}})

    if not expected_gaps:
        require("gaps" not in cov, f"{stem}: empty gaps must be omitted when complete")
    else:
        require("gaps" in cov, f"{stem}: missing required gaps {expected_gaps}")
        require(cov["gaps"] == expected_gaps, f"{stem}: gaps {cov['gaps']} != expected {expected_gaps}")

    return resolved_cause


def check_ok_bundle_semantics(
    stem: str,
    rec: dict[str, object],
    doc: dict[str, object],
    lim_obj: dict[str, object],
    cov: dict[str, object] | None = None,
    expected_subject_uri: str | None = None,
) -> None:
    fmt_kind = str(rec["format"]["kind"])  # type: ignore[index]
    rec_q: dict[str, object] = rec["quality"]  # type: ignore[assignment]
    require(rec_q["reasons"] == sorted(rec_q["reasons"]), f"{stem}: receipt quality.reasons unsorted")  # type: ignore[arg-type]
    require(rec["quality"] == doc["quality"], f"{stem}: receipt.quality != document.quality")

    budgets: dict[str, int] = lim_obj["budgets"]  # type: ignore[assignment]
    input_bytes = int(rec["input_bytes"])  # type: ignore[arg-type]
    output_bytes = len(str(doc["text"]).encode("utf-8"))
    block_count = len(doc["blocks"])  # type: ignore[arg-type]

    require(
        input_bytes <= budgets["max_input_bytes"],
        f"{stem}: receipt.input_bytes ({input_bytes}) > budgets.max_input_bytes ({budgets['max_input_bytes']})",
    )
    require(
        output_bytes <= budgets["max_output_bytes"],
        f"{stem}: document UTF-8 bytes ({output_bytes}) > budgets.max_output_bytes ({budgets['max_output_bytes']})",
    )
    require(
        block_count <= budgets["max_blocks"],
        f"{stem}: block count ({block_count}) > budgets.max_blocks ({budgets['max_blocks']})",
    )

    reasons: list[str] = doc["quality"]["reasons"]  # type: ignore[index]
    if "limit_truncated" in reasons:
        require(
            lim_obj["output_overflow"] == "truncate_partial",
            f"{stem}: limit_truncated emitted when output_overflow={lim_obj['output_overflow']!r}",
        )

    if fmt_kind in ("pdf", "pptx"):
        pages: list[dict[str, int]] = doc["pages"]  # type: ignore[assignment]
        require(
            len(pages) <= budgets["max_pages"],
            f"{stem}: walked pages ({len(pages)}) > budgets.max_pages ({budgets['max_pages']})",
        )
        if fmt_kind == "pdf":
            min_glyphs = sum(p["line_count"] + p["unmapped_glyph_count"] for p in pages)
            require(
                min_glyphs <= budgets["max_positioned_glyphs"],
                f"{stem}: observed glyph lower bound ({min_glyphs}) > budgets.max_positioned_glyphs ({budgets['max_positioned_glyphs']})",
            )
        require(cov is not None and expected_subject_uri is not None, f"{stem}: paginated ok bundle missing coverage")
        resolved_cause = check_coverage_profile(
            stem,
            cov,  # type: ignore[arg-type]
            doc,
            expected_subject_uri,  # type: ignore[arg-type]
            lim_obj=lim_obj,
        )
        check_document_invariants(doc, fmt_kind, f"{stem}.document.json", cutoff_cause=resolved_cause)
    else:
        require(cov is None, f"{stem}: non-paginated bundle unexpected coverage")
        resolved_cause = "mid_page" if "limit_truncated" in reasons else "none"
        check_document_invariants(doc, fmt_kind, f"{stem}.document.json", cutoff_cause=resolved_cause)


def check_refused_bundle_semantics(stem: str, rec: dict[str, object], lim_obj: dict[str, object]) -> None:
    budgets: dict[str, int] = lim_obj["budgets"]  # type: ignore[assignment]
    refusal: dict[str, object] = rec["refusal"]  # type: ignore[assignment]
    input_bytes = int(rec["input_bytes"])  # type: ignore[arg-type]
    if refusal["kind"] == "limit_exceeded":
        code = str(refusal["code"])
        expected_budget = budgets[code]
        require(
            refusal["budget"] == expected_budget,
            f"{stem}: refusal.budget {refusal['budget']} != limits.budgets[{code}] ({expected_budget})",
        )
        if code == "max_input_bytes":
            require(
                input_bytes > expected_budget,
                f"{stem}: max_input_bytes refusal requires input_bytes ({input_bytes}) > budget ({expected_budget})",
            )
        else:
            require(
                input_bytes <= budgets["max_input_bytes"],
                f"{stem}: post-Phase-1 refusal has input_bytes ({input_bytes}) > max_input_bytes ({budgets['max_input_bytes']})",
            )
        if code in ("max_pages", "max_blocks", "max_output_bytes"):
            require(
                lim_obj["output_overflow"] == "refuse",
                f"{stem}: output limit refusal requires output_overflow='refuse', got {lim_obj['output_overflow']!r}",
            )


def check_bundle_tie_out(
    stem: str,
    rec_path: Path,
    rec: dict[str, object],
    limits_by_id: dict[tuple[str, int], tuple[Path, dict[str, object], str]],
) -> None:
    lp: dict[str, object] = rec["limits_profile"]  # type: ignore[assignment]
    key = (str(lp["profile_id"]), int(lp["revision"]))  # type: ignore[arg-type]
    require(key in limits_by_id, f"{stem}: unknown limits_profile {key}")
    _, lim_obj, lim_jcs_sha = limits_by_id[key]
    require(
        lp["effective_limits_jcs_sha256"] == lim_jcs_sha,
        f"{stem}: effective_limits_jcs_sha256 mismatch ({lp['effective_limits_jcs_sha256']} != {lim_jcs_sha})",
    )

    fmt_kind = str(rec["format"]["kind"])  # type: ignore[index]

    if rec["outcome"] == "ok":
        doc_path = EXAMPLES / f"{stem}.document.json"
        require(doc_path.exists(), f"{stem}: missing paired document {doc_path.name}")
        doc = read_json(doc_path)
        require(
            rec["document_jcs_sha256"] == jcs_digest_via_goneat(doc_path),
            f"{stem}: document_jcs_sha256 mismatch",
        )
        cov_path = EXAMPLES / f"{stem}.coverage.json"
        if fmt_kind in ("pdf", "pptx"):
            require(cov_path.exists(), f"{stem}: paginated ok bundle missing {cov_path.name}")
            cov = read_json(cov_path)
            expected_subject_uri = f"urn:docprims:receipt:{jcs_hex_via_goneat(rec_path)}"
            check_ok_bundle_semantics(stem, rec, doc, lim_obj, cov=cov, expected_subject_uri=expected_subject_uri)
        else:
            require(not cov_path.exists(), f"{stem}: non-paginated bundle unexpected coverage file")
            check_ok_bundle_semantics(stem, rec, doc, lim_obj)
    else:
        check_refused_bundle_semantics(stem, rec, lim_obj)


def main() -> None:
    require(
        CRUCIBLE_COV_SCHEMA.is_file(),
        f"missing required Crucible coverage-attestation schema at {CRUCIBLE_COV_SCHEMA}",
    )
    actual_examples = tuple(sorted(p.name for p in EXAMPLES.glob("*.json")))
    require(
        actual_examples == EXPECTED_EXAMPLE_FILES,
        f"example inventory mismatch:\n  got:      {actual_examples}\n  expected: {EXPECTED_EXAMPLE_FILES}",
    )

    verify_fixed_point_geometry_vectors()

    manifest = read_json(BASE / "contract.json")
    require(manifest["capability"] == "contract: docprims-extraction/v0", "bad capability")
    require(manifest["status"] == "proposed", "expected proposed status")

    doc_schema = BASE / str(manifest["entry_schema"])
    obj_schemas: dict[str, str] = manifest["object_schemas"]  # type: ignore[assignment]
    limits_schema = BASE / obj_schemas["limits"]
    receipt_schema = BASE / obj_schemas["receipt"]
    refusal_schema = BASE / obj_schemas["refusal"]

    for s in (doc_schema, limits_schema, receipt_schema, refusal_schema, CRUCIBLE_COV_SCHEMA):
        goneat_validate_schema(s)

    limits_by_id: dict[tuple[str, int], tuple[Path, dict[str, object], str]] = {}
    for lim_file in [EXAMPLES / "default-limits.json"] + sorted(EXAMPLES.glob("*.limits.json")):
        assert_valid(limits_schema, lim_file)
        lim_obj = read_json(lim_file)
        key = (str(lim_obj["profile_id"]), int(lim_obj["revision"]))  # type: ignore[arg-type]
        limits_by_id[key] = (lim_file, lim_obj, jcs_digest_via_goneat(lim_file))

    for doc_file in sorted(EXAMPLES.glob("*.document.json")):
        assert_valid(doc_schema, doc_file)

    for cov_file in sorted(EXAMPLES.glob("*.coverage.json")):
        assert_valid(CRUCIBLE_COV_SCHEMA, cov_file)

    for rec_file in sorted(EXAMPLES.glob("*.receipt.json")):
        assert_valid(receipt_schema, rec_file)
        rec = read_json(rec_file)
        stem = rec_file.name[: -len(".receipt.json")]
        check_bundle_tie_out(stem, rec_file, rec, limits_by_id)

    # === Negative Controls (Schema + Semantic Tie-Outs, EPR-0002) ===
    ex1_doc = read_json(EXAMPLES / "ex1-two-page-multibyte.document.json")
    ex1_rec = read_json(EXAMPLES / "ex1-two-page-multibyte.receipt.json")
    ex1_cov = read_json(EXAMPLES / "ex1-two-page-multibyte.coverage.json")
    ex2_doc = read_json(EXAMPLES / "ex2-two-page-all-scanned.document.json")
    ex2_cov = read_json(EXAMPLES / "ex2-two-page-all-scanned.coverage.json")
    ex3b_doc = read_json(EXAMPLES / "ex3b-cap50-truncate.document.json")
    ex3b_rec = read_json(EXAMPLES / "ex3b-cap50-truncate.receipt.json")
    ex3b_cov = read_json(EXAMPLES / "ex3b-cap50-truncate.coverage.json")
    ex3b_lim = read_json(EXAMPLES / "ex3b-cap50-truncate.limits.json")
    ex5_doc = read_json(EXAMPLES / "ex5-cap0-combined-reasons.document.json")
    ex6_doc = read_json(EXAMPLES / "ex6-xlsx-sparse-rows.document.json")
    ex7_doc = read_json(EXAMPLES / "ex7-maxpages1-image-page1.document.json")
    ex7_rec = read_json(EXAMPLES / "ex7-maxpages1-image-page1.receipt.json")
    ex7_cov = read_json(EXAMPLES / "ex7-maxpages1-image-page1.coverage.json")
    ex7_lim = read_json(EXAMPLES / "ex7-maxpages1-image-page1.limits.json")
    ex8_doc = read_json(EXAMPLES / "ex8-maxpages0-truncate.document.json")
    ex8_cov = read_json(EXAMPLES / "ex8-maxpages0-truncate.coverage.json")
    ex8_lim = read_json(EXAMPLES / "ex8-maxpages0-truncate.limits.json")
    def_lim = read_json(EXAMPLES / "default-limits.json")

    # N1: Wrong capability token or extra capability element
    bad = copy.deepcopy(ex1_doc)
    bad["capabilities"] = ["contract: wrong/v0"]
    assert_invalid_schema_obj(doc_schema, bad, "wrong capability token")
    bad2 = copy.deepcopy(ex1_doc)
    bad2["capabilities"] = ["contract: docprims-extraction/v0", "contract: extra/v0"]
    assert_invalid_schema_obj(doc_schema, bad2, "extra capability element in v0")

    # N2: Optional spelling violation (partial with empty reasons)
    bad = copy.deepcopy(ex1_doc)
    bad["quality"] = {"status": "partial", "reasons": []}
    assert_invalid_schema_obj(doc_schema, bad, "document partial with empty reasons")
    bad_rec = copy.deepcopy(ex1_rec)
    bad_rec["quality"] = {"status": "partial", "reasons": []}
    assert_invalid_schema_obj(receipt_schema, bad_rec, "receipt partial with empty reasons")

    # N3: Unsorted quality.reasons or missing completed-page image_only_pages reason
    bad = copy.deepcopy(ex5_doc)
    bad["quality"] = {"status": "partial", "reasons": ["undecodable_glyphs", "limit_truncated"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad, "pdf", "unsorted-reasons", cutoff_cause="mid_page"),
        "unsorted quality.reasons",
    )
    bad_missing_img = copy.deepcopy(ex5_doc)
    bad_missing_img["quality"] = {"status": "partial", "reasons": ["limit_truncated", "undecodable_glyphs"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad_missing_img, "pdf", "dropped-completed-page-image-only", cutoff_cause="mid_page"),
        "dropped image_only_pages from completed page 1 under mid-page truncation",
    )

    # N4: Safe integer overflow > 2^53 - 1 in bbox_mpt & container bbox != child union
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][1]["loc"]["bbox_mpt"] = [0, 0, 9007199254740992, 1000]  # type: ignore[index]
    assert_invalid_schema_obj(doc_schema, bad, "integer > 2^53 - 1 in bbox_mpt")
    bad_union = copy.deepcopy(ex1_doc)
    bad_union["blocks"][0]["loc"]["bbox_mpt"] = [0, 0, 999999, 999999]  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_union, "pdf", "bad-container-union"),
        "container bbox != child union",
    )

    # N5: Container block carrying duplicate text field or empty leaf text
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][0]["text"] = "duplicate"  # type: ignore[index]
    assert_invalid_schema_obj(doc_schema, bad, "container block carrying text")
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][1]["text"] = ""  # type: ignore[index]
    assert_invalid_schema_obj(doc_schema, bad, "empty leaf text")

    # N6: Block kind coupled to wrong locator kind or wrong document format
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][1]["loc"] = {"kind": "xml:locator", "index": 0}  # type: ignore[index]
    assert_invalid_schema_obj(doc_schema, bad, "pdf:line with xml:locator")
    bad_fmt_blk = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "A",
        "pages": [],
        "blocks": [
            {
                "id": "b0",
                "kind": "xml:text",
                "text": "A",
                "doc_text_range": {"start_byte": 0, "end_byte": 1},
                "loc": {"kind": "xml:locator", "index": 0},
            }
        ],
    }
    assert_semantic_failure(
        lambda: check_document_invariants(bad_fmt_blk, "pdf", "xml-block-in-pdf"),
        "xml:text block inside pdf document",
    )

    # N7: Container page missing from pages[] or non-preorder b1 placed after p2
    bad_no_p2 = copy.deepcopy(ex1_doc)
    bad_no_p2["pages"] = [ex1_doc["pages"][0]]  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_no_p2, "pdf", "missing-page2-summary"),
        "p2 container without pages[1] summary",
    )
    bad_order = copy.deepcopy(ex1_doc)
    b_list = list(bad_order["blocks"])  # type: ignore[arg-type]
    bad_order["blocks"] = [b_list[0], b_list[1], b_list[3], b_list[2], b_list[4]]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_order, "pdf", "non-preorder-b1-after-p2"),
        "b1 moved after p2 container",
    )

    # N8: PPTX slide container with paragraph_index or PPTX paragraph leaf missing paragraph_index
    pptx_doc = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "Slide title",
        "pages": [
            {
                "page": 1,
                "width_mpt": 960000,
                "height_mpt": 540000,
                "rotation_deg": 0,
                "line_count": 1,
                "utf8_bytes": 11,
                "scalar_count": 11,
                "image_count": 0,
                "unmapped_glyph_count": 0,
            }
        ],
        "blocks": [
            {
                "id": "p1",
                "kind": "pptx:slide",
                "doc_text_range": {"start_byte": 0, "end_byte": 11},
                "children": ["b0"],
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1, "paragraph_index": 0},
            },
            {
                "id": "b0",
                "kind": "pptx:paragraph",
                "parent": "p1",
                "text": "Slide title",
                "doc_text_range": {"start_byte": 0, "end_byte": 11},
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1, "paragraph_index": 0},
            },
        ],
    }
    assert_invalid_schema_obj(doc_schema, pptx_doc, "pptx:slide carrying paragraph_index")
    pptx_doc2 = copy.deepcopy(pptx_doc)
    del pptx_doc2["blocks"][0]["loc"]["paragraph_index"]  # type: ignore[index]
    del pptx_doc2["blocks"][1]["loc"]["paragraph_index"]  # type: ignore[index]
    assert_invalid_schema_obj(doc_schema, pptx_doc2, "pptx:paragraph missing paragraph_index")

    # N9: Repeated identical text leaves pointing at the same [2, 3) slice
    rep_doc = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "A\nA",
        "blocks": [
            {
                "id": "b0",
                "kind": "xml:text",
                "text": "A",
                "doc_text_range": {"start_byte": 2, "end_byte": 3},
                "loc": {"kind": "xml:locator", "index": 0},
            },
            {
                "id": "b1",
                "kind": "xml:text",
                "text": "A",
                "doc_text_range": {"start_byte": 2, "end_byte": 3},
                "loc": {"kind": "xml:locator", "index": 1},
            },
        ],
    }
    assert_semantic_failure(
        lambda: check_document_invariants(rep_doc, "xml", "repeated-slice-alias"),
        "repeated text non-cumulative byte ranges",
    )

    # N10: XLSX cells-to-text mismatch, forbidden NUL in cell, trailing empty cell, and multibyte sheet_name > 256 UTF-8 bytes
    bad_xlsx = copy.deepcopy(ex6_doc)
    bad_xlsx["blocks"][0]["cells"] = ["Different", "", "Coût €"]  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx, "xlsx", "xlsx-cells-mismatch"),
        "xlsx cells != tab-joined text",
    )
    bad_xlsx_nul = copy.deepcopy(ex6_doc)
    bad_xlsx_nul["blocks"][0]["cells"] = ["Bad\x00", "", "Coût €"]  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx_nul, "xlsx", "xlsx-cell-nul"),
        "xlsx cell containing NUL",
    )
    bad_xlsx_trail = copy.deepcopy(ex6_doc)
    bad_xlsx_trail["blocks"][0]["cells"] = ["Item", "", "Coût €", ""]  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx_trail, "xlsx", "xlsx-trailing-empty"),
        "xlsx trailing empty cell",
    )
    bad_xlsx_utf8 = copy.deepcopy(ex6_doc)
    bad_xlsx_utf8["blocks"][0]["loc"]["sheet_name"] = "é" * 200  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx_utf8, "xlsx", "xlsx-sheet-name-utf8-overflow"),
        "sheet_name exceeding 256 UTF-8 bytes",
    )

    # N11: Coverage profile mutations + max_pages=1 completed image-only & max_pages=0 prefix-gap controls
    ex2_subj = str(ex2_cov["subject"]["subject_uri"])  # type: ignore[index]
    bad_cov_nogap = copy.deepcopy(ex2_cov)
    del bad_cov_nogap["gaps"]
    assert_semantic_failure(
        lambda: check_coverage_profile("ex2-nogap", bad_cov_nogap, ex2_doc, ex2_subj),
        "dropped required image_only gaps",
    )
    ex1_subj = str(ex1_cov["subject"]["subject_uri"])  # type: ignore[index]
    bad_cov_float = copy.deepcopy(ex1_cov)
    bad_cov_float["claims"][1]["volume"]["observed"] = 45.5  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_coverage_profile("ex1-float", bad_cov_float, ex1_doc, ex1_subj),
        "non-integer coverage volume",
    )
    bad_cov_exp = copy.deepcopy(ex1_cov)
    bad_cov_exp["claims"][0]["volume"]["expected"] = 1  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_coverage_profile("ex1-bad-exp", bad_cov_exp, ex1_doc, ex1_subj),
        "expected pages < observed pages",
    )
    bad_cov_extra = copy.deepcopy(ex1_cov)
    bad_cov_extra["claims"].append(  # type: ignore[attr-defined]
        {
            "scope": {"partition": {"page": "99"}},
            "basis": "confirmed",
            "method": "enumerated",
            "volume": {"unit": "utf8_bytes", "observed": 10},
        }
    )
    assert_semantic_failure(
        lambda: check_coverage_profile("ex1-extra-page", bad_cov_extra, ex1_doc, ex1_subj),
        "extra nonexistent page-99 claim",
    )

    # max_pages=1 completed image-only final walked page MUST NOT lose image_only_pages or image_only gap
    ex7_subj = str(ex7_cov["subject"]["subject_uri"])  # type: ignore[index]
    bad_ex7_doc = copy.deepcopy(ex7_doc)
    bad_ex7_doc["quality"] = {"status": "partial", "reasons": ["limit_truncated"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad_ex7_doc, "pdf", "ex7-dropped-image-only-reason", cutoff_cause="max_pages"),
        "max_pages=1 completed image-only page missing image_only_pages reason",
    )
    bad_ex7_rec = copy.deepcopy(ex7_rec)
    bad_ex7_rec["quality"] = bad_ex7_doc["quality"]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("ex7-bad-doc", bad_ex7_rec, bad_ex7_doc, ex7_lim, cov=ex7_cov, expected_subject_uri=ex7_subj),
        "max_pages=1 bundle dropping image_only_pages while keeping prefix gap",
    )
    bad_ex7_cov_no_img = copy.deepcopy(ex7_cov)
    bad_ex7_cov_no_img["gaps"] = [{"code": "limit_truncated", "scope": {"prefix": "pages"}}]
    assert_semantic_failure(
        lambda: check_coverage_profile(
            "ex7-dropped-image-only-gap", bad_ex7_cov_no_img, ex7_doc, ex7_subj, lim_obj=ex7_lim, cutoff_cause="max_pages"
        ),
        "max_pages=1 completed image-only page missing image_only gap",
    )
    bad_ex7_cov_wrong_scope = copy.deepcopy(ex7_cov)
    bad_ex7_cov_wrong_scope["gaps"] = [
        {"code": "image_only", "scope": {"partition": {"page": "1"}}},
        {"code": "limit_truncated", "scope": {"partition": {"page": "1"}}},
    ]
    assert_semantic_failure(
        lambda: check_coverage_profile(
            "ex7-wrong-trunc-scope", bad_ex7_cov_wrong_scope, ex7_doc, ex7_subj, lim_obj=ex7_lim, cutoff_cause="max_pages"
        ),
        "max_pages=1 cutoff using page-partition scope instead of prefix='pages'",
    )

    # max_pages=0 MUST carry prefix='pages' limit_truncated gap and reject its omission or page-partition scope
    ex8_subj = str(ex8_cov["subject"]["subject_uri"])  # type: ignore[index]
    bad_ex8_no_gap = copy.deepcopy(ex8_cov)
    del bad_ex8_no_gap["gaps"]
    assert_semantic_failure(
        lambda: check_coverage_profile("ex8-omitted-prefix-gap", bad_ex8_no_gap, ex8_doc, ex8_subj, lim_obj=ex8_lim),
        "max_pages=0 omitting required prefix='pages' limit_truncated gap",
    )
    bad_ex8_page_gap = copy.deepcopy(ex8_cov)
    bad_ex8_page_gap["gaps"] = [{"code": "limit_truncated", "scope": {"partition": {"page": "1"}}}]
    assert_semantic_failure(
        lambda: check_coverage_profile("ex8-page-gap", bad_ex8_page_gap, ex8_doc, ex8_subj, lim_obj=ex8_lim),
        "max_pages=0 using partition page=1 gap with 0 walked pages",
    )

    # Mid-page truncation (walked=2 < max_pages=10000) claiming prefix='pages' gap MUST fail against lim_obj
    ex3b_subj = str(ex3b_cov["subject"]["subject_uri"])  # type: ignore[index]
    bad_ex3b_prefix = copy.deepcopy(ex3b_cov)
    bad_ex3b_prefix["gaps"] = [{"code": "limit_truncated", "scope": {"prefix": "pages"}}]
    assert_semantic_failure(
        lambda: check_coverage_profile("ex3b-false-prefix", bad_ex3b_prefix, ex3b_doc, ex3b_subj, lim_obj=ex3b_lim),
        "mid-page truncation falsely claiming max_pages prefix gap when walked_count != max_pages",
    )

    # N12: Effective resource-limit and overflow-policy compliance on outcome == "ok"
    for zero_budget_name in ("max_input_bytes", "max_output_bytes", "max_blocks", "max_pages"):
        bad_lim_zero = copy.deepcopy(def_lim)
        bad_lim_zero["budgets"][zero_budget_name] = 0  # type: ignore[index]
        assert_semantic_failure(
            lambda lim=bad_lim_zero: check_ok_bundle_semantics(
                "ex1-over-budget", ex1_rec, ex1_doc, lim, cov=ex1_cov, expected_subject_uri=ex1_subj
            ),
            f"outcome=ok violating effective {zero_budget_name}=0",
        )
    bad_lim_refuse_on_trunc = copy.deepcopy(ex3b_lim)
    bad_lim_refuse_on_trunc["output_overflow"] = "refuse"
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "ex3b-refuse-policy", ex3b_rec, ex3b_doc, bad_lim_refuse_on_trunc, cov=ex3b_cov, expected_subject_uri=ex3b_subj
        ),
        "limit_truncated outcome=ok when effective output_overflow='refuse'",
    )

    # N13: Receipt format coupling & encrypted/uninspected security_posture rules
    bad = copy.deepcopy(ex1_rec)
    bad["format"] = {"family": "text", "kind": "pdf"}
    assert_invalid_schema_obj(receipt_schema, bad, "format family=text with kind=pdf")
    bad = copy.deepcopy(ex1_rec)
    bad["security_posture"]["handler"] = "Adobe.PubSec"  # type: ignore[index]
    assert_invalid_schema_obj(receipt_schema, bad, "encrypted outcome=ok with non-standard handler")
    bad = copy.deepcopy(ex1_rec)
    bad["security_posture"]["revision"] = 1  # type: ignore[index]
    assert_invalid_schema_obj(receipt_schema, bad, "encrypted outcome=ok with revision 1")
    bad = copy.deepcopy(ex1_rec)
    bad["format"] = {"family": "ooxml", "kind": "docx"}
    assert_invalid_schema_obj(receipt_schema, bad, "encrypted outcome=ok on non-pdf format")
    bad = copy.deepcopy(ex1_rec)
    bad["security_posture"] = {
        "state": "encrypted",
        "handler": "standard",
        "revision": 6,
        "empty_user_password": False,
        "permissions_mask": -1516,
    }
    assert_invalid_schema_obj(receipt_schema, bad, "outcome=ok with empty_user_password=false")
    bad = copy.deepcopy(ex1_rec)
    bad["security_posture"] = {"state": "uninspected"}
    assert_invalid_schema_obj(receipt_schema, bad, "outcome=ok with security_posture=uninspected")
    bad_enc_ref = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "input_sha256": "sha256:" + "99" * 32,
        "input_bytes": 512,
        "format": {"family": "pdf", "kind": "pdf"},
        "engine": {"name": "docprims", "tree": "go", "version": "0.2.0"},
        "text_assembly_profile": "docprims-text-assembly/v0",
        "limits_profile": ex1_rec["limits_profile"],
        "security_posture": {"state": "unencrypted"},
        "sensitivity": "unknown",
        "outcome": "refused",
        "refusal": {"kind": "encrypted", "code": "password_required"},
    }
    assert_invalid_schema_obj(receipt_schema, bad_enc_ref, "encrypted refusal with state=unencrypted")

    # N14: Refusal & Limits schema guards
    assert_invalid_schema_obj(
        refusal_schema,
        {"kind": "limit_exceeded", "code": "max_output_bytes", "budget": 50, "observed": 66},
        "limit_exceeded carrying non-deterministic observed field",
    )
    assert_invalid_schema_obj(
        refusal_schema,
        {"kind": "unsupported", "code": "invalid_pdf_xref"},
        "mismatched refusal kind/code",
    )
    assert_invalid_schema_obj(
        refusal_schema,
        {"kind": "limit_exceeded", "code": "max_output_bytes"},
        "limit_exceeded without budget",
    )
    bad_lim_unknown = copy.deepcopy(def_lim)
    bad_lim_unknown["budgets"]["unknown_budget"] = 10  # type: ignore[index]
    assert_invalid_schema_obj(limits_schema, bad_lim_unknown, "unknown budget field")

    # N15: Cross-artifact digest tie-out mutation
    bad_tie = copy.deepcopy(ex1_rec)
    bad_tie["limits_profile"]["effective_limits_jcs_sha256"] = "sha256:" + "00" * 32  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_bundle_tie_out(
            "ex1-two-page-multibyte",
            EXAMPLES / "ex1-two-page-multibyte.receipt.json",
            bad_tie,
            limits_by_id,
        ),
        "tampered effective_limits_jcs_sha256",
    )

    total_neg = SCHEMA_NEG_CONTROLS + SEMANTIC_NEG_CONTROLS
    print(
        f"docprims-extraction/v0: all schemas, {len(EXPECTED_EXAMPLE_FILES)} inventoried examples, "
        f"geometry/rotation/admission vectors, cross-artifact JCS tie-outs, and {total_neg} negative controls "
        f"({SCHEMA_NEG_CONTROLS} schema + {SEMANTIC_NEG_CONTROLS} semantic) PASSED."
    )


if __name__ == "__main__":
    main()
